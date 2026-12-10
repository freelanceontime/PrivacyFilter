#!/usr/bin/env python3
"""Values the user has judged public, and the line they must not cross.

The local model over-redacts, and no prompt wording fixed it: measured on one
real audit report it hid the public vulnerability id CVE-2027-1066 and the
generic page titles quoted in the prose. So a value can be released by hand in
Review and remembered, the mirror of remembering a private term -- it is put
back in the message, shown as released so it can be concealed again in one
click, and sent as ordinary text rather than as a reference.

Saved public values are replaced by opaque markers before the local model sees
the message. Saved private values take precedence. Public matching is exact
case, and an overlapping deterministic rule must agree with the saved span
and kind before it can be released.

The glossary and public list point at temporary files. Only the model call is
stubbed, and the chat endpoints are driven directly.
"""
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import privacy_engine
import server
from privacy_engine import detector

failures = []


def check(label, condition, detail=''):
    if condition:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}' + (f' -- {detail}' if detail else ''))
        failures.append(label)


LOOPBACK = {'Host': f'127.0.0.1:{server.PORT}', 'Origin': f'http://127.0.0.1:{server.PORT}',
            'X-Private-Chat': '1'}
LOCAL = {'REMOTE_ADDR': '127.0.0.1'}


def call(view, path, payload):
    """One request to a chat endpoint, exactly as the page sends it."""
    with server.app.test_request_context(path, method='POST', headers=LOOPBACK,
                                         environ_base=LOCAL, json=payload):
        result = view('c1')
    response, status = result if isinstance(result, tuple) else (result, 200)
    return response.get_json(), status


def run_job(findings, use_glossary=True):
    """Drive the real redact_job with a model that returns only visible spans."""
    original = 'An audit note mentioning ' + ', '.join(value for value, _, _ in findings) + ' in one message.'

    def model(messages, *_args, **_kwargs):
        prompt = json.loads(messages[1]['content'])['text_to_analyze']
        return {'entities': [{'text': value, 'kind': kind} for value, kind, source in findings
                             if source == 'model' and value in prompt]}

    server.chats.clear()
    server.chats['c1'] = {'id': 'c1', 'owner': None, 'generation': 0, 'pending': None,
                          'vault': detector.Vault(), 'history': [], 'messages': [],
                          'state': 'filtering', 'progress': '', 'error': None,
                          'review': True, 'saved': False, 'updated': 0.0, 'touched': 0.0}
    with patch.object(privacy_engine, '_ollama_json', model):
        server.redact_job('c1', 0, original, detector.Vault(), [],
                          review=True, use_glossary=use_glossary)
    return server.chats['c1']


