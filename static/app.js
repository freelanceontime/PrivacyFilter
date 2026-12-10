'use strict';
const $ = id => document.getElementById(id);
const chats = new Map();
const dispatched = new Set();
let current = null;
let connected = false;
let selectedComparison = null;
let comparisonKey = null;
let boundaryEdit = null;
let polling = false;
// How many values were hidden when a re-check started, so the finished pass can
// report what it added. Null means no re-check is in flight.
let recheckFrom = null;
let creating = false;

async function api(path, body, method = 'POST') {
  const response = await fetch('/api/' + path, {
    method, headers: {'Content-Type': 'application/json', 'X-Private-Chat': '1'},
    ...(method === 'GET' ? {} : {body: JSON.stringify(body || {})})
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'The local service could not complete the request.');
  return data;
}
function error(message) { $('error').textContent = message || ''; $('error').hidden = !message; }
function busy(chat) { return chat && ['filtering', 'reviewing', 'prepared', 'sending'].includes(chat.state); }
const TOKEN = /\[\[PRIVATE_[A-Z]+_[a-f0-9]+_\d+\]\]/g;
let selected = '';
let packagedExtension = null;
let modelDown = false;
let extensionVersion = null;
let chatSignedIn = false;
let chatTabs = 0;
let defaultInstructions = '';
let defaultDetector = '';
let modelReason = '';
const MAX_MESSAGE_LENGTH = 12000;

// Which chat service the filtered message is sent to. The companion owns the
// real registry (extension/providers.js) and reports it in every status reply;
// this list only keeps the selector populated before the companion answers, and
// is replaced by the companion's own list as soon as it does.
const FALLBACK_PROVIDERS = [
  {id: 'chatgpt', label: 'ChatGPT', newChat: 'https://chatgpt.com/'},
  {id: 'gemini', label: 'Gemini', newChat: 'https://gemini.google.com/app'},
  {id: 'copilot', label: 'Copilot', newChat: 'https://copilot.com/chat'},
  {id: 'learnkata', label: 'LearnKata', newChat: 'https://learnkata.ai/chat'},
  {id: 'claude', label: 'Claude', newChat: 'https://claude.ai/new'}
];
let providers = FALLBACK_PROVIDERS;
let providerStatus = {};
function storedProvider() {
  try { return localStorage.getItem('provider') || FALLBACK_PROVIDERS[0].id; }
  catch { return FALLBACK_PROVIDERS[0].id; }
}
let providerId = storedProvider();
const providerOf = id => providers.find(entry => entry.id === id) || providers[0];
const activeProvider = () => providerOf(providerId);
const providerLabel = () => activeProvider()?.label || 'the chat service';
// Every provider-dependent string in the page is written once in the markup as
// a {provider} template, so switching service relabels the whole page and no
// service name is hard-coded in the logic.
function applyProviderText() {
  const label = providerLabel();
  for (const element of document.querySelectorAll('[data-ptpl]')) {
    element.textContent = element.dataset.ptpl
      .replace(/\{provider\}/g, label)
      .replace(/\{PROVIDER\}/g, label.toUpperCase());
  }
  const home = activeProvider()?.newChat;
  if (home) for (const id of ['manual-link', 'setup-link']) { const link = $(id); if (link) link.href = home; }
  document.title = `Privacy Chat \u2014 ${label}`;
}
function fillProviderSelect() {
  const select = $('provider');
  const signature = providers.map(entry => entry.id + ':' + entry.label).join('|');
  if (select.dataset.signature !== signature) {
    select.dataset.signature = signature;
    select.replaceChildren();
    for (const entry of providers) {
      const option = document.createElement('option');
      option.value = entry.id; option.textContent = entry.label;
      select.append(option);
    }
  }
  // A remembered choice can name a service that no longer exists, because it
  // was removed from the companion's registry since it was stored. Fall back to
  // the first available one and persist that, so the stale name does not linger
  // in storage and reappear on the next load.
  if (!providers.some(entry => entry.id === providerId)) {
    providerId = providers[0].id;
    try { localStorage.setItem('provider', providerId); } catch {}
  }
  select.value = providerId;
  applyProviderText();
}
function node(tag, className, text) {
  const element = document.createElement(tag); element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}
// The composer grows with what is in it, up to the height the stylesheet caps,
// after which it scrolls. Every path that changes the value calls this.
function fitComposer() {
  const prompt = $('prompt');
  prompt.style.height = 'auto';
  prompt.style.height = prompt.scrollHeight + 'px';
}
function characterLength(value) { return Array.from(value).length; }
function updateComposerLimit(value = $('prompt').value) {
  const count = characterLength(value);
  const tooLong = count > MAX_MESSAGE_LENGTH;
  $('character-count').textContent = count.toLocaleString();
  $('limit-warning').hidden = !tooLong;
  return count;
}
function setPrompt(value) {
  $('prompt').value = value;
  updateComposerLimit(value);
  fitComposer();
}
function chatIcon() {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', 'M2.6 3.2h10.8a1 1 0 0 1 1 1v5.6a1 1 0 0 1-1 1H6.4L3.3 13.4v-2.6h-.7a1 1 0 0 1-1-1V4.2a1 1 0 0 1 1-1z');
  svg.append(path);
  return svg;
}
// Collapsed, the rail keeps only the marks: the diamond, the plus, the cog and
// one icon per conversation.
function applySidebar(collapsed) {
  $('sidebar').classList.toggle('collapsed', collapsed);
  $('collapse').setAttribute('aria-label', collapsed ? 'Expand the sidebar' : 'Collapse the sidebar');
  $('collapse').title = collapsed ? 'Expand the sidebar' : 'Collapse the sidebar';
}
let listSignature = '';
let messageSignature = '';
// Newest first, by the server's wall-clock `updated`. A Map iterates in
// insertion order, which put every new chat at the bottom of the sidebar and
// never moved a chat back up when it took a new reply.
function orderedChats() {
  return [...chats].sort((a, b) => (b[1].updated || 0) - (a[1].updated || 0));
}
function updateList() {
  const ordered = orderedChats();
  // The order is part of the signature, so a chat moving up redraws the list.
  const signature = JSON.stringify([current, ordered.map(([id, chat]) =>
    [id, chat.messages.find(m => m.role === 'user')?.text || chat.pending?.original || ''])]);
  if (signature === listSignature) return;
  listSignature = signature;
  $('chat-list').replaceChildren();
  for (const [id, chat] of ordered) {
    const row = node('div', 'chat-item' + (id === current ? ' active' : ''));
    const title = chat.messages.find(m => m.role === 'user')?.text || chat.pending?.original || 'New conversation';
    const button = node('button', 'chat-open');
    button.append(chatIcon(), node('span', 'label', title));
    button.title = title;
    button.onclick = () => { current = id; selectedComparison = null; error(''); render(); };
    const remove = node('button', 'delete', '×'); remove.setAttribute('aria-label', 'Delete conversation');
    remove.onclick = async () => {
      try {
        if (chat.pending) window.postMessage({source: 'private-chat-page', type: 'cancel', id: chat.pending.id}, location.origin);
        await api('chats/' + id, {}, 'DELETE'); chats.delete(id);
        if (current === id) current = orderedChats()[0]?.[0] || null;
        selectedComparison = null;
        if (!current) await newChat(); else render();
      } catch (e) { error(e.message); }
    };
    row.append(button, remove); $('chat-list').append(row);
  }
}
function step(id, done) { $(id).classList.toggle('done', Boolean(done)); }
function companionIsCompatible(version) {
  return !packagedExtension || version === packagedExtension || version === '0.9.4'
    || (location.hostname === '127.0.0.1' && version === '0.9.3');
}

function updateSetup() {
  const loaded = connected && companionIsCompatible(extensionVersion);
  step('step-developer', loaded);
  step('step-load', loaded);
  const needsLanCompanion = !loaded && location.hostname !== '127.0.0.1';
  $('lan-companion-download').hidden = !needsLanCompanion;
  $('lan-companion-instructions').hidden = !needsLanCompanion;
  step('step-signin', chatSignedIn);
  const label = providerLabel();
  $('step-signin-text').textContent = chatSignedIn ? `Signed in to ${label} in this browser.`
    : chatTabs ? `A ${label} tab is open but not signed in. Sign in to continue.`
    : 'in that browser and sign in normally.';
  step('step-ready', loaded && chatSignedIn);
  $('step-ready-text').textContent = loaded && chatSignedIn
    ? `Ready. The companion reuses one ${label} tab and returns completed replies here.`
    : connected && !loaded
    ? `Reload the companion at chrome://extensions: v${extensionVersion} is loaded, v${packagedExtension} is ready.`
    : 'Reload this page once the steps above are done.';
}
function askStatus() { window.postMessage({source:'private-chat-page', type:'status'}, location.origin); }
function showExtraction(chat) {
  // Structural diagnostics from the companion, so a bad capture can be reported
  // with what the extractor actually saw.
  const present = Boolean(chat?.extraction) && $('compare-toggle').checked;
  $('extraction').hidden = !present;
  if (present) $('extraction-text').textContent = chat.extraction;
}
const TOKEN_PARTS = /\[\[PRIVATE_([A-Z]+)_[a-f0-9]+_\d+\]\]/;
const kindOfToken = token => (token.match(TOKEN_PARTS)?.[1] || 'VALUE').toLowerCase();

// Split a redacted message into its literal runs and the tokens between them,
// always literal-first and literal-last: [L0, T1, L1, ... Tn, Ln].
function splitOnTokens(text) {
  const parts = [];
  let last = 0;
  for (const match of text.matchAll(TOKEN)) {
    parts.push({literal: text.slice(last, match.index)}, {token: match[0]});
    last = match.index + match[0].length;
  }
  parts.push({literal: text.slice(last)});
  return parts;
}

// Work out which span of the original became which token, by anchoring on the
// literal text that surrounds each one. Derived here on purpose: the page
// already holds the original, so this needs nothing new from the server and the
// vault stays where it is. Returns null if the alignment is not exact, and the
// caller then shows plain text rather than a guess.
function alignToOriginal(original, redacted) {
  const parts = splitOnTokens(redacted);
  if (parts.length === 1) return null;
  const out = [];
  const head = parts[0].literal;
  if (!original.startsWith(head)) return null;
  if (head) out.push({text: head, ref: null});
  let cursor = head.length;
  for (let index = 1; index < parts.length; index += 2) {
    const token = parts[index].token;
    const after = parts[index + 1].literal;
    const isLast = index + 1 === parts.length - 1;
    let end;
    if (after) {
      end = original.indexOf(after, cursor);
      if (end < 0) return null;
    } else if (isLast) {
      end = original.length;
    } else {
      return null;  // two tokens with nothing between them: the split is ambiguous
    }
    out.push({text: original.slice(cursor, end), ref: token});
    cursor = end;
    if (after) { out.push({text: after, ref: null}); cursor += after.length; }
  }
  // Every character of the original must be accounted for, which rejects a
  // mis-split where an anchor also occurred inside a hidden value.
  if (cursor !== original.length) return null;
  return out;
}

// Which layer found each token. The local AI's finds are underlined, so one
// look at Side by side says what the deterministic rules missed and the model
// caught — and, over time, which misses are worth a new rule.
const SOURCE_LABEL = {
  rule: 'caught by a local rule',
  model: 'caught by the local AI',
  known: 'already hidden earlier in this chat',
  review: 'marked by you before sending',
};
const sourceOf = (sources, ref) =>
  Object.hasOwn(SOURCE_LABEL, sources?.[ref]) ? sources[ref] : 'rule';

// Nodes, never HTML: a private value could otherwise carry markup into the page.
function paintSpans(target, spans, sources, review = false) {
  target.replaceChildren();
  for (const span of spans) {
    if (span.released) {
      const mark = node('span', 'public-token', '[[' + span.text + ']]');
      mark.dataset.released = span.released;
      mark.title = 'You marked this public, so it is sent as ordinary text. Click to conceal it.';
      target.append(mark);
      continue;
    }
    if (!span.ref) { target.append(document.createTextNode(span.text)); continue; }
    const kind = kindOfToken(span.ref);
    const source = sourceOf(sources, span.ref);
    const mark = node('span', review ? 'token' : 'hidden-value kind-' + kind + ' source-' + source, span.text);
    mark.dataset.ref = span.ref;
    mark.title = kind.toUpperCase() + ' — hidden before sending, ' + SOURCE_LABEL[source];
    target.append(mark);
  }
}

function paintReviewSpans(target, pending) {
  const original = Array.from(pending.original);
  const text = (start, end) => original.slice(start, end).join('');
  const fragment = document.createDocumentFragment();
  let cursor = 0;
  for (const {start, end, ref} of pending.spans) {
    const value = text(start, end);
    const kind = ref ? kindOfToken(ref) : '';
    const source = sourceOf(pending.sources, ref);
    const className = ref ? (target.id === 'review-text' ? 'token' : `hidden-value kind-${kind} source-${source}`)
      : 'public-token';
    const mark = node('span', `review-mark ${className}`);
    mark.dataset.start = start;
    if (ref) mark.dataset.ref = ref;
    else mark.dataset.released = value;
    mark.title = ref ? `${kind.toUpperCase()} — ${SOURCE_LABEL[source]}. Click to mark public.`
      : 'Marked public. Click to conceal it.';
    const label = ref && target.id !== 'original-text' ? ref.slice(2, -2) : value;
    mark.append(boundaryHandle('left', '[['), node('span', 'value-text', label), boundaryHandle('right', ']]'));
    fragment.append(text(cursor, start), mark);
    cursor = end;
  }
  fragment.append(text(cursor));
  target.replaceChildren(fragment);
}

function boundaryHandle(edge, brackets) {
  const handle = node('button', 'boundary-handle', brackets);
  handle.type = 'button';
  handle.dataset.edge = edge;
  handle.title = `Move the ${edge} bracket with the Left and Right arrow keys`;
  handle.setAttribute('aria-label', handle.title);
  return handle;
}

// The redacted side: every token coloured by its kind, carrying the same ref as
// the value it replaced so hovering either one highlights the pair. Values the
// reviewer has released are marked here too, so they can be seen and concealed
// from this pane as well as from Review.
function paintRedacted(target, text, sources, released, review = false) {
  const parts = [];
  for (const part of splitOnTokens(text)) {
    if (part.token !== undefined) { parts.push({text: part.token, ref: part.token}); continue; }
    let rest = part.literal;
    for (;;) {
      const found = (released || [])
        .map(value => ({value, at: rest.indexOf(value)}))
        .filter(hit => hit.at >= 0)
        .sort((a, b) => a.at - b.at)[0];
      if (!found) break;
      if (found.at) parts.push({text: rest.slice(0, found.at), ref: null});
      parts.push({text: found.value, ref: null, released: found.value});
      rest = rest.slice(found.at + found.value.length);
    }
    parts.push({text: rest, ref: null});
  }
  paintSpans(target, parts, sources, review);
}

function showComparison(data, editable = false) {
  $('comparison').hidden = !$('compare-toggle').checked || !data;
  if (!data) return;
  const original = data.original ?? data.text ?? '';
  const redacted = data.redacted ?? null;
  const sources = data.sources ?? {};
  const released = data.released ?? [];
  const key = JSON.stringify([data.id, original, redacted, sources, released, data.outbound, editable]);
  if (comparisonKey === key) return;
  comparisonKey = key;
  if (editable && data.spans) {
    paintReviewSpans($('original-text'), data);
    paintReviewSpans($('redacted-text'), data);
  } else {
    const aligned = redacted ? alignToOriginal(original, redacted) : null;
    if (aligned) paintSpans($('original-text'), aligned, sources);
    else $('original-text').textContent = original;
    if (redacted) paintRedacted($('redacted-text'), redacted, sources, released);
    else $('redacted-text').textContent = 'Checking locally…';
  }
  if (data.outbound) paintRedacted($('outbound-text'), data.outbound, sources, released);
  else $('outbound-text').textContent = 'No message has been sent.';
  showLegend(redacted, sources);
}

// Only the kinds this message actually contains, so the legend stays short.
function showLegend(redacted, sources) {
  const box = $('compare-legend');
  const tokens = [...(redacted || '').matchAll(TOKEN)].map(match => match[0]);
  const kinds = [...new Set(tokens.map(kindOfToken))];
  box.replaceChildren();
  box.hidden = !kinds.length;
  for (const kind of kinds.sort()) {
    const row = node('span', '');
    const swatch = document.createElement('i');
    swatch.className = 'hidden-value kind-' + kind;
    row.append(swatch, document.createTextNode(kind.toUpperCase()));
    box.append(row);
  }
  // Explain the underline, but only when this message actually has one.
  if (tokens.some(token => sourceOf(sources, token) === 'model')) {
    const row = node('span', 'legend-source');
    row.append(node('i', 'underline-sample'), document.createTextNode('CAUGHT BY LOCAL AI'));
    box.append(row);
  }
}

// Hovering a value or its token lights up both sides of the pair.
$('comparison').addEventListener('mouseover', event => {
  const ref = event.target.closest('[data-ref]')?.dataset.ref;
  for (const mark of $('comparison').querySelectorAll('[data-ref]')) {
    mark.classList.toggle('linked', Boolean(ref) && mark.dataset.ref === ref);
  }
});
$('comparison').addEventListener('mouseleave', () => {
  for (const mark of $('comparison').querySelectorAll('.linked')) mark.classList.remove('linked');
});
function releaseRecheck() {
  $('recheck').disabled = false;
  $('recheck').classList.remove('busy');
}

// The redacted text is rendered as nodes, never HTML: a private value could
// otherwise carry markup into this page.
function renderReview(chat) {
  const reviewing = chat.state === 'reviewing' && Boolean(chat.pending);
  $('review').hidden = !reviewing;
  if (!reviewing) {
    // A re-check that ended in an error never comes back here, so release the
    // button rather than leave it spinning for a pass that is over.
    if (chat.state === 'error') { recheckFrom = null; releaseRecheck(); }
    return;
  }
  const text = chat.pending.redacted;
  const target = $('review-text');
  const degraded = chat.pending.degraded;
  $('review-degraded').hidden = !degraded;
  if (degraded) {
    $('review-degraded').textContent =
      `${degraded} Only emails, URLs, file paths and labelled secrets were hidden automatically. Mark anything else private before sending, or discard the message.`;
  }
  const count = chat.pending.references;
  $('review-count').textContent = count === 1 ? '1 private value hidden' : count + ' private values hidden';
  // A re-check has landed. Say what the extra pass actually achieved, so the
  // reviewer can judge whether another one is worth waiting for.
  if (recheckFrom !== null) {
    const found = count - recheckFrom;
    $('review-selection').textContent = found > 0
      ? `Found ${found} more private ${found === 1 ? 'value' : 'values'}. Select anything else that should stay private.`
      : 'Nothing further found. Select anything it missed to mark it yourself.';
    recheckFrom = null;
    releaseRecheck();
  }
  // Polling re-renders every second; rebuilding unchanged text would drop the
  // selection the reviewer is about to mark.
  const released = chat.pending.released || [];
  const key = JSON.stringify([chat.pending.id, chat.pending.revision, text, released]);
  if (target.dataset.rendered === key) return;
  target.dataset.rendered = key;
  if (chat.pending.spans) paintReviewSpans(target, chat.pending);
  else paintRedacted(target, text, chat.pending.sources, released, true);
}
// A chat service frames a returned document in its own block; the companion fences
// those so they can be shown, and copied, separately from the prose.
function messageParts(text) {
  const parts = [];
  let buffer = [];
  let block = false;
  let code = false;
  for (const line of String(text).split('\n')) {
    if (line.trim().startsWith('```')) {
      parts.push({block, code, text: buffer.join('\n').trim()});
      buffer = [];
      // An opening fence says which kind of block follows.
      if (!block) code = line.trim().slice(3).trim() === 'code';
      block = !block;
      continue;
    }
    buffer.push(line);
  }
  parts.push({block, code, text: buffer.join('\n').trim()});
  return parts.filter(part => part.text);
}
async function writeClipboard(value) {
  if (navigator.clipboard) {
    await navigator.clipboard.writeText(value);
    return;
  }

  // Chrome exposes the Clipboard API only in secure contexts.
  const focused = document.activeElement;
  const field = document.createElement('textarea');
  field.value = value;
  field.readOnly = true;
  field.style.position = 'fixed';
  field.style.opacity = '0';
  (focused?.closest('dialog[open]') || document.body).append(field);
  try {
    field.select();
    if (!document.execCommand('copy')) throw new Error('Clipboard is unavailable.');
  } finally {
    field.remove();
    focused?.focus();
  }
}

async function copyText(value, button) {
  const label = button.textContent;
  try {
    await writeClipboard(value);
    button.textContent = 'Copied';
  } catch { button.textContent = 'Copy failed'; }
  setTimeout(() => { button.textContent = label; }, 1600);
}
function copyButton(value, className) {
  const button = node('button', className, 'Copy');
  button.onclick = () => copyText(value, button);
  return button;
}
// A markdown pipe table, which is how the companion captures a table from the
// service. Shown as a real table rather than a stack of pipes, built node by
// node out of text: no markup from a reply is ever parsed as HTML, which is the
// same rule as the rest of this file.
const TABLE_LINE = /^\s*\|.*\|\s*$/;
const TABLE_RULE = /^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$/;
function tableCells(line) {
  return line.trim().replace(/^\|/, '').replace(/\|\s*$/, '')
    // Only an unescaped pipe divides cells; the companion escapes any pipe
    // that was part of the text itself.
    .split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, '|'));
}
// A table this large is a misreading, not a table. Returning null shows the
// original lines as text instead, which is also the answer for anything else
// that does not come apart cleanly: a reply never loses content to this.
const TABLE_CELL_BUDGET = 4000;
function tableFrom(lines) {
  // A rule-shaped line is the header delimiter only directly under the first
  // row. Anywhere else it is a data row -- cells holding "--" for a value that
  // does not apply are ordinary -- and discarding those dropped real rows.
  const kept = lines.filter(line => TABLE_RULE.test(line) || tableCells(line).some(cell => cell));
  const heading = kept.length > 1 && TABLE_RULE.test(kept[1]);
  const rows = kept.filter((line, index) => !(heading && index === 1)).map(tableCells);
  const width = rows.length ? rows[0].length : 0;
  if (!width || rows.length * width > TABLE_CELL_BUDGET) return null;
  // Rows that are nothing but dashes all the way down are a run of rules, not
  // a table with content: show the original lines instead of a box holding a
  // dash. A single "--" among real values is a value and stays.
  if (rows.every(cells => cells.every(cell => /^:?-{2,}:?$/.test(cell)))) return null;
  const wrapper = node('div', 'reply-table-wrap');
  const table = node('table', 'reply-table');
  const head = document.createElement('thead');
  const body = document.createElement('tbody');
  rows.forEach((cells, index) => {
    const row = document.createElement('tr');
    // The first row fixes the shape: a short row is padded, and anything past
    // that width rejoins the final cell rather than adding a column. A private
    // value restored with a pipe in it would otherwise push every later value
    // one column along, under the wrong heading.
    const shaped = cells.length > width
      ? [...cells.slice(0, width - 1), cells.slice(width - 1).join(' | ')]
      : [...cells, ...Array(width - cells.length).fill('')];
    for (const cell of shaped) row.append(node(heading && index === 0 ? 'th' : 'td', '', cell));
    (heading && index === 0 ? head : body).append(row);
  });
  if (head.childElementCount) table.append(head);
  table.append(body);
  wrapper.append(table);
  return wrapper;
}
// Prose split into runs of table lines and runs of everything else. A lone
// pipe line is a sentence that happens to contain one, not a table.
function textRuns(text) {
  const runs = [];
  for (const line of String(text).split('\n')) {
    const table = TABLE_LINE.test(line);
    const last = runs[runs.length - 1];
    if (last && last.table === table) last.lines.push(line);
    else runs.push({table, lines: [line]});
  }
  const merged = [];
  for (const run of runs) {
    // Two ordinary lines that happen to open and close with a pipe are prose.
    // A table has to look like one: a header delimiter, or a row divided into
    // more than one cell.
    const table = run.table && run.lines.length >= 2 &&
      run.lines.some(line => TABLE_RULE.test(line) || tableCells(line).length > 1);
    const last = merged[merged.length - 1];
    if (last && !last.table && !table) last.lines.push(...run.lines);
    else merged.push({table, lines: run.lines});
  }
  return merged;
}
// No remote HTML, images, scripts, or markdown links: restored content is text.
function renderMessage(article, message) {
  if (message.role !== 'assistant') { article.append(node('div', 'message-text', message.text)); return; }
  const parts = messageParts(message.text);
  for (const part of parts) {
    if (!part.block) {
      for (const run of textRuns(part.text)) {
        const table = run.table ? tableFrom(run.lines) : null;
        if (table) { article.append(table); continue; }
        const text = run.lines.join('\n').replace(/^\n+|\n+$/g, '');
        if (text.trim()) article.append(node('div', 'message-text', text));
      }
      continue;
    }
    // A returned document keeps the page's own type; only a code sample is set
    // in monospace, the way the chat services distinguish the two.
    const wrapper = node('div', 'reply-block');
    const bar = node('div', 'block-bar');
    bar.append(copyButton(part.text, 'block-copy'));
    wrapper.append(bar, node('div', part.code ? 'block-code' : 'block-text', part.text));
    article.append(wrapper);
  }
  // One copy control per message: a block carries its own, and copying it must
  // not pick up the reply's commentary around it.
  if (!parts.some(part => part.block)) article.append(copyButton(message.text, 'message-copy'));
}
function render() {
  const chat = chats.get(current); updateList();
  if (!chat) return;
  const active = busy(chat);
  $('welcome').hidden = chat.messages.length > 0 || active;
  const signature = JSON.stringify([current, active, $('compare-toggle').checked,
    chat.messages.map(message => [message.role, message.text]),
    active ? (chat.pending?.original || chat.draft || '') : '']);
  if (signature !== messageSignature) {
  messageSignature = signature;
  $('messages').replaceChildren();
  for (const message of chat.messages) {
    const article = node('article', 'message ' + message.role);
    article.append(node('div', 'message-label', message.role === 'user' ? 'You' : '◈  Privacy Chat'));
    renderMessage(article, message);
    if (message.role === 'user') {
      const inspect = node('button', 'compare-message', 'Inspect original / redacted');
      inspect.hidden = !$('compare-toggle').checked;
      inspect.onclick = () => { selectedComparison = message; showComparison(message); $('comparison').scrollIntoView({block:'nearest'}); };
      article.append(inspect);
    }
    $('messages').append(article);
  }
  if (active) $('messages').append(node('article', 'message user pending', chat.pending?.original || chat.draft || 'Checking message…'));
  }
  renderReview(chat);
  const latest = [...chat.messages].reverse().find(m => m.role === 'user');
  showComparison(selectedComparison || chat.pending || (chat.state === 'filtering' ? {original: chat.draft} : latest),
    !selectedComparison && chat.state === 'reviewing');
  showExtraction(chat);
  $('status-text').textContent = !active && modelDown ? modelReason : (chat.progress || 'Ready');
  $('status').classList.toggle('stalled', !active && modelDown);
  $('status').classList.toggle('busy', active);
  $('cancel').hidden = !active;
  $('prompt').disabled = active;
  $('send').disabled = active || !$('prompt').value.trim() ||
    characterLength($('prompt').value) > MAX_MESSAGE_LENGTH;
  $('manual').hidden = !(chat.pending && (chat.manual || (!connected && chat.state === 'prepared')));
  if (chat.manualReason) $('manual-reason').textContent = chat.manualReason;
  if (chat.error) {
    error(chat.error);
    if (chat.draft && !$('prompt').value) { setPrompt(chat.draft); $('send').disabled=false; }
  }
}
async function newChat() {
  if (creating) return;
  creating = true;
  try {
    const chat = await api('chats'); chats.set(chat.id, chat); current = chat.id;
    selectedComparison = null; error(''); setPrompt(''); render(); $('prompt').focus();
  } catch (e) { error(e.message); } finally { creating = false; }
}
async function send() {
  const chat = chats.get(current); const text = $('prompt').value;
  if (!chat || busy(chat) || !text.trim()) return;
  const count = characterLength(text);
  if (count > MAX_MESSAGE_LENGTH) {
    error(`This message has ${count.toLocaleString()} characters. The full text is still here; split it into messages of 12,000 characters or fewer.`);
    return;
  }
  error(''); selectedComparison = null;
  // Mark locally before awaiting to prevent duplicate Enter/click submissions.
  chat.epoch = (chat.epoch || 0) + 1; chat.state = 'filtering'; chat.progress = 'Checking your message locally…'; chat.draft = text; render();
  try {
    const updated = await api(`chats/${chat.id}/prepare`, {text, review: $('review-toggle').checked});
    Object.assign(chat, updated, {draft: text, manual: false, manualReason: null});
    setPrompt(''); render();
  } catch (e) { chat.state = 'idle'; render(); error(e.message); }
}
async function dispatch(chat) {
  if (!connected || !chat.pending || chat.manual || dispatched.has(chat.pending.id)) return;
  const pending = chat.pending;
  dispatched.add(pending.id);
  try {
    await api(`chats/${chat.id}/sending`, {turn: pending.id});
    chat.state = 'sending'; chat.progress = `Opening ${providerLabel()}…`;
    // Only the cloud payload crosses the extension boundary. No original or vault.
    window.postMessage({source: 'private-chat-page', type: 'send', id: pending.id,
      text: pending.outbound, provider: providerId}, location.origin);
    if (chat.id === current) render();
  } catch (e) { chat.manual = true; chat.manualReason = e.message; if (chat.id === current) render(); }
}
async function poll() {
  if (polling) return;
  polling = true;
  try {
    for (const chat of chats.values()) {
      if (!busy(chat) || (boundaryEdit?.chat === chat && boundaryEdit.steps.length)) continue;
      try {
        const epoch = chat.epoch;
        const data = await api('chats/' + chat.id, null, 'GET');
        if (!chats.has(chat.id) || chat.epoch !== epoch || !busy(chat)) continue;
        if (data.pending?.id === chat.pending?.id &&
            (data.pending?.revision ?? 0) < (chat.pending?.revision ?? 0)) continue;
        Object.assign(chat, data);
        if (chat.state === 'sending' && chat.browserProgress) chat.progress = chat.browserProgress;
        if (chat.state === 'prepared') await dispatch(chat);
        if (chat.id === current) render();
      } catch (e) { if (chat.id === current) error(e.message); }
    }
  } finally { polling = false; }
}
window.addEventListener('message', async event => {
  if (event.source !== window || event.origin !== location.origin || event.data?.source !== 'private-chat-companion') return;
  const data = event.data;
  if (data.type === 'stale') {
    connected = false; chatSignedIn = false; updateSetup();
    $('connection').classList.remove('connected');
    $('connection-text').textContent = 'Extension updated — reload this page to reconnect';
    return;
  }
  if (data.type === 'status') {
    // The companion reports every service it knows plus the tab/sign-in state
    // of each, so the checklist describes the one that is selected.
    if (Array.isArray(data.known) && data.known.length) {
      providers = data.known.map(entry => ({
        ...entry,
        newChat: entry.newChat || FALLBACK_PROVIDERS.find(f => f.id === entry.id)?.newChat
      }));
      fillProviderSelect();
    }
    providerStatus = data.providers || {};
    observeProviders();
    const mine = providerStatus[providerId] || {};
    chatSignedIn = Boolean(mine.signedIn);
    chatTabs = Number(mine.tabs) || 0;
    updateSetup();
    return;
  }
  if (data.type === 'ready') {
    const wasConnected = connected;
    connected = true; $('connection').classList.add('connected'); $('connection-text').textContent = 'Chrome Extension Connected';
    if (data.version) $('connection-text').textContent += ' · v' + data.version;
    // The app updates itself on launch; the browser will not, so say plainly
    // when the loaded companion is older than the one in this folder.
    if (data.version && !companionIsCompatible(data.version)) {
      $('connection').classList.add('outdated');
      $('connection-text').textContent =
        `Companion v${data.version} is loaded — v${packagedExtension} is ready. Reload it at chrome://extensions`;
    } else {
      $('connection').classList.remove('outdated');
    }
    const changed = !wasConnected || extensionVersion !== (data.version || null);
    extensionVersion = data.version || null;
    $('setup-button').textContent = 'Details';
    updateSetup();
    if (changed) render();
    return;
  }
  const chat = [...chats.values()].find(c => c.pending?.id === data.id);
  if (!chat) return;
  if (data.debug) { chat.extraction = data.debug; if (chat.id === current) showExtraction(chat); }
  if (data.type === 'progress') {
    chat.browserProgress = data.message;
    chat.progress = data.message;
    if (chat.id === current) render();
  } else if (data.type === 'reply') {
    try {
      chat.epoch = (chat.epoch || 0) + 1;
      const updated = await api(`chats/${chat.id}/reply`, {turn: data.id, text: data.text});
      // A reply that lands in a chat the person is not looking at still moves
      // it up the sidebar. Only render() calls updateList(), and rendering
      // another chat would pull the view off the one being read, so the list
      // is refreshed on its own here.
      Object.assign(chat, updated, {manual:false});
      if (chat.id === current) { render(); $('prompt').focus(); } else updateList();
      // A completed round trip is the only thing that earns "known good".
      reportHealth(providerId, 'worked',
        {capabilities: providerStatus[providerId]?.capabilities}).then(showAdvisory);
    } catch (e) { chat.manual = true; chat.manualReason = e.message; if (chat.id === current) {render(); error(e.message);} }
  } else if (data.type === 'error') {
    chat.manual = true; chat.manualReason = data.message + ' Use the filtered message below to continue manually.';
    if (chat.id === current) render();
    // Only a failure that actually implicates the service is recorded against
    // it. A local precondition (the tab held a draft, the job was refused
    // before anything was sent) says nothing about the service, and recording
    // it made the app warn that the service looked broken when it was fine.
    // The probe goes with the failure so the reason is stamped with the
    // companion version that produced it, and a later build can discount it.
    if (!data.local) {
      reportHealth(providerId, 'failed',
        {reason: data.message, capabilities: providerStatus[providerId]?.capabilities}).then(showAdvisory);
    }
  }
});
$('composer').onsubmit = event => { event.preventDefault(); send(); };
$('prompt').onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); send();} };
$('prompt').oninput = () => {
  const count = updateComposerLimit();
  $('send').disabled = busy(chats.get(current)) || !$('prompt').value.trim() ||
    count > MAX_MESSAGE_LENGTH;
  fitComposer();
};
// A paste lands after the event, and rewrapping on resize changes the height.
$('prompt').addEventListener('paste', () => setTimeout(fitComposer, 0));
window.addEventListener('resize', fitComposer);
fitComposer();
$('new-chat').onclick = newChat;
let sidebarCollapsed = false;
try { sidebarCollapsed = localStorage.getItem('sidebar') === 'collapsed'; } catch {}
applySidebar(sidebarCollapsed);
$('collapse').onclick = () => {
  sidebarCollapsed = !sidebarCollapsed;
  applySidebar(sidebarCollapsed);
  try { localStorage.setItem('sidebar', sidebarCollapsed ? 'collapsed' : ''); } catch {}
};
$('compare-toggle').onchange = () => { selectedComparison = null; render(); };

