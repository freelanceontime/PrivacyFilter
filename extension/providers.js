// The one place a chat service is described. Everything else in the companion
// is provider-agnostic and reads this registry, so supporting a new assistant,
// or repairing one whose markup changed, is an edit to this file alone.
//
// Future-proofing is by layering, not by pinning. Every selector field is an
// ordered list of candidates that is appended to the GENERIC list below, and
// the adapter uses the first one that matches:
//
//   1. provider hints  — exact, fastest, the first thing to break on a redesign
//   2. semantic/ARIA   — aria-label, role, data-testid: changes rarely
//   3. structural       — contenteditable, <form>, block layout: changes almost never
//
// A provider that drops its own markup therefore degrades to the semantic and
// structural tiers rather than failing. Never add a hashed/generated class name
// (Copilot's `f1s184ao`, Gemini's `ng-tns-c3877765458-11`): those change per
// build. Prefer aria-label, data-testid, role and element names.
//
// The adapter reports which tier matched in its diagnostics snapshot, so when a
// service does change you can see what is still carrying the integration.
'use strict';
(() => {
  const GENERIC = {
    // Any real composer is a textarea or a contenteditable host.
    editor: [
      'textarea[data-testid*="composer" i]',
      '[contenteditable="true"][role="textbox"]',
      '[contenteditable="true"]',
      'textarea'
    ],
    // Submit controls are labelled for screen readers everywhere.
    send: [
      'button[aria-label^="Send" i]',
      'button[aria-label*="send message" i]',
      'button[aria-label*="submit" i]',
      'button[type="submit"]'
    ],
    // Present only while a response is being generated, so it is the most
    // reliable "still writing" signal there is.
    stop: [
      'button[aria-label^="Stop" i]',
      'button[aria-label*="stop generating" i]',
      'button[aria-label*="stop response" i]',
      'button[aria-label*="cancel" i][aria-label*="response" i]'
    ],
    // Author-marked turns. Used to tell "this tab already holds a conversation"
    // and to keep the outbound prompt from being read back as the answer.
    userTurn: [
      '[data-message-author-role="user"]',
      '[data-turn="user"]',
      '[data-role="user"]',
      '[data-author="user"]'
    ],
    assistantTurn: [
      '[data-message-author-role="assistant"]',
      '[data-turn="assistant"]',
      '[data-role="assistant"]',
      '[data-author="assistant"]'
    ],
    // The rendered answer body inside a turn.
    answerBody: [
      '.markdown',
      '.prose',
      '[class*="MarkdownRoot"]'
    ],
    // A turn grows these only once its answer is finished.
    completed: [
      'button[aria-label*="copy response" i]',
      'button[aria-label="Copy"]',
      'button[aria-label*="read aloud" i]',
      'button[aria-label*="good response" i]',
      'button[aria-label*="regenerate" i]'
    ],
    // Containers to search for an answer when nothing above matched.
    turnContainer: ['article', '[data-testid^="conversation-turn-"]'],
    // Progress words a service shows in place of an answer. Never a reply.
    statusText: /^(writing|thinking|searching|reasoning|analysing|analyzing|working|generating|typing|responding|reading|just a sec|getting started)[\s.…]*$/i
  };

  const PROVIDERS = [
    {
      id: 'chatgpt',
      label: 'ChatGPT',
      // The first entry is the one a new conversation is opened at.
      origins: ['https://chatgpt.com/*', 'https://chat.openai.com/*'],
      newChat: 'https://chatgpt.com/',
      // ChatGPT renders an accessibility heading above each turn and repeats
      // the prompt under "You said"; the answer is the block after this one.
      saidHeading: /^ChatGPT said:?$/i,
      // Rebuilt December 2026. ChatGPT dropped every data-testid from the
      // composer and the transcript and moved to per-build hashed class names
      // (`HWLnAHP_`, `X0I4qxsU`, `BQZwFn7g`), none of which may be pinned.
      // What it kept is its accessibility markup, so that is what these aim
      // at: the composer's aria-label, a submit button labelled "Send", and an
      // sr-only heading per message carrying `data-conversation-role`. The
      // retired hints are kept after the current ones, so an older build or a
      // staged rollback still resolves at the provider tier instead of
      // silently dropping to the generic one.
      selectors: {
        editor: ['div.ProseMirror[contenteditable="true"][aria-label*="Ask" i]',
                 '.ProseMirror[contenteditable="true"]', '#prompt-textarea',
                 '[contenteditable="true"][data-lexical-editor="true"]'],
        // Rendered only once the composer holds text, so finding none on an
        // idle page is normal and is never evidence that anything broke.
        send: ['button[type="submit"][aria-label="Send" i]', '#composer-submit-button',
               '[data-testid="send-button"]', 'button[aria-label="Send prompt"]'],
        stop: ['button[aria-label^="Stop" i]', '[data-testid="stop-button"]'],
        // `data-message-author-role` is gone. Two things mark a prompt now: the
        // sr-only "You said:" heading, which carries the role, and the
        // right-aligned bubble holding the text. The bubble is the one that
        // matters — the heading is only a SIBLING of the message, so without it
        // the prompt has no user-marked ancestor and the answer scan would read
        // it back as the reply.
        userTurn: ['[data-conversation-role="user"]', '[class~="group/user-message"]'],
        assistantTurn: ['[data-response-body]', '[data-conversation-role="assistant"]',
                        '[data-testid*="assistant" i]'],
        // `.markdown` and `.prose` are both gone; the rendered answer is the
        // block ChatGPT marks as the copyable contents of the response. Scoped
        // to the response body because the prompt bubble carries the same
        // marker, and matching that would return the prompt as the answer.
        answerBody: ['[data-response-body] [data-markdown-copy="contents"]'],
        // `[data-testid$="turn-action-button"]` is gone; the action bar is
        // labelled instead. "Copy" is matched exactly — the prompt bubble
        // carries "Copy message", and matching that would call a prompt a
        // finished answer.
        completed: ['button[aria-label="Copy"]', 'button[aria-label="Read aloud"]',
                    '[data-testid$="turn-action-button"]'],
        // Deliberately NOT `[data-turn-key]`, which is the new per-exchange
        // wrapper and holds the prompt AND the answer: canonicalising an
        // assistant turn to it would hand the outbound prompt back as the
        // reply. This wrapper is the answer alone. It excludes the action bar,
        // which sits outside it, so `completed` will not match inside this
        // container and the watcher uses its quiet-period finish rule instead.
        // Not `[data-response-body]` either: it is the assistant turn itself, so
        // listing it here would canonicalise that turn to itself and count the
        // same answer twice, once per marker above.
        turnContainer: ['[data-chatgpt-assistant-response]',
                        '[data-testid^="conversation-turn-"]']
      }
    },
    {
      id: 'gemini',
      label: 'Gemini',
      origins: ['https://gemini.google.com/*'],
      newChat: 'https://gemini.google.com/app',
      saidHeading: /^Gemini said:?$/i,
      selectors: {
        // Quill editor. The role/contenteditable generics already reach it;
        // these just get there first.
        editor: ['.ql-editor[role="textbox"]', 'div[contenteditable="true"][aria-label*="prompt" i]'],
        send: ['button[aria-label="Send message"]'],
        stop: ['button[aria-label*="Stop" i]'],
        userTurn: ['user-query', '.query-text'],
        assistantTurn: ['model-response'],
        answerBody: ['.markdown-main-panel', 'message-content .markdown'],
        completed: ['button[aria-label="Copy"]', 'button[aria-label="Good response"]', 'button[aria-label="Redo"]'],
        turnContainer: ['model-response', '.response-container']
      }
    },
    {
      id: 'copilot',
      label: 'Copilot',
      // copilot.microsoft.com now redirects to copilot.com; both are claimed so
      // the adapter survives the redirect settling either way.
      origins: ['https://copilot.microsoft.com/*', 'https://copilot.com/*'],
      newChat: 'https://copilot.com/chat',
      saidHeading: /^Copilot said:?$/i,
      // Copilot's composer leaves zero-width markers in the editor; the adapter
      // strips those from every comparison (see `comparable`).
      selectors: {
        editor: ['#m365-chat-editor-target-element', '[contenteditable="true"][role="textbox"]'],
        send: ['button[aria-label="Send"]'],
        stop: ['button[aria-label*="Stop" i]'],
        // `chatQuestion` wraps a `chatOutput` node that echoes the prompt back.
        // Both are marked as user markup so neither can be mistaken for the
        // reply — reading `chatOutput` would send the prompt back as an answer.
        userTurn: ['[data-testid="chatQuestion"]', '[data-testid="chatOutput"]'],
        assistantTurn: ['[data-testid="lastChatMessage"]', '[id^="response-id_"]'],
        answerBody: ['[data-testid="markdown-reply"]'],
        completed: ['button[aria-label*="Copy Response" i]', 'button[aria-label*="Try Again" i]'],
        turnContainer: ['[data-testid="lastChatMessage"]', '[id^="response-id_"]', '[data-testid="m365-chat-llm-web-ui-chat-message"]']
      }
    },
    {
      id: 'learnkata',
      label: 'LearnKata',
      origins: ['https://learnkata.ai/*'],
      newChat: 'https://learnkata.ai/chat',
      // No per-turn accessibility heading, so there is nothing to anchor on.
      saidHeading: null,
      selectors: {
        // A plain textarea; the generic tier already reaches it.
        editor: ['textarea[placeholder*="How can I help" i]'],
        // Nothing semantic to hold on to here: no form, no aria-label, no
        // data-testid, no type="submit". The controls are icon-only buttons
        // whose Lucide icon name is the one meaningful, non-generated token in
        // the markup, so the icon identifies the control.
        send: ['button:has(svg.lucide-send)'],
        stop: ['button:has(svg.lucide-square)'],
        // The prompt and the answer are rendered by the SAME component, so they
        // share a `_markdown_<hash>_5` CSS-modules class. Matching that alone
        // would read the outbound prompt back as the reply. The user's message
        // is the right-aligned bubble, so that shape marks it as user markup and
        // the answer is whatever markdown sits outside it.
        userTurn: ['div.ml-auto:has([class*="markdown" i])'],
        // The hash in `_markdown_zw6nt_5` changes per build, so match the
        // module name rather than the generated class.
        answerBody: ['[class*="markdown" i]'],
        completed: ['button:has(svg.lucide-copy)'],
        // Deliberately `.py-4` and not the broader `.flex.gap-3`: the latter
        // also matches the sidebar account row, which holds the signed-in
        // user's name and email and would be offered up as an answer.
        turnContainer: ['div.flex.gap-3.py-4']
      }
    },
    {
      id: 'claude',
      label: 'Claude',
      origins: ['https://claude.ai/*'],
      newChat: 'https://claude.ai/new',
      saidHeading: /^Claude said:?$/i,
      selectors: {
        // The composer is a tiptap editor. There is also a HIDDEN
        // textarea[data-testid="static-composer-input"] on the page; the
        // explicit testid first keeps insertion off it.
        editor: ['[data-testid="chat-input"]', '.ProseMirror[contenteditable="true"]'],
        send: ['[data-testid="chat-input-send"]', 'button[aria-label="Send message"]'],
        // Removed from the DOM entirely when generation ends, so no phantom.
        stop: ['[data-testid="chat-input-stop"]', 'button[aria-label="Stop response"]'],
        userTurn: ['[data-testid="user-message"]'],
        assistantTurn: ['[data-testid="assistant-message"]'],
        // `.font-claude-response` and `.font-claude-message` are gone from the
        // current build; the body is a prose/standard-markdown block. The
        // `_blocks_<hash>` class beside it is generated, so it is not used.
        answerBody: ['.standard-markdown', '.prose'],
        completed: ['button[aria-label="Retry"]', 'button[aria-label="Copy"]'],
        turnContainer: ['[data-testid="assistant-message"]']
      }
    }
  ];

  // Selector list for one field: provider hints first, then the generic tiers,
  // de-duplicated and tagged so the adapter can report which tier matched.
  function selectorTiers(provider, field) {
    const own = provider?.selectors?.[field] || [];
    const tiers = [];
    const seen = new Set();
    for (const selector of own) if (!seen.has(selector)) { seen.add(selector); tiers.push({selector, tier: 'provider'}); }
    for (const selector of (GENERIC[field] || [])) if (!seen.has(selector)) { seen.add(selector); tiers.push({selector, tier: 'generic'}); }
    return tiers;
  }
  const selectorList = (provider, field) => selectorTiers(provider, field).map(entry => entry.selector);
  // One comma-joined selector, for the cases that want every match at once.
  const selectorAll = (provider, field) => selectorList(provider, field).join(',');

  const patternToRegExp = pattern => new RegExp('^' + pattern
    .replace(/[.+?^${}()|[\]\\]/g, '\\$&')
    .replace(/\*/g, '.*') + '$');

  function providerForUrl(url) {
    if (typeof url !== 'string') return null;
    return PROVIDERS.find(provider => provider.origins.some(pattern => patternToRegExp(pattern).test(url))) || null;
  }
  const providerById = id => PROVIDERS.find(provider => provider.id === id) || null;
  // Every host the companion may act on, for the manifest and for tab queries.
  const allOrigins = () => PROVIDERS.flatMap(provider => provider.origins);

  const api = {PROVIDERS, GENERIC, selectorTiers, selectorList, selectorAll,
    providerForUrl, providerById, allOrigins,
    statusText: provider => provider?.selectors?.statusText || GENERIC.statusText,
    DEFAULT_ID: 'chatgpt'};

  // Loaded as a content script, as a service-worker importScripts, and as a
  // plain page script, so publish on whichever global exists.
  globalThis.PrivacyChatProviders = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
})();
