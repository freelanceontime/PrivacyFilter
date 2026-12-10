#!/usr/bin/env python3
"""Revealing an over-redacted value, and the things it must refuse.

The local model over-redacts: measured on one real audit report it hid the
public vulnerability id CVE-2027-1066 as a SCOPE value, and hid generic page
titles quoted in the prose. A reply that reads "the [[PRIVATE_SCOPE_0009]]
vulnerability" is useless, and five prompt wordings failed to fix it, so review
can put a value back by hand.

That makes this the one path in the app that deliberately un-hides something,
so the refusals are the point of this file as much as the feature:

  * any value may be released, whichever layer found it, because the reviewer
    is looking at the value when they click it and asked for that control
    explicitly -- a rule finding is not treated as more sacred than a model
    finding;
  * a reference that is not in the vault, not in the message being reviewed, or
    not a reference at all, is refused rather than quietly ignored;
  * a value too long to put back is refused, so no release is one-way;
  * a value already used in an earlier turn is refused, because the references
    in those turns would stop resolving;
  * and every other value keeps its protection, verified by the same absence
    check a fresh message gets.

One thing this file does not prove, and a reviewer should know it: releasing a
span can expose a private value nested inside it when that inner value has no
mapping of its own, which happens when span merging kept only the outer span.

The last check here is the one that caught a real defect in review. References
used to be numbered from how many mappings were live, so dropping one let the
next turn mint a reference that already existed in the chat's history and bind
it to a different value: the reply would restore the wrong text, and the
clobbered value would silently stop being covered by the absence check.

Framework-free, no model, and writes nothing.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import privacy_engine as engine
from privacy_engine import Blocked, detector

failures = []


def check(label, condition, detail=''):
    if condition:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}' + (f' -- {detail}' if detail else ''))
        failures.append(label)


def refuses(label, call):
    try:
        call()
    except Blocked as error:
        print(f'  ok   {label} -- {error}')
        return
    except Exception as error:  # noqa: BLE001
        print(f'  FAIL {label} -- raised {type(error).__name__}: {error}')
        failures.append(label)
        return
    print(f'  FAIL {label} -- it was allowed')
    failures.append(label)


# A vault as a prepared turn leaves it: the model's guesses and one rule hit.
def prepared():
    vault = detector.Vault(namespace='abcdef')
    scope = vault.hide('CVE-2027-1066', 'SCOPE', source='model')
    client = vault.hide('Thornbury Rail', 'CLIENT', source='model')
    email = vault.hide('dana@thornbury.example', 'EMAIL', source='rule')
    secret = vault.hide('Summer2026!', 'SECRET', source='model')
    text = (f'The audit of {client} found an issue related to {scope}. '
            f'Contact {email} with password {secret}.')
    return vault, text, {'scope': scope, 'client': client, 'email': email, 'secret': secret}


def main():
    del failures[:]

    vault, text, ref = prepared()
    candidate, _history, shown, outbound, value = engine.reveal_value(
        text, [], vault, ref['scope'])
    check('the revealed value comes back', value == 'CVE-2027-1066', value)
    check('it is readable in the message again', 'CVE-2027-1066' in shown, shown)
    check('and in what gets sent', 'CVE-2027-1066' in outbound)
    check('its reference is gone from the message', ref['scope'] not in shown, shown)
    check('it leaves the vault', ref['scope'] not in candidate.values,
          str(candidate.values))
    check('the original vault is untouched', ref['scope'] in vault.values)
    for name in ('client', 'email', 'secret'):
        check(f'the {name} value is still hidden', ref[name] in candidate.values)
    check('no other value is readable in what gets sent',
          all(hidden not in outbound for hidden in
              ('Thornbury Rail', 'dana@thornbury.example', 'Summer2026!')), outbound[:200])

    # A wire-form reference, as the page actually holds it.
    vault, text, ref = prepared()
    wired = text.replace(ref['scope'], engine.wire_ref(ref['scope']))
    _c, _h, shown, _o, value = engine.reveal_value(wired, [], vault,
                                                   engine.wire_ref(ref['scope']))
    check('a wire-form reference works too', value == 'CVE-2027-1066'
          and 'CVE-2027-1066' in shown, shown)

    # Any layer may be released. The rules hide by shape, so they are what
    # catch a reference code or a standard's number as though it were a
    # credential, and a reviewer reading the value in its sentence is better
    # placed than a heuristic to say whether it is private.
    for name, expected in (('email', 'dana@thornbury.example'), ('secret', 'Summer2026!')):
        vault, text, ref = prepared()
        try:
            got = engine.reveal_value(text, [], vault, ref[name])[4]
            check(f'a {name} value can be revealed when the reviewer says so',
                  got == expected, got)
        except Blocked as error:
            check(f'a {name} value can be revealed when the reviewer says so', False, str(error))

    # The refusals that remain are the ones that would release something the
    # reviewer did not point at, or break a turn already sent.
    vault, text, ref = prepared()
    refuses('an unknown reference is refused',
            lambda: engine.reveal_value(text, [], vault,
                                        '__PRIVATE_CLIENT_abcdef_0099__'))
    refuses('plain text is not a reference',
            lambda: engine.reveal_value(text, [], vault, 'Thornbury Rail'))
    refuses('a reference already revealed cannot be revealed twice',
            lambda: engine.reveal_value(
                shown, [], engine.reveal_value(text, [], vault, ref['scope'])[0],
                ref['scope']))

    # Guards that came out of review. Each one is a way a click could have
    # released more than the user pointed at.

    # A span must not be released while something private sits inside it: the
    # page title holds the client acronym, and releasing the title would put
    # the acronym in the payload while the filter still believed it hidden.
    # A span can be released while something private inside it stays hidden:
    # the rebuild re-masks whatever is still in the vault, so the page title
    # comes back as text with the client acronym still a reference. No guard is
    # needed for this, but it must keep working, so it is pinned here.
    nested = detector.Vault(namespace='abcdef')
    acronym = nested.hide('TMRL', 'CLIENT', source='model')
    title = nested.hide('Confirm Details - TMRL', 'PROJECT', source='model')
    _c, _h, shown_text, outbound, got = engine.reveal_value(
        f'The page title is {title}.', [], nested, title)
    check('a span containing a protected value can be revealed',
          got == 'Confirm Details - TMRL', got)
    check('the words around it come back as text',
          'Confirm Details' in shown_text, shown_text)
    check('but the value inside it stays hidden',
          'TMRL' not in shown_text.replace('Confirm Details', ''), shown_text)
    check('and stays hidden in what gets sent',
          'TMRL' not in outbound.replace('Confirm Details', ''))
    check('the shorter value inside it can still be revealed',
          engine.reveal_value(f'Seen on {acronym}.', [], nested, acronym)[4] == 'TMRL')

    # The same text hidden under two references: releasing one would contradict
    # the other, which still masks it.
    twice = detector.Vault(namespace='abcdef')
    first = twice.hide('Payment Amount', 'PROJECT', source='model')
    twice.values['__PRIVATE_SCOPE_abcdef_0002__'] = 'Payment Amount'
    twice.kinds['__PRIVATE_SCOPE_abcdef_0002__'] = 'SCOPE'
    twice.sources['__PRIVATE_SCOPE_abcdef_0002__'] = 'model'
    refuses('a value hidden twice is refused',
            lambda: engine.reveal_value(f'On {first}.', [], twice, first))

    # A reference already quoted in an earlier turn: its mapping is what
    # restores that turn's markers, so releasing it would strand them.
    vault, text, ref = prepared()
    earlier = [{'role': 'user', 'content': f'Earlier I mentioned {engine.wire_ref(ref["scope"])}.'},
               {'role': 'assistant', 'content': 'Noted.'}]
    refuses('a reference used in an earlier turn is refused',
            lambda: engine.reveal_value(text, earlier, vault, ref['scope']))

    # A key the model labelled as ordinary text: released if asked for, because
    # the reviewer can see it and the rules only ever guessed at its shape.
    keyed = detector.Vault(namespace='abcdef')
    token = keyed.hide('a3f9c2e81b7d4f6a9c0e2b5d8f1a4c7e', 'VALUE', source='model')
    check('even a key-shaped value is the reviewer\'s call',
          engine.reveal_value(f'Using {token}.', [], keyed, token)[4]
          == 'a3f9c2e81b7d4f6a9c0e2b5d8f1a4c7e')

    # But the values this feature exists for are all revealable.
    for value, kind in (('CVE-2027-1066', 'SCOPE'), ('BW-49201', 'VALUE'),
                        ('ISO 27001', 'SCOPE'), ('WCAG 1.4.3', 'SCOPE'),
                        ('Confirmation', 'PROJECT'), ('General Enquiry', 'PROJECT')):
        fresh = detector.Vault(namespace='abcdef')
        spot = fresh.hide(value, kind, source='model')
        try:
            got = engine.reveal_value(f'Report mentions {spot} once.', [], fresh, spot)[4]
            check(f'{value!r} can be revealed', got == value, got)
        except Blocked as error:
            check(f'{value!r} can be revealed', False, str(error))

    # The defect review caught: a dropped mapping must not let a later turn
    # reissue that number. Without the issue counter the next hide() returns
    # the client's own reference and rebinds it.
    vault, text, ref = prepared()
    candidate = engine.reveal_value(text, [], vault, ref['scope'])[0]
    before = dict(candidate.values)
    minted = candidate.hide('Kestrel Assurance', 'CLIENT', source='review')
    check('a later value gets a fresh reference', minted not in before,
          f'{minted} was already bound to {before.get(minted)!r}')
    check('no existing value was rebound',
          all(candidate.values[existing] == bound for existing, bound in before.items()),
          str(candidate.values))
    check('the revealed number is not reissued', minted != ref['scope'], minted)

    # And that holds across a restart, where the counter comes back from the
    # saved record rather than from the references still present.
    reloaded = detector.Vault(namespace=candidate.namespace)
    reloaded.values.update(candidate.values)
    reloaded.kinds.update(candidate.kinds)
    reloaded.issued = candidate.issued
    again = reloaded.hide('Marram Digital', 'CLIENT', source='review')
    check('a restored vault does not reissue either',
          again not in candidate.values and again != ref['scope'], again)

    # A vault saved before the counter existed has none, so the number is read
    # back off the references themselves.
    older = detector.Vault(namespace='abcdef')
    older.values.update({'__PRIVATE_CLIENT_abcdef_0001__': 'One',
                         '__PRIVATE_CLIENT_abcdef_0002__': 'Two'})
    older.kinds.update({'__PRIVATE_CLIENT_abcdef_0001__': 'CLIENT',
                        '__PRIVATE_CLIENT_abcdef_0002__': 'CLIENT'})
    minted = older.hide('Three', 'CLIENT', source='review')
    check('an older save numbers above its references',
          minted == '__PRIVATE_CLIENT_abcdef_0003__', minted)

    # The original-text pane, where the readable words are and so where a
    # reviewer clicks first. Its highlights are inferred by aligning the two
    # texts, and the alignment anchors on the next literal it can find, so it
    # can hand a click the wrong words: this is the case Codex reproduced.
    vault = detector.Vault(namespace='abcdef')
    outer = vault.hide('Alpha for Beta', 'CLIENT', source='model')
    inner = vault.hide('Gamma', 'CLIENT', source='model')
    staged = f'Start {engine.wire_ref(outer)} for {engine.wire_ref(inner)} end'
    try:
        engine.reveal_value(staged, [], vault, outer, expect='Alpha')
        check('a highlight narrower than its value is refused', False, 'it was released')
    except Blocked as refusal:
        check('a highlight narrower than its value is refused',
              'does not line up' in str(refusal), str(refusal)[:40])
    try:
        engine.reveal_value(staged, [], vault, inner, expect='Beta for Gamma')
        check('a highlight wider than its value is refused', False, 'it was released')
    except Blocked:
        check('a highlight wider than its value is refused', True)
    after = engine.reveal_value(staged, [], vault, outer, expect='Alpha for Beta')[0]
    check('a highlight that matches its value is released',
          outer not in after.values and inner in after.values)
    check('a click from a pane with exact references still needs no highlight',
          engine.reveal_value(staged, [], vault, inner)[4] == 'Gamma')

    print()
    if failures:
        print(f'{len(failures)} check(s) failed: ' + ', '.join(failures))
        return 1
    print('All reveal checks passed.')
    return 0


class RevealTest(unittest.TestCase):
    """So the command the README documents actually exercises these checks."""

    def test_revealing_a_value_is_safe(self):
        self.assertEqual(main(), 0, 'failed: ' + ', '.join(failures))


if __name__ == '__main__':
    sys.exit(main())