// Side by side starts at a readable column, but a long redacted line is easier
// to compare wide. Drag the panel's right edge, or focus it and use the arrow
// keys. The panel stays centred by growing from both edges at once, so the
// handle tracks the pointer exactly. The chosen width is kept in this browser.
const COMPARE_DEFAULT = 950;
const COMPARE_MIN = 560;

// The widest the panel can be without overflowing the scrolling area it sits in.
function compareLimit() {
  const area = document.querySelector('.scroll-area');
  const styles = getComputedStyle(area);
  return Math.max(COMPARE_MIN, Math.round(
    area.clientWidth - parseFloat(styles.paddingLeft) - parseFloat(styles.paddingRight)));
}

// Apply a width, clamped to what fits now. `save` records it as the preference;
// a clamp forced by a small window must not overwrite a wider choice, so
// re-applying on resize passes false and the preference survives.
function applyCompareWidth(width, save) {
  const limit = compareLimit();
  const value = Math.round(Math.min(Math.max(width, COMPARE_MIN), limit));
  document.documentElement.style.setProperty('--compare-width', value + 'px');
  const handle = $('compare-resize');
  handle.setAttribute('aria-valuenow', value);
  handle.setAttribute('aria-valuemin', COMPARE_MIN);
  handle.setAttribute('aria-valuemax', limit);
  if (save) { try { localStorage.setItem('compare-width', String(value)); } catch {} }
  return value;
}

