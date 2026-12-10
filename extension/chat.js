// Uses only the chat service's visible website UI. It never reads cookies or
// auth tokens. Every selector comes from providers.js, so this file holds the
// behaviour (insert, verify, submit, read the answer) and none of the markup.
(() => {
  if (globalThis.__privateChatCompanion) return;
  globalThis.__privateChatCompanion = true;

  const P = globalThis.PrivacyChatProviders;
  const provider = P?.providerForUrl(location.href);
  if (!provider) return;

  let running = null;
  // Which selector tier actually matched each element, so a service that
  // changes its markup can be diagnosed from the page itself: "editor:
  // generic" means the provider hint has already broken and the structural
  // fallback is carrying it.
  const matched = {};
  const log = (...args) => { try { console.log('[PrivacyChat]', provider.id, ...args); } catch {} };
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  // Copilot's composer leaves zero-width markers (U+200B/U+200C) in the editor
  // after an insertion, and services sprinkle non-breaking spaces through
  // rendered text. Neither is content, and comparing with them in place would
  // reject a correctly inserted prompt.
  const comparable = text => String(text ?? '')
    .replace(/[​-‍⁠﻿]/g, '')
    .replace(/ /g, ' ')
    .replace(/\s+/gu, ' ')
    .trim();

  async function publish(message) {
    const attempts = (message.type === 'reply' || message.type === 'error') ? 8 : 3;
    for (let attempt = 0; attempt < attempts; attempt++) {
      try {
        const response = await chrome.runtime.sendMessage(message);
        if (response?.ok && !response.error) return true;
      } catch {}
      if (attempt < attempts - 1) await delay(350);
    }
    return false;
  }

  // Screen-reader duplicates are clipped to about a pixel rather than hidden,
  // and services ship them for headings and follow-up chips. This has to judge
  // them from style alone: a background tab may skip layout entirely, and
  // measuring boxes there reports every element as empty.
  function rendered(element) {
    if (element.hidden || element.getAttribute('aria-hidden') === 'true') return false;
    const style = window.getComputedStyle(element);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (/rect\(0px(,\s*0px){3}\)/.test(style.clip) || style.clipPath === 'inset(50%)') return false;
    const width = Number.parseFloat(style.width);
    const height = Number.parseFloat(style.height);
    return !(width <= 1 && height <= 1 && style.position === 'absolute');
  }
  // Layout-free: a hidden background tab may skip layout entirely, and
  // measuring boxes there reports the composer and its buttons as missing.
  const visible = element => Boolean(element) && rendered(element);

  // Whether this document is being laid out at all. Chrome skips layout in a
  // fully hidden tab, where every box measures as zero, so a box measurement is
  // only meaningful when the document itself reports one.
  function layoutAvailable() {
    const body = document.body;
    return Boolean(body) && (body.clientHeight > 0 || body.getClientRects().length > 0);
  }
  const laidOut = element => element.offsetParent !== null || element.getClientRects().length > 0;
  // For a control we are about to act on, style alone is not enough. ChatGPT
  // keeps a "Stop" button in the DOM after generation finishes, and it reports
  // display:flex, visibility:visible and a 36px box while having no offset
  // parent — it is not laid out and not on screen. Treating it as present makes
  // the reply watcher wait forever for a generation that already ended, and
  // clicking a control in that state does nothing at all. So when the document
  // has layout, require the element to actually have a box; when it does not
  // (a throttled background tab), fall back to the style-only test.
  const actionable = element => visible(element) && (!layoutAvailable() || laidOut(element));

  // First match for a field, trying the provider's own selectors before the
  // generic tiers, and preferring one that is actually rendered.
  function pick(field, extra) {
    let fallback = null;
    for (const {selector, tier} of P.selectorTiers(provider, field)) {
      for (const element of document.querySelectorAll(selector)) {
        if (extra && !extra(element)) continue;
        if (visible(element)) { matched[field] = tier; return element; }
        if (!fallback) fallback = element;
      }
    }
    return fallback;
  }
  // Every match for a field across all tiers, in document order, de-duplicated.
  function pickAll(field) {
    const found = new Set();
    for (const {selector, tier} of P.selectorTiers(provider, field)) {
      for (const element of document.querySelectorAll(selector)) {
        if (!found.has(element)) { found.add(element); matched[field] = matched[field] || tier; }
      }
    }
    return [...found];
  }
  const joined = field => P.selectorAll(provider, field);

  const editorElement = () => pick('editor');
  const editorText = editor => editor instanceof HTMLTextAreaElement ? editor.value : editor?.innerText;
  const stopButton = () => [...document.querySelectorAll(joined('stop'))].find(actionable);
  const streamingFlag = message => Boolean(message?.matches?.('[data-is-streaming="true"],.result-streaming') ||
    message?.querySelector?.('[data-is-streaming="true"],.result-streaming'));
  const userMessages = () => document.querySelectorAll(joined('userTurn'));

  // The rendered answer body inside a turn, or null when the turn holds none.
  const answerBody = message => {
    const bodies = joined('answerBody');
    if (message?.matches?.(bodies)) return message;
    return message?.querySelector(bodies);
  };

  // Each assistant turn on the page, canonicalised to one node per turn so a
  // page carrying several of the markers below is counted once.
  function assistantMessages() {
    const turns = [];
    const seen = new Set();
    const containers = joined('turnContainer');
    const userMarkup = joined('userTurn');
    const add = turn => { if (turn && !seen.has(turn)) { seen.add(turn); turns.push(turn); } };
    // Tier 1: the service marks its assistant turns.
    for (const node of pickAll('assistantTurn')) {
      if (node.closest(userMarkup)) continue;
      add(node.closest(containers) || node);
    }
    // Tier 2: no author markup, but an accessibility heading names the speaker.
    // The wrapper holds both a "You said" copy of the prompt and the real
    // answer, so take only the block after this service's own heading; reading
    // the wrapper would send the outbound prompt back as the answer.
    if (provider.saidHeading) {
      for (const heading of document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')) {
        if (!provider.saidHeading.test(heading.innerText.trim())) continue;
        const sibling = heading.nextElementSibling;
        if (!sibling || sibling.closest(userMarkup)) continue;
        add(sibling);
      }
    }
    // Tier 3: answer bodies are still rendered markdown inside the main region.
    for (const body of document.querySelectorAll(joined('answerBody'))) {
      if (body.closest('form,nav,aside') || body.closest(userMarkup)) continue;
      if (!body.closest('main,[role="main"]') && document.querySelector('main,[role="main"]')) continue;
      add(body.closest(containers) || body);
    }
    // Tier 4: one container per message and nothing else. On the fresh page the
    // companion uses there are no old turns, and the baseline map below still
    // guards against unrelated static content.
    for (const turn of document.querySelectorAll(containers)) {
      if (turn.closest('form,nav,aside') || turn.matches(userMarkup) || turn.closest(userMarkup)) continue;
      add(turn);
    }
    return turns;
  }

  // Whether this tab already holds a conversation. Counting user turns alone is
  // not enough: current ChatGPT publishes no user-turn attribute at all, so a
  // tab deep in a conversation would report itself as a fresh composer. The
  // worker's tab survey and the job's own precondition must agree on this, or
  // the worker hands over a tab it believes is fresh and the job then refuses
  // it, which strands the message with nothing navigated and nothing sent.
  function holdsConversation() {
    if (userMessages().length) return true;
    return assistantMessages().some(turn => responseText(answerBody(turn) || turn, true).trim());
  }

  // A turn only grows its action bar once the answer is complete. The bar must
  // be this message's own: a user turn carries the same buttons, and matching
  // those would treat a status placeholder as a finished answer. Controls
  // inside the answer itself (a code block's own copy button) are excluded, so
  // a reply containing code is not called finished the moment it renders.
  function completedTurn(message) {
    const containers = joined('turnContainer');
    const turn = message.closest(containers) || message.parentElement?.parentElement;
    const body = answerBody(message);
    const userMarkup = joined('userTurn');
    return [...(turn?.querySelectorAll(joined('completed')) || [])].some(button =>
      !button.closest(userMarkup) && !(body && body.contains(button)) &&
      (message.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING));
  }

  // A copyable document or code sample carries its own copy control.
  const COPY_CONTROL = 'button[aria-label*="copy" i],button[data-testid*="copy" i],[role="button"][aria-label*="copy" i]';
  const FENCE = '```';
  const SKIPPED = new Set(['BUTTON', 'SCRIPT', 'STYLE', 'SVG', 'NOSCRIPT', 'TEXTAREA', 'SELECT', 'OPTION', 'VIDEO', 'AUDIO', 'CANVAS']);
  const BLOCKS = new Set(['ADDRESS', 'ARTICLE', 'ASIDE', 'BLOCKQUOTE', 'DD', 'DIV', 'DL', 'DT', 'FIELDSET', 'FIGCAPTION',
    'FIGURE', 'FOOTER', 'FORM', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'HEADER', 'HR', 'LI', 'MAIN', 'NAV', 'OL', 'P',
    'PRE', 'SECTION', 'TABLE', 'TBODY', 'TD', 'TFOOT', 'TH', 'THEAD', 'TR', 'UL']);
  const SPACED = new Set(['BLOCKQUOTE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'HR', 'OL', 'P', 'PRE', 'TABLE', 'UL']);

  const STATUS_TEXT = P.statusText(provider);
  const escapeRe = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  // Also drop a bare "<service> said" heading if one is captured with the body.
  const SAID_LINE = provider.saidHeading
    ? new RegExp('^[ \\t]*' + escapeRe(provider.label) + ' said:?[ \\t]*$\\n?', 'gim')
    : null;
  // Some services head each turn with the speaker's name on its own line
  // ("Grok", "You"), which is transcript chrome rather than part of the answer.
  // Only a line that is exactly that name is removed, so prose that merely
  // mentions the service by name is left alone.
  const SPEAKER_LINE = provider.speakerLabel
    ? new RegExp('^[ \\t]*(?:' + escapeRe(provider.label) + '|You)[ \\t]*$\\n?', 'gim')
    : null;

  // A structural summary of what the extractor saw, for diagnosing a capture
  // that went wrong. It carries the redacted text the service already holds,
  // never anything private, and only ever reaches the local page.
  function snapshot(reason) {
    const describe = message => {
      const body = answerBody(message);
      const text = responseText(body || message);
      return {tag: message.tagName.toLowerCase(), testid: message.dataset?.testid || null,
        classes: String(message.className || '').split(/\s+/).filter(Boolean).slice(0, 3),
        markdown: Boolean(body), completed: completedTurn(message), rendered: rendered(message),
        length: text.length, head: text.slice(0, 80)};
    };
    const answer = [...assistantMessages()].reverse().find(answerBody);
    const outline = [...(answerBody(answer)?.children || [])].slice(0, 24).map(child => ({
      tag: child.tagName.toLowerCase(),
      kids: [...child.children].slice(0, 4).map(inner => inner.tagName.toLowerCase()),
      text: responseText(child).slice(0, 40)}));
    const state = {reason, provider: provider.id, version: chrome.runtime.getManifest().version,
      url: location.pathname, tiers: matched,
      stopButton: Boolean(stopButton()), streamingFlag: streamingFlag(answer),
      assistants: assistantMessages().slice(-3).map(describe), outline};
    return JSON.stringify(state).slice(0, 7500);
  }

  function structuralOutline() {
    const signature = element => ({tag: element.tagName.toLowerCase(), id: element.id || null,
      testid: element.dataset?.testid || null, turn: element.dataset?.turn || null,
      role: element.getAttribute('role'), classes: String(element.className || '').split(/\s+/).filter(Boolean).slice(0, 4)});
    return [...document.querySelectorAll('p')].slice(-8).map(paragraph => {
      const chain = [];
      for (let node = paragraph, depth = 0; node && depth < 5; node = node.parentElement, depth++) chain.push(signature(node));
      return chain;
    });
  }

  function listMarker(item) {
    const list = item.parentElement;
    if (list?.tagName !== 'OL') return '• ';
    const start = Number.parseInt(list.getAttribute('start') || '1', 10);
    const value = Number.parseInt(item.getAttribute('value') || '', 10);
    const index = [...list.children].filter(child => child.tagName === 'LI').indexOf(item);
    return (Number.isFinite(value) ? value : (Number.isFinite(start) ? start : 1) + index) + '. ';
  }

  // Everything in one cell on one line. A cell can hold paragraphs, breaks and
  // lists, none of which can survive inside a table row, so its blocks become
  // spaces rather than newlines.
  function cellText(cell, options) {
    const out = {parts: [], afterMarker: false};
    for (const child of cell.childNodes) collect(child, out,
      {pre: false, item: false, fence: false, inBlock: true, root: false, whole: options.whole});
    let text = '';
    for (const part of out.parts) {
      if (part.gap) { if (text && !text.endsWith(' ')) text += ' '; continue; }
      text += part.text.replace(/\s+/g, ' ');
    }
    // A literal pipe would split the cell it sits in.
    return text.trim().replace(/\|/g, '\\|');
  }

  // A table cell is display: table-cell, which the block test in collect() reads
  // as a block of its own: every cell and every separator took a line of its
  // own, so a ten-row comparison arrived as sixty fragments stacked vertically.
  // Build the rows here instead, one markdown row per line, with the delimiter
  // row that makes the first row headings. That survives as plain text, pastes
  // into a report, and reads as a table wherever markdown is understood.
  function tableText(node, out, options) {
    // querySelectorAll reaches a row without passing through its ancestors,
    // which is where the recursive walk applied the visibility test. A
    // display:none on a <tbody> leaves the rows inside it with an unchanged
    // computed style of their own, so without this a hidden section would be
    // captured as though it were on the page -- the same class of mistake as
    // reading a screen-reader-only copy of the answer.
    const shown = element => {
      for (let step = element; step && step !== node; step = step.parentElement) {
        if (!rendered(step)) return false;
      }
      return true;
    };
    const rows = [...node.querySelectorAll('tr')]
      .filter(row => row.closest('table') === node && shown(row));
    // Rows carrying nothing are dropped before the first row is picked, so an
    // empty leading row cannot be what decides whether there are headings.
    const body = rows
      .map(row => ({row, cells: [...row.children]
        .filter(cell => (cell.tagName === 'TD' || cell.tagName === 'TH') && rendered(cell))
        .map(cell => cellText(cell, options))}))
      .filter(entry => entry.cells.some(cell => cell));
    if (!body.length) return;
    const width = Math.max(...body.map(entry => entry.cells.length));
    const line = cells => '| ' + [...cells, ...Array(width - cells.length).fill('')].join(' | ') + ' |';
    const heading = [...body[0].row.children].some(cell => cell.tagName === 'TH');
    out.parts.push({gap: 2});
    // A caption is a direct child of the table and often carries the units or
    // the date range its rows are read against, so it is kept above them.
    const caption = [...node.children].find(child => child.tagName === 'CAPTION');
    if (caption && rendered(caption) && caption.textContent.trim()) {
      out.parts.push({text: caption.textContent.trim().replace(/\s+/g, ' ')}, {gap: 1});
    }
    body.forEach((entry, index) => {
      out.parts.push({text: line(entry.cells)}, {gap: 1});
      if (index === 0 && heading) out.parts.push({text: line(Array(width).fill('---'))}, {gap: 1});
    });
    out.parts.push({gap: 2});
  }

  // innerText needs layout and collapses to textContent on a detached clone, so
  // walk the live nodes and rebuild the block structure explicitly.
  function collect(node, out, options) {
    if (node.nodeType === Node.TEXT_NODE) { out.parts.push({text: node.textContent, pre: options.pre}); out.afterMarker = false; return; }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const tag = node.tagName;
    if (SKIPPED.has(tag) || node.getAttribute('role') === 'button') return;
    // A line break generates no box of its own, so it has to be read before the
    // visibility filter, which would otherwise drop every single-line break.
    if (tag === 'BR') { out.parts.push({gap: 1}); return; }
    if (!rendered(node)) return;
    if (tag === 'TABLE') { tableText(node, out, options); return; }
    // A code block's toolbar — the language label plus the wrap and copy
    // buttons — is a short row that carries a copy control but no code of its
    // own, sitting above the <pre>. Skip it whole so the language label never
    // lands in the captured answer. A genuine copyable document also lacks a
    // <pre> but runs far longer and is fenced below, so the short-length guard
    // keeps it; the code's own <pre> carries no copy control.
    if (node.querySelector(COPY_CONTROL) && !node.querySelector('pre') &&
        node.textContent.trim().length <= 24) return;
    // A returned document or code sample sits in a container with its own copy
    // control. Fence it so the local page can present it as a block beside the
    // prose, the way the service does.
    // Never the message itself: turn controls live inside the body, so a
    // wrapper holding the whole reply would otherwise become one block and
    // swallow its own commentary.
    const length = node.textContent.trim().length;
    // Claude frames a returned document in a <blockquote> and puts no copy
    // control on it, so the rule below never fenced it. The local page then had
    // no block to offer and fell back to a single whole-message copy, so
    // copying the rewritten text took the reply's commentary with it -- "What
    // changed", the closing advice -- which is not what anyone wants to paste
    // into a report. A substantial quote that is not the entire reply is the
    // returned document, so fence it too. The same whole-reply guard applies:
    // a reply that is nothing but a quote stays prose, because there a
    // whole-message copy is already exactly the right control.
    const quoted = tag === 'BLOCKQUOTE' && length > 40 && options.whole - length >= 16;
    const fenced = options.fence && !options.inBlock && !options.root &&
      (tag === 'PRE' || quoted || (node.querySelector(COPY_CONTROL) && length > 40 && options.whole - length >= 16));
    if (fenced) out.parts.push({gap: 2}, {text: tag === 'PRE' ? FENCE + 'code' : FENCE}, {gap: 1});
    // Services lay parts of a reply out with CSS rather than block tags, so the
    // computed display decides what starts a new line. A preformatted
    // white-space rule means the element's own newlines are content.
    const style = window.getComputedStyle(node);
    const pre = options.pre || tag === 'PRE' || /^(pre|pre-wrap|pre-line|break-spaces)$/.test(style.whiteSpace);
    const blockish = !/^(inline|contents|ruby)/.test(style.display);
    const item = options.item || tag === 'LI';
    // List item text is wrapped in its own paragraph. Keeping paragraph spacing
    // there would put a blank line between every number and its step, so blocks
    // inside an item stay tight and the first one joins the marker.
    // A loose cell (no <table> ancestor to group it) still must not break the
    // row it belongs to, so it stays inline and the separator below joins it.
    const cellish = tag === 'TD' || tag === 'TH';
    let gap = SPACED.has(tag) ? 2 : cellish ? 0 : (BLOCKS.has(tag) || blockish) ? 1 : 0;
    if (item && gap) gap = 1;
    if (gap) { if (out.afterMarker) out.afterMarker = false; else out.parts.push({gap}); }
    if (tag === 'LI') { out.parts.push({text: listMarker(node)}); out.afterMarker = true; }
    if ((tag === 'TD' || tag === 'TH') && node.previousElementSibling) out.parts.push({text: ' | '});
    for (const child of node.childNodes) collect(child, out,
      {pre, item, fence: options.fence, inBlock: options.inBlock || fenced, root: false, whole: options.whole});
    if (gap) out.parts.push({gap});
    if (fenced) out.parts.push({gap: 1}, {text: FENCE}, {gap: 2});
  }

  function responseText(source, fence) {
    if (!source) return '';
    const out = {parts: [], afterMarker: false};
    collect(source, out, {pre: false, item: false, fence: Boolean(fence), inBlock: false,
      root: true, whole: source.textContent.trim().length});
    let text = '';
    let gap = 0;
    for (const part of out.parts) {
      if (part.gap) { gap = Math.max(gap, part.gap); continue; }
      const chunk = part.pre ? part.text : part.text.replace(/\s+/g, ' ');
      if (!chunk || (!part.pre && !chunk.trim() && !text)) continue;
      if (!text) { text = chunk.replace(/^\s+/, ''); }
      else if (gap) { text = text.replace(/[ \t]+$/, '') + '\n'.repeat(gap) + (part.pre ? chunk : chunk.replace(/^ +/, '')); }
      else if (text.endsWith(' ') && chunk.startsWith(' ')) { text += chunk.slice(1); }
      else { text += chunk; }
      gap = 0;
    }
    // Some lists render the bullet in a block of its own, so the marker and its
    // text are siblings rather than one item. Join a line that holds nothing
    // but a marker to the text underneath it, whatever produced it.
    let result = text.replace(/[ \t]+\n/g, '\n')
      .replace(/^[ \t]*((?:[•▪◦‣∙·•]|\d{1,3}[.)]))[ \t]*\n+[ \t]*(?=\S)/gm, '$1 ')
      // Consecutive items belong together rather than drifting apart.
      .replace(/^((?:[•▪◦‣∙·•]|\d{1,3}[.)])[ \t].*)\n{2,}(?=(?:[•▪◦‣∙·•]|\d{1,3}[.)])[ \t])/gm, '$1\n')
      // Drop any line that is only a streaming status word ("Writing",
      // "Thinking", …); it leaks in when a capture races the live stream, and
      // can land mid-answer, not just at the start.
      .replace(/^[ \t]*(?:writing|thinking|searching|reasoning|analysing|analyzing|working|generating|typing|responding|reading)[ \t.…]*$\n?/gim, '');
    // Accessibility headings ("Gemini said", "Copilot said") are rendered text
    // in some services and belong to the page, not the answer.
    if (SAID_LINE) result = result.replace(SAID_LINE, '');
    if (SPEAKER_LINE) result = result.replace(SPEAKER_LINE, '');
    return result.replace(/\n{3,}/g, '\n\n').trim();
  }

  function sendButton(editor) {
    const scope = editor?.closest('form') || editor?.parentElement?.parentElement || document;
    // Deliberately the style-only test here, not `actionable`. A send control
    // that has no layout box yet — the tab was created in the background and
    // the composer has not been painted — is still the right button to press,
    // and requiring a box made this return nothing, so the click never happened
    // and the job fell through to the form and keyboard paths. Pressing a
    // control that turns out to be inert is harmless now that submission needs
    // positive evidence: a no-op click simply falls through to those paths.
    const inScope = [...scope.querySelectorAll(joined('send'))]
      .find(button => visible(button) && !button.closest(joined('stop')) && !button.matches(joined('stop')));
    if (inScope) return inScope;
    // Copilot's composer has no <form> and places Send outside the editor's
    // immediate ancestors, so fall back to the whole document.
    return [...document.querySelectorAll(joined('send'))]
      .find(button => visible(button) && !button.matches(joined('stop')));
  }

  // Positive evidence that a turn was added to the page: author-marked turns,
  // assistant turns, and the accessibility headings a service renders per turn
  // ("You said:" / "ChatGPT said:"). Current ChatGPT publishes no turn
  // attributes at all, so the headings are the only countable signal there.
  function turnSignals() {
    let headings = 0;
    for (const heading of document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')) {
      if (/said:?$/i.test(heading.innerText.trim())) headings++;
    }
    return userMessages().length + assistantMessages().length + headings;
  }

  // An emptied composer is NOT proof on its own. A service can clear or replace
  // the composer without accepting the message, and ChatGPT restores a saved
  // draft into a freshly loaded composer, so a re-query can return a different
  // or detached node whose text reads as empty. Treating that as "sent" is what
  // reports a reply that is never coming, so it only counts alongside a real
  // turn appearing, a stop control, or the node we typed into still being the
  // live composer and now empty.
  function submissionStarted(editor, before) {
    if (turnSignals() > before.signals) return true;
    if (userMessages().length > before.users) return true;
    if (stopButton()) return true;
    const live = editorElement();
    return Boolean(editor?.isConnected) && live === editor &&
      !String(editorText(editor) ?? '').trim();
  }

  async function waitForSubmission(editor, before, job, attempts = 12) {
    for (let index = 0; index < attempts && running === job; index++) {
      if (submissionStarted(editor, before)) return true;
      await delay(250);
    }
    return false;
  }

  function clearEditor(editor) {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(editor);
    selection.removeAllRanges();
    selection.addRange(range);
    document.execCommand('delete', false);
    editor.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'deleteContentBackward'}));
  }

  // Rich editors apply a handled paste over several asynchronous updates, so the
  // composer holds a partial payload for a moment. Wait for the exact text and
  // for it to stop changing; anything else is a partial or duplicated insertion.
  async function settled(editor, expected, attempts) {
    let stable = 0;
    for (let index = 0; index < attempts; index++) {
      if (comparable(editorText(editor)) === expected) { if (++stable >= 3) return true; } else stable = 0;
      await delay(60);
    }
    return false;
  }

  // Put the caret in the composer and select whatever it already holds, so an
  // editing command has an editable selection to apply to. Chrome refuses every
  // editing command when there is no such selection, and refuses it by
  // returning false without touching the page — which is indistinguishable from
  // a broken editor unless the composer is read back afterwards.
  function selectEditorContents(editor) {
    editor.focus();
    const selection = window.getSelection();
    if (!selection) return false;
    const range = document.createRange();
    range.selectNodeContents(editor);
    selection.removeAllRanges();
    selection.addRange(range);
    return selection.rangeCount > 0;
  }

  // Whether this document can run editing commands at all. Chrome refuses them
  // in a document that does not have focus, and the worker makes the chat tab
  // active in its window without that window necessarily being the focused one,
  // so a perfectly healthy page can refuse every insertion. That refusal is
  // recoverable — the worker can bring the window forward — and it says nothing
  // about the service's markup.
  const canEdit = () => document.hasFocus();

  // A synthetic paste is the gentlest insertion. A content script runs in an
  // isolated world, though, and a rich editor reading an empty clipboard from a
  // cross-world DataTransfer will accept this event and insert nothing, so
  // being "handled" proves nothing on its own.
  async function insertByPaste(editor, text, expected) {
    const transfer = new DataTransfer();
    transfer.setData('text/plain', text);
    const handled = !editor.dispatchEvent(new ClipboardEvent('paste', {bubbles:true, cancelable:true, clipboardData:transfer}));
    return handled && settled(editor, expected, 12);
  }

  // execCommand routes through the browser's own input pipeline, which every
  // editor tested honours. Its return value is advisory only: it is false
  // whenever the document is unfocused or the selection moved, and it can be
  // true for an insertion a rich editor then rewrites.
  async function insertByCommand(editor, text, expected) {
    if (String(editorText(editor) ?? '').trim()) clearEditor(editor);
    if (!selectEditorContents(editor)) return false;
    const accepted = document.execCommand('insertText', false, text);
    if (!accepted) log('execCommand reported failure; reading the composer back anyway');
    editor.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:text}));
    return settled(editor, expected, 25);
  }

  // Last resort, and the only route that needs neither focus nor a working
  // editing command: write the paragraphs the editor would have built and let
  // its own DOM observer read them back into its state. ProseMirror and Quill
  // both reconcile external mutations. An editor that instead reverts them
  // leaves the composer wrong, which the read-back catches.
  async function insertByDom(editor, text, expected) {
    editor.focus();
    editor.replaceChildren(...String(text).split('\n').map(line => {
      const block = document.createElement('p');
      block.appendChild(line ? document.createTextNode(line) : document.createElement('br'));
      return block;
    }));
    const selection = window.getSelection();
    if (selection) {
      const range = document.createRange();
      range.selectNodeContents(editor.lastElementChild || editor);
      range.collapse(false);
      selection.removeAllRanges();
      selection.addRange(range);
    }
    editor.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:text}));
    return settled(editor, expected, 25);
  }

  // Whether the composer holds something this companion put there: a filtered
  // payload carries private references, or is this job's own text verbatim,
  // left by an attempt that inserted it and then failed before submitting.
  // Anything else is the person's own writing and is never touched.
  function ownPayload(editor, text) {
    const draft = String(editorText(editor) ?? '').trim();
    if (!draft || holdsConversation()) return false;
    return draft.includes('[[PRIVATE_') || comparable(draft) === comparable(text);
  }

  // Clear our own leftover payload. A service that saves the composer restores
  // it into every freshly loaded page, so a payload left behind once would have
  // the tab refused as "holding a draft" on every later send, with nothing in
  // the flow ever clearing it. Returns whether the composer ended up empty.
  async function clearOwnPayload(editor, text) {
    if (!ownPayload(editor, text)) return false;
    log('clearing a payload this companion left in the composer');
    if (editor instanceof HTMLTextAreaElement) {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(editor, '');
      editor.dispatchEvent(new Event('input', {bubbles:true}));
    } else {
      clearEditor(editor);
    }
    await delay(300);
    return !String(editorText(editor) ?? '').trim();
  }

  // Fills the composer and reports whether the composer ended up holding the
  // text. It never throws, and it never abandons the message because one
  // technique said no: a service moving its markup and a service refusing an
  // insertion are different failures, and only the composer's own contents tell
  // them apart. Every route is tried, the composer is read back after each, and
  // the caller is left to decide what an honest "no" means.
  async function insertFilteredText(editor, text) {
    editor.focus();
    const expected = comparable(text);
    const holds = () => comparable(editorText(editor)) === expected;
    if (editor instanceof HTMLTextAreaElement) {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(editor, text);
      editor.dispatchEvent(new Event('input', {bubbles:true}));
      return holds();
    }
    if (await insertByPaste(editor, text, expected)) { log('inserted via paste'); return true; }
    log('paste did not populate the composer; trying the editing command');
    if (await insertByCommand(editor, text, expected)) { log('inserted via execCommand'); return true; }
    log('execCommand left', comparable(editorText(editor)).length, 'chars in the composer; writing the DOM instead');
    // Tried before anything that takes over the user's screen, because it needs
    // neither document focus nor a working editing command.
    if (await insertByDom(editor, text, expected)) { log('inserted by writing the composer DOM'); return true; }
    // Only now, and only when the document genuinely cannot run an editing
    // command, is it worth taking the window: Chrome refuses execCommand
    // without document focus, and that is the one cause of a composer that
    // will not accept text which this page can still do something about.
    if (!canEdit()) {
      log('document is not focused; asking the worker to bring this window forward');
      await publish({type:'wake'});
      await delay(1200);
      for (let attempt = 0; attempt < 2; attempt++) {
        if (await insertByCommand(editor, text, expected)) {
          log('inserted via execCommand once focused, attempt', attempt);
          return true;
        }
      }
    }
    // Nothing worked. Leave the composer empty rather than stranding a partial
    // message in it, which would read as a draft and block the next attempt.
    log('no insertion route populated the composer; clearing it');
    try { if (String(editorText(editor) ?? '').trim()) clearEditor(editor); } catch {}
    return holds();
  }

  // A failure that is about THIS companion's own preconditions, not about the
  // chat service: the tab was not in a usable state. It must never be recorded
  // as the service's health, or the app warns that ChatGPT looks broken when
  // nothing about ChatGPT was involved.
  const localFault = message => Object.assign(new Error(message), {local: true});

  async function run(job) {
    running = job;
    log('run() started for job', job.id, 'at', location.pathname);
    const replyDeadline = Date.now() + 240000;
    const editorDeadline = Date.now() + 20000;
    let editor;
    let asked = false;
    // A service may server-render a stand-in composer and swap it for the real
    // one when the page hydrates. Claude does exactly this: a bare
    // textarea[data-testid="static-composer-input"], outside any form, which is
    // the only visible composer until tiptap takes over. It matches a GENERIC
    // tier ('textarea[data-testid*="composer" i]'), so the adapter would latch
    // onto it, insert the text, read it back intact — and leave the real
    // composer empty, so its send control stayed disabled and nothing was ever
    // sent. Background tabs make this far more likely, since hydration is
    // deprioritised in them.
    //
    // So while a service that declares its own editor selectors has not yet
    // matched one, prefer to wait: a generic match is accepted only after the
    // grace window, which keeps a genuinely renamed composer working instead of
    // refusing to send.
    const ownEditor = (provider.selectors?.editor || []).length > 0;
    const genericGrace = Date.now() + 8000;
    while (Date.now() < editorDeadline && running === job) {
      editor = editorElement();
      if (visible(editor)) {
        const standIn = ownEditor && matched.editor === 'generic' && Date.now() < genericGrace;
        if (!standIn) break;
      }
      if (!asked && Date.now() > editorDeadline - 16000) { asked = true; await publish({type:'wake', id:job.id}); }
      await delay(500);
    }
    if (running !== job) return;
    if (!visible(editor)) throw new Error(provider.label + ' is not ready. Complete sign-in and try again.');
    log('editor found:', editor.id || editor.className || editor.tagName, 'tier:', matched.editor,
        'existing draft chars:', String(editorText(editor) ?? '').trim().length);
    // Services differ in what they mark: current ChatGPT publishes no
    // user-turn attribute at all, so counting user turns alone cannot tell a
    // fresh composer from a tab holding a conversation. Any assistant turn
    // already on the page means this is not a fresh composer, and submitting
    // here would risk reading that conversation's answer back as the reply.
    // Our own leftover payload is not the person's draft and must not lock the
    // tab out for good; a real conversation, or writing of theirs, still stops.
    await clearOwnPayload(editor, job.text);
    if (holdsConversation() || String(editorText(editor) ?? '').trim()) {
      throw localFault('The ' + provider.label + ' tab contains a conversation or draft. Start a new message from Privacy Chat.');
    }

    await publish({type:'progress', id:job.id, message:'Sending your filtered message to ' + provider.label + '…'});
    // The composer's own contents are the verdict, not any technique's return
    // code: an insertion that reports failure but lands is a send, and one that
    // reports success but lands nothing is not. Only a composer that does not
    // hold the text stops the message, and then the message says so plainly
    // rather than blaming the service's markup.
    const inserted = await insertFilteredText(editor, job.text);
    if (!inserted || comparable(editorText(editor)) !== comparable(job.text)) {
      throw new Error('Could not put the filtered text into ' + provider.label +
        '’s message box, so nothing was submitted. Use the manual copy option.');
    }
    await publish({type:'progress', id:job.id, message:'Filtered text verified; submitting to ' + provider.label + '…'});

    log('text inserted and verified; locating send button');
    let button;
    for (let index = 0; index < 8 && running === job; index++) {
      button = sendButton(editor);
      if (button && !button.disabled && button.getAttribute('aria-disabled') !== 'true') break;
      await delay(250);
    }
    if (running !== job) return;
    log('send button:', button ? (button.id || button.getAttribute('aria-label') || button.dataset.testid) : 'NONE',
        'laidOut:', button ? laidOut(button) : 'n/a', 'layoutAvailable:', layoutAvailable(),
        'disabled:', button ? (button.disabled || button.getAttribute('aria-disabled') === 'true') : 'n/a');
    // Keep the actual nodes and their text. Counting alone misses a reply when
    // a service reuses a placeholder turn or replaces one container with another.
    const beforeAssistants = new Map(assistantMessages().map(message =>
      [message, responseText(answerBody(message) || message, true)]));
    // Every answer text the page already held. A service that re-renders a turn
    // into a new container, or restores an earlier conversation, otherwise
    // presents old content as a brand-new node and it is captured as the reply.
    // Identity-based tracking cannot see that; the text can.
    const beforeTexts = new Set([...beforeAssistants.values()]
      .map(text => comparable(text)).filter(text => text.length > 0));
    const before = {users: userMessages().length, signals: turnSignals()};
    log('submission baseline:', JSON.stringify(before));
    let submitted = false;

    if (button && !button.disabled && button.getAttribute('aria-disabled') !== 'true') {
      button.click();
      submitted = await waitForSubmission(editor, before, job);
      log('after button.click(), submitted:', submitted);
    }
    if (!submitted) {
      const form = editor.closest('form');
      log('button path failed; form present:', !!form, '- trying requestSubmit');
      if (form) {
        try { form.requestSubmit(button?.matches('[type="submit"]') ? button : undefined); }
        catch { form.dispatchEvent(new Event('submit', {bubbles:true, cancelable:true})); }
        submitted = await waitForSubmission(editor, before, job);
        log('after form submit, submitted:', submitted);
      }
    }
    if (!submitted) {
      await publish({type:'progress', id:job.id, message:'Trying ' + provider.label + '’s keyboard submission path…'});
      for (const type of ['keydown', 'keypress', 'keyup']) {
        editor.dispatchEvent(new KeyboardEvent(type, {key:'Enter', code:'Enter', keyCode:13, which:13, bubbles:true, cancelable:true}));
      }
      submitted = await waitForSubmission(editor, before, job, 20);
    }
    if (!submitted) {
      // Structure only, never page text. This used to list the aria-labels of
      // the last eight buttons in scope. When the editor has no form ancestor
      // the scope falls back to the whole document, and on claude.ai the last
      // buttons on the page are the recent-artifacts list — so real project and
      // client names were being lifted off the page into an error that is sent
      // to the server, stored in provider_health.json and shown in the banner.
      // A tool whose purpose is keeping client names off a page must not
      // harvest them to explain itself. So the report below is built only from
      // OUR OWN selectors plus counts and booleans: enough to tell a renamed
      // control from a disabled one, with nothing of the person's in it.
      const report = P.selectorList(provider, 'send').map((selector, index) => {
        let found;
        try { found = [...document.querySelectorAll(selector)]; }
        catch (error) { return index + ':unusable-selector'; }
        if (!found.length) return index + ':absent';
        const shown = found.filter(visible);
        const ready = shown.filter(item =>
          !item.disabled && item.getAttribute('aria-disabled') !== 'true');
        return index + ':' + found.length + 'found/' + shown.length + 'shown/' + ready.length + 'ready';
      });
      throw new Error(provider.label + ' did not accept the message, so nothing was'
        + ' submitted. Its send control was ' + (sendButton(editor)
            ? 'found but never became available' : 'not found')
        + '. Send selectors ' + report.join(' ')
        + '. Editor tier ' + (matched.editor || 'none')
        + ', inside a form: ' + !!editor.closest('form')
        + '. Use the manual copy option.');
    }

    await publish({type:'progress', id:job.id, message:provider.label + ' is writing a reply…'});
    log('submitted; watching for the reply. assistant turns before submit:', beforeAssistants.size);
    let lastText = '';
    let lastLog = 0;
    let outlined = false;
    let stableSince = Date.now();
    // How long this answer actually paused between chunks while streaming. The
    // wait for "finished" is measured against that rather than a fixed guess,
    // so a smooth answer lands quickly and a halting one still gets its time.
    let longestGap = 0;
    // A hidden tab can be throttled hard enough that nothing readable appears.
    // Ask once for it to be brought forward briefly rather than time out.
    let woken = false;
    const readingSince = Date.now();
    while (Date.now() < replyDeadline && running === job) {
      await delay(300);
      const messages = assistantMessages();
      const changed = messages.filter(message => {
        const body = answerBody(message);
        const text = responseText(body || message, true);
        return !beforeAssistants.has(message) || beforeAssistants.get(message) !== text;
      });
      if (!changed.length) {
        if (Date.now() - lastLog > 3000) {
          lastLog = Date.now();
          log('no new assistant turn yet. current count:', messages.length);
          if (!outlined) { outlined = true; log('current paragraph structure:', structuralOutline()); }
        }
        continue;
      }
      // A service can keep a status element as the last assistant node while
      // the answer sits in an earlier one, so prefer the last turn with a body.
      const latest = [...changed].reverse().find(answerBody) || changed[changed.length - 1];
      const completed = completedTurn(latest);
      // Services render their own progress inside the turn, body and all, so
      // the candidate is judged by what it says: a status word is never an
      // answer.
      const body = answerBody(latest);
      const candidate = responseText(body || latest, true);
      // Text the page was already showing before this message was submitted is
      // never the answer to it, however new its container looks.
      const stale = beforeTexts.has(comparable(candidate));
      if (stale && Date.now() - lastLog > 3000) {
        lastLog = Date.now();
        log('ignoring a candidate that was already on the page before submitting, length', candidate.length);
      }
      const text = (stale || STATUS_TEXT.test(candidate)) ? '' : candidate;
      if (text !== lastText) {
        if (lastText) longestGap = Math.max(longestGap, Date.now() - stableSince);
        lastText = text;
        stableSince = Date.now();
      }
      if (!text && !woken && Date.now() - readingSince > 20000) {
        woken = true;
        await publish({type:'wake', id:job.id});
      }
      if (!text) {
        if (Date.now() - lastLog > 3000) {
          lastLog = Date.now();
          log('a turn changed but yielded no readable answer text yet');
        }
        continue;
      }
      // A visible Stop control is tied to active generation. Some services
      // leave data-is-streaming on a completed turn, so that attribute is only
      // diagnostic and must not block a finished answer forever.
      const stop = stopButton();
      if (stop) {
        if (Date.now() - lastLog > 3000) {
          lastLog = Date.now();
          log('still generating according to', stop.getAttribute('aria-label') || stop.dataset.testid || 'a stop control',
              '— laid out:', laidOut(stop), 'chars so far:', text.length);
        }
        continue;
      }
      // We only reach here with a non-empty answer while the service is NOT
      // generating (no stop control), so the answer has stopped growing. The
      // turn's action bar is the fastest finish signal; when it hasn't rendered
      // yet, fall back on the answer simply holding still for a few seconds.
      // The length no longer gates this, so a one-word reply returns too.
      const settledFor = Date.now() - stableSince;
      const quiet = Math.min(Math.max(1200, longestGap * 3), 8000);
      const fallbackQuiet = Math.max(quiet, 6000);
      if (Date.now() - lastLog > 3000) {
        lastLog = Date.now();
        log('reply progress — completed:', completed, 'streamingFlag:', streamingFlag(latest), 'chars:', text.length, 'stableFor:', settledFor, 'need:', completed ? quiet : fallbackQuiet);
      }
      if (completed ? settledFor > quiet : settledFor > fallbackQuiet) {
        log('reply captured, length', text.length, '— sending back to Privacy Chat');
        if (await publish({type:'reply', id:job.id, text, debug: snapshot('captured')})) {
          running = null;
          return;
        }
        log('reply delivery was not acknowledged; retaining it and retrying');
      }
    }
    if (running === job) throw new Error('No complete reply was detected. Check the ' + provider.label + ' tab and paste its reply manually.');
  }

  chrome.runtime.onMessage.addListener((message, _sender, respond) => {
    log('message received:', message.type);
    if (message.type === 'capabilities') {
      // A read-only structural probe, for the startup check. It reports only
      // what can honestly be established on an idle page: that this script was
      // injected at all, that the account is signed in (a composer exists),
      // which selector tier the composer resolved at, and whether every
      // selector still parses in this browser.
      //
      // It deliberately does NOT claim anything about the send control, the
      // answer body or the completion markers: those elements do not exist
      // until the composer holds text or a reply is generating, so their
      // absence here is normal and reporting it as breakage would cry wolf on
      // every start. Whether the reply path still works is answered by the
      // recorded outcome of the last real send, not by this probe.
      const editor = editorElement();
      const broken = [];
      for (const field of ['editor', 'send', 'stop', 'userTurn', 'assistantTurn', 'answerBody', 'completed', 'turnContainer']) {
        for (const {selector} of P.selectorTiers(provider, field)) {
          try { document.querySelector(selector); }
          catch { broken.push(field + ': ' + selector); }
        }
      }
      respond({provider:provider.id, injected:true, signedIn:visible(editor),
        editorTier:matched.editor || null, holdsConversation:holdsConversation(),
        unsupportedSelectors:broken, version:chrome.runtime.getManifest().version});
    } else if (message.type === 'inspect') {
      const editor = editorElement();
      const text = editorText(editor);
      const noConversation = !holdsConversation();
      respond({provider:provider.id, ready:visible(editor),
        fresh:visible(editor) && noConversation && !String(text ?? '').trim(),
        ownDraft:visible(editor) && noConversation && String(text ?? '').includes('[[PRIVATE_')});
    } else if (message.type === 'clear-own-draft') {
      const editor = editorElement();
      const text = editorText(editor);
      const ownDraft = visible(editor) && !holdsConversation() &&
        String(text ?? '').includes('[[PRIVATE_');
      if (!ownDraft) { respond({ok:false}); return; }
      editor.focus();
      if (editor instanceof HTMLTextAreaElement) {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(editor, '');
        editor.dispatchEvent(new Event('input', {bubbles:true}));
      } else {
        clearEditor(editor);
      }
      respond({ok:!String(editorText(editor) ?? '').trim()});
    } else if (message.type === 'probe') {
      publish({type:'chat-ready', provider:provider.id, version:chrome.runtime.getManifest().version});
      respond({ok:true, provider:provider.id});
    } else if (message.type === 'run' && !running) {
      const job = {id:message.id, text:message.text};
      run(job).catch(async error => {
        log('run() failed:', error.message);
        if (running === job) {
          running = null;
          // Leave the composer as we found it. A payload left in it would have
          // this tab refused on every send that follows.
          try { await clearOwnPayload(editorElement(), job.text); } catch {}
          await publish({type:'error', id:job.id, message:error.message,
                         local:error?.local === true, debug:snapshot('failed')});
        }
      });
      respond({ok:true});
    } else if (message.type === 'cancel' && running?.id === message.id) {
      running = null; stopButton()?.click(); respond({ok:true});
    }
  });
  log('content script loaded on', location.pathname, 'version', chrome.runtime.getManifest().version);
  publish({type:'chat-ready', provider:provider.id, version:chrome.runtime.getManifest().version});
})();
