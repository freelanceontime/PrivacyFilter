#!/usr/bin/env python3
"""The remembered-terms file must never lose a term the user did not remove.

Every write to glossary.json is a read-modify-write, so whatever the read fails
to understand the write would delete. These checks pin that down: a term stays
unless it is forgotten on purpose, whatever shape it was stored in, and an
unreadable file is set aside rather than written over.

Framework-free, and operates only on a temporary directory.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server

failures = []


def check(label, condition, detail=''):
    if condition:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}{" - " + detail if detail else ""}')
        failures.append(label)


def with_glossary(content):
    """Point the server at a throwaway glossary holding `content`."""
    path = Path(tempfile.mkdtemp(prefix='glossary-test-')) / 'glossary.json'
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2),
                    encoding='utf-8')
    server.GLOSSARY = path
    server.glossary_notice = None
    return path


def stored(path):
    return json.loads(path.read_text(encoding='utf-8'))['terms']


print('A mark keeps terms this version cannot read:')
# Each of these is a shape load_glossary() skips. Before the fix the next mark
# rebuilt the file from that reading and deleted them.
for label, entry in [
    ('a kind this version does not know', {'text': 'Acme Holdings', 'kind': 'ORGANISATION'}),
    ('a bare string from an older layout', 'Acme Holdings'),
    ('a different key for the text', {'value': 'Acme Holdings', 'kind': 'CLIENT'}),
    ('an entry that is not an object', 42),
]:
    path = with_glossary({'terms': [entry, {'text': 'Project Orion', 'kind': 'PROJECT'}]})
    server.remember_term('New Term', 'CLIENT')
    after = stored(path)
    check(label, entry in after and len(after) == 3, f'kept {after}')

print()
print('Forgetting removes only what was asked for:')
path = with_glossary({'terms': [{'text': 'Acme Holdings', 'kind': 'CLIENT'},
                                {'text': 'Legacy', 'kind': 'ORGANISATION'}]})
server.forget_terms(['Acme Holdings'])
after = stored(path)
check('the named term goes', not any(e.get('text') == 'Acme Holdings' for e in after))
check('an unreadable neighbour stays', {'text': 'Legacy', 'kind': 'ORGANISATION'} in after,
      f'kept {after}')

print()
print('An unreadable file is set aside, never written over:')
path = with_glossary('{"terms": [{"text": "Acme Hol')
server.remember_term('New Term', 'CLIENT')
aside = list(path.parent.glob('glossary.unreadable-*.json'))
check('the damaged file is kept', len(aside) == 1, f'found {aside}')
check('its bytes are untouched',
      aside and aside[0].read_text(encoding='utf-8') == '{"terms": [{"text": "Acme Hol')
check('a fresh glossary carries on', [e['text'] for e in stored(path)] == ['New Term'])
check('the problem is reported', bool(server.glossary_notice))

print()
print('A save that is interrupted cannot empty the file:')
path = with_glossary({'terms': [{'text': 'Acme Holdings', 'kind': 'CLIENT'}]})
real_dumps = json.dumps


def interrupted(*args, **kwargs):
    raise KeyboardInterrupt('process killed part way through the write')


json.dumps = interrupted
try:
    server.remember_term('New Term', 'CLIENT')
except KeyboardInterrupt:
    pass
finally:
    json.dumps = real_dumps
check('the previous glossary survives',
      [e['text'] for e in stored(path)] == ['Acme Holdings'])

print()
print('An ordinary mark still works:')
path = with_glossary({'terms': [{'text': 'Acme Holdings', 'kind': 'CLIENT'}]})
server.remember_term('Project Orion', 'PROJECT')
server.remember_term('acme holdings', 'CLIENT')      # same term, different case
check('the new term is added', [e['text'] for e in stored(path)]
      == ['Acme Holdings', 'Project Orion'])
check('a repeat is not duplicated', len(stored(path)) == 2)

print()
if failures:
    print(f'{len(failures)} check(s) failed')
    sys.exit(1)
print('all checks passed')