let comparePreference = COMPARE_DEFAULT;
try { comparePreference = Number(localStorage.getItem('compare-width')) || COMPARE_DEFAULT; } catch {}
applyCompareWidth(comparePreference, false);
window.addEventListener('resize', () => applyCompareWidth(comparePreference, false));

$('compare-resize').addEventListener('pointerdown', event => {
  const handle = $('compare-resize');
  event.preventDefault();
  handle.setPointerCapture(event.pointerId);
  // The panel is centred in a container that does not move while it grows, so
  // its centre is fixed for the whole drag: width is twice the gap to it.
  const panel = $('comparison');
  const centre = panel.getBoundingClientRect().left + panel.offsetWidth / 2;
  const move = moved => { comparePreference = applyCompareWidth((moved.clientX - centre) * 2, false); };
  const stop = () => {
    handle.removeEventListener('pointermove', move);
    handle.removeEventListener('pointerup', stop);
    handle.removeEventListener('pointercancel', stop);
    document.body.classList.remove('resizing');
    applyCompareWidth(comparePreference, true);
  };
  document.body.classList.add('resizing');
  handle.addEventListener('pointermove', move);
  handle.addEventListener('pointerup', stop);
  handle.addEventListener('pointercancel', stop);
});

$('compare-resize').addEventListener('keydown', event => {
  const step = event.shiftKey ? 120 : 40;
  const current = $('comparison').offsetWidth;
  const next = {ArrowLeft: current - step, ArrowRight: current + step,
                Home: COMPARE_MIN, End: compareLimit()}[event.key];
  if (next === undefined) return;
  event.preventDefault();
  comparePreference = applyCompareWidth(next, true);
});

