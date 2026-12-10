import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {existsSync} from 'node:fs';
import {cp, mkdtemp, readFile, rm, writeFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright';

const root = fileURLToPath(new URL('../', import.meta.url));
const workspace = await mkdtemp(join(tmpdir(), 'private-chat-browser-'));
const venvPython = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const python = process.env.PYTHON || (existsSync(venvPython) ? venvPython : 'python');
const cve = 'CVE-2023-4863';
const wide = `${cve}. The`;
const original = `This describes ${wide} issue was published.`;
const cveSentence = `...historically affected by ${cve}. The application also returned build metadata...`;
const publicFile = join(workspace, 'public.json');
const modelInputs = [];
const stub = createServer(async (request, response) => {
  response.setHeader('Content-Type', 'application/json');
  if (request.url === '/api/tags') {
    response.end(JSON.stringify({models: [{name: 'browser-test'}]}));
    return;
  }
  if (request.url !== '/api/chat' || request.method !== 'POST') {
    response.writeHead(404).end('{}');
    return;
  }
  let body = '';
  for await (const chunk of request) body += chunk;
  const {messages} = JSON.parse(body);
  const input = JSON.parse(messages[1].content).text_to_analyze;
  modelInputs.push(input);
  const entities = [];
  if (input.endsWith('. The issue was published.')) {
    // Over-select by the same amount whether the identifier or a marker is visible.
    const span = input.includes(wide) ? wide : input.match(/\[\[PUBLIC_KNOWN_[\da-f]+_\d+\]\]\. The/)?.[0];
    if (span) entities.push({text: span, kind: 'CLIENT'});
  }
  response.end(JSON.stringify({done: true, done_reason: 'stop',
    message: {content: JSON.stringify({entities})}}));
});

let app;
let browser;
try {
  stub.listen(0, '127.0.0.1');
  await once(stub, 'listening');
  assert.notEqual(stub.address().port, 8787);
  await Promise.all(['server.py', 'privacy_engine.py', 'vendor', 'static'].map(path =>
    cp(join(root, path), join(workspace, path), {recursive: true})));
  // The isolated app uses test copies of the data files and its own configuration.
  await Promise.all([
    writeFile(publicFile, '{"terms":[]}'),
    writeFile(join(workspace, 'glossary.json'), '{"terms":[]}'),
    writeFile(join(workspace, 'config.json'), JSON.stringify({
      local_ai: `http://127.0.0.1:${stub.address().port}`, local_model: 'browser-test',
    })),
  ]);
  const env = {...process.env};
  for (const key of Object.keys(env)) {
    if (key.startsWith('PI_PRIVACY_') || key.startsWith('PRIVATE_CHAT_')) delete env[key];
  }
  app = spawn(python, ['-u', '-c', `
from pathlib import Path
from werkzeug.serving import make_server
import server

workspace = Path.cwd()
server.chats.clear()
server.CHATS_DIR = workspace / 'chats'
server.PUBLIC = workspace / 'public.json'
server.GLOSSARY = workspace / 'glossary.json'
httpd = make_server('127.0.0.1', 0, server.app, threaded=True)
server.PORT = httpd.server_port
assert server.PORT != 8787
server.ORIGIN = f'http://127.0.0.1:{server.PORT}'
server.ALLOWED_HOSTS = {f'127.0.0.1:{server.PORT}'}
print(server.ORIGIN, flush=True)
httpd.serve_forever()
`], {cwd: workspace, env, stdio: ['ignore', 'pipe', 'inherit']});
  const lines = createInterface({input: app.stdout});
  const origin = await Promise.race([
    once(lines, 'line').then(([line]) => line),
    once(app, 'exit').then(([code]) => { throw new Error(`Test app exited with code ${code}`); }),
  ]);
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  browser = await chromium.launch(process.env.BROWSER_EXECUTABLE ?
    {executablePath: process.env.BROWSER_EXECUTABLE} : {});
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  page.setDefaultTimeout(10_000);
  await page.goto(origin);
  await page.locator('#review-toggle').check();
  await page.locator('#compare-toggle').check();
  const send = async (text = original) => {
    await page.locator('#prompt').fill(text);
    await page.locator('#send').click();
    await page.locator('#review').waitFor({state: 'visible'});
  };

  // With an empty public list the stub hides the whole reported span.
  await send();
  const hidden = page.locator('#original-text [data-ref^="[[PRIVATE_CLIENT_"]');
  assert.equal(await hidden.locator('.value-text').textContent(), wide);
  assert.deepEqual(modelInputs, [original]);

  // A real click and bracket adjustments save the exact public identifier.
  await hidden.locator('.value-text').click();
  const publicMark = page.locator('#review-text [data-released]');
  const rightBracket = publicMark.locator('[data-edge="right"]');
  for (let end = wide.length; end > cve.length; end--) {
    await rightBracket.press('ArrowLeft');
    await page.locator(`#review-text [data-released="${wide.slice(0, end - 1)}"]`).waitFor();
  }
  assert.deepEqual(JSON.parse(await readFile(publicFile, 'utf8')).terms, [{text: cve, kind: 'CLIENT'}]);
  await page.locator('#review-discard').click();
  await page.locator('#review').waitFor({state: 'hidden'});

  // The same message now reaches the model with the public identifier masked.
  await send();
  assert.equal(modelInputs.length, 2);
  assert.match(modelInputs[1], /\[\[PUBLIC_KNOWN_[\da-f]+_\d+\]\]\. The/);
  assert.ok(!modelInputs[1].includes(cve));
  const checkPublicMark = async (followingText) => {
    for (const pane of ['#review-text', '#original-text', '#redacted-text']) {
      const mark = page.locator(`${pane} [data-released]`);
      assert.equal(await mark.count(), 1);
      assert.equal(await mark.getAttribute('data-released'), cve);
      assert.equal(await mark.evaluate(node => node.nextSibling.nodeValue), followingText);
      assert.equal(await page.locator(`${pane} [data-ref]`).count(), 0);
    }
  };
  await checkPublicMark('. The issue was published.');

  // The reported sentence uses the remembered value with an empty model response.
  await page.locator('#review-discard').click();
  await page.locator('#review').waitFor({state: 'hidden'});
  await send(cveSentence);
  assert.equal(modelInputs.length, 3);
  assert.match(modelInputs[2], /\[\[PUBLIC_KNOWN_[\da-f]+_\d+\]\]\. The application/);
  assert.ok(!modelInputs[2].includes(cve));
  await checkPublicMark('. The application also returned build metadata...');
  assert.ok(await page.locator('#review-degraded').isHidden());
  const approved = page.waitForResponse(response => response.url().endsWith('/approve'));
  await page.locator('#approve').click();
  const response = await approved;
  assert.ok(response.ok());
  const {pending: {outbound}} = await response.json();
  assert.ok(outbound.includes(cveSentence));
  assert.doesNotMatch(outbound, /\[\[(?:PUBLIC_KNOWN|PRIVATE_[A-Z]+)_[\da-f]+_\d+\]\]/);
  console.log('Browser check passed. Both panes and Review mark only the remembered CVE public.');
} finally {
  await browser?.close();
  if (app && app.exitCode === null && app.signalCode === null) {
    const exited = once(app, 'exit');
    app.kill();
    await exited;
  }
  if (stub.listening) await new Promise((resolve, reject) => stub.close(error => error ? reject(error) : resolve()));
  await rm(workspace, {recursive: true, force: true});
}
