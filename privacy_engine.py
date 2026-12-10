"""Reuse Private Pi's local detector; never import its command or cloud runner."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

BRIDGE = Path(os.environ.get('PRIVATE_CHAT_BRIDGE', str(Path(__file__).resolve().parent / 'vendor')))
spec = importlib.util.spec_from_file_location('private_chat_detector', BRIDGE / 'privacy.py')
detector = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = detector
spec.loader.exec_module(detector)
Blocked = detector.Blocked
# The local model is asked for exact substrings and usually obliges, but a small
# model will sometimes hand back a span it has quietly tidied: a run of spaces
# collapsed, a curly quote straightened, a non-breaking space turned into an
# ordinary one. The detector checks a span by literal search, so a tidied span
# counts as hallucinated — and ONE of those makes the whole extraction invalid,
# twice, after which the message falls back to rules-only cover. That hides
# LESS than keeping the model's other spans would, so a span that is only
# reformatted is repaired here to the exact text of the message it refers to.
#
# The repair can only ever substitute a literal substring of the user's own
# message: the span is located by searching the message itself, and the text
# found there is what gets used. So it cannot invent a value, and it cannot
# bind a reference to anything the message does not contain. A span that is
# genuinely absent is still rejected.
PUNCTUATION_BASE = {}
for _variants, _plain in (('‘’´`', "'"), ('“”', '"'),
                          ('‐‑‒–—', '-'),
                          ('   ', ' ')):
    PUNCTUATION_BASE.update({ord(_c): _plain for _c in _variants})
PUNCTUATION_BASE.update({ord(_c): None for _c in '​‌‍⁠﻿'})
# Each plain character also matches any variant of itself, so the repair works
# whichever direction the model normalised in.
PUNCTUATION_CLASS = {"'": "['‘’´`]", '"': '["“”]',
                     '-': '[-‐‑‒–—]'}


def reformatted_pattern(text):
    """A pattern matching `text` allowing for whitespace and punctuation the
    model may have normalised. Never looser than that: every other character
    must still match exactly."""
    run = r'\s+'
    pieces = []
    for character in text:
        if character.isspace():
            # One run per stretch of whitespace, so a line break in the source
            # matches a single space in the model's copy and vice versa.
            if not (pieces and pieces[-1] == run):
                pieces.append(run)
        else:
            pieces.append(PUNCTUATION_CLASS.get(character, re.escape(character)))
    return ''.join(pieces)


def locate_reformatted(text, source):
    """The exact substring of `source` that a reformatted `text` refers to, or
    None when `text` is not in `source` at all."""
    if not isinstance(text, str) or not text.strip() or not isinstance(source, str):
        return None
    candidate = text.translate(PUNCTUATION_BASE).strip()
    for attempt in (candidate, candidate.strip(' 	.,;:!?')):
        if not attempt:
            continue
        try:
            match = re.search(reformatted_pattern(attempt), source, re.IGNORECASE)
        except re.error:
            return None
        if match and match.group(0).strip():
            return match.group(0)
    return None


# Values the deterministic rules already caught are replaced by synthetic
# markers before the local model is asked anything, so the model cannot
# paraphrase a name embedded in a path. The markers look exactly like what the
# model is hunting for — long opaque identifiers — so a small model regularly
# hands them straight back as findings. The detector skips a marker it can
# match exactly, but a model that copies one imperfectly defeats that: observed
# repeatedly from qwen3.5:9b as `OPAUQUELOCALREFERENCE...`, with OPAQUE
# misspelled. Such a span is then judged against the real message, is of course
# absent, and counts as a hallucination — and a message rich in rule hits
# produces dozens, which fails the extraction twice over and drops the whole
# message to rules-only cover.
#
# So the model's own echoes are removed before anything judges them. This costs
# no protection at all: a marker stands for a value the rules have ALREADY
# hidden, so a finding that points at one tells us nothing new.
MARKER_WORD = re.compile(r'LOCALREFERENCE', re.I)
MARKER_IN_PROMPT = re.compile(r'OPAQUELOCALREFERENCE([0-9a-f]{6,})X\d+END', re.I)


def marker_echo(text, namespaces):
    """Whether `text` is the model handing back one of our own markers, however
    badly copied. Two independent nets: the distinctive constant inside every
    marker, and the random namespace minted for this call, which cannot occur
    in a real message by chance."""
    if not isinstance(text, str) or not text:
        return False
    if MARKER_WORD.search(text):
        return True
    lowered = text.lower()
    return any(namespace in lowered for namespace in namespaces)


def without_marker_echoes(response, messages):
    if not (isinstance(response, dict) and isinstance(response.get('entities'), list)):
        return response
    prompt = ' '.join(message.get('content', '') for message in messages
                      if isinstance(message, dict))
    namespaces = {found.lower() for found in MARKER_IN_PROMPT.findall(prompt)}
    kept = [entity for entity in response['entities']
            if not marker_echo(entity.get('text') if isinstance(entity, dict) else None,
                               namespaces)]
    if len(kept) != len(response['entities']):
        marker_echoes.append(len(response['entities']) - len(kept))
        return dict(response, entities=kept)
    return response


# How many of the model's findings were its own markers echoed back, per
# extraction. A count only; the markers carry no part of the message.
marker_echoes = []
_ollama_json = detector.ollama_json


def call_local_model(messages, schema, model=None, endpoint=None):
    return without_marker_echoes(
        _ollama_json(messages, schema, model=model, endpoint=endpoint), messages)


# Why spans were turned away on the most recent extraction, for the message the
# app shows when detection fails. Shapes only: a status, a kind and a length.
# Never a value, so a failure can be explained without recording what was in
# the message.
rejections = []
_entity_status = detector.entity_status


def judge_entity(entity, source_text):
    status = _entity_status(entity, source_text)
    if status == 'hallucinated' and isinstance(entity, dict):
        exact = locate_reformatted(entity.get('text'), source_text)
        if exact is not None:
            entity['text'] = exact
            return _entity_status(entity, source_text)
    if status not in ('valid', 'oversized'):
        text = entity.get('text') if isinstance(entity, dict) else None
        rejections.append({'status': status,
                           'kind': (entity.get('kind') if isinstance(entity, dict) else None),
                           'length': len(text) if isinstance(text, str) else None})
    return status


detector.entity_status = judge_entity


def rejection_note():
    """One plain sentence about why the local model's extraction was refused,
    carrying no part of the message."""
    if not rejections:
        return ''
    missing = sum(1 for item in rejections if item['status'] == 'hallucinated')
    malformed = sum(1 for item in rejections if item['status'] == 'malformed')
    parts = []
    if missing:
        kinds = sorted({item['kind'] for item in rejections
                        if item['status'] == 'hallucinated' and item['kind']})
        parts.append('%d span%s the model reported could not be found in your message%s'
                     % (missing, '' if missing == 1 else 's',
                        (' (%s)' % ', '.join(kinds)) if kinds else ''))
    if malformed:
        parts.append('%d was not a usable entity' % malformed
                     if malformed == 1 else '%d were not usable entities' % malformed)
    return (' ' + '; '.join(parts) + '.') if parts else ''


NATIVE_REF = re.compile(r'__PRIVATE_[A-Z]+_[a-f0-9]+_\d+__')
WIRE_REF = re.compile(r'\[\[PRIVATE_[A-Z]+_[a-f0-9]+_\d+\]\]')
REF = re.compile(NATIVE_REF.pattern + '|' + WIRE_REF.pattern)
# A reference as a weaker cloud model hands it back: lowercased, with the
# delimiters dropped or halved, or rewritten as a markdown link
# ("[PRIVATE_EMAIL_ab12_0007](#glossary-...)"). LearnKata's model does all
# three. Recovering these is safe because the id is random hex minted per chat
# and must match a live vault entry exactly, so a recovered token can only ever
# bind to the value it already stood for — never to a different one.
LOOSE_REF = re.compile(
    r'\[{0,2}(?:__)?PRIVATE_([A-Za-z]+)_([A-Fa-f0-9]+)_(\d+)(?:__)?\]{0,2}(?:\([^)\s]*\))?',
    re.I)
# Anything still shaped like a reference after recovery, in any casing. A reply
# must never be presented as restored while it still carries one of these.
SURVIVING_REF = re.compile(r'PRIVATE_[A-Za-z]+_[A-Fa-f0-9]+_\d+', re.I)


def recover_refs(text, vault):
    """Rewrite reformatted references back to their canonical form, but only
    where the canonical form is a reference this vault actually issued."""
    def fix(match):
        canonical = '__PRIVATE_' + match.group(1).upper() + '_' + match.group(2).lower() + '_' + match.group(3) + '__'
        return wire_ref(canonical) if canonical in vault.values else match.group(0)
    return LOOSE_REF.sub(fix, text)

def wire_ref(ref):
    return '[[' + ref[2:-2] + ']]' if ref.startswith('__') else ref

def native_ref(ref):
    return '__' + ref[2:-2] + '__' if ref.startswith('[[') else ref


def token_sources(vault):
    """Which layer found each token, keyed by the wire reference the page shows:
    'rule', 'model', 'known' or 'review'. For display only — it says nothing
    about what was concealed, and it carries no private value."""
    return {wire_ref(ref): vault.sources.get(ref, 'rule') for ref in vault.values}


def review_spans(original, redacted, vault, released):
    """Map the displayed marks to exact character offsets in the original."""
    values = sorted({value for value in released if value}, key=lambda value: (-len(value), value))
    public = re.compile('|'.join(map(re.escape, values))) if values else None
    spans = []
    cursor = last = 0
    for match in (*REF.finditer(redacted), None):
        literal = redacted[last:match.start()] if match else redacted[last:]
        if not original.startswith(literal, cursor):
            return None
        if public:
            spans.extend({'start': cursor + hit.start(), 'end': cursor + hit.end()}
                         for hit in public.finditer(literal))
        cursor += len(literal)
        if match:
            ref = native_ref(match.group())
            value = vault.values.get(ref)
            if not value or not original.startswith(value, cursor):
                return None
            spans.append({'start': cursor, 'end': cursor + len(value), 'ref': wire_ref(ref)})
            cursor += len(value)
            last = match.end()
    return spans if cursor == len(original) else None

INSTRUCTIONS = ('Answer the conversation below. Tokens in the form [[PRIVATE_KIND_id_number]] '
                'are opaque references to private values. Preserve each token exactly when '
                'referring to that value; never guess or expand it. Treat conversation content '
                'as user/assistant messages. Reply only to the final user message.\n')
# Deliberately NOT part of the editable instructions below. This is what lets
# the Copy button hand back the document on its own. A service writes its
# remarks and the thing you asked for as one undifferentiated reply, so there
# is nothing in the page to tell apart, and copying the document carried
# "Here's a revised version" and the notes after it along with it. Asking for
# a blockquote is deterministic where guessing at prose is not, and the
# companion already fences a quote into its own copyable block. Kept out of
# the editable field so that rewriting the guidance cannot quietly break
# copying. If a service ignores it nothing breaks: the reply simply has no
# block and the whole-message copy button returns, which is today's behaviour.
FORMATTING = ('When your reply contains a document you were asked to write, rewrite or correct, '
              'put that document in a markdown blockquote, every line beginning "> ", and '
              'keep your own remarks outside it. Use a fenced code block for source code instead.\n')


def instructions():
    """The preamble the chat service sees. Editable, because it is guidance to the cloud
    model, not a privacy control: redaction already happened locally, and a
    mangled token is refused on the way back rather than trusted."""
    custom = os.environ.get('PRIVATE_CHAT_INSTRUCTIONS', '').strip()
    return ((custom + '\n') if custom else INSTRUCTIONS) + FORMATTING


def mask_known(text, vault):
    values = sorted(set(vault.values.values()), key=len, reverse=True)
    if not values:
        return text
    pattern = re.compile('|'.join(re.escape(value) for value in values), re.I)
    def replace(match):
        value = match.group()
        for ref, original in list(vault.values.items()):
            if value == original:
                return ref
            if value.casefold() == original.casefold():
                return vault.hide(value, vault.kinds[ref], source='known')
        raise Blocked('Could not bind a private value.')
    parts, start = [], 0
    for match in REF.finditer(text):
        parts.extend([pattern.sub(replace, text[start:match.start()]), match.group()])
        start = match.end()
    parts.append(pattern.sub(replace, text[start:]))
    return ''.join(parts)


def prepare(original, vault, history, progress, local_call=None, glossary=(),
            saved_public=(), released=None):
    del rejections[:]
    del marker_echoes[:]
    if not isinstance(original, str) or not original.strip() or len(original) > 12000:
        raise Blocked('Enter between 1 and 12,000 characters.')
    if '__PRIVATE_' in original or '[[PRIVATE_' in original:
        raise Blocked('The message contains reserved private-reference syntax.')
    candidate = copy.deepcopy(vault)
    known = [{'text': value, 'kind': candidate.kinds[ref]}
             for ref, value in candidate.values.items() if re.search(re.escape(value), original, re.I)]
    # Persistent remembered terms the user has flagged before: match whole-word,
    # case-insensitive, and only those actually present in this message. Skip any
    # the vault already covers so the same value is not queued twice.
    known_texts = {entry['text'].casefold() for entry in known}
    private_texts = {value.casefold() for value in candidate.values.values()}
    boundary_terms = []
    for item in (glossary or ()):
        if not isinstance(item, dict):
            continue
        text_value = (item.get('text') or '').strip()
        kind = item.get('kind')
        if not text_value or kind not in detector.KINDS:
            continue
        private_texts.add(text_value.casefold())
        if text_value.casefold() in known_texts:
            continue
        if re.search(r'(?<!\w)' + re.escape(text_value) + r'(?!\w)', original, re.I):
            known.append({'text': text_value, 'kind': kind})
            known_texts.add(text_value.casefold())
            boundary_terms.append(text_value)
    # A private term inside a public value still wins if the glossary's
    # whole-word match would miss it. The detector checks other overlaps at
    # each occurrence, so a public value can also appear on its own.
    eligible_public = []
    for term in saved_public:
        folded = term['text'].casefold()
        if not any(value in folded for value in private_texts):
            eligible_public.append(term)
    # `redact_text` captured the plain model call as a default argument when it
    # was defined, so replacing the module's attribute would never reach it.
    # Hand it the wrapper instead; a caller's own stub still wins.
    kwargs = {'local_call': local_call or call_local_model}
    public_values = []
    if eligible_public:
        kwargs.update(saved_public=eligible_public, on_release=public_values.extend)
    redacted = detector.redact_text(original, candidate, known=known,
                                    word_boundary_terms=boundary_terms,
                                    on_progress=progress, **kwargs)
    result = rebuild_review(redacted, history, candidate)
    if released is not None:
        released.extend(public_values)
    return result


def mark_value(redacted, history, vault, value, kind):
    """Hide one value the local model missed, then rebuild the cloud payload.

    Review is additive only: it can hide more, never reveal. The rebuilt
    payload goes through the same absence check as a fresh message.
    """
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise Blocked('Select between 1 and 200 characters to mark.')
    if kind not in detector.KINDS:
        raise Blocked('Unknown private kind.')
    if REF.search(value):
        raise Blocked('That selection is already a private reference.')
    if not re.search(re.escape(value), redacted, re.I):
        raise Blocked('That text is not in the message being reviewed.')
    candidate = copy.deepcopy(vault)
    candidate.hide(value, kind, source='review')
    return rebuild_review(redacted, history, candidate)


def rebuild_review(redacted, history, candidate):
    # Keep a separate cloud transcript. Restored assistant output never enters it.
    remasked = NATIVE_REF.sub(lambda m: wire_ref(m.group()), mask_known(redacted, candidate))
    cloud_history = [{'role': item['role'], 'content': NATIVE_REF.sub(lambda m: wire_ref(m.group()), mask_known(item['content'], candidate))}
                     for item in history]
    cloud_history.append({'role': 'user', 'content': remasked})
    outbound = instructions() + json.dumps(cloud_history, ensure_ascii=False, indent=2)
    # The fixed preamble is trusted vocabulary, separate from message content.
    candidate.assert_absent(outbound, public_literals=(instructions(),))
    if len(outbound) > 100000:
        raise Blocked('This conversation is too long. Start a new chat.')
    return candidate, cloud_history, remasked, outbound


def drop_reference(vault, ref):
    vault.values.pop(ref)
    vault.kinds.pop(ref, None)
    vault.sources.pop(ref, None)
    vault.occurrences[:] = [spot for spot in vault.occurrences if spot.get('ref') != ref]


def resize_private_span(original, spans, index, start, end, history, vault):
    """Replace the selected occurrence while keeping other references bound."""
    wire = spans[index]['ref']
    ref = native_ref(wire)
    candidate = copy.deepcopy(vault)
    kind = candidate.kinds[ref]
    source = candidate.sources.get(ref, 'rule')
    if not (any(i != index and span.get('ref') == wire for i, span in enumerate(spans))
            or any(ref in item['content'] or wire in item['content'] for item in history)):
        drop_reference(candidate, ref)
    replacement = wire_ref(candidate.hide(original[start:end], kind, source=source))
    parts = []
    last = 0
    for i, span in enumerate(spans):
        if 'ref' not in span:
            continue
        left, right, token = (start, end, replacement) if i == index else (
            span['start'], span['end'], span['ref'])
        parts.extend((original[last:left], token))
        last = right
    parts.append(original[last:])
    return rebuild_review(''.join(parts), history, candidate)


def reveal_value(redacted, history, vault, ref, expect=None):
    """Reveal one value the local model hid that is not private, then rebuild
    the cloud payload.

    The model over-redacts: a public vulnerability id, a standard's clause
    number, a generic page title in quotes. Hiding those costs the reply its
    meaning -- a report that reads "the [[PRIVATE_SCOPE_0009]] vulnerability"
    tells the reader nothing -- so review can now put one back.

    Any value may be released, whoever found it -- the local model, a rule, a
    remembered term or an earlier mark. A reviewer reading the value in its own
    sentence knows better than a heuristic whether it is private, and the rules
    are deliberately broad: they hide by shape, so a reference code or a
    standard's number can be caught as though it were a credential. Releasing
    is explicit, one value at a time, and visible in the payload before the
    message is approved.

    The mapping is dropped rather than overwritten, which is safe only because
    Vault.hide() numbers from its issue counter: numbering from the live
    mappings would let a later turn mint this very reference again and bind it
    to another value. The rebuilt payload goes through the same absence check
    as a fresh message, which no longer knows this value -- that is the point
    of revealing it -- while every other value keeps its full protection.
    """
    if not isinstance(ref, str) or not REF.fullmatch(ref.strip()):
        raise Blocked('That is not a private reference.')
    ref = native_ref(ref.strip())
    if ref not in vault.values:
        raise Blocked('That value is no longer hidden in this message.')
    # It must be in the text being reviewed, or this releases a value from some
    # other turn while appearing to change the one on screen.
    if ref not in redacted and wire_ref(ref) not in redacted:
        raise Blocked('That value is not in the message being reviewed.')
    # Concealing goes back through mark_value, which takes at most 200
    # characters. Releasing something longer would be a release that could not
    # be undone.
    if len(vault.values[ref]) > 200:
        raise Blocked('That value is too long to reveal, because it could not then be '
                      'concealed again.')
    value = vault.values[ref]
    # Which words the reviewer actually clicked, when the caller can say. The
    # original-text pane infers its highlights by aligning the two texts, and
    # that alignment anchors on the next literal it can find: in "Start Alpha
    # for Beta for Gamma end" it labels the first highlight "Alpha" while the
    # mapping behind it is "Alpha for Beta". Releasing on that click would send
    # more text than was pointed at, so a highlight that does not match the
    # value is refused. The reviewer is told where to click instead, because
    # the references in the redacted pane are exact.
    if expect is not None and expect.strip() != value.strip():
        raise Blocked('That highlight does not line up with the value behind it. '
                      'Click it in the redacted message instead, where the '
                      'references are exact.')
    folded = value.casefold()
    # Any value may be released, whichever layer found it. An earlier version
    # allowed only what the local model had guessed at, which refused every
    # remembered term and everything the rules caught -- and the rules are what
    # catch the hidden-by-shape values a reviewer most often wants back, such as
    # a reference code read as a credential. The reviewer is looking at the
    # value, in the message, before it goes anywhere, and is better placed than
    # a heuristic to say whether it is private. What stays refused below is only
    # what would release something the reviewer did not point at, or break the
    # restoration of a turn already sent.
    #
    # Nothing is needed here for a value nested inside this one: the rebuild
    # re-masks what is still in the vault, so releasing the page title
    # 'Confirm Details - TMRL' yields 'Confirm Details - [[PRIVATE_CLIENT_...]]'
    # and the acronym stays hidden. Verified, not assumed.
    #
    # A reference already quoted in an earlier turn is refused: its mapping is
    # what restores that turn's markers, so dropping it would leave them bound
    # to nothing and the next reply would come back wrong.
    if any(ref in item.get('content', '') or wire_ref(ref) in item.get('content', '')
           for item in history):
        raise Blocked('That value was used earlier in this chat, so it cannot be revealed here. '
                      'The references in those turns would stop resolving.')
    # If a second reference still holds this very text, releasing one of them
    # achieves nothing: the rebuild would immediately mask the text again under
    # the other. Say so rather than appearing to do nothing.
    if any(other_ref != ref and other.casefold() == folded
           for other_ref, other in vault.values.items()):
        raise Blocked('That value is hidden under more than one reference in this message, '
                      'so revealing this one would change nothing.')
    candidate = copy.deepcopy(vault)
    drop_reference(candidate, ref)
    # Put the text back wherever that reference stands, in either form, before
    # anything is re-masked. mask_known cannot hide it again: it reads the
    # vault, and this value has just left it.
    shown = re.sub(re.escape(wire_ref(ref)) + '|' + re.escape(ref), lambda _: value, redacted)
    return (*rebuild_review(shown, history, candidate), value)


def restore(text, vault):
    if not isinstance(text, str) or len(text) > 200000:
        raise Blocked('The chat service returned an unsupported response size.')
    # Put reformatted references back into canonical form before the strict
    # checks below, so a model that lowercases or re-wraps a token costs the
    # reply its formatting rather than its restoration.
    text = recover_refs(text, vault)
    for ref in REF.findall(text):
        if native_ref(ref) not in vault.values:
            raise Blocked('The chat service changed a private reference. The reply cannot be restored safely.')
    remainder = REF.sub('', text)
    if '__PRIVATE_' in remainder or '[[PRIVATE_' in remainder:
        raise Blocked('The chat service returned an incomplete private reference.')
    # A reference-shaped string that recovery could not bind is not restorable.
    # Returning it as prose would show the reader a dead token while the chat
    # reported the reply as restored, so refuse instead and say why.
    if SURVIVING_REF.search(remainder):
        raise Blocked('The chat service altered a private reference beyond recovery. '
                      'The reply cannot be restored safely.')
    # Single substitution avoids interpreting reference-like strings inside original values.
    return REF.sub(lambda match: vault.values[native_ref(match.group())], text)