$('compare-resize').addEventListener('dblclick', () => {
  comparePreference = applyCompareWidth(COMPARE_DEFAULT, true);
});
$('setup-button').onclick = () => { updateSetup(); askStatus(); $('setup').showModal(); };
$('close-setup').onclick = () => $('setup').close();
$('cancel').onclick = async () => {
  const chat = chats.get(current); if (!chat) return;
  try {
    if (chat.pending) window.postMessage({source: 'private-chat-page', type: 'cancel', id: chat.pending.id}, location.origin);
    chat.epoch = (chat.epoch || 0) + 1;
    Object.assign(chat, await api(`chats/${chat.id}/cancel`), {manual:false}); render();
  } catch (e) { error(e.message); }
};
$('copy-extraction').onclick = async () => {
  try { await writeClipboard($('extraction-text').textContent); $('status-text').textContent = 'Extraction details copied'; }
  catch { error('Clipboard is unavailable. Select the text above to copy it.'); }
};
$('copy-outbound').onclick = async () => {
  try { await writeClipboard(chats.get(current).pending.outbound); $('status-text').textContent = 'Filtered message copied'; }
  catch { error('Clipboard is unavailable. Copy from the full message in Side by side.'); }
};
$('restore-reply').onclick = async () => {
  const chat = chats.get(current); if (!chat?.pending) return;
  try {
    chat.epoch = (chat.epoch || 0) + 1;
    Object.assign(chat, await api(`chats/${chat.id}/reply`, {turn: chat.pending.id, text: $('manual-reply').value}), {manual:false});
    $('manual-reply').value = ''; error(''); render();
  } catch(e) { error(e.message); }
};
// Review is two-way. Selecting text hides more of it; clicking a value changes
// which side it is on. The local model over-redacts -- it hides public
// vulnerability ids, standards' clause numbers and generic page titles quoted
// in prose -- and a reply about "the [[PRIVATE_SCOPE_0009]] vulnerability" is
// no use to anyone. What may be released is decided on the server: this only
// asks, and a refusal comes back as a message.
async function toggleValue(event) {
  const chat = chats.get(current);
  if (!chat?.pending || chat.state !== 'reviewing') return;
  if (event.target.closest('.boundary-handle') ||
      (event.currentTarget === $('comparison') && selectedComparison)) return;
  // Dragging across a value to select part of it ends in a click on that same
  // value. Without this, selecting "CVE-2023-4863" inside a released
  // "[[CVE-2023-4863. The]]" to narrow it would conceal the whole thing first.
  if (!window.getSelection().isCollapsed) return;
  // The original pane is where the readable words are, so it is the pane a
  // reviewer reaches for first. Its highlights are inferred by aligning the
  // two texts though, and that alignment can attach the wrong words to a
  // reference, so a click there sends the words that were on screen and the
  // server refuses anything that does not match them exactly.
  const inferred = !!event.target.closest('#original-text');
  const hidden = event.target.closest('[data-ref]');
  const shown = event.target.closest('[data-released]');
  if (!hidden && !shown) return;
  // The side-by-side panes also render older messages and the whole payload.
  // Only the turn being reviewed can be changed, so a mark from anywhere else
  // is left alone rather than aimed at the wrong message.
  const ref = hidden?.dataset.ref;
  if (hidden && !(chat.pending.redacted || '').includes(ref)) return;
  const value = shown?.dataset.released;
  if (shown && !(chat.pending.released || []).includes(value)) return;
  try {
    if (hidden) {
      Object.assign(chat, await api(`chats/${chat.id}/reveal`,
        {turn: chat.pending.id, ref,
          expect: inferred ? (hidden.querySelector('.value-text') || hidden).textContent : undefined}));
      $('review-selection').textContent = location.hostname !== '127.0.0.1'
        ? 'Marked public for this message. It is sent as ordinary text — click it to conceal it.'
        : 'Marked public and remembered. It is sent as ordinary text — click it to conceal it.';
    } else {
      Object.assign(chat, await api(`chats/${chat.id}/conceal`, {turn: chat.pending.id, text: value}));
      $('review-selection').textContent = 'Hidden again, and no longer remembered as public.';
    }
    error('');
    render();
  } catch (e) { error(e.message); }
}
$('review-text').addEventListener('click', toggleValue);
// Both sides of the comparison carry the same refs, so a value can be clicked
// wherever the reviewer happens to be reading it.
$('comparison').addEventListener('click', toggleValue);

