# Private Chat for Chrome

A local chat website that removes detected private details using your LAN AI,
sends the filtered conversation through your normal signed-in ChatGPT browser
session, and restores the details in the reply displayed on the local page.
No Codex, Claude, OpenAI API key, cookie export, or command-execution feature.

## Windows setup

1. Copy/extract this whole folder onto your Windows machine.
2. Install Python 3.10 or later with the Python launcher enabled if needed.
3. Double-click **Start Private Chat.cmd**. On the first run it creates a local
   Python environment and installs Flask/Waitress. It then starts a background
   local server and opens Chrome at **http://127.0.0.1:8787/**.
4. In Chrome open `chrome://extensions`, enable **Developer mode**, choose
   **Load unpacked**, and select this folder's **extension** directory.
5. Sign in at **https://chatgpt.com/** in that same Chrome profile.
6. Reload the local webpage. Its status should say **Chrome Extension Connected**.
7. Paste your text and send. Turn on **Side by side** for the testing comparison.

Keep the folder in place after loading the extension. The background server runs
until Windows signs out/restarts (or its Python process is stopped). Starting the
launcher again opens the existing service. Reloading the webpage reopens the
chats the server still holds, rather than starting an empty one. Chrome is the
intended browser.
Use `http://127.0.0.1:8787/` for the default loopback setup.

## Local AI

The included `vendor/privacy.py` comes from your Private Pi bridge. It defaults to
**http://127.0.0.1:11434**, model **gemma4:latest** — an Ollama on this same PC. To
use a shared model on another machine, set its address in **Settings** or `config.json`;
that PC must be on the same LAN or a trusted VPN that can reach it. Original text
reaches that model via HTTP; it is not on-device inference in the Chrome tab.

Change it in **Settings** in the sidebar (address, model, remote access, token,
and light/dark appearance). **Model** lists what the address above it actually
has installed, re-reading that list whenever the address, network rule or token
changes; the model in use stays selectable even when the service no longer lists
it, marked *not installed*, so saving never switches model behind your back. If
the address cannot be reached, the saved model is kept rather than cleared.
Saving applies immediately to new messages and writes
`config.json` beside the app, which can also be edited directly:

```json
{"local_ai": "http://127.0.0.1:11434", "local_model": "gemma4:latest"}
```

`PI_PRIVACY_ENDPOINT`, `PI_PRIVACY_MODEL`, `PI_PRIVACY_ALLOW_REMOTE` and
`PI_PRIVACY_AUTH_TOKEN` override the file. `http://` is accepted only for a loopback
or private address (127.x, 10.x, 172.16-31.x, 192.168.x, localhost). Restart the app
after editing. For local development, `PRIVATE_CHAT_BRIDGE` can point to a directory
containing an updated `privacy.py`.

### Sharing the app with someone off your network

Each person runs their own copy of the server and extension; the filtering is local
to whoever is typing. The simplest share is the folder plus their own Ollama at
`http://127.0.0.1:11434`.

To have several people filter through one machine's model instead, expose that model
over https (an ngrok tunnel, for example) and set:

```json
{"local_ai": "https://your-tunnel.ngrok.app", "allow_remote_ai": true, "ai_auth_token": "a-long-random-string"}
```

Remote hosts must be `https`, and the token is sent as `Authorization: Bearer …`
(`user:pass` becomes Basic auth instead). Put that auth in front of the tunnel too,
or anyone who finds the URL can run your GPU. With this on, the sidebar says
**Remote AI** and the Setup dialog says so plainly, because unredacted text now
reaches that host over the internet before it is filtered. What ChatGPT receives is
unchanged: the filtered payload only.

## Installing on another machine

```
git clone https://github.com/freelanceontime/PrivacyFilter.git
```

Then double-click **Start Private Chat.cmd** in the clone. Copying the folder by
hand works too (`.venv` and `node_modules` are rebuilt or ignored). The launcher:

- finds Python 3.10 or later, and offers to install it with winget if there is none
- creates `.venv` in the folder, rebuilding it if the one copied over belongs to
  another machine
- installs Flask and waitress, which needs internet access once
- prints the path to load as the Chrome companion, then starts the app

Run `Start Private Chat.cmd /check` to do the setup and stop, without launching.

### LAN access for this deployment

The companion always supports `http://127.0.0.1:8787/`. To reach the app from
another machine, open the companion popup, choose **Set LAN IP**, and enter the
IP or address of the locally running AI — the private IPv4 address of the PC
this server and its model are on, which `ipconfig` shows. Approve Chrome's
access request. On the server, use that same address for `PRIVATE_CHAT_LAN_HOST`
and the LAN listener. The default launcher listens on loopback:

