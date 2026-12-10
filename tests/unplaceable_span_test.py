#!/usr/bin/env python3
"""One span the model cannot quote must not stop the message.

The detector judges each reported span by looking for it in the message. A span
that is not there cannot be hidden -- there is nothing to replace -- so that
span is no use. But one of them used to invalidate every other finding in the
same answer, twice, and the message then fell back to the deterministic rules
alone. The rules are only there to assist the local model, not to stand in for
it, so that outcome hid less than the answer had already got right.

It happens over ordinary wording. Asked about a line reading "Guidelines (WCAG)
2.2 Level AA", the model answers "WCAG 2.2 Level AA", joining the acronym to the
version across the ")". That span really is absent, and it used to take the rest
of a good answer down with it.

Now the unplaceable span is dropped on its own and the confirmed findings are
kept. Two limits are pinned alongside that: the retry still happens first, and
an answer with nothing placeable at all is still refused, so this cannot become
a way to accept whatever the model makes up.

Every name here is invented. The model is stubbed, so these checks are
deterministic and need no local AI. Framework-free, and writes nothing.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import privacy_engine as engine

failures = []


def check(label, condition, detail=''):
    if condition:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}' + (f' -- {detail}' if detail else ''))
        failures.append(label)


# Invented throughout. WCAG is a published standard, and appears only because
# its bracketed acronym is the wording that provokes the stitched span.
REPORT = ('An accessibility audit of the Thornbury Rail booking site was carried out on '
          'behalf of Marram Digital. Pages were tested against the Web Content '
          'Accessibility Guidelines (WCAG) 2.2 Level AA success criteria. A total of 8 '
          'tickets have been raised by Kestrel Assurance within the issue tracker.')
PLACED = [{'text': 'Thornbury Rail', 'kind': 'CLIENT'},
          {'text': 'Marram Digital', 'kind': 'CLIENT'},
          {'text': 'Kestrel Assurance', 'kind': 'PERSON'}]
# The real shape of the complaint: a span stitched across the bracket.
STITCHED = {'text': 'WCAG 2.2 Level AA', 'kind': 'SCOPE'}
# In no part of REPORT, so it can never be placed.
UNPLACEABLE = {'text': 'Saltmarsh Holdings', 'kind': 'CLIENT'}


def answering(*entities):
    """A stubbed local model that reports the given spans every time."""
    def call(messages, schema, model=None, endpoint=None):
        return {'entities': [dict(entity) for entity in entities]}
    return call


def answering_then(first, second):
    """A stubbed model that answers differently on the retry, so the retry can
    be shown to still happen."""
    state = {'calls': 0}

    def call(messages, schema, model=None, endpoint=None):
        state['calls'] += 1
        return {'entities': [dict(entity) for entity in (first if state['calls'] == 1
                                                         else second)]}

    call.state = state
    return call


def run(text, *entities, call=None):
    """prepare() with a stubbed model. Returns the hidden values, or the error."""
    vault = engine.detector.Vault()
    try:
        candidate, _history, _redacted, outbound = engine.prepare(
            text, vault, [], lambda message: None,
            local_call=call or answering(*entities))
        return {'hidden': sorted(candidate.values.values()), 'outbound': outbound}
    except Exception as error:  # noqa: BLE001
        return {'error': f'{type(error).__name__}: {error}'}


def main():
    del failures[:]

    for label, absent in (('a span stitched across a bracket', STITCHED),
                          ('a span absent from the message', UNPLACEABLE)):
        result = run(REPORT, absent, *PLACED)
        check(f'{label} no longer stops the message', 'error' not in result,
              result.get('error', ''))
        if 'error' in result:
            continue
        for span in PLACED:
            check(f"  {span['text']!r} is still hidden", span['text'] in result['hidden'],
                  str(result['hidden']))
        check('  the unplaceable span itself is not in the vault',
              absent['text'] not in result['hidden'], str(result['hidden']))
        check('  every hidden value is a literal substring of the message',
              all(value in REPORT for value in result['hidden']), str(result['hidden']))

    # The drop must not pre-empt the retry: the model often quotes the span
    # exactly the second time, and an exact span hides more than a dropped one.
    # The first answer carries good spans too, so proceeding straight away
    # would have looked like success.
    call = answering_then([UNPLACEABLE] + PLACED, PLACED)
    result = run(REPORT, call=call)
    check('an unplaceable span still earns the retry first',
          call.state['calls'] == 2, f"calls={call.state['calls']}")
    check('the retried answer is the one used',
          'Kestrel Assurance' in result.get('hidden', []), str(result.get('hidden')))

    # Nothing placeable at all is still refused, so the message still goes to
    # the rules-only fallback and its review rather than out unchecked.
    result = run(REPORT, UNPLACEABLE)
    check('an answer with nothing placeable still stops', 'error' in result,
          str(result.get('hidden')))

    # A clean answer is untouched.
    result = run(REPORT, *PLACED)
    check('a clean answer still hides everything it found',
          'error' not in result and len(result.get('hidden', [])) == len(PLACED),
          str(result.get('hidden', result.get('error'))))

    print()
    if failures:
        print(f'{len(failures)} check(s) failed: ' + ', '.join(failures))
        return 1
    print('All unplaceable-span checks passed.')
    return 0


class UnplaceableSpanTest(unittest.TestCase):
    """So the command the README documents actually exercises these checks."""

    def test_one_unplaceable_span_does_not_stop_the_message(self):
        self.assertEqual(main(), 0, 'failed: ' + ', '.join(failures))


if __name__ == '__main__':
    sys.exit(main())
