#!/usr/bin/env python3
"""Private chat and redaction server. No chat-service credentials or cloud client."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
import json
import os
import logging
from pathlib import Path
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from zipfile import ZIP_DEFLATED, ZipFile

from flask import Flask, jsonify, request, session, send_file, send_from_directory

CONFIG = Path(__file__).resolve().parent / 'config.json'
GLOSSARY = Path(__file__).resolve().parent / 'glossary.json'
# Values the user has judged public: a CVE id, a standard's clause number, a
# generic page title the local model mistook for a product. Saved the same
# way remembered private terms are, and the mirror image of them -- but the
# consequences are not mirrored, so this file is deliberately simpler. A
# glossary that cannot be read is set aside rather than overwritten, because
# losing it means a client name stops being hidden. A public list that cannot
# be read is simply empty, because losing it only means a value the user had
# released goes back to being hidden, and that is the safe direction.
PUBLIC = Path(__file__).resolve().parent / 'public.json'
HEALTH = Path(__file__).resolve().parent / 'provider_health.json'
CHATS_DIR = Path(__file__).resolve().parent / 'chats'


# Whether finished conversations are written to this computer. Off unless the
# person turns it on. Kept in one place so there is a single answer to "are we
# saving?" rather than a flag threaded through every call.
preferences = {'save_chats': False}


def load_config():
    """Optional local overrides, applied before the detector reads them.

    An environment variable still wins, so a launcher can override the file.
    """
    try:
        data = json.loads(CONFIG.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        print(f'Ignoring {CONFIG.name}: {error}', flush=True)
        return
    for key, name in (('local_ai', 'PI_PRIVACY_ENDPOINT'), ('local_model', 'PI_PRIVACY_MODEL'),
                      ('ai_auth_token', 'PI_PRIVACY_AUTH_TOKEN'),
                      ('instructions', 'PRIVATE_CHAT_INSTRUCTIONS'),
                      ('detector_prompt', 'PRIVATE_CHAT_DETECTOR_PROMPT')):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            os.environ.setdefault(name, value.strip())
    if data.get('allow_remote_ai') is True:
        os.environ.setdefault('PI_PRIVACY_ALLOW_REMOTE', '1')
    preferences['save_chats'] = data.get('save_chats') is True


load_config()
import privacy_engine
from privacy_engine import Blocked, detector, mark_value, prepare, restore, token_sources

# Python modules here are imported once at start, so a pull that changes this
# file only takes effect after a restart. Update Private Chat.cmd does that.
app = Flask(__name__, static_folder='static')
app.secret_key = secrets.token_bytes(32)
logging.getLogger('werkzeug').setLevel(logging.ERROR)
app.config.update(MAX_CONTENT_LENGTH=1024 * 1024, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE='Strict', SESSION_COOKIE_NAME='private_chat_session')
STARTED = time.time()
PORT = 8787
ORIGIN = f'http://127.0.0.1:{PORT}'
LAN_HOST = os.environ.get('PRIVATE_CHAT_LAN_HOST')
ALLOWED_HOSTS = {f'127.0.0.1:{PORT}'}
if LAN_HOST:
    ALLOWED_HOSTS.add(f'{LAN_HOST}:{PORT}')
lock = threading.RLock()
glossary_lock = threading.Lock()
public_lock = threading.Lock()
health_lock = threading.Lock()
chats = {}
executor = ThreadPoolExecutor(max_workers=2)


# The last problem with the glossary file, if any. Surfaced in Settings as well
# as printed, because this server normally runs under pythonw, which has no
# console: a warning printed there is a warning nobody can see.
glossary_notice = None


def note_glossary_problem(message):
    global glossary_notice
    glossary_notice = message
    print(message, flush=True)


def parse_glossary():
    """The stored entries exactly as they are, and whether the file was readable.

    Deliberately filters nothing. Every write is rebuilt from this, so an entry
    that this version cannot read — one from an older or newer layout, or with a
    kind it does not know — survives instead of being dropped. `intact` is False
    when the file exists but could not be read or parsed; nothing may then be
    written over it."""
    try:
        raw = GLOSSARY.read_text(encoding='utf-8')
    except FileNotFoundError:
        return [], True
    except OSError as error:
        note_glossary_problem(f'Could not read {GLOSSARY.name}: {error}')
        return [], False
    if not raw.strip():
        return [], True
    try:
        data = json.loads(raw)
    except ValueError as error:
        note_glossary_problem(f'{GLOSSARY.name} is not readable JSON: {error}')
        return [], False
    entries = data.get('terms') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        note_glossary_problem(f'{GLOSSARY.name} holds no list of terms.')
        return [], False
    return entries, True


def usable_term(entry):
    """One stored entry in the shape this version understands, or None."""
    if not isinstance(entry, dict):
        return None
    text_value = entry.get('text')
    kind = entry.get('kind')
    if not isinstance(text_value, str) or not text_value.strip() or len(text_value) > 200:
        return None
    if kind not in detector.KINDS:
        return None
    return {'text': text_value.strip(), 'kind': kind}


def load_glossary():
    """Persistent 'remembered terms': values the user has flagged before, hidden
    automatically in every future message. Stored loopback-only beside the app
    and gitignored — it holds real client names. Returns a clean, deduplicated
    list of {'text', 'kind'}; a missing or malformed file is simply empty.

    This reading is for use, not for rewriting: see parse_glossary."""
    terms, seen = [], set()
    for entry in parse_glossary()[0]:
        term = usable_term(entry)
        if term is None:
            continue
        key = term['text'].casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def save_glossary(entries):
    """Write to a spare file and move it into place in one step.

    Writing in place truncates the file first, so a process that stops in
    between — killed, or the machine losing power — leaves an empty or
    half-written glossary and every remembered term is gone. This way the file
    on disk is always either the previous glossary or the new one."""
    spare = GLOSSARY.with_name(GLOSSARY.name + '.writing')
    spare.write_text(json.dumps({'terms': entries}, ensure_ascii=False, indent=2) + '\n',
                     encoding='utf-8')
    os.replace(spare, GLOSSARY)


def set_unreadable_glossary_aside():
    """Keep a glossary that cannot be parsed rather than writing over it.

    The terms in it are the user's own and are often still readable by hand, so
    a file that confuses this code is moved, never overwritten."""
    kept = GLOSSARY.with_name(f'{GLOSSARY.stem}.unreadable-{int(time.time())}{GLOSSARY.suffix}')
    try:
        os.replace(GLOSSARY, kept)
    except OSError as error:
        note_glossary_problem(f'Could not set {GLOSSARY.name} aside: {error}')
        return False
    note_glossary_problem(f'{GLOSSARY.name} could not be read, so it was kept as {kept.name} '
                          f'and a new one started. Terms remembered before then are in that '
                          f'file, and need marking again to take effect.')
    return True


def editable_entries():
    """The stored entries ready to be changed and written back, or None if the
    file is unreadable and could not be set aside — in which case the caller
    must not write, because writing would destroy what is still in there."""
    entries, intact = parse_glossary()
    if intact:
        return entries
    if GLOSSARY.exists() and not set_unreadable_glossary_aside():
        return None
    return []


def remember_term(text_value, kind):
    """Add one flagged value to the glossary (case-insensitive dedup). Never
    raises: a glossary that cannot be written must not fail the mark itself."""
    if not isinstance(text_value, str) or not text_value.strip() or len(text_value) > 200:
        return
    if kind not in detector.KINDS:
        return
    # Secrets are remembered too, which means a password or token is written in
    # plain text to glossary.json. That is a deliberate, scoped trade-off: the
    # file lives beside the app on this machine only and is listed in
    # .gitignore, so it is never committed or shared, and the alternative was
    # re-marking the same credential in every new chat. Remove a term in
    # Settings to forget it. Nothing here is ever sent to a chat service: the
    # glossary is only ever used to hide these values before a message leaves.
    text_value = text_value.strip()
    with glossary_lock:
        entries = editable_entries()
        if entries is None:
            return
        for entry in entries:
            term = usable_term(entry)
            if term and term['text'].casefold() == text_value.casefold():
                return
        entries.append({'text': text_value, 'kind': kind})
        try:
            save_glossary(entries)
        except OSError as error:
            note_glossary_problem(f'Could not write {GLOSSARY.name}: {error}')


def forget_terms(texts):
    drop = {text.strip().casefold() for text in texts if isinstance(text, str) and text.strip()}
    with glossary_lock:
        entries = editable_entries()
        if entries is None:
            return load_glossary()
        # Drop only what was asked for. An entry this version cannot read stays:
        # the user did not ask to forget it, and it is still theirs.
        kept = []
        for entry in entries:
            term = usable_term(entry)
            if term and term['text'].casefold() in drop:
                continue
            kept.append(entry)
        try:
            save_glossary(kept)
        except OSError as error:
            note_glossary_problem(f'Could not write {GLOSSARY.name}: {error}')
        return load_glossary()


def load_public():
    """Values the user has released, as a list of {'text', 'kind'}.

    Never raises and never complains: anything unreadable reads as empty, which
    leaves every value hidden. Reuses usable_term, so an entry has to be in the
    shape this version understands before it can release anything.
    """
    try:
        data = json.loads(PUBLIC.read_text(encoding='utf-8'))
    except (FileNotFoundError, OSError, ValueError):
        return []
    entries = data.get('terms') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    terms, seen = [], set()
    for entry in entries:
        term = usable_term(entry)
        if term is None or term['text'].casefold() in seen:
            continue
        seen.add(term['text'].casefold())
        terms.append(term)
    return terms


def save_public(entries):
    """Write to a spare file and move it into place, as the glossary does, so a
    stop halfway through cannot leave a half-written list."""
    spare = PUBLIC.with_name(PUBLIC.name + '.writing')
    spare.write_text(json.dumps({'terms': entries}, ensure_ascii=False, indent=2) + '\n',
                     encoding='utf-8')
    os.replace(spare, PUBLIC)


def remember_public(text_value, kind, replacing=None):
    """Release one value for future messages. Never raises: a list that cannot
    be written must not fail the reveal the user just asked for.

    A released value is put back in the message and shown as released in
    Review, where one click conceals it again -- so with Review on the user
    sees every release before it leaves. With Review off it simply goes, which
    is the same bargain that setting already makes for everything else.
    """
    if not isinstance(text_value, str) or not text_value.strip() or len(text_value) > 200:
        return
    if kind not in detector.KINDS:
        return
    text_value = text_value.strip()
    with public_lock:
        entries = load_public()
        updated = entries.copy()
        if replacing is not None and replacing.strip().casefold() != text_value.casefold():
            updated = [term for term in entries
                       if term['text'].casefold() != replacing.strip().casefold()]
        if not any(term['text'].casefold() == text_value.casefold() for term in updated):
            updated.append({'text': text_value, 'kind': kind})
        if updated == entries:
            return
        try:
            save_public(updated)
        except OSError as error:
            print(f'Could not write {PUBLIC.name}: {error}', flush=True)


def forget_public(texts):
    """Stop releasing these values. They go back to being hidden whenever the
    filter finds them, which is the safe direction, so this never needs to
    refuse."""
    drop = {text.strip().casefold() for text in texts if isinstance(text, str) and text.strip()}
    with public_lock:
        kept = [term for term in load_public() if term['text'].casefold() not in drop]
        try:
            save_public(kept)
        except OSError as error:
            print(f'Could not write {PUBLIC.name}: {error}', flush=True)
        return load_public()


def loopback_request():
    return request.host == f'127.0.0.1:{PORT}' and request.remote_addr == '127.0.0.1'


@app.before_request
def local_boundary():
    if request.host not in ALLOWED_HOSTS:
        return jsonify(error=f'Open {ORIGIN} to use Privacy Chat.'), 403
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        if request.headers.get('Origin') != f'http://{request.host}' or request.headers.get('X-Private-Chat') != '1':
            return jsonify(error='This request must come from the local chat page.'), 403
        if not request.is_json:
            return jsonify(error='Expected JSON.'), 415
    if (request.path.startswith(('/api/settings', '/api/glossary', '/api/public'))
            and not loopback_request()):
        return jsonify(error=f'Open {ORIGIN} on the server to manage settings and remembered terms.'), 403
    if 'owner' not in session:
        session['owner'] = secrets.token_urlsafe(32)


@app.after_request
def security_headers(response):
    response.headers.update({
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
        'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
    return response


def packaged_extension_version():
    """The companion version in this folder, which a browser may not have loaded."""
    try:
        return json.loads((Path(__file__).resolve().parent / 'extension' / 'manifest.json')
                          .read_text(encoding='utf-8')).get('version')
    except (OSError, ValueError, AttributeError):
        return None


@app.get('/api/health')
def health():
    # The address and whether it is authenticated, never the credential itself.
    return jsonify(app='private-chat-web', started=STARTED, local_model=detector.configured_local_model(),
                   local_ai=detector.configured_local_endpoint(),
                   remote=detector.is_remote(), authenticated=bool(detector.auth_header()),
                   extension_version=packaged_extension_version())


def current_settings():
    return {'local_ai': detector.configured_local_endpoint(), 'local_model': detector.configured_local_model(),
            'allow_remote_ai': detector.remote_allowed(), 'remote': detector.is_remote(),
            'authenticated': bool(detector.auth_header()), 'config_path': str(CONFIG),
            'instructions': (os.environ.get('PRIVATE_CHAT_INSTRUCTIONS', '').strip()
                             or privacy_engine.INSTRUCTIONS.strip()),
            'default_instructions': privacy_engine.INSTRUCTIONS.strip(),
            'detector_prompt': (os.environ.get('PRIVATE_CHAT_DETECTOR_PROMPT', '').strip()
                                or detector.DETECTOR_PROMPT),
            'default_detector_prompt': detector.DETECTOR_PROMPT,
            'save_chats': preferences['save_chats']}


def requested(body):
    """Validate a settings change without applying it."""
    endpoint = str(body.get('local_ai') or '').strip().rstrip('/')
    model = str(body.get('local_model') or '').strip()
    allow_remote = bool(body.get('allow_remote_ai'))
    if not endpoint or len(endpoint) > 300:
        raise Blocked('Enter the address of the model service.')
    if not model or len(model) > 120:
        raise Blocked('Enter the model name.')
    was = os.environ.get('PI_PRIVACY_ALLOW_REMOTE', '')
    os.environ['PI_PRIVACY_ALLOW_REMOTE'] = '1' if allow_remote else ''
    try:
        endpoint = detector.approved_endpoint(endpoint)
    finally:
        os.environ['PI_PRIVACY_ALLOW_REMOTE'] = was
    token = body.get('ai_auth_token')
    if body.get('clear_token'):
        token = ''
    elif not isinstance(token, str) or not token.strip():
        token = os.environ.get('PI_PRIVACY_AUTH_TOKEN', '')  # blank means "leave it alone"
    if len(token) > 500:
        raise Blocked('That token is too long.')
    text = body.get('instructions')
    text = text.strip() if isinstance(text, str) else ''
    if len(text) > 2000:
        raise Blocked('Keep the instructions under 2,000 characters.')
    # Storing the default as empty lets a later improvement to it still apply.
    guidance = '' if text == privacy_engine.INSTRUCTIONS.strip() else text
    prompt = body.get('detector_prompt')
    prompt = prompt.strip() if isinstance(prompt, str) else ''
    if len(prompt) > 6000:
        raise Blocked('Keep the detector prompt under 6,000 characters.')
    prompt = '' if prompt == detector.DETECTOR_PROMPT.strip() else prompt
    return endpoint, model, allow_remote, token.strip(), guidance, prompt


def requested_endpoint(body):
    """Validate just the service address and token, for listing the models it
    has before one has been chosen. Same approval rule as a settings save: a
    routable host is refused unless remote access is deliberately enabled, and
    then only over TLS."""
    endpoint = str(body.get('local_ai') or '').strip().rstrip('/')
    if not endpoint or len(endpoint) > 300:
        raise Blocked('Enter the address of the model service.')
    was = os.environ.get('PI_PRIVACY_ALLOW_REMOTE', '')
    os.environ['PI_PRIVACY_ALLOW_REMOTE'] = '1' if body.get('allow_remote_ai') else ''
    try:
        endpoint = detector.approved_endpoint(endpoint)
    finally:
        os.environ['PI_PRIVACY_ALLOW_REMOTE'] = was
    token = body.get('ai_auth_token')
    if not isinstance(token, str) or not token.strip():
        token = os.environ.get('PI_PRIVACY_AUTH_TOKEN', '')  # blank means "the saved one"
    if len(token) > 500:
        raise Blocked('That token is too long.')
    return endpoint, token.strip()


def installed_models(endpoint, token=None, timeout=6):
    """The model names this service reports. Sorted and de-duplicated so the
    settings list is stable between openings; a name is dropped unless it is a
    plausible string, since it is shown in the page. A token of None means the
    saved one, matching auth_header."""
    probe = urllib.request.Request(endpoint + '/api/tags',
                                   headers={'ngrok-skip-browser-warning': 'true',
                                            **detector.auth_header(token)})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(probe, timeout=timeout) as response:
        payload = json.load(response)
    listed = payload.get('models') if isinstance(payload, dict) else None
    names = [item.get('name') for item in listed or [] if isinstance(item, dict)]
    return sorted({name for name in names if isinstance(name, str) and 0 < len(name) <= 120})


@app.post('/api/models')
def list_models():
    """What the settings dropdown offers. Deliberately takes the address from
    the body rather than the saved configuration, so the list follows the
    address being typed before anything is saved."""
    body = request.get_json(silent=True)
    try:
        endpoint, token = requested_endpoint(body if isinstance(body, dict) else {})
    except Blocked as error:
        return jsonify(error=str(error)), 422
    try:
        return jsonify(models=installed_models(endpoint, token))
    except urllib.error.HTTPError as error:
        return jsonify(error=f'The model service answered {error.code}.'), 502
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return jsonify(error='Could not reach that address.'), 502


# A short-lived cache: the page asks often, and the probe must not become a
# second source of load on the model service. Deliberately outside the chat
# lock, so a slow or dead endpoint cannot stall the rest of the app.
model_state = {'checked': 0.0, 'value': None}


def probe_model(timeout=2.5):
    model = detector.configured_local_model()
    try:
        endpoint = detector.approved_endpoint()
    except Blocked as error:
        return {'endpoint': detector.configured_local_endpoint(), 'model': model,
                'reachable': False, 'installed': None, 'reason': str(error)}
    try:
        names = installed_models(endpoint, timeout=timeout)
    except Exception:
        return {'endpoint': endpoint, 'model': model, 'reachable': False, 'installed': None,
                'reason': 'The filtering service is not responding.'}
    return {'endpoint': endpoint, 'model': model, 'reachable': True, 'installed': model in names,
            'remote': detector.is_remote(endpoint),
            'reason': None if model in names else 'That model is not installed on the service.'}


@app.get('/api/model')
def model_status():
    now = time.monotonic()
    # One probe a minute at most, however many pages or tabs are asking.
    if model_state['value'] is None or now - model_state['checked'] > 60:
        model_state.update(value=probe_model(), checked=now)
    return jsonify(model_state['value'])


@app.get('/api/settings')
def read_settings():
    return jsonify(current_settings())


@app.post('/api/settings')
def write_settings():
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    try:
        endpoint, model, allow_remote, token, guidance, prompt = requested(body)
    except Blocked as error:
        return jsonify(error=str(error)), 422
    # Absent means leave it alone, so a page from an older build cannot switch
    # saving off just by saving the model settings.
    save_chats = preferences['save_chats'] if body.get('save_chats') is None else bool(body['save_chats'])
    os.environ.update({'PI_PRIVACY_ENDPOINT': endpoint, 'PI_PRIVACY_MODEL': model,
                       'PI_PRIVACY_ALLOW_REMOTE': '1' if allow_remote else '',
                       'PI_PRIVACY_AUTH_TOKEN': token, 'PRIVATE_CHAT_INSTRUCTIONS': guidance,
                       'PRIVATE_CHAT_DETECTOR_PROMPT': prompt})
    try:
        CONFIG.write_text(json.dumps({'local_ai': endpoint, 'local_model': model,
                                      'allow_remote_ai': allow_remote, 'ai_auth_token': token,
                                      'instructions': guidance, 'detector_prompt': prompt,
                                      'save_chats': save_chats},
                                     indent=2) + '\n', encoding='utf-8')
    except OSError:
        return jsonify(error=f'Settings applied, but {CONFIG.name} could not be written.'), 500
    preferences['save_chats'] = save_chats
    model_state.update(value=None, checked=0.0)
    return jsonify(current_settings())


@app.post('/api/settings/test')
def test_settings():
    body = request.get_json(silent=True)
    try:
        endpoint, model, _allow, token, _guidance, _prompt = requested(body if isinstance(body, dict) else {})
    except Blocked as error:
        return jsonify(error=str(error)), 422
    try:
        names = installed_models(endpoint, token, timeout=10)
    except urllib.error.HTTPError as error:
        return jsonify(error=f'The model service answered {error.code}.'), 502
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return jsonify(error='Could not reach that address.'), 502
    return jsonify(ok=True, models=len(names), has_model=model in names,
                   sample=[name for name in names if isinstance(name, str)][:8])


@app.get('/static/privacyfilter-companion.zip')
def companion_download():
    extension = Path(__file__).resolve().parent / 'extension'
    archive = BytesIO()
    with ZipFile(archive, 'w', ZIP_DEFLATED) as package:
        for asset in sorted(extension.rglob('*')):
            if asset.is_file() and asset.suffix in {'.html', '.js', '.json', '.png'}:
                package.write(asset, Path('extension') / asset.relative_to(extension))
    archive.seek(0)
    return send_file(archive, mimetype='application/zip', as_attachment=True,
                     download_name='privacyfilter-companion.zip')


@app.get('/')
def index():
    return send_from_directory(app.static_folder, 'index.html')


def belongs(chat):
    """Whether this request may use this chat.

    A live chat belongs to the browser that made it. A chat restored from disk
    has owner None -- it belongs to this install -- because the cookie that
    made it cannot outlive the process: the signing key is minted fresh each
    launch. Keeping a key file purely to preserve that identity would have been
    machinery in service of nothing, since an install serves one person on one
    machine, so a restored chat is simply theirs.
    """
    return chat['owner'] is None or chat['owner'] == session['owner']


def owned(chat_id):
    chat = chats.get(chat_id)
    if not chat or not belongs(chat):
        return None
    chat['touched'] = time.monotonic()
    # touched is monotonic, for the idle sweep, and says nothing across a
    # restart. updated is the wall clock the sidebar is ordered by, and only
    # something that changes the chat earns a new one: the page polls every
    # chat that is waiting for a reply, so stamping reads too would let a
    # background chat climb over one the person had just started, on nothing
    # but its own status requests.
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        chat['updated'] = time.time()
    return chat


# One JSON file per saved chat, in chats/. A file per chat rather than one big
# file so a bad write can only cost the chat it was writing, and so a chat can
# be read or thrown away by hand. Deliberately not a database: at a hundred
# local conversations there is nothing to gain from one, and plenty to break.
SCHEMA = 1
SAFE_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


def as_record(chat):
    """The parts of a chat worth keeping. Everything about a turn in flight is
    left out: `pending` belongs to a job this process was running, and state,
    progress and error describe that job. A restored chat therefore comes back
    idle, rather than claiming a send is still going."""
    vault = chat['vault']
    # No owner is written. It is never read back, because a restored chat
    # belongs to the install rather than to the cookie that made it -- see
    # belongs(). Storing it meant a restored chat saved itself with owner null
    # and was then refused by this very loader on the next start: a chat
    # survived exactly one restart and then silently stopped loading, with its
    # file left on disk.
    return {'schema': SCHEMA, 'id': chat['id'],
            'saved_at': time.time(), 'messages': chat['messages'],
            'history': chat['history'], 'review': bool(chat['review']),
            # The vault is kept whole on purpose, and the issue counter with
            # it. References are numbered from the counter, never from how many
            # mappings are live, so that revealing a value can drop one without
            # a later turn minting a reference that already exists in this
            # chat's history and binding it to the wrong value. Saving the
            # counter is what keeps that true across a restart, once a dropped
            # mapping means the live references no longer reach the top number.
            'vault': {'values': vault.values, 'kinds': vault.kinds,
                      'namespace': vault.namespace, 'sources': vault.sources,
                      'issued': vault.issued}}


def as_timestamp(value):
    """A wall clock read back from a saved file, or 0.0.

    Ordering by this field put it in a position no stored field had held
    before: a single chats/*.json with a quoted or malformed saved_at made
    sorted() compare a string with a float, so /api/chats answered 500 and the
    sidebar showed no conversations at all. One unreadable field is allowed to
    cost its own chat its place in the order, nothing more.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    # NaN would make the ordering itself inconsistent; infinities would pin the
    # chat to one end of it for ever.
    return number if float('-inf') < number < float('inf') else 0.0


def from_record(data):
    vault = detector.Vault()
    stored = data.get('vault') or {}
    for field, into in (('values', vault.values), ('kinds', vault.kinds), ('sources', vault.sources)):
        if isinstance(stored.get(field), dict):
            into.update(stored[field])
    if isinstance(stored.get('namespace'), str) and stored['namespace']:
        vault.namespace = stored['namespace']
    # The high-water mark, set now rather than left to Vault.hide() to work out
    # later. A save written before the counter existed has none, and reading it
    # off the references on demand is too late: if a release drops the highest
    # mapping first, the number it retired is no longer visible to read, and the
    # next mark reissues it for another value. A marker in the saved history
    # then restores to the wrong text.
    present = (re.search(r'_(\d{4,})__$', ref) for ref in vault.values)
    highest = max((int(found.group(1)) for found in present if found), default=0)
    stored_issued = stored.get('issued')
    vault.issued = max(highest, stored_issued if isinstance(stored_issued, int) else 0)
    return {'id': data['id'],
            # Not the owner it was written with: see belongs(). None means this
            # computer, which is the only thing still true after a restart.
            'owner': None,
            # touched is a monotonic clock, which means nothing after a restart.
            # Restored chats start their idle life now; saved_at is the wall
            # clock used for ordering.
            'touched': time.monotonic(), 'saved_at': as_timestamp(data.get('saved_at')),
            'updated': as_timestamp(data.get('saved_at')),
            'vault': vault, 'history': data.get('history') or [],
            'messages': data.get('messages') or [], 'pending': None,
            'state': 'idle', 'progress': 'Ready', 'error': None,
            'generation': 0, 'review': bool(data.get('review')), 'saved': True}


def remember(chat):
    """Write a saved chat, or do nothing. Never raises: failing to keep a copy
    must not spoil a conversation that otherwise worked."""
    if not chat.get('saved') or not preferences['save_chats']:
        return
    # The same check the load path makes. Ids are minted by
    # secrets.token_urlsafe, so this cannot fire today; without it a chat id
    # holding '..' would put the file somewhere else entirely, and a guard on
    # reading but not on writing is only half a guard.
    if not SAFE_ID.match(str(chat.get('id') or '')):
        return
    try:
        CHATS_DIR.mkdir(exist_ok=True)
        path = CHATS_DIR / (chat['id'] + '.json')
        spare = path.with_name(path.name + '.writing')
        spare.write_text(json.dumps(as_record(chat), indent=2), encoding='utf-8')
        os.replace(spare, path)          # atomic, so a crash leaves the old copy
    except (OSError, TypeError, ValueError) as error:
        print(f'Could not save chat: {error}', flush=True)


def forget(chat_id):
    """Remove a saved chat from disk. The × in the sidebar is the only thing
    that deletes history, which is what makes the setting itself harmless."""
    if not SAFE_ID.match(str(chat_id or '')):
        return
    try:
        (CHATS_DIR / (chat_id + '.json')).unlink(missing_ok=True)
    except OSError as error:
        print(f'Could not remove saved chat: {error}', flush=True)


def restore_saved_chats():
    """Load saved chats at start up. A file that cannot be read, or that comes
    from a newer build, is left alone and skipped: better to lose sight of one
    conversation than to refuse to start or to guess at a layout we do not
    know."""
    try:
        files = sorted(CHATS_DIR.glob('*.json'))
    except OSError:
        return
    for path in files:
        if not SAFE_ID.match(path.stem):
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            print(f'Ignoring {path.name}: {error}', flush=True)
            continue
        # The id must match the filename, so nothing outside chats/ can be
        # reached and no file can claim another chat's place.
        if (not isinstance(data, dict) or data.get('schema') != SCHEMA
                or data.get('id') != path.stem):
            continue
        try:
            chats[data['id']] = from_record(data)
        except (KeyError, TypeError, ValueError) as error:
            print(f'Ignoring {path.name}: {error}', flush=True)


restore_saved_chats()


def view(chat):
    result = {key: chat.get(key) for key in
              ('id', 'state', 'progress', 'messages', 'pending', 'error', 'review', 'updated')}
    pending = result['pending']
    if chat['state'] == 'reviewing' and pending and isinstance(pending.get('original'), str):
        result['pending'] = dict(pending, spans=privacy_engine.review_spans(
            pending['original'], pending['redacted'], chat['vault'], pending.get('released') or []))
    return result


@app.get('/api/chats')
def list_chats():
    """Every chat this browser owns, newest first.

    Without this the page had no way to find the chats the server was already
    holding. It kept its own list in memory only, so a refresh started empty,
    made a brand new chat, and the earlier ones -- still alive on the server
    for eight hours -- were simply never asked for.
    """
    with lock:
        mine = [chat for chat in chats.values() if belongs(chat)]
    # Wall clock, not touched: every chat restored at start up is given the
    # same monotonic instant in filename order, so sorting on that returned
    # saved chats in chat-id order rather than newest first.
    mine.sort(key=lambda chat: as_timestamp(chat.get('updated')), reverse=True)
    return jsonify(chats=[view(chat) for chat in mine])


@app.post('/api/chats')
def new_chat():
    with lock:
        now = time.monotonic()
        for key in list(chats):
            # A saved chat is meant to still be here tomorrow, so the idle
            # sweep leaves it alone. Only unsaved ones are transient.
            if not chats[key].get('saved') and now - chats[key]['touched'] > 8 * 3600:
                del chats[key]
        if len(chats) >= 100:
            return jsonify(error='Close an existing chat first.'), 429
        chat_id = secrets.token_urlsafe(24)
        chat = {'id': chat_id, 'owner': session['owner'], 'touched': now,
                'updated': time.time(),
                'vault': detector.Vault(), 'history': [], 'messages': [], 'pending': None,
                'state': 'idle', 'progress': 'Ready', 'error': None, 'generation': 0, 'review': False,
                # Decided once, here, and kept for the life of the chat. Turning
                # the setting off later stops new chats being saved and stops
                # this one being written again; it never deletes what is already
                # on disk, because a preference should not destroy anything.
                'saved': preferences['save_chats']}
        chats[chat_id] = chat
        return jsonify(view(chat))


@app.get('/api/chats/<chat_id>')
def get_chat(chat_id):
    with lock:
        chat = owned(chat_id)
        return jsonify(view(chat)) if chat else (jsonify(error='Chat expired. Start a new chat.'), 404)


@app.delete('/api/chats/<chat_id>')
def delete_chat(chat_id):
    with lock:
        if not owned(chat_id):
            return jsonify(error='Chat not found.'), 404
        del chats[chat_id]
    forget(chat_id)
    return jsonify(ok=True)


def redact_job(chat_id, generation, original, vault, history, review=False, use_glossary=True):
    def progress(message):
        with lock:
            chat = chats.get(chat_id)
            if chat and chat['generation'] == generation:
                chat['progress'] = message
    glossary = load_glossary() if use_glossary else []
    saved_public = load_public() if use_glossary else []
    started = time.monotonic()
    try:
        released = []
        candidate, cloud_history, redacted, outbound = prepare(original, vault, history, progress,
                                                               glossary=glossary, saved_public=saved_public,
                                                               released=released)
        found = {}
        for layer in token_sources(candidate).values():
            found[layer] = found.get(layer, 0) + 1
        # How the pass went, for diagnosing a message that comes back with
        # nothing hidden. Counts and layer names only: never a value, never any
        # part of the message, so this is safe to leave on and safe to read.
        print(f'[filter] ok in {time.monotonic() - started:.1f}s  chars={len(original)} '
              f'found={sum(found.values())} by={found} released={len(released)} '
              f'hidden={len(candidate.values)}', flush=True)
        if not found.get('model'):
            print('[filter] NOTE: the local model contributed nothing to this message '
                  '(it either found nothing or everything it found was already known)', flush=True)
        with lock:
            chat = chats.get(chat_id)
            if not chat or chat['generation'] != generation:
                return
            turn_id = secrets.token_urlsafe(24)
            chat.update(vault=candidate, state='reviewing' if review else 'prepared',
                        progress='Review before sending' if review else 'Ready to send',
                        pending={'id': turn_id, 'original': original, 'redacted': redacted,
                                 'outbound': outbound, 'references': len(candidate.values),
                                 'sources': token_sources(candidate), 'released': released,
                                 # Bumped by every change to this turn. Approval
                                 # must name the revision that was on screen.
                                 'revision': 0},
                        staged_history=cloud_history)
    except Exception as error:
        # Say what was actually refused. The note carries a count and a kind,
        # never any part of the message, so an opaque block becomes something
        # the reviewer can act on.
        reason = ((str(error) + privacy_engine.rejection_note())
                  if isinstance(error, Blocked) else 'Local filtering failed.')
        # The one case that really does come back with no model redaction. The
        # reason carries a count and a kind at most, never message text.
        print(f'[filter] FELL BACK to rules only after {time.monotonic() - started:.1f}s  '
              f'chars={len(original)}  {type(error).__name__}: {reason}', flush=True)
        # Detection failing is not a reason to lose the message. Fall back to
        # the deterministic rules, which still hide emails, URLs, paths,
        # labelled secrets and anything already known, then hand it to review
        # so nothing is sent until a person has checked it.
        try:
            released = []
            candidate, cloud_history, redacted, outbound = prepare(
                original, vault, history, progress, glossary=glossary,
                saved_public=saved_public, released=released,
                local_call=lambda *_a, **_k: {'entities': []})
        except Exception:
            with lock:
                chat = chats.get(chat_id)
                if chat and chat['generation'] == generation:
                    chat.update(state='error', progress='Message was not sent', error=reason)
            return
        with lock:
            chat = chats.get(chat_id)
            if not chat or chat['generation'] != generation:
                return
            turn_id = secrets.token_urlsafe(24)
            chat.update(vault=candidate, state='reviewing', review=True,
                        progress='The local model could not check this — review it before sending',
                        pending={'id': turn_id, 'original': original, 'redacted': redacted,
                                 'outbound': outbound, 'references': len(candidate.values),
                                 'sources': token_sources(candidate), 'released': released, 'degraded': reason},
                        staged_history=cloud_history)


@app.post('/api/chats/<chat_id>/prepare')
def prepare_chat(chat_id):
    body = request.get_json(silent=True)
    original = body.get('text') if isinstance(body, dict) else None
    if not isinstance(original, str) or not original.strip() or len(original) > 12000:
        return jsonify(error='Enter between 1 and 12,000 characters.'), 400
    with lock:
        chat = owned(chat_id)
        if not chat:
            return jsonify(error='Chat expired.'), 404
        if chat['state'] not in ('idle', 'error'):
            return jsonify(error='Finish or cancel the current message first.'), 409
        review = bool(body.get('review'))
        chat['generation'] += 1
        chat.update(state='filtering', progress='Checking your message locally…', error=None, pending=None, review=review)
        executor.submit(redact_job, chat_id, chat['generation'], original, chat['vault'], chat['history'], review,
                        use_glossary=loopback_request())
        return jsonify(view(chat)), 202


@app.post('/api/chats/<chat_id>/recheck')
def recheck(chat_id):
    """Ask the local model to look at the message under review a second time.

    Additive by construction, like marking: the re-run starts from the vault as
    it stands, so every value already hidden is passed back in as known and
    masked out before the model is asked. The model therefore spends its
    attention on what is left, which is why a second pass finds more — and
    nothing it fails to find again can be revealed, because this never removes
    a value. The vault is only replaced if the new pass succeeds.
    """
    with lock:
        chat = owned(chat_id)
        if not chat:
            return jsonify(error='Chat expired.'), 404
        if chat['state'] != 'reviewing' or not chat['pending']:
            return jsonify(error='There is no message waiting to be reviewed.'), 409
        # The pending message is deliberately left in place: a failed re-check
        # must not cost the user the message they were part way through
        # reviewing.
        chat['generation'] += 1
        chat.update(state='filtering', progress='Checking the message again locally…', error=None)
        executor.submit(redact_job, chat_id, chat['generation'], chat['pending']['original'],
                        chat['vault'], chat['history'], True, use_glossary=loopback_request())
        return jsonify(view(chat)), 202


@app.post('/api/chats/<chat_id>/mark')
def mark(chat_id):
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn') or chat['state'] != 'reviewing':
            return jsonify(error='This message is no longer under review.'), 409
        try:
            candidate, cloud_history, redacted, outbound = mark_value(
                chat['pending']['redacted'], chat['history'], chat['vault'],
                body.get('text'), body.get('kind'))
        except Blocked as error:
            return jsonify(error=str(error)), 422
        # A value marked private is no longer released, and nor is any
        # released value it sits inside. Revealing "Thornbury Rail. The" and
        # then marking "Thornbury Rail" private revises that release; left in
        # place, the wide value stayed remembered as public, so the next time
        # the filter produced that exact span it sent the client name
        # automatically. Withdrawing too much is the safe direction: it only
        # means a value is hidden again until someone releases it.
        marked = body.get('text').strip() if isinstance(body.get('text'), str) else ''
        withdrawn = [value for value in (chat['pending'].get('released') or [])
                     if marked and marked.casefold() in value.casefold()]
        chat['pending'].update(redacted=redacted, outbound=outbound, references=len(candidate.values),
                               sources=token_sources(candidate),
                               revision=(chat['pending'].get('revision') or 0) + 1,
                               released=[value for value in (chat['pending'].get('released') or [])
                                         if value not in withdrawn])
        chat.update(vault=candidate, staged_history=cloud_history,
                    progress='Review before sending')
        # Remember what the user just flagged, so this value is hidden
        # automatically in every future message, in this chat and new ones.
        if loopback_request():
            remember_term(body.get('text'), body.get('kind'))
            # Private wins. Marking a value by hand is a decision to hide it,
            # so any standing release of it is withdrawn -- otherwise the next
            # pass, or a re-check of this very message, would release it again
            # and quietly undo the mark. That includes the wide release it was
            # found inside, for the reason above -- and any wide term saved in an
            # EARLIER message. Looking only at this message's releases left a
            # "Thornbury Rail. The" saved last time in place after the name was
            # marked private here, and the next message that produced that span
            # sent the client name.
            remembered = [term['text'] for term in load_public()
                          if marked and marked.casefold() in term['text'].casefold()]
            forget_public([body.get('text')] + withdrawn + remembered)
        return jsonify(view(chat))


@app.post('/api/chats/<chat_id>/narrow')
def narrow(chat_id):
    """Make only part of a released value the public one.

    The filter's spans can run wide: it hid "CVE-2023-4863. The" as one value,
    and revealing that releases and remembers the whole span. The reviewer can
    select the exact text to keep as public for future messages.

    Nothing about the outgoing message changes. Every character of the wide
    value is already going out as ordinary text, so this only moves which part
    of it is called public: the display shows the boundary the reviewer chose,
    and the remembered term is one worth remembering. That is why it is only
    offered inside a released value. Narrowing what is still HIDDEN would put
    text in clear, which is a reveal, and goes through reveal's checks instead.

    The boundary is chosen by a person looking at the words. The filter never
    narrows a span itself: an automatic trim was tried and it leaked a surname
    ("Dr. May" hid only "Dr"), the last character of a password, and a client
    acronym.
    """
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if (not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn')
                or chat['state'] != 'reviewing'):
            return jsonify(error='This message is no longer under review.'), 409
        text_value = body.get('text')
        text_value = text_value.strip() if isinstance(text_value, str) else ''
        released = list(chat['pending'].get('released') or [])
        # Public has to describe text that is actually going out in clear. A
        # release records the whole literal it put back, but part of it can be
        # masked again under its own reference, and narrowing to that part
        # would remember a value that is still hidden as public -- and release
        # it automatically next time. The page cannot select hidden text, but
        # this does not rely on the page.
        if not text_value or text_value not in chat['pending']['redacted']:
            return jsonify(error='Only text that is going out as ordinary text can be marked '
                                 'public.'), 422
        if text_value in released:
            return jsonify(view(chat))
        wide = next((value for value in released if text_value and text_value in value), None)
        if wide is None:
            return jsonify(error='Select part of a public value, shown [[like this]], to make '
                                 'only that part public.'), 422
        # Keep the saved kind for rule conflicts and for concealing it again.
        kind = next((term['kind'] for term in load_public() if term['text'] == wide), 'VALUE')
        chat['pending'].update(
            released=sorted((set(released) - {wide}) | {text_value}),
            revision=(chat['pending'].get('revision') or 0) + 1)
        if loopback_request():
            forget_public([wide])
            remember_public(text_value, kind)
        return jsonify(view(chat))


@app.post('/api/chats/<chat_id>/reveal')
def reveal(chat_id):
    """Put one value back that the local model hid but is not private.

    The inverse of marking, and the answer to the filter over-redacting: it
    hides public vulnerability ids, standards' clause numbers and generic page
    titles quoted in prose, and a reply that reads "the [[PRIVATE_SCOPE_0009]]
    vulnerability" is useless. What may be released is decided in
    privacy_engine.reveal_value, not here.
    """
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if (not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn')
                or chat['state'] != 'reviewing'):
            return jsonify(error='This message is no longer under review.'), 409
        ref = body.get('ref')
        # Read the kind off the vault before revealing, because revealing takes
        # the mapping out: remembering it under the wrong label would hide it
        # back under the wrong one later.
        kind = (chat['vault'].kinds.get(privacy_engine.native_ref(ref.strip()), 'VALUE')
                if isinstance(ref, str) else 'VALUE')
        # The text of the highlight that was clicked, when the browser can say
        # which words were on screen: see reveal_value.
        expect = body.get('expect')
        try:
            candidate, cloud_history, redacted, outbound, value = privacy_engine.reveal_value(
                chat['pending']['redacted'], chat['history'], chat['vault'], ref,
                expect=expect if isinstance(expect, str) else None)
        except Blocked as error:
            return jsonify(error=str(error)), 422
        chat['pending'].update(
            redacted=redacted, outbound=outbound, references=len(candidate.values),
            sources=token_sources(candidate),
            revision=(chat['pending'].get('revision') or 0) + 1,
            released=sorted(set(chat['pending'].get('released') or []) | {value}))
        chat.update(vault=candidate, staged_history=cloud_history,
                    progress='Review before sending')
        # Remember it, so the same value is released in future messages too --
        # shown as released every time, never silently: see remember_public.
        if loopback_request():
            remember_public(value, kind)
        return jsonify(view(chat))


@app.post('/api/chats/<chat_id>/conceal')
def conceal(chat_id):
    """Hide a released value again, and stop releasing it in future messages.

    Private wins: this is always allowed, and it takes the value off the public
    list as well as hiding it in the message under review.
    """
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if (not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn')
                or chat['state'] != 'reviewing'):
            return jsonify(error='This message is no longer under review.'), 409
        text_value = body.get('text')
        if not isinstance(text_value, str) or not text_value.strip():
            return jsonify(error='Nothing to conceal.'), 422
        # Only something this turn actually released. Accepting arbitrary text
        # here made conceal a second way to mark a value private, with none of
        # mark's own checks, and let it forget a term it had never released.
        released = chat['pending'].get('released') or []
        if text_value not in released:
            text_value = text_value.strip()
        if text_value not in released:
            return jsonify(error='That value was not released in this message.'), 422
        # The kind it was released under, so hiding it again gives it the label
        # it had before. Exact text: a term saved under one kind must not
        # relabel a different value that merely folds to the same letters.
        kind = next((term['kind'] for term in load_public()
                     if term['text'] == text_value.strip()), 'VALUE')
        try:
            candidate, cloud_history, redacted, outbound = mark_value(
                chat['pending']['redacted'], chat['history'], chat['vault'], text_value, kind)
        except Blocked as error:
            return jsonify(error=str(error)), 422
        # Forget only once it is actually hidden again. Forgetting first left
        # the value released in the message while the list said otherwise.
        if loopback_request():
            forget_public([text_value])
        chat['pending'].update(
            redacted=redacted, outbound=outbound, references=len(candidate.values),
            sources=token_sources(candidate),
            revision=(chat['pending'].get('revision') or 0) + 1,
            released=[value for value in (chat['pending'].get('released') or [])
                      if value != text_value])
        chat.update(vault=candidate, staged_history=cloud_history,
                    progress='Review before sending')
        return jsonify(view(chat))


@app.post('/api/chats/<chat_id>/resize')
def resize_value(chat_id):
    """Move a displayed mark's left or right boundary by one character."""
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        pending = chat['pending'] if chat else None
        if not pending or pending['id'] != body.get('turn') or chat['state'] != 'reviewing':
            return jsonify(error='This message is no longer under review.'), 409
        revision = pending.get('revision') or 0
        if type(body.get('revision')) is not int or body['revision'] != revision:
            return jsonify(error='This message changed while you were reviewing it.'), 409
        offset, edge, step = body.get('start'), body.get('edge'), body.get('step')
        if type(offset) is not int or edge not in ('left', 'right') or type(step) is not int or step not in (-1, 1):
            return jsonify(error='Choose a bracket and move it one character.'), 422
        original = pending['original']
        released = pending.get('released') or []
        spans = privacy_engine.review_spans(original, pending['redacted'], chat['vault'], released) or []
        index = next((i for i, span in enumerate(spans) if span['start'] == offset), None)
        if index is None:
            return jsonify(error='That value is no longer marked in this message.'), 422
        span = spans[index]
        start = span['start'] + (step if edge == 'left' else 0)
        end = span['end'] + (step if edge == 'right' else 0)
        minimum = spans[index - 1]['end'] if index else 0
        maximum = spans[index + 1]['start'] if index + 1 < len(spans) else len(original)
        before, after = original[span['start']:span['end']], original[start:end]
        if not (minimum <= start < end <= maximum and after.strip()
                and len(after) <= max(200, len(before))):
            return jsonify(error='The bracket has reached the limit of this value.'), 422
        if 'ref' in span:
            try:
                candidate, history, redacted, outbound = privacy_engine.resize_private_span(
                    original, spans, index, start, end, chat['history'], chat['vault'])
            except Blocked as error:
                return jsonify(error=str(error)), 422
            pending.update(redacted=redacted, outbound=outbound, references=len(candidate.values),
                           sources=token_sources(candidate))
            chat.update(vault=candidate, staged_history=history)
        else:
            pending['released'] = sorted((set(released) - {before}) | {after})
            if loopback_request():
                kind = next((term['kind'] for term in load_public()
                             if term['text'] == before.strip()), 'VALUE')
                remember_public(after, kind, replacing=before)
        pending['revision'] = revision + 1
        return jsonify(view(chat))


@app.get('/api/public')
def public_list():
    return jsonify(terms=load_public())


@app.post('/api/public/remove')
def public_remove():
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    texts = body.get('texts')
    if not isinstance(texts, list):
        return jsonify(error='Nothing to remove.'), 422
    return jsonify(terms=forget_public(texts))


# What was true about each chat service the last time a message actually went
# through it, and how the most recent attempt ended. This is observation, not
# configuration: it exists so the app can say "something about this service has
# changed since we last saw it work" at startup. It never blocks a send, and it
# is advisory only — a structural change often still works, and the only proof
# either way is a real message.
def load_health():
    try:
        data = json.loads(HEALTH.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        print(f'Ignoring {HEALTH.name}: {error}', flush=True)
        return {}


def save_health(data):
    HEALTH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + os.linesep, encoding='utf-8')


# The part of a probe that is worth comparing between runs. The composer tier
# matters because a drop from the service's own selector to a generic fallback
# means its markup moved; selectors this browser cannot parse matter because
# they silently match nothing.
def fingerprint(capabilities):
    if not isinstance(capabilities, dict):
        return None
    return {'editor_tier': capabilities.get('editorTier'),
            'signed_in': bool(capabilities.get('signedIn')),
            'unsupported': sorted(capabilities.get('unsupportedSelectors') or []),
            # The companion's own version, so a recorded failure can be told
            # apart from one the build now installed would still produce.
            # Without it, a fault that has since been fixed keeps being
            # reported as the current state of the service.
            'version': capabilities.get('version')}


# Whether the probe sees the PAGE as structurally different from the last build
# proven to work. This is deliberately not about history: a message that failed
# earlier says nothing about what the page looks like now, and conflating the
# two is what made a service that probes as healthy read as broken.
def looks_different(entry):
    seen = entry.get('last_seen') or {}
    good = entry.get('known_good') or {}
    if seen.get('unsupported'):
        return True
    if not good:
        return False
    if good.get('editor_tier') == 'provider' and seen.get('editor_tier') == 'generic':
        return True
    return seen.get('editor_tier') is None and bool(seen.get('signed_in'))


def advise(entry):
    """Plain advisories for one service. Empty when nothing looks different."""
    notes = []
    seen = entry.get('last_seen')
    good = entry.get('known_good')
    if seen and seen.get('unsupported'):
        notes.append('This browser cannot use %d of the rules for this service, so they match nothing.'
                     % len(seen['unsupported']))
    if seen and good:
        if good.get('editor_tier') == 'provider' and seen.get('editor_tier') == 'generic':
            notes.append('Its message box is now found only by a fallback rule, so the page has changed '
                         'since this service last worked. Sending may still work.')
        elif seen.get('editor_tier') is None and seen.get('signed_in'):
            notes.append('Its message box could not be recognised at all, so a send would probably fail.')
    # Deliberately nothing here about a message that failed before. The
    # banner answers one question -- has this service's page changed in a way
    # that may stop it working, or need a code change? -- and a past failure
    # cannot answer it: the cause may already be fixed, and there is no
    # evidence either way until the next real message. Replaying it meant a
    # single failure shouted on every page load with nothing to act on, long
    # after the fault was gone. A send that fails now still reports itself at
    # the time, in the conversation; this banner stays quiet.
    return notes


@app.get('/api/provider-health')
def provider_health_get():
    with health_lock:
        data = load_health()
    return jsonify(providers={pid: {**entry, 'advisories': advise(entry),
                                    'changed': looks_different(entry)}
                              for pid, entry in data.items()})


@app.post('/api/provider-health')
def provider_health_post():
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    provider = body.get('provider')
    event = body.get('event')
    if not isinstance(provider, str) or not re.fullmatch(r'[a-z0-9-]{1,32}', provider):
        return jsonify(error='Unknown chat service.'), 400
    if event not in ('observed', 'worked', 'failed'):
        return jsonify(error='Unknown health event.'), 400
    stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with health_lock:
        data = load_health()
        entry = data.get(provider) if isinstance(data.get(provider), dict) else {}
        entry['seq'] = int(entry.get('seq') or 0) + 1
        if event == 'observed':
            seen = fingerprint(body.get('capabilities'))
            if seen:
                entry['last_seen'] = {**seen, 'at': stamp}
        elif event == 'worked':
            entry['last_success'] = {'at': stamp, 'seq': entry['seq']}
            # A real round trip is the only thing that earns "known good", so
            # promote whatever the probe saw at that moment to the baseline.
            seen = fingerprint(body.get('capabilities')) or entry.get('last_seen')
            if seen:
                entry['known_good'] = {k: v for k, v in seen.items() if k != 'at'}
        else:
            reason = body.get('reason')
            seen = fingerprint(body.get('capabilities')) or entry.get('last_seen') or {}
            entry['last_failure'] = {'at': stamp, 'seq': entry['seq'],
                                     'reason': (reason[:200] if isinstance(reason, str) else None),
                                     'version': seen.get('version')}
        data[provider] = entry
        try:
            save_health(data)
        except OSError as error:
            print(f'Could not write {HEALTH.name}: {error}', flush=True)
    return jsonify(ok=True, advisories=advise(entry), changed=looks_different(entry))


@app.get('/api/glossary')
def glossary_list():
    # The notice travels with the terms so a glossary problem is visible in
    # Settings. It names the file and what happened, never a remembered value.
    return jsonify(terms=load_glossary(), notice=glossary_notice)


@app.post('/api/glossary/remove')
def glossary_remove():
    body = request.get_json(silent=True)
    texts = body.get('texts') if isinstance(body, dict) else None
    if not isinstance(texts, list):
        return jsonify(error='Provide the terms to remove.'), 400
    return jsonify(terms=forget_terms(texts))


@app.post('/api/chats/<chat_id>/approve')
def approve(chat_id):
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn') or chat['state'] != 'reviewing':
            return jsonify(error='This message is no longer under review.'), 409
        # The turn id alone is not enough. Revealing or marking rewrites the
        # payload under the same id, so an approval given for the earlier text
        # would send text the reviewer never saw -- reproduced with two tabs,
        # and possible in one while a click is still in flight.
        seen = body.get('revision')
        current = chat['pending'].get('revision') or 0
        if not isinstance(seen, int) or seen != current:
            return jsonify(error='This message changed while you were reviewing it. '
                                 'Check it again before sending.'), 409
        chat.update(state='prepared', progress='Ready to send')
        return jsonify(view(chat))


@app.post('/api/chats/<chat_id>/sending')
def sending(chat_id):
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn') or chat['state'] != 'prepared':
            return jsonify(error='This message is no longer ready to send.'), 409
        chat.update(state='sending', progress='Waiting for a reply…')
        return jsonify(ok=True)


@app.post('/api/chats/<chat_id>/reply')
def reply(chat_id):
    with lock:
        chat = owned(chat_id)
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if not chat or not chat['pending'] or chat['pending']['id'] != body.get('turn') or chat['state'] not in ('prepared', 'sending'):
            return jsonify(error='This reply belongs to an expired message.'), 409
        raw = body.get('text')
        try:
            if not isinstance(raw, str) or not raw.strip():
                raise Blocked('The chat service returned an empty reply.')
            display = restore(raw, chat['vault'])
        except Blocked as error:
            return jsonify(error=str(error)), 422
        pending = chat['pending']
        chat['messages'].extend([
            {'role': 'user', 'text': pending['original'], 'redacted': pending['redacted'],
             'outbound': pending['outbound'], 'sources': pending.get('sources', {})},
            {'role': 'assistant', 'text': display}])
        chat['history'] = chat.pop('staged_history') + [{'role': 'assistant', 'content': raw}]
        chat.update(state='idle', progress='Done — private details restored in the reply', pending=None, error=None)
        remember(chat)
        return jsonify(view(chat))


@app.post('/api/chats/<chat_id>/cancel')
def cancel(chat_id):
    with lock:
        chat = owned(chat_id)
        if not chat:
            return jsonify(error='Chat expired.'), 404
        chat['generation'] += 1
        chat.update(state='idle', progress='Ready', pending=None, error=None)
        chat.pop('staged_history', None)
        return jsonify(view(chat))


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error='Request is too large.'), 413


if __name__ == '__main__':
    # Fail here rather than on the first message if the endpoint is unusable.
    endpoint = detector.approved_endpoint()
    remote = detector.is_remote(endpoint)
    print(f'Privacy Chat: {ORIGIN}', flush=True)
    print(f'{"Remote" if remote else "Local"} AI: {endpoint} ({detector.configured_local_model()})', flush=True)
    if remote:
        print('Unredacted text is sent to this host over the internet.', flush=True)
        if not detector.auth_header():
            print('WARNING: no ai_auth_token set; anyone who finds that URL can use the model.', flush=True)
    app.run(host='127.0.0.1', port=PORT, debug=False, threaded=True)