```sh
PRIVATE_CHAT_LAN_HOST=<ai-host-ip> .venv/bin/python -m waitress \
  --listen=127.0.0.1:8787 --listen=<ai-host-ip>:8787 server:app
```

On a LAN client, load the checkout's `extension` folder in Chrome, or
download the companion ZIP from **Setup** on the LAN page. Use this HTTP
setup on a trusted network. Manage settings and remembered terms from the
server's loopback page.

### Staying up to date

A clone updates itself: the launcher runs `git pull --ff-only` before starting,
so every machine picks up changes the next time it opens. **Update Private
Chat.cmd** does the same on demand, with the prerequisite check after it.

Chrome does not reload extensions on its own, so after an update the page says
which companion version is loaded and which one is waiting. Reload it at
`chrome://extensions` when it does.

`config.json` is not in the repository: it can hold an access token, and each
machine has its own. Copy `config.example.json` to `config.json` to change the
model address, or use Settings in the app.

Each machine still needs two things of its own: the Chrome extension loaded from
that folder's `extension` directory at `chrome://extensions` with Developer mode
on, and a reachable filtering model in `config.json` (the LAN address works for
any machine on the same network; check it from Settings inside the app).

## Review before sending

Turn on **Review before sending** to hold each filtered message on this page instead
of dispatching it. The redacted text is shown with every hidden value as a token;
select anything the local model missed, choose what kind of value it is, and mark it.
Marking only ever hides more, and the rebuilt payload goes through the same
leak check as a fresh message. Nothing reaches ChatGPT until you choose Send.

The cycle button beside the hidden-value count asks the local model to look at
the same message again, which often finds more: everything already hidden is
masked out before the model is asked, so the second pass reads a shorter message
and spends its attention on what is left. It is additive like marking — the
re-run starts from what is already hidden, so a value can never be revealed by
it, including one you marked yourself — and it says how many more it found.

## What happens to each message

- The local server detects private details using the bridge's regex and local AI.
- A per-chat map replaces findings with stable opaque references. It is held in
  memory, and written to disk only for chats saved under **Keep my chats on this
  computer** (see below).
  The webpage's wire markers use `[[PRIVATE_KIND_id_number]]` so Markdown does
  not consume leading/trailing underscores.
- The companion reuses one empty ChatGPT tab, submits the filtered conversation
  in the background, and returns the completed response to Private Chat. Later
  turns reset that same companion tab to a fresh composer. It uses visible page
  controls, not internal API endpoints. The browser handles authentication.
- Once a complete reply is detected, the local server restores references and
  shows the reply. It buffers replies to avoid showing half-restored tokens.
- In **Side by side**, the left pane is your exact original and the right pane is
  the filtered current message. Expand the full payload to inspect the exact text
  submitted, including instructions and history. Earlier messages are inspectable.
  Each hidden value is tinted by kind, and **underlined when the local AI caught
  it** rather than a deterministic rule, so one look shows what the rules missed
  and the model found — which is how you spot a miss worth turning into a rule.
  Hovering either pane names the kind and the layer that caught it. The layer is
  shown for information only; it has no bearing on what is concealed.
- The Side by side panel starts at a readable column. Drag its right edge to
  widen it, or focus the edge and use the arrow keys (Shift for larger steps,
  Home and End for the narrowest and widest that fit). Double-click the edge to
  return to the default. The width is remembered in this browser, and is capped
  at what fits the window, so a narrow window never loses a wider choice.

Conversations are text-only. Replies are displayed as plain text to avoid executing
model-produced HTML or fetching remote images. No attachment parsing, tools,
terminal operations, or clipboard reading is included. **Copy filtered message**
writes only the filtered payload. The copy controls on a reply, and on a document
inside one, write the restored text, which contains the real private values -- that
is their purpose. **Copy details** writes the extraction diagnostics.

## Keeping chats on this computer

Off by default. **Settings -> Keep my chats on this computer** saves finished
conversations so a refresh or a restart brings them back, and records the choice
as `save_chats` in `config.json`.

- A chat takes the setting as it stands when the chat is created, and keeps it for
  the rest of its life. Turning the setting off stops new chats being saved and
  stops saved ones being written again; it never deletes anything already on disk.
- Each saved chat is one unencrypted JSON file, `chats/<id>.json`, beside the app.
  It holds the original messages, the filtered history sent to the service, and the
  whole token-to-value map, because restoring a later reply needs it. Treat the
  directory as being as sensitive as the conversations themselves. It is in
  `.gitignore`, along with `config.json`, `glossary.json` and
  `provider_health.json`; do not commit any of them.