def main():
    del failures[:]
    workspace = Path(tempfile.mkdtemp(prefix='public-terms-'))
    real_glossary, real_public = server.GLOSSARY, server.PUBLIC
    server.GLOSSARY = workspace / 'glossary.json'
    server.PUBLIC = workspace / 'public.json'
    try:
        MODEL = [('Thornbury Rail', 'CLIENT', 'model'), ('CVE-2027-1066', 'SCOPE', 'model'),
                 ('Confirmation', 'PROJECT', 'model')]

        # Nothing released yet: the filter's own output stands.
        chat = run_job(MODEL)
        check('with no public list, everything stays hidden',
              'CVE-2027-1066' not in chat['pending']['outbound'])
        check('and nothing is reported as released',
              not chat['pending']['released'], str(chat['pending']['released']))

        # Remember two values, as a click would.
        server.remember_public('CVE-2027-1066', 'SCOPE')
        server.remember_public('Confirmation', 'PROJECT')
        chat = run_job(MODEL)
        pending = chat['pending']
        check('a remembered value is released into the payload',
              'CVE-2027-1066' in pending['outbound'])
        check('so is the second one', 'Confirmation' in pending['outbound'])
        check('both are reported as released so Review can show them',
              sorted(pending['released']) == ['CVE-2027-1066', 'Confirmation'],
              str(pending['released']))
        check('the client name is still hidden',
              'Thornbury Rail' not in pending['outbound'])
        check('the released values are gone from the vault',
              all(value not in chat['vault'].values.values()
                  for value in ('CVE-2027-1066', 'Confirmation')),
              str(chat['vault'].values))
        check('the reference count reflects what is left',
              pending['references'] == 1, str(pending['references']))

        # A saved term releases whatever layer found the value, because the
        # reviewer put it on the list deliberately and sees it released in
        # Review every time.
        server.forget_public(['CVE-2027-1066', 'Confirmation'])
        server.remember_public('dana@thornbury.example', 'EMAIL')
        chat = run_job([('dana@thornbury.example', 'EMAIL', 'rule'),
                                   ('Thornbury Rail', 'CLIENT', 'model')])
        check('a saved term releases a rule-found value too',
              'dana@thornbury.example' in chat['pending']['outbound'])
        check('and reports it as released',
              chat['pending']['released'] == ['dana@thornbury.example'],
              str(chat['pending']['released']))
        check('while a value not on the list stays hidden',
              'Thornbury Rail' not in chat['pending']['outbound'])
        server.forget_public(['dana@thornbury.example'])

        # An unreadable list releases nothing.
        server.remember_public('CVE-2027-1066', 'SCOPE')
        server.PUBLIC.write_text('{ this is not json', encoding='utf-8')
        chat = run_job(MODEL)
        check('an unreadable public list releases nothing',
              'CVE-2027-1066' not in chat['pending']['outbound'])
        server.PUBLIC.unlink()

        # Now the endpoints, as the page drives them.
        chat = run_job(MODEL)
        turn = chat['pending']['id']
        ref = privacy_engine.wire_ref(
            next(r for r, v in chat['vault'].values.items() if v == 'CVE-2027-1066'))
        with server.app.test_request_context(
                f'/api/chats/c1/reveal', method='POST', headers=LOOPBACK, environ_base=LOCAL,
                json={'turn': turn, 'ref': ref}):
            body = server.reveal('c1')
        shown = body.get_json() if hasattr(body, 'get_json') else body[0].get_json()
        check('revealing through the endpoint releases the value',
              'CVE-2027-1066' in server.chats['c1']['pending']['outbound'])
        check('the endpoint reports it as released',
              'CVE-2027-1066' in (shown['pending']['released'] or []),
              str(shown['pending'].get('released')))
        check('and it is remembered for next time',
              any(term['text'] == 'CVE-2027-1066' for term in server.load_public()),
              str(server.load_public()))
        check('remembered under the kind it was hidden as',
              next(term['kind'] for term in server.load_public()
                   if term['text'] == 'CVE-2027-1066') == 'SCOPE')

        # Concealing it again: hidden here, and off the list.
        with server.app.test_request_context(
                f'/api/chats/c1/conceal', method='POST', headers=LOOPBACK, environ_base=LOCAL,
                json={'turn': turn, 'text': 'CVE-2027-1066'}):
            body = server.conceal('c1')
        check('concealing hides it again',
              'CVE-2027-1066' not in server.chats['c1']['pending']['outbound'])
        check('and stops releasing it in future messages',
              not any(term['text'] == 'CVE-2027-1066' for term in server.load_public()),
              str(server.load_public()))
        check('it is no longer reported as released',
              'CVE-2027-1066' not in (server.chats['c1']['pending']['released'] or []))

        # A reveal aimed at a turn that has moved on is refused.
        with server.app.test_request_context(
                f'/api/chats/c1/reveal', method='POST', headers=LOOPBACK, environ_base=LOCAL,
                json={'turn': 'a-stale-turn-id', 'ref': ref}):
            body = server.reveal('c1')
        status = body[1] if isinstance(body, tuple) else 200
        check('a stale turn is refused', status == 409, str(status))

        # Narrowing a public value that took in too much.
        print()
        print('narrowing a public value to the part that is public:')
        WIDE = 'CVE-2023-4863. The'
        server.remember_public(WIDE, 'CLIENT')
        chat = run_job([(WIDE, 'CLIENT', 'model'), ('Thornbury Rail', 'CLIENT', 'model')])
        turn = chat['pending']['id']
        before = chat['pending']['outbound']
        revision = chat['pending'].get('revision') or 0
        check('the wide span starts out released', chat['pending']['released'] == [WIDE],
              str(chat['pending']['released']))
        shown, status = call(server.narrow, '/api/chats/c1/narrow',
                             {'turn': turn, 'text': 'CVE-2023-4863'})
        pending = server.chats['c1']['pending']
        check('narrowing is accepted', status == 200, str(status))
        check('only the selected part is now the public value',
              pending['released'] == ['CVE-2023-4863'], str(pending['released']))
        check('the outgoing message does not change at all', pending['outbound'] == before)
        check('the change bumps the revision, so a stale approval is refused',
              (pending.get('revision') or 0) == revision + 1)
        remembered = {term['text']: term['kind'] for term in server.load_public()}
        check('the wide span is no longer remembered', WIDE not in remembered, str(remembered))
        check('the narrow value is remembered, under the same kind',
              remembered.get('CVE-2023-4863') == 'CLIENT', str(remembered))

        shown, status = call(server.narrow, '/api/chats/c1/narrow',
                             {'turn': turn, 'text': 'not in any public value'})
        check('text outside every public value is refused', status == 422, str(status))
        shown, status = call(server.narrow, '/api/chats/c1/narrow',
                             {'turn': turn, 'text': 'Thornbury Rail'})
        check('a value that is still hidden cannot be made public this way',
              status == 422, str(status))
        check('and it stays hidden',
              'Thornbury Rail' not in server.chats['c1']['pending']['outbound'])

        print()
        print('what the narrowed term does in later messages:')
        chat = run_job([('CVE-2023-4863', 'CLIENT', 'model')])
        check('it releases the value when it appears on its own',
              'CVE-2023-4863' in chat['pending']['outbound'])
        chat = run_job([(WIDE, 'CLIENT', 'model')])
        check('it releases only the saved value and leaves the surrounding text ordinary',
              WIDE in chat['pending']['redacted'] and chat['pending']['released'] == ['CVE-2023-4863'],
              str(chat['pending']['released']))
        server.forget_public(['CVE-2023-4863'])

        # Revealing a wide span and then marking the private part of it. Before
        # this fix the wide span stayed remembered as public, so the next time
        # the filter produced that exact span it sent the client name.
        print()
        print('marking part of a released value private:')
        WIDE_CLIENT = 'Thornbury Rail. The'
        server.remember_public(WIDE_CLIENT, 'CLIENT')
        chat = run_job([(WIDE_CLIENT, 'CLIENT', 'model')])
        turn = chat['pending']['id']
        check('the wide span starts out released', chat['pending']['released'] == [WIDE_CLIENT],
              str(chat['pending']['released']))
        shown, status = call(server.mark, '/api/chats/c1/mark',
                             {'turn': turn, 'text': 'Thornbury Rail', 'kind': 'CLIENT'})
        pending = server.chats['c1']['pending']
        check('marking the private part is accepted', status == 200, str(status))
        check('the client name is hidden', 'Thornbury Rail' not in pending['outbound'])
        check('the rest of the sentence still goes out', '. The' in pending['redacted'],
              pending['redacted'])
        check('the wide span is no longer shown as released', pending['released'] == [],
              str(pending['released']))
        check('and is no longer remembered as public',
              not any(term['text'] == WIDE_CLIENT for term in server.load_public()),
              str(server.load_public()))
        chat = run_job([(WIDE_CLIENT, 'CLIENT', 'model')])
        check('so the next message with that span keeps the client name hidden',
              'Thornbury Rail' not in chat['pending']['outbound'])

        # The same mark, when the wide span was saved as public in an EARLIER
        # message. Looking only at this message's releases left it in place, so
        # a later message that produced the span sent the client name.
        print()
        print('a wide public term saved in an earlier message:')
        server.remember_public(WIDE_CLIENT, 'CLIENT')
        chat = run_job([('Thornbury Rail', 'CLIENT', 'model')])
        turn = chat['pending']['id']
        ref = privacy_engine.wire_ref(next(iter(chat['vault'].values)))
        call(server.reveal, '/api/chats/c1/reveal', {'turn': turn, 'ref': ref})
        shown, status = call(server.mark, '/api/chats/c1/mark',
                             {'turn': turn, 'text': 'Thornbury Rail', 'kind': 'CLIENT'})
        check('marking the name private here is accepted', status == 200, str(status))
        check('the wide term saved earlier is withdrawn too',
              not any(term['text'] == WIDE_CLIENT for term in server.load_public()),
              str(server.load_public()))
        server.GLOSSARY.unlink(missing_ok=True)
        chat = run_job([(WIDE_CLIENT, 'CLIENT', 'model')])
        check('so a later message with that span keeps the client name hidden',
              'Thornbury Rail' not in chat['pending']['outbound'])

        # Private wins over a saved public value that contains a private term,
        # however the two came to be saved.
        print()
        print('private wins over a public term that contains it:')
        server.remember_public(WIDE_CLIENT, 'CLIENT')
        server.remember_term('Thornbury Rail', 'CLIENT')
        chat = run_job([(WIDE_CLIENT, 'CLIENT', 'model')])
        check('a saved public span containing a remembered private term is not released',
              'Thornbury Rail' not in chat['pending']['outbound']
              and chat['pending']['released'] == [], str(chat['pending']['released']))
        chat = run_job([(WIDE_CLIENT, 'CLIENT', 'model')], use_glossary=False)
        check('and nothing is released at all when remembered terms are off',
              chat['pending']['released'] == [])
        server.forget_public([WIDE_CLIENT])
        server.GLOSSARY.unlink(missing_ok=True)

        # Narrowing to text that is still hidden. A release records the whole
        # literal, but part of it can be masked again under its own reference.
        print()
        print('narrowing only ever describes text that is in clear:')
        chat = run_job([('Orchid Stamp', 'PROJECT', 'model')])
        pending = server.chats['c1']['pending']
        pending['released'] = ['Orchid Stamp. Next']
        shown, status = call(server.narrow, '/api/chats/c1/narrow',
                             {'turn': pending['id'], 'text': 'Orchid Stamp'})
        check('narrowing to a part that is still hidden is refused', status == 422, str(status))
        check('and it is not remembered as public',
              not any(term['text'] == 'Orchid Stamp' for term in server.load_public()),
              str(server.load_public()))

    finally:
        server.GLOSSARY, server.PUBLIC = real_glossary, real_public
        server.chats.clear()
        shutil.rmtree(workspace, ignore_errors=True)

    print()
    if failures:
        print(f'{len(failures)} check(s) failed: ' + ', '.join(failures))
        return 1
    print('All public term checks passed.')
    return 0


