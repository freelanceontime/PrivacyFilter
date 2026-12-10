"""Deterministic-rule regression test: keys, credential values and internal
addresses must never reach the cloud payload, and ordinary report prose must
survive untouched.

Run from the app folder, no test framework needed:

    python tests/secret_rules_test.py

The local model is stubbed out to return nothing, so every pass or failure here
is the regex layer's own doing. That is the layer that has to hold when the
local model misses something, which for keys it reliably does.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import privacy_engine
detector = privacy_engine.detector


def no_model(messages, schema, model=None, endpoint=None):
    return {'entities': []}


# (name, literal, expected kind) - each must be concealed whole, by rule alone.
#
# Issuer-prefixed fixtures carry a self-describing body rather than a realistic
# random one. The rules key on the issuer format and length, not on entropy, so
# a placeholder exercises them exactly as a real key would, and nothing here
# reads as a live credential to a secret scanner. The two AWS values are
# Amazon's own published documentation examples. The unprefixed fixtures below
# them do have to look random: those rules test entropy.
MUST_CONCEAL = [
    ('Stripe secret key', 'sk_live_EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('Stripe webhook secret', 'whsec_EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('OpenAI key', 'sk-proj-EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('Anthropic key', 'sk-ant-EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('AWS access key id', 'AKIAIOSFODNN7EXAMPLE', 'SECRET'),
    ('AWS secret access key', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'SECRET'),
    ('Google API key', 'AIzaEXAMPLEONLYNOTAREALKEYEXAMPLEONLYNO', 'SECRET'),
    ('Google OAuth token', 'ya29.EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('GitHub token', 'ghp_EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('GitHub fine-grained PAT', 'github_pat_EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('GitLab token', 'glpat-EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('Slack bot token', 'xoxb-EXAMPLEONLYNOTAREALKEY', 'SECRET'),
    ('SendGrid key', 'SG.EXAMPLEONLYNOTAREAL.KEYEXAMPLEONLYNOTREAL', 'SECRET'),
    ('Twilio identifier', 'ACdeadbeefdeadbeefdeadbeefdeadbeef', 'SECRET'),
    ('npm token', 'npm_EXAMPLEONLYNOTAREALKEYEXAMPLEONLY', 'SECRET'),
    ('DigitalOcean token', 'dop_v1_deadbeefdeadbeefdeadbeefdeadbeef', 'SECRET'),
    ('Shopify token', 'shpat_deadbeefdeadbeefdeadbeef', 'SECRET'),
    ('Hugging Face token', 'hf_EXAMPLEONLYNOTAREALKEYEXAMPLE', 'SECRET'),
    ('hex client secret', 'a8f93c7d21b64e09f52a781dc309e4b6', 'SECRET'),
    ('SHA-256 digest', '9b74c9897bac770ffc029102a200c5de1640b1a2e0a0f1b3c5d7e9f0a2b4c6d8', 'SECRET'),
    ('opaque session id', 'JSESSIONID9fQm2WvRpLn7Kd4ZcYtHs6Bg', 'SECRET'),
    ('base64 blob', 'eHE5Um0yV3ZScExuN0tkNFpjWXRIczZCZ1JmMVRxTzh3', 'SECRET'),
    ('JWT', 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhZG1pbiJ9.ZmFrZV9zaWduYXR1cmU', 'SECRET'),
    ('internal address and port', '172.19.4.201:1433', 'SCOPE'),
    ('internal address', '192.168.40.12', 'SCOPE'),
]

# A credential value is caught through the label beside it, which is how a
# report writes one. Shape alone cannot find an ordinary human password, so
# these are the labelled forms the rules do cover.
MUST_CONCEAL_LABELLED = [
    ('password, no separator', 'with the password NfsAdmin!2026#Secure, the account',
     'NfsAdmin!2026#Secure'),
    ('password of', 'a database password of NFS_DB_Prod!9284, and an', 'NFS_DB_Prod!9284'),
    ('API key', 'including an API key sk_live_EXAMPLEONLYNOTAREALKEY, an',
     'sk_live_EXAMPLEONLYNOTAREALKEY'),
    ('AWS access key', 'an AWS access key AKIAIOSFODNN7EXAMPLE, an', 'AKIAIOSFODNN7EXAMPLE'),
    ('client secret of', 'an OAuth client secret of a8f93c7d21b64e09f52a781dc309e4b6.',
     'a8f93c7d21b64e09f52a781dc309e4b6'),
    ('quoted password', 'the password was "Tr0ub4dor&3" on first login', 'Tr0ub4dor&3'),
]

# The name in a greeting and under a sign-off. Measured on a real covering
# email: the local model lost both, so neither is left to its judgement.
MUST_CONCEAL_NAMES = [
    ('greeting', 'Hi Rebecca,' + chr(10) + chr(10) + 'Please find the report attached.', 'Rebecca'),
    ('greeting, full name', 'Dear Margaret Ellsworth,' + chr(10) + 'The report is attached.',
     'Margaret Ellsworth'),
    ('good morning', 'Good morning Priya,' + chr(10) + 'As discussed.', 'Priya'),
    ('sign-off', 'Kind regards,' + chr(10) + chr(10) + 'Marcus Thorne' + chr(10) + 'Tester',
     'Marcus Thorne'),
    ('sign-off, one name', 'Thanks,' + chr(10) + 'Rebecca' + chr(10), 'Rebecca'),
    ('sign-off, no comma', 'Regards' + chr(10) + chr(10) + 'Aaron Keller' + chr(10), 'Aaron Keller'),
    ('quoted reply', '> Hi Rebecca,' + chr(10), 'Rebecca'),
]

# Ordinary report prose. None of it may be concealed by a shape rule: a value
# in the vault is masked everywhere in the message and Review can only ever
# hide more, never give a word back.
MUST_SURVIVE = [
    # A greeting that names nobody, and a finding heading whose first word is
    # capitalised by grammar. "Exposed application secrets" once put "Exposed"
    # in the vault as a client name, masking every "exposed" in the email.
    'Hi team,' + chr(10) + 'The report is attached.',
    'Hi All,' + chr(10) + 'Please review the findings.',
    'Hi there,' + chr(10) + 'Please review the findings.',
    'Exposed application secrets were identified in the response.',
    '- Exposed application secrets - Stripe keys were identified.',
    'Internal application logs were reviewed for unauthorised activity.',
    'The exposed configuration file disclosed database credentials.',
    'The password policy requires complexity and rotation every 90 days.',
    'Password reuse across the account self-service portal was observed.',
    "The account holder's name was disclosed in the response body.",
    'Evidence is at src/main/java/com/acme/handlers/SessionController.java line 214.',
    'The NSApplicationDelegateProtocol implementation ignored the callback.',
    'The session token was not rotated after authentication.',
    'API key rotation procedures were not documented anywhere.',
    'An access key management process should be introduced.',
    'The server responded on 127.0.0.1:8080 during local verification.',
    'Public resolver 8.8.8.8 was reachable from the DMZ segment.',
    'Enable MFA for all administrator and system administrator accounts.',
    'The secret management solution was not deployed to production.',
    'The application uses AES-256-GCM with a 12-byte initialisation vector.',
    'A privilege escalation path existed via the administrator role.',
    'The authentication token expires after fifteen minutes of inactivity.',
]

PEM = ('-----BEGIN RSA PRIVATE KEY-----' + chr(10) +
       'MIIBOgIBAAJBAKj34GkxFhD90vcNLYLI' + chr(10) +
       '-----END RSA PRIVATE KEY-----')

failures = []


def check(name, condition, detail=''):
    if condition:
        print('  ok    ' + name)
    else:
        print('  FAIL  ' + name + ((' - ' + detail) if detail else ''))
        failures.append(name)


def conceal(text):
    vault = detector.Vault()
    redacted = detector.redact_text(text, vault, local_call=no_model)
    return vault, redacted


print('Keys and addresses concealed whole, with the right kind:')
for name, literal, kind in MUST_CONCEAL:
    vault, redacted = conceal('The notes record ' + literal + ' in the evidence log.')
    stored = {value.strip(): vault.kinds[ref] for ref, value in vault.values.items()}
    check(name, stored.get(literal) == kind,
          'got ' + repr(stored) if literal not in redacted else 'left in clear')

print()
print('Credential values caught through their label:')
for name, text, literal in MUST_CONCEAL_LABELLED:
    vault, redacted = conceal(text)
    check(name, literal not in redacted, 'left in clear')

print()
print('Names in a greeting or under a sign-off:')
for name, text, literal in MUST_CONCEAL_NAMES:
    vault, redacted = conceal(text)
    stored = {value.strip() for value in vault.values.values()}
    check(name, literal in stored, 'got ' + repr(sorted(stored)))

print()
print('A PEM private key block:')
vault, redacted = conceal('The backup held this key:' + chr(10) + PEM + chr(10) + 'Nothing else.')
check('PEM block', 'MIIBOgIBAAJBAKj34GkxFhD90vcNLYLI' not in redacted, 'left in clear')

print()
print('Ordinary report prose survives:')
for line in MUST_SURVIVE:
    vault, redacted = conceal(line)
    check(line[:58], not vault.values,
          'concealed ' + repr([v for v in vault.values.values()]))

print()
print('Nothing reaches the outbound payload, and the reply restores:')
report = ('The export at https://api.example.com/v2/customers disclosed an API key '
          'sk_live_EXAMPLEONLYNOTAREALKEY, an AWS secret access key '
          'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY, a database at 10.24.16.82:5432 '
          'and a password of NFS_DB_Prod!9284.')
vault = detector.Vault()
candidate, history, redacted, outbound = privacy_engine.prepare(
    report, vault, [], lambda message: None, local_call=no_model)
for literal in ('sk_live_EXAMPLEONLYNOTAREALKEY', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
                '10.24.16.82', 'NFS_DB_Prod!9284'):
    check('absent from payload: ' + literal[:34], literal not in outbound)
reply = 'Summary: ' + ' '.join(privacy_engine.wire_ref(ref) for ref in candidate.values)
restored = privacy_engine.restore(reply, candidate)
check('every value restored', all(value in restored for value in candidate.values.values()))

print()
if failures:
    print('%d failing check(s)' % len(failures))
    sys.exit(1)
print('all checks passed')