- A chat is written when a turn finishes. A turn still in flight is never saved, so
  a restored chat comes back idle rather than claiming a send is still running.
- The sidebar x deletes the chat and its saved file. That is the only thing that
  removes saved history.
- A file that cannot be read, or that was written by a newer build, is left alone
  and skipped at start up rather than stopping the app.

With saving off, nothing about a conversation is written to disk and
`GET /api/chats` still lets a refresh reopen whatever the running server holds.

## Boundaries and current limitations

Keys and tokens are caught by rule, not left to the local model. Issuer formats
(`sk_live_`, `AKIA...`, `ghp_`, Slack, SendGrid, Twilio and others), JWTs, PEM
private-key blocks, any dense high-entropy run of 20 characters or more, and
RFC1918 addresses with their port are concealed deterministically, because a
small local model reads a key as noise and skips it. Run
`python tests/secret_rules_test.py` to check that layer on its own.

A password is different: it varies from one person to the next and has no shape
to match, so an ordinary-looking one (`Summer2026`) cannot be found by rule. What
the rules catch is a password named by the label beside it ("the password X", "a
database password of X", "client secret of X") with a value dense enough not to
be the next word of the sentence. Anything else is left to the local model and to
**Review before sending**, which is the backstop for exactly this case; a value
marked there is remembered on this computer, so a password that recurs across
reports is caught by name on later messages.

Those remembered terms live in `glossary.json` beside the app, and every change
to them is a read, a change and a write of the whole file. So the read must not
discard anything: an entry written by another version, or carrying a kind this
one does not know, is kept exactly as it was found rather than dropped, because
a dropped entry would be deleted by that write. A file that cannot be parsed at
all is moved to `glossary.unreadable-<time>.json` and never written over, and
the problem is reported in Settings — the server usually runs under `pythonw`,
which has no console for a printed warning. Saves go to a spare file that is
then moved into place, so a save interrupted part way through leaves the
previous glossary rather than an empty one. `tests/glossary_durability_test.py`
covers these.

Detection is best-effort; neither the local model nor regex guarantees catching
all private facts. A long hex digest or a UUID is concealed along with real keys,
which costs a detail that returns on restoration. Public IP addresses are not
treated as internal, and a username is not a credential shape. A known-value check blocks residual detected values, and local
filter failures stop sending. No unfiltered fallback is used. Unknown or damaged
reply references stop restoration rather than guessing.

This is a local prototype, not a public multi-user hosting service. The server
binds to loopback by default, enforces the page's origin/host, sends no-store
headers, and holds text and maps in memory unless a chat is saved. A live chat is
owned by the browser session that made it; a chat reloaded from disk belongs to the
install instead, so any browser on the machine can open it. Deleting a conversation
with the sidebar's x clears its server map and its saved file. An unsaved chat is
otherwise discarded at process exit, or by an eight-hour idle cleanup on the next
new conversation; a saved chat is exempt from both and stays until you delete it.
Python memory deletion is not secure erasure.
ChatGPT can retain the redacted conversations according to the account's settings.
Each turn creates a fresh ChatGPT conversation in the same reusable companion tab
and resends filtered history.
The extension stores only redacted jobs temporarily in Chrome session storage and
removes them on completion/cancel/timeout. Its permissions are storage, alarms
and scripting, with host access to the chat services it supports (chatgpt.com,
chat.openai.com, gemini.google.com, copilot.microsoft.com, copilot.com, claude.ai,
learnkata.ai) plus a local-page content script. `http://*/*` is requested only as
an optional permission, for a LAN deployment. No cookies permission.

ChatGPT's page layout can change. If sign-in, a usage limit, changed controls, or a
slow response prevents automation, the page offers filtered copy/paste and local
reply restoration. Inspect the ChatGPT tab in that case. Do not type original
private details into the companion's ChatGPT tab. Cancellation cannot undo text
already submitted to ChatGPT. Keep a companion tab visible if Chrome throttles it.

## Development and verification

Linux: install `requirements.txt` into a virtual environment, then run `./run.sh`.
Both launchers use Waitress bound to loopback.

```sh
python3 -m unittest discover -s tests -p "*_test.py" -v
```

The `-p` matters: the test files are named `*_test.py`, which the default
discovery pattern (`test*.py`) does not match, so leaving it off runs nothing and
still exits successfully.

There is no browser test suite in this checkout. Nothing here establishes
compatibility with the live, signed-in chat websites, and no fixture could: the
services change their markup without notice, and a page replica only ever proves
the replica still works. That check has to be a real message sent from the user's
own Chrome profile, preferably on the target Windows machine.