function boundaryKey(event) {
  const handle = event.target.closest('.boundary-handle');
  if (!handle) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    handle.blur();
    return;
  }
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
  event.preventDefault();
  const chat = chats.get(current);
  if (chat?.state !== 'reviewing') return;
  let edit = boundaryEdit;
  if (edit?.handle !== handle) {
    edit = {chat, turn: chat.pending.id, handle, steps: []};
    boundaryEdit = edit;
  }
  edit.steps.push(event.key === 'ArrowLeft' ? -1 : 1);
  if (edit.steps.length === 1) void moveBoundary(edit);
}

async function moveBoundary(edit) {
  const {chat, turn} = edit;
  $('approve').disabled = true;
  chat.epoch = (chat.epoch || 0) + 1;
  try {
    while (edit.steps.length && boundaryEdit === edit && document.activeElement === edit.handle &&
           chat.state === 'reviewing' && chat.pending?.id === turn && current === chat.id) {
      const step = edit.steps[0];
      const {pending} = chat;
      const markStart = Number(edit.handle.parentElement.dataset.start);
      const pane = edit.handle.closest('pre');
      const {edge} = edit.handle.dataset;
      const index = pending.spans.findIndex(span => span.start === markStart);
      if (index < 0) break;
      const span = pending.spans[index];
      const start = span.start + (edge === 'left' ? step : 0);
      const end = span.end + (edge === 'right' ? step : 0);
      const original = Array.from(pending.original);
      const minimum = pending.spans[index - 1]?.end ?? 0;
      const maximum = pending.spans[index + 1]?.start ?? original.length;
      if (start >= minimum && end <= maximum && start < end &&
          end - start <= Math.max(200, span.end - span.start) && original.slice(start, end).join('').trim()) {
        const updated = await api(`chats/${chat.id}/resize`,
          {turn, revision: pending.revision ?? 0, start: markStart, edge, step});
        if (chat.pending?.id !== turn || chat.state !== 'reviewing' ||
            updated.pending.revision < (chat.pending.revision ?? 0)) break;
        const refocus = current === chat.id && document.activeElement === edit.handle;
        Object.assign(chat, updated);
        if (current === chat.id) { error(''); render(); }
        if (refocus) {
          edit.handle = pane.querySelector(`[data-start="${start}"] [data-edge="${edge}"]`);
          edit.handle?.focus();
        }
      }
      edit.steps.shift();
    }
  } catch (e) {
    if (current === chat.id) error(e.message);
  } finally {
    edit.steps.length = 0;
    if (boundaryEdit === edit) $('approve').disabled = false;
  }
}