class PublicTermsTest(unittest.TestCase):
    """So the command the README documents actually exercises these checks."""

    def test_released_values_stay_within_the_guards(self):
        self.assertEqual(main(), 0, 'failed: ' + ', '.join(failures))

    def prepare(self, original, value, kind, model, glossary=(), vault=None):
        inputs, released = [], []

        def local_call(messages, *_args, **_kwargs):
            text = json.loads(messages[1]['content'])['text_to_analyze']
            inputs.append(text)
            return {'entities': model(text)}

        candidate, _, redacted, outbound = privacy_engine.prepare(
            original, vault or detector.Vault(), [], lambda _: None, local_call=local_call,
            glossary=glossary, saved_public=[{'text': value, 'kind': kind}], released=released)
        self.assertNotIn('[[PUBLIC_KNOWN_', outbound)
        self.assertEqual(privacy_engine.restore(redacted, candidate), original)
        return inputs, released, candidate, redacted, outbound

    def test_public_markers_survive_wide_extraction_without_losing_real_findings(self):
        cve = 'CVE-2023-4863'
        original = f'{cve}. The note mentions {cve} and Orchid Lane.'

        def model(text):
            first, second = re.findall(r'\[\[PUBLIC_KNOWN_[\da-f]+_\d+\]\]', text)
            return [{'text': first + '. The', 'kind': 'SCOPE'},
                    {'text': second, 'kind': 'SCOPE'},
                    {'text': 'Orchid Lane', 'kind': 'CLIENT'}]

        inputs, released, vault, redacted, outbound = self.prepare(original, cve, 'SCOPE', model)
        self.assertEqual(len(inputs), 1)
        self.assertNotIn(cve, inputs[0])
        self.assertEqual(released, [cve])
        self.assertEqual(redacted.count(cve), 2)
        self.assertTrue(redacted.startswith(cve + '. The'))
        self.assertNotIn('Orchid Lane', outbound)
        self.assertEqual(list(vault.values.values()), ['Orchid Lane'])
        spans = privacy_engine.review_spans(original, redacted, vault, released)
        self.assertEqual([original[span['start']:span['end']] for span in spans if 'ref' not in span], [cve, cve])

    def test_saved_cve_before_a_new_sentence_is_released(self):
        cve = 'CVE-2023-4863'
        original = f'...historically affected by {cve}. The application also returned build metadata...'
        inputs, released, vault, redacted, outbound = self.prepare(original, cve, 'CLIENT', lambda _: [])
        self.assertEqual(released, [cve])
        self.assertEqual(redacted, original)
        self.assertIn(original, outbound)
        self.assertNotIn(cve, inputs[0])
        self.assertFalse(vault.values)
        start = original.index(cve)
        self.assertEqual(privacy_engine.review_spans(original, redacted, vault, released),
                         [{'start': start, 'end': start + len(cve)}])

    def test_model_hides_a_dotted_name_that_overlaps_a_client_rule(self):
        name = 'J.P. Morgan Billing'
        original = f'{name} system'
        # The saved public name overlaps the rule's partial private match.
        inputs, released, vault, _, outbound = self.prepare(
            original, name, 'CLIENT', lambda _: [{'text': name, 'kind': 'CLIENT'}])
        self.assertEqual(released, [])
        self.assertEqual(list(vault.values.values()), [name])
        self.assertIn('J.P. OPAQUELOCALREFERENCE', inputs[0])
        for word in name.split():
            self.assertNotIn(word, outbound)

    def test_titles_with_or_without_a_period_are_hidden_by_rule(self):
        for original, name in (
            ('Please send this to Mr. Smith today.', 'Mr. Smith'),
            ('Dr. Patel reviewed the findings.', 'Dr. Patel'),
            ('Mrs. Jane Doe signed off.', 'Mrs. Jane Doe'),
            ('Please send this to Mr Smith today.', 'Mr Smith'),
            ('Dr. Patel. Jane reviewed the findings.', 'Dr. Patel'),
            ('Dr. Patel Billing system', 'Dr. Patel Billing'),
        ):
            with self.subTest(original=original):
                _, released, vault, _, outbound = self.prepare(original, name, 'CLIENT', lambda _: [])
                self.assertEqual(released, [])
                self.assertEqual(list(vault.values.values()), [name])
                ref, = vault.values
                self.assertEqual((vault.kinds[ref], vault.sources[ref]), ('PERSON', 'rule'))
                for word in name.split():
                    self.assertNotIn(word, outbound)

    def test_name_rules_leave_ordinary_sentences_unchanged(self):
        original = 'historically affected by CVE-2023-4863. The application also returned build metadata.'
        _, _, vault, redacted, _ = self.prepare(original, 'unused', 'CLIENT', lambda _: [])
        self.assertFalse(vault.values)
        self.assertEqual(redacted, original)

    def test_legal_suffixes_can_end_with_a_period(self):
        for suffix in ('Ltd.', 'Inc.', 'Co.'):
            with self.subTest(suffix=suffix):
                name = f'Orchid {suffix}'
                original = f'The client is {name} The review is ready.'
                _, _, vault, _, outbound = self.prepare(original, 'unused', 'CLIENT', lambda _: [])
                self.assertEqual(list(vault.values.values()), [name])
                self.assertNotIn('Orchid', outbound)
                self.assertIn(' The review is ready.', outbound)

    def test_saved_private_wins_for_nested_and_crossing_public_spans(self):
        original = 'A note about Thornbury Rail North.'
        for public, private in [('Thornbury Rail North', 'Thornbury Rail'),
                                ('Thornbury Rail', 'Thornbury Rail North'),
                                ('Rail North', 'Thornbury Rail'),
                                ('Thornbury Rail', 'thornbury rail')]:
            with self.subTest(public=public, private=private):
                glossary = [{'text': private, 'kind': 'CLIENT'}]
                inputs, released, _, _, outbound = self.prepare(original, public, 'SCOPE', lambda _: [], glossary)
                self.assertNotIn('[[PUBLIC_KNOWN_', inputs[0])
                self.assertEqual(released, [])
                self.assertNotIn(private.casefold(), outbound.casefold())

    def test_saved_public_does_not_override_a_vault_reference_or_conflicting_rule(self):
        vault = detector.Vault(namespace='abcdef')
        vault.hide('Orchid Lane', 'CLIENT', source='review')
        for original, public, kind, private, previous in [
                ('A note about Orchid Lane.', 'Orchid Lane', 'PROJECT', 'Orchid Lane', vault),
                ('password: Demo-Case-77', 'Demo-Case-77', 'PROJECT', 'Demo-Case-77', None),
                ('password: demo-case-77', 'Demo-Case-77', 'SECRET', 'demo-case-77', None),
                ('password: Demo-Case-77', 'Demo-Case', 'PROJECT', 'Demo-Case-77', None)]:
            with self.subTest(original=original, public=public):
                inputs, released, _, _, outbound = self.prepare(original, public, kind, lambda _: [], vault=previous)
                self.assertNotIn(private, inputs[0])
                self.assertNotIn(private, outbound)
                self.assertEqual(released, [])

    def test_a_standalone_public_occurrence_is_released_beside_a_longer_private_one(self):
        public = 'Thornbury Rail'
        private = f'{public} North'
        glossary = [{'text': private, 'kind': 'CLIENT'}]
        inputs, released, _, redacted, outbound = self.prepare(
            f'Public name {public}. Internal name {private}.', public, 'CLIENT', lambda _: [], glossary)
        self.assertEqual(inputs[0].count('[[PUBLIC_KNOWN_'), 1)
        self.assertEqual(released, [public])
        self.assertEqual(redacted.count(public), 1)
        self.assertNotIn(private, outbound)

    def test_public_placeholder_preserves_finding_title_rules(self):
        cve = 'CVE-2023-4863'
        original = f'{cve}: Browser Image Handling'
        _, released, _, redacted, _ = self.prepare(
            original, cve, 'SCOPE', lambda _: [{'text': 'Browser Image Handling', 'kind': 'SCOPE'}])
        self.assertEqual(released, [cve])
        self.assertEqual(redacted, original)

    def test_a_public_name_does_not_release_its_derived_acronym(self):
        name = 'Thornbury Rail'
        _, released, _, redacted, outbound = self.prepare(
            f'{name} (TRL) published an advisory. See TRL for details.', name, 'CLIENT', lambda _: [])
        self.assertEqual(released, [name])
        self.assertIn(name, redacted)
        self.assertNotIn('TRL', outbound)

    def test_resize_keeps_the_payload_and_review_boundaries_in_sync(self):
        wide = 'CVE-2023-4863. The'
        original = f'\U0001f331 {wide} Orchid Lane'
        vault = detector.Vault(namespace='abcdef')
        client = privacy_engine.wire_ref(vault.hide('Orchid Lane', 'CLIENT', source='model'))
        redacted = f'\U0001f331 {wide} {client}'
        chat = {'state': 'reviewing', 'owner': None, 'vault': vault, 'history': [],
                'pending': {'id': 'turn', 'original': original, 'redacted': redacted,
                            'outbound': redacted, 'released': [wide], 'revision': 0}}
        path = '/api/chats/c1/resize'
        move = {'turn': 'turn', 'revision': 0, 'start': 2, 'edge': 'right', 'step': -1}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(server, 'PUBLIC', Path(directory) / 'public.json'), \
                patch.dict(server.chats, {'c1': chat}, clear=True):
            server.remember_public(wide, 'SCOPE')
            shown, status = call(server.resize_value, path, move)
            self.assertEqual(status, 200)
            pending = shown['pending']
            self.assertEqual(pending['spans'][0], {'start': 2, 'end': 2 + len(wide) - 1})
            self.assertEqual(pending['outbound'], redacted)
            self.assertEqual(server.load_public(), [{'text': wide[:-1], 'kind': 'SCOPE'}])
            self.assertEqual(call(server.resize_value, path, move)[1], 409)

            # An adjacent private value cannot be pulled into the public span.
            client_start = original.index('Orchid Lane')
            move.update(revision=1, step=1)
            self.assertEqual(call(server.resize_value, path, move)[1], 200)
            move['revision'] = 2
            self.assertEqual(call(server.resize_value, path, move)[1], 200)
            move['revision'] = 3
            self.assertEqual(call(server.resize_value, path, move)[1], 422)

            # A private resize keeps the selected portion and prior turn's reference hidden.
            chat['history'] = [{'role': 'user', 'content': client}]
            move.update(start=client_start, edge='left')
            shown, status = call(server.resize_value, path, move)
            self.assertEqual(status, 200)
            pending = shown['pending']
            self.assertEqual(pending['spans'][1]['start'], client_start + 1)
            self.assertNotIn('rchid Lane', pending['outbound'])
            self.assertIn(client, pending['outbound'])
            self.assertEqual(privacy_engine.restore(pending['redacted'], chat['vault']), original)


if __name__ == '__main__':
    sys.exit(main())
