#!/usr/bin/env python3
"""Values the user has judged public, and the line they must not cross.

The local model over-redacts, and no prompt wording fixed it: measured on one
real audit report it hid the public vulnerability id CVE-2027-1066 and the
generic page titles quoted in the prose. So a value can be released by hand in
Review and remembered, the mirror of remembering a private term -- it is put
back in the message, shown as released so it can be concealed again in one
click, and sent as ordinary text rather than as a reference.

What is remembered only ever saves the click: each released value goes through
the same guarded path a click uses, and any guard that refuses leaves the value
hidden, as does a public list that cannot be read. A saved term releases only
the exact text it was saved for, under the kind it was saved under -- matching
on folded case released a different value than the one approved, putting a
rule-hidden password in the payload in clear.

The real glossary and public list are never touched: both are pointed at a
temporary directory. No model is needed -- preparation is stubbed -- and the
chat endpoints are driven directly.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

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


def staged(*hidden):
    """A prepared turn: a vault, the masked text, and the payload for it."""
    vault = detector.Vault(namespace='abcdef')
    refs = [vault.hide(value, kind, source=source) for value, kind, source in hidden]
    # Every hidden value gets a place in the text, so a release has something
    # to put back whatever the test hides.
    redacted = 'An audit note mentioning ' + ', '.join(refs) + ' in one message.'
    redacted = privacy_engine.NATIVE_REF.sub(lambda m: privacy_engine.wire_ref(m.group()), redacted)
    history = [{'role': 'user', 'content': redacted}]
    outbound = privacy_engine.instructions() + json.dumps(history, ensure_ascii=False, indent=2)
    return vault, redacted, history, outbound


def run_job(workspace, hidden, use_glossary=True):
    """Drive the real redact_job with preparation stubbed out."""
    vault, redacted, history, outbound = staged(*hidden)
    server.prepare = lambda *a, **k: (vault, list(history), redacted, outbound)
    server.chats.clear()
    server.chats['c1'] = {'id': 'c1', 'owner': None, 'generation': 0, 'pending': None,
                          'vault': detector.Vault(), 'history': [], 'messages': [],
                          'state': 'filtering', 'progress': '', 'error': None,
                          'review': True, 'saved': False, 'updated': 0.0, 'touched': 0.0}
    server.redact_job('c1', 0, 'the original message', detector.Vault(), [],
                      review=True, use_glossary=use_glossary)
    return server.chats['c1']


def main():
    del failures[:]
    workspace = Path(tempfile.mkdtemp(prefix='public-terms-'))
    real_glossary, real_public, real_prepare = server.GLOSSARY, server.PUBLIC, server.prepare
    server.GLOSSARY = workspace / 'glossary.json'
    server.PUBLIC = workspace / 'public.json'
    try:
        MODEL = [('Thornbury Rail', 'CLIENT', 'model'), ('CVE-2027-1066', 'SCOPE', 'model'),
                 ('Confirmation', 'PROJECT', 'model')]

        # Nothing released yet: the filter's own output stands.
        chat = run_job(workspace, MODEL)
        check('with no public list, everything stays hidden',
              'CVE-2027-1066' not in chat['pending']['outbound'])
        check('and nothing is reported as released',
              not chat['pending']['released'], str(chat['pending']['released']))

        # Remember two values, as a click would.
        server.remember_public('CVE-2027-1066', 'SCOPE')
        server.remember_public('Confirmation', 'PROJECT')
        chat = run_job(workspace, MODEL)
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
        chat = run_job(workspace, [('dana@thornbury.example', 'EMAIL', 'rule'),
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
        chat = run_job(workspace, MODEL)
        check('an unreadable public list releases nothing',
              'CVE-2027-1066' not in chat['pending']['outbound'])
        server.PUBLIC.unlink()

        # Now the endpoints, as the page drives them.
        chat = run_job(workspace, MODEL)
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

    finally:
        server.GLOSSARY, server.PUBLIC, server.prepare = real_glossary, real_public, real_prepare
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


if __name__ == '__main__':
    sys.exit(main())