for (const id of ['original-text', 'redacted-text', 'review-text']) {
  $(id).addEventListener('keydown', boundaryKey);
}

document.addEventListener('selectionchange', () => {
  const selection = window.getSelection();
  const inside = selection.rangeCount && $('review-text').contains(selection.getRangeAt(0).commonAncestorContainer);
  selected = inside ? selection.toString().trim() : '';
  // A public value is shown [[like this]] and the brackets are display only,
  // so a selection that takes them in means the value inside. Left alone when
  // a hidden reference is in the selection, which mark refuses on its own.
  if (selected && !/\[\[PRIVATE_/.test(selected)) selected = selected.replace(/^\[\[/, '').replace(/\]\]$/, '').trim();
  $('mark-selection').disabled = !selected;
  $('review-selection').textContent = selected ? 'Selected: ' + (selected.length > 60 ? selected.slice(0, 60) + '…' : selected) : 'Select text above to mark it.';
});
$('mark-selection').onclick = async () => {
  const chat = chats.get(current); if (!chat?.pending || !selected) return;
  try {
    const kind = $('review-kind').value;
    if (kind === 'PUBLIC') {
      // Only part of a released value is the public one: keep just that part
      // as public. The outgoing text does not change, only the boundary.
      Object.assign(chat, await api(`chats/${chat.id}/narrow`, {turn: chat.pending.id, text: selected}));
      selected = ''; $('mark-selection').disabled = true;
      $('review-selection').textContent = location.hostname !== '127.0.0.1'
        ? 'Only that part is marked public now.'
        : 'Only that part is marked public now, and that is what is remembered.';
      error(''); render();
      return;
    }
    Object.assign(chat, await api(`chats/${chat.id}/mark`, {turn: chat.pending.id, text: selected, kind}));
    selected = ''; $('mark-selection').disabled = true;
    // Say what actually happened. Everything flagged here, secrets included, is
    // remembered in glossary.json beside the app on this machine, which is
    // gitignored and never leaves it.
    const marked = location.hostname !== '127.0.0.1' ? 'Marked for this conversation.'
      : kind === 'SECRET' ? 'Marked and remembered on this computer.' : 'Marked and remembered.';
    $('review-selection').textContent = marked + ' Select anything else that should stay private.';
    error(''); render();
  } catch (e) { error(e.message); }
};
// Another pass by the local model over the same message. Everything already
// hidden is masked out before the model is asked again, so it can only add —
// and so it reads a shorter message, which is why a second pass finds more.
$('recheck').onclick = async () => {
  const chat = chats.get(current); if (!chat?.pending) return;
  $('recheck').disabled = true;
  $('recheck').classList.add('busy');
  recheckFrom = chat.pending.references;
  try {
    Object.assign(chat, await api(`chats/${chat.id}/recheck`, {}));
    error(''); render();
  } catch (e) {
    recheckFrom = null;
    $('recheck').disabled = false;
    $('recheck').classList.remove('busy');
    error(e.message);
  }
};
$('approve').onclick = async () => {
  const chat = chats.get(current); if (!chat?.pending) return;
  try {
    // The revision pins what was on screen: if a reveal or conceal landed
     // since this view was painted, the server refuses rather than sending text
     // that was never reviewed.
    Object.assign(chat, await api(`chats/${chat.id}/approve`,
      {turn: chat.pending.id, revision: chat.pending.revision ?? 0}));
    error(''); render(); await dispatch(chat);
  } catch (e) { error(e.message); }
};
$('review-discard').onclick = () => $('cancel').click();
$('review-toggle').onchange = () => { try { localStorage.setItem('review-mode', $('review-toggle').checked ? '1' : ''); } catch {} };
try { $('review-toggle').checked = localStorage.getItem('review-mode') === '1'; } catch {}
// Loopback polling only: this asks the local service for the state of a chat,
// and never touches the chat service. Back off while waiting on a reply so a page
// is not asking every second for minutes at a time.
function schedulePoll() {
  const waiting = [...chats.values()].some(chat => chat.state === 'sending');
  const idle = ![...chats.values()].some(busy);
  setTimeout(async () => { await poll(); schedulePoll(); }, idle ? 3000 : waiting ? 2500 : 1000);
}
schedulePoll();
// Appearance is per-browser, so it lives in this page rather than the server.
function applyTheme(choice) {
  if (choice === 'light' || choice === 'dark') document.documentElement.dataset.theme = choice;
  else delete document.documentElement.dataset.theme;
}
function storedTheme() { try { return localStorage.getItem('theme') || 'system'; } catch { return 'system'; } }
applyTheme(storedTheme());
$('theme').value = storedTheme();
$('theme').onchange = () => {
  applyTheme($('theme').value);
  try { localStorage.setItem('theme', $('theme').value); } catch {}
};

// The model list the service last reported, so reopening settings or saving
// does not blank the dropdown while a fresh list is on its way.
let detectedModels = [];

// Fill the model dropdown. The saved model is always selectable even when the
// service does not list it: a dropdown that quietly dropped it would change
// which model runs the moment someone pressed Save.
function setModelOptions(names, current) {
  const select = $('ai-model');
  const listed = (Array.isArray(names) ? names : []).filter(name => typeof name === 'string' && name);
  const options = current && !listed.includes(current) ? [...listed, current] : listed;
  select.replaceChildren();
  for (const name of options) {
    const option = document.createElement('option');
    option.value = name;
    // textContent, never HTML: these names come from the model service.
    option.textContent = listed.includes(name) ? name : name + ' — not installed';
    select.append(option);
  }
  if (!options.length) {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = 'No models detected';
    select.append(option);
  }
  select.value = options.includes(current) ? current : (options[0] ?? '');
}

// Ask the service at the address currently typed, not the saved one, so the
// list follows an address being changed before anything is saved.
async function loadModels(keep) {
  const chosen = keep ?? $('ai-model').value;
  const hint = $('model-hint');
  hint.textContent = 'Looking for installed models…';
  try {
    const data = await api('models', {local_ai: $('ai-url').value,
                                      allow_remote_ai: $('ai-remote').checked,
                                      ai_auth_token: $('ai-token').value});
    detectedModels = Array.isArray(data.models) ? data.models : [];
    setModelOptions(detectedModels, chosen);
    hint.textContent = detectedModels.length
      ? `${detectedModels.length} model${detectedModels.length === 1 ? '' : 's'} on this service. ` +
        'Saving makes the chosen one the default for new messages.'
      : 'That service reports no installed models.';
    if (chosen && !detectedModels.includes(chosen)) {
      hint.textContent += ` ${chosen} is not installed there.`;
    }
  } catch (problem) {
    detectedModels = [];
    setModelOptions([], chosen);
    hint.textContent = `${problem.message} Keeping the saved model.`;
  }
}

// The model's address is configuration, not page state: show what the server is
// actually using, and say which it is — a remote model sees text before it is
// filtered.
function showSettings(data) {
  const address = String(data.local_ai || '').replace(/^https?:\/\//, '');
  if (!address) return;
  $('setup-local-ai').textContent = `${address} · ${data.local_model}`;
  $('remote-note').hidden = !data.remote;
  $('ai-url').value = data.local_ai || '';
  setModelOptions(detectedModels, data.local_model || '');
  $('ai-remote').checked = Boolean(data.allow_remote_ai);
  $('save-chats').checked = Boolean(data.save_chats);
  $('instructions').value = data.instructions || '';
  $('detector-prompt').value = data.detector_prompt || '';
  if (data.default_detector_prompt) defaultDetector = data.default_detector_prompt;
  if (data.default_instructions) defaultInstructions = data.default_instructions;
  $('token-state').textContent = data.authenticated ? '· saved' : '· none set';
  if (data.config_path) $('config-path').textContent = data.config_path;
}
function settingsBody(extra) {
  return {local_ai: $('ai-url').value, local_model: $('ai-model').value,
          allow_remote_ai: $('ai-remote').checked, ai_auth_token: $('ai-token').value,
          instructions: $('instructions').value, detector_prompt: $('detector-prompt').value, ...extra};
}
function settingsStatus(message, failed) {
  $('settings-status').textContent = message;
  $('settings-status').classList.toggle('failed', Boolean(failed));
}
api('settings', null, 'GET').then(showSettings).catch(() => {});
api('health', null, 'GET').then(health => { packagedExtension = health.extension_version || null; }).catch(() => {});

// Remembered terms (the persistent glossary). Flagging a value in Review adds it
// here on the server; this panel lists them and lets the user remove any.
const GLOSSARY_KINDS = {CLIENT: 'Client', PERSON: 'Person', EMAIL: 'Email', URL: 'URL',
  SECRET: 'Secret', PROJECT: 'Project', SCOPE: 'Scope', PATH: 'Path', VALUE: 'Value'};
function updateGlossaryButton() {
  const any = $('glossary-list').querySelectorAll('.glossary-check:checked').length > 0;
  $('glossary-remove').disabled = !any;
}
function renderGlossary(terms) {
  const box = $('glossary-list');
  box.textContent = '';
  if (!Array.isArray(terms) || !terms.length) {
    const empty = document.createElement('p');
    empty.className = 'setup-note';
    empty.textContent = 'Nothing remembered yet. Flag a value in Review to add it.';
    box.appendChild(empty);
    $('glossary-remove').disabled = true;
    return;
  }
  for (const term of terms) {
    const row = document.createElement('label');
    row.className = 'glossary-row';
    const check = document.createElement('input');
    check.type = 'checkbox'; check.className = 'glossary-check'; check.value = term.text;
    check.onchange = updateGlossaryButton;
    const text = document.createElement('span');
    text.className = 'glossary-term'; text.textContent = term.text;   // textContent: never interpret stored values as markup
    const kind = document.createElement('em');
    kind.className = 'glossary-kind'; kind.textContent = GLOSSARY_KINDS[term.kind] || term.kind;
    row.append(check, text, kind);
    box.appendChild(row);
  }
  updateGlossaryButton();
}
// The startup advisory. The companion probes each service's page read-only and
// the local service remembers what was true the last time a message actually
// came back, so the app can say "this looks different from when it worked"
// without ever getting in the way. Nothing here blocks a send: a changed page
// often still works, and only a real message proves it either way.
let reportedObservation = {};
async function reportHealth(provider, event, extra) {
  try { return await api('provider-health', {provider, event, ...extra}); }
  catch { return null; }
}
// Sent once per service per page load, when its probe first arrives.
function observeProviders() {
  for (const [id, state] of Object.entries(providerStatus)) {
    if (!state?.capabilities || reportedObservation[id]) continue;
    reportedObservation[id] = true;
    reportHealth(id, 'observed', {capabilities: state.capabilities}).then(showAdvisory);
  }
}
function renderAdvisory(byProvider) {
  const box = $('advisory');
  const label = providerLabel();
  const info = byProvider?.[providerId];
  const notes = info?.advisories || [];
  box.replaceChildren();
  if (!notes.length) { box.hidden = true; return; }
  const head = document.createElement('strong');
  // Every note the server can now produce says the same thing: this service's
  // page has changed in a way that may stop it working. The other heading,
  // "About your last message", existed for a note about an earlier failed
  // send, which is no longer reported at all -- it was history nobody could
  // act on, shouted on every page load.
  head.textContent = `${label} looks different from when it last worked.`;
  const list = document.createElement('ul');
  for (const note of notes) list.append(node('li', '', note));
  const tail = node('p', '', 'Nothing is blocked — send as usual.');
  tail.style.margin = '6px 0 0';
  box.append(head, list, tail);
  box.hidden = false;
}
async function showAdvisory() {
  try { renderAdvisory((await api('provider-health', null, 'GET')).providers); }
  catch {}
}
async function loadGlossary() {
  try {
    loadPublic();
    const data = await api('glossary', null, 'GET');
    renderGlossary(data.terms || []);
    // A glossary the server could not read is reported here. It would otherwise
    // be printed to a process with no console, where nobody would ever see it.
    showGlossaryNotice(data.notice);
  } catch {}
}
// Values released as public, the mirror of the remembered terms above. Removing
// one here only stops it being released in future messages: it cannot recall
// anything already sent, which is why the note in Settings says so plainly.
function updatePublicButton() {
  const any = $('public-list').querySelectorAll('.public-check:checked').length > 0;
  $('public-remove').disabled = !any;
}
function renderPublic(terms) {
  const box = $('public-list');
  box.textContent = '';
  if (!Array.isArray(terms) || !terms.length) {
    const empty = document.createElement('p');
    empty.className = 'setup-note';
    empty.textContent = 'Nothing marked public yet. Click a hidden value in Review to add it.';
    box.appendChild(empty);
    $('public-remove').disabled = true;
    return;
  }
  for (const term of terms) {
    const row = document.createElement('label');
    row.className = 'glossary-row';
    const check = document.createElement('input');
    check.type = 'checkbox'; check.className = 'public-check'; check.value = term.text;
    check.onchange = updatePublicButton;
    const text = document.createElement('span');
    text.className = 'glossary-term'; text.textContent = term.text;   // textContent: never interpret stored values as markup
    const kind = document.createElement('em');
    kind.className = 'glossary-kind'; kind.textContent = GLOSSARY_KINDS[term.kind] || term.kind;
    row.append(check, text, kind);
    box.appendChild(row);
  }
  updatePublicButton();
}
async function loadPublic() {
  try {
    renderPublic((await api('public', null, 'GET')).terms);
  } catch (problem) {
    renderPublic([]);
  }
}
$('public-remove').onclick = async () => {
  const texts = [...$('public-list').querySelectorAll('.public-check:checked')]
    .map(box => box.value);
  if (!texts.length) return;
  try {
    renderPublic((await api('public/remove', {texts})).terms);
    $('settings-status').textContent = texts.length === 1
      ? 'That value will be hidden again from now on.'
      : `Those ${texts.length} values will be hidden again from now on.`;
  } catch (problem) { error(problem.message); }
};

function showGlossaryNotice(notice) {
  const box = $('glossary-notice');
  box.hidden = !notice;
  box.textContent = notice || '';   // textContent: the message names a file, never a value
}
$('glossary-remove').onclick = async () => {
  const texts = [...$('glossary-list').querySelectorAll('.glossary-check:checked')].map(c => c.value);
  if (!texts.length) return;
  try {
    renderGlossary((await api('glossary/remove', {texts})).terms || []);
    settingsStatus(texts.length === 1 ? 'Removed 1 remembered term.'
      : `Removed ${texts.length} remembered terms.`);
  } catch (e) { settingsStatus(e.message, true); }
};

// The filtering model is on the network: say what was actually checked, rather
// than showing a healthy light for a service nobody has spoken to.
async function checkModel() {
  try {
    const status = await api('model', null, 'GET');
    const address = String(status.endpoint || '').replace(/^https?:\/\//, '');
    modelDown = !status.reachable || status.installed === false;
    $('local-dot').classList.toggle('down', modelDown);
    $('local-ai').textContent = !status.reachable ? `No answer from ${address}`
      : status.installed === false ? `${status.model} missing on ${address}`
      : `${status.remote ? 'Remote' : 'Local'} AI: ${address} · ${providerLabel()} replies`;
    modelReason = modelDown ? (status.reason || 'The filtering model is unavailable.') : '';
  } catch {
    modelDown = true;
    modelReason = 'The local service is not answering.';
    $('local-dot').classList.add('down');
    $('local-ai').textContent = 'Local service unavailable';
  }
  if (chats.get(current)) render();
}
checkModel();
// Once a minute is enough for a service that either answers or does not. A
// focus check keeps it responsive when you come back from a VPN; that request
// is loopback and normally served from the cache, so it adds no load.
setInterval(checkModel, 60000);
window.addEventListener('focus', checkModel);
$('settings-button').onclick = async () => {
  settingsStatus('');
  try { showSettings(await api('settings', null, 'GET')); } catch (e) { settingsStatus(e.message, true); }
  loadGlossary();
  $('settings').showModal();
  loadModels();  // after the dialog is up: the list arrives when the service answers
};
// A different address, network rule or token means a different set of models.
// Refresh on change rather than on every keystroke, and keep whatever is
// selected so retyping an address does not pick a model for the user.
for (const field of ['ai-url', 'ai-remote', 'ai-token']) {
  $(field).addEventListener('change', () => loadModels());
}
$('close-settings').onclick = () => $('settings').close();
$('save-settings').onclick = async () => {
  settingsStatus('Saving…');
  try {
    showSettings(await api('settings', settingsBody({save_chats: $('save-chats').checked})));
    await checkModel();
    $('ai-token').value = '';
    settingsStatus('Saved. New messages use these settings.');
  } catch (e) { settingsStatus(e.message, true); }
};
$('test-settings').onclick = async () => {
  settingsStatus('Contacting the model service…');
  try {
    const result = await api('settings/test', settingsBody());
    settingsStatus(result.has_model
      ? `Reached it. ${$('ai-model').value} is installed (${result.models} models available).`
      : `Reached it, but ${$('ai-model').value} is not installed. Available: ${result.sample.join(', ') || 'none'}.`,
      !result.has_model);
  } catch (e) { settingsStatus(e.message, true); }
};
$('reset-detector').onclick = () => {
  $('detector-prompt').value = defaultDetector;
  settingsStatus('Default restored. Save to apply it.');
};
$('reset-instructions').onclick = () => {
  $('instructions').value = defaultInstructions;
  settingsStatus('Default restored. Save to apply it.');
};
$('clear-token').onclick = async () => {
  try {
    showSettings(await api('settings', settingsBody({ai_auth_token: '', clear_token: true})));
    $('ai-token').value = ''; settingsStatus('Token removed.');
  } catch (e) { settingsStatus(e.message, true); }
};
function ping() {
  window.postMessage({source:'private-chat-page',type:'ping'},location.origin);
  askStatus();
}
// Switching service relabels the page, re-reads that service's sign-in state
// and applies to the next message sent; a reply already in flight is unaffected
// because its job carries the provider it was dispatched with.
$('provider').onchange = () => {
  providerId = $('provider').value;
  try { localStorage.setItem('provider', providerId); } catch {}
  const mine = providerStatus[providerId] || {};
  chatSignedIn = Boolean(mine.signedIn);
  chatTabs = Number(mine.tabs) || 0;
  applyProviderText(); updateSetup(); checkModel(); askStatus(); render(); showAdvisory();
};
fillProviderSelect();
showAdvisory();
setInterval(ping, 3000); ping();
setTimeout(() => {
  if (connected) return;
  $('connection-text').textContent = location.hostname === '127.0.0.1'
    ? `Connect the Chrome extension to use your ${providerLabel()} account`
    : 'Chrome companion unavailable at this network address. Open Setup for the LAN copy.';
}, 1600);
// Reopen whatever the server still holds for this browser before making
// anything new. This ran as a bare newChat() on every page load, so a refresh
// always created a fresh chat and abandoned the ones the server was still
// holding. If the list cannot be fetched, fall through to a new chat rather
// than leaving the person with no composer.
async function openLastSession() {
  try {
    const data = await api('chats', null, 'GET');
    for (const chat of data.chats || []) chats.set(chat.id, chat);
    current = (data.chats || [])[0]?.id || null;
  } catch { current = null; }
  if (current) render(); else await newChat();
}
openLastSession();
