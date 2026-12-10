#!/usr/bin/env python3
"""The sidebar must list chats newest first, across a restart.

Saved chats are restored in filename order, which is chat-id order and says
nothing about age. Each one used to be stamped with the same monotonic instant
as it loaded, and the listing sorted on that, so a restart silently reordered
the sidebar by id. These checks pin the wall clock as the ordering key, and pin
the two ways ordering by a stored field can go wrong: a status poll must not
promote a chat, and one malformed timestamp in chats/ must not be able to take
the whole listing down with it.

Framework-free, and operates only on a temporary directory. Also exposed as a
unittest case so `python -m unittest discover -s tests -p "*_test.py"` runs it.
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server

failures = []


def check(label, condition, detail=''):
    if condition:
        print(f'  ok   {label}')
    else:
        print(f'  FAIL {label}' + (f' -- {detail}' if detail else ''))
        failures.append(label)


def write_saved(directory, chat_id, saved_at, text):
    """One saved chat on disk, as remember() writes it."""
    record = {
        'schema': server.SCHEMA, 'id': chat_id, 'saved_at': saved_at,
        'messages': [{'role': 'user', 'text': text}],
        'history': [], 'review': False,
        'vault': {'values': {}, 'kinds': {}, 'namespace': 'abc123', 'sources': {}},
    }
    (directory / (chat_id + '.json')).write_text(json.dumps(record), encoding='utf-8')


# The local boundary in server.py only answers the real page: the right host,
# and for writes an Origin and the X-Private-Chat header.
BASE = 'http://127.0.0.1:8787'
WRITE_HEADERS = {'Origin': BASE, 'X-Private-Chat': '1'}


def get(client, path):
    return client.get(BASE + path)


def post(client, path, payload=None):
    return client.post(BASE + path, json=payload or {}, headers=WRITE_HEADERS)


def listing(client):
    return get(client, '/api/chats').get_json()['chats']


def listed_ids(client):
    return [chat['id'] for chat in listing(client)]


def main():
    del failures[:]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        server.CHATS_DIR = directory
        now = time.time()

        # Filename order is deliberately the opposite of age order: 'aaa' is
        # the oldest, 'zzz' the newest. Sorting by anything derived from the
        # filename, or from when the file happened to load, gets this wrong.
        write_saved(directory, 'aaa_oldest', now - 9000, 'three hours ago')
        write_saved(directory, 'mmm_middle', now - 3600, 'an hour ago')
        write_saved(directory, 'zzz_newest', now - 60, 'a minute ago')

        server.chats.clear()
        server.restore_saved_chats()
        check('all three saved chats restored', len(server.chats) == 3,
              f'restored {sorted(server.chats)}')

        client = server.app.test_client()
        order = listed_ids(client)
        check('newest saved chat is first after a restart',
              order == ['zzz_newest', 'mmm_middle', 'aaa_oldest'], f'got {order}')

        # A chat restored from disk is ordered by when it was last saved, not
        # by when the process happened to read it off disk.
        stamps = [server.chats[chat_id]['updated'] for chat_id in order]
        check('restored chats keep distinct wall-clock stamps',
              len(set(stamps)) == 3 and stamps == sorted(stamps, reverse=True),
              f'got {stamps}')

        # A brand new chat belongs at the top, above everything restored.
        created = post(client, '/api/chats').get_json()['id']
        order = listed_ids(client)
        check('a new chat is listed first', order[0] == created, f'got {order}')
        check('the new chat is listed with a wall-clock stamp the page can sort on',
              isinstance(listing(client)[0]['updated'], float))

        # The page polls every chat that is waiting for a reply. Those are
        # GETs, and they must not reorder the sidebar underneath the person:
        # a background chat would climb over the one they had just started on
        # nothing but its own status requests.
        time.sleep(0.01)
        polled = get(client, '/api/chats/aaa_oldest')
        check('an older chat can still be read', polled.status_code == 200,
              f'status {polled.status_code}')
        order = listed_ids(client)
        check('a status poll does not promote a chat', order[0] == created, f'got {order}')

        # Something that changes the chat does promote it. owned() is the one
        # place that decides, so the rule is checked there, under a write.
        before = server.chats['aaa_oldest']['updated']
        time.sleep(0.01)
        with server.app.test_request_context(BASE + '/api/chats/aaa_oldest', method='POST'):
            server.owned('aaa_oldest')
        check('a write promotes a chat', server.chats['aaa_oldest']['updated'] > before,
              f"{before} -> {server.chats['aaa_oldest']['updated']}")
        order = listed_ids(client)
        check('the written chat is now first', order[0] == 'aaa_oldest', f'got {order}')

        # The monotonic clock is still what the idle sweep reads, so it must
        # not have been replaced by the wall clock.
        check('touched is still monotonic, for the idle sweep',
              server.chats['aaa_oldest']['touched'] < time.time() / 2,
              f"touched={server.chats['aaa_oldest']['touched']}")

        # One hand-edited or half-written file must not cost the listing.
        # Sorting on a stored field is new, and a string next to a float used
        # to raise straight out of /api/chats, which showed an empty sidebar.
        write_saved(directory, 'bad_string', 'not a number', 'malformed')
        write_saved(directory, 'bad_quoted', str(now - 120), 'quoted number')
        server.chats.clear()
        server.restore_saved_chats()
        response = get(client, '/api/chats')
        check('a malformed saved_at does not break the listing',
              response.status_code == 200, f'status {response.status_code}')
        if response.status_code == 200:
            ids = [chat['id'] for chat in response.get_json()['chats']]
            check('every chat is still listed', len(ids) == 5, f'got {ids}')
            check('the unreadable timestamp sorts last', ids[-1] == 'bad_string', f'got {ids}')
            # A quoted number is still a number, so it keeps its real place.
            check('a numeric string is read as a timestamp',
                  ids.index('bad_quoted') == 1, f'got {ids}')

        # Nothing was written outside the temporary directory.
        names = sorted(p.name for p in directory.glob('*.json'))
        check('no stray files written', names == [
            'aaa_oldest.json', 'bad_quoted.json', 'bad_string.json',
            'mmm_middle.json', 'zzz_newest.json'], f'found {names}')

    print()
    if failures:
        print(f'{len(failures)} check(s) failed: ' + ', '.join(failures))
        return 1
    print('All chat ordering checks passed.')
    return 0


class ChatOrderTest(unittest.TestCase):
    """So the command the README documents actually exercises these checks."""

    def test_chats_are_ordered_newest_first(self):
        self.assertEqual(main(), 0, 'failed: ' + ', '.join(failures))


if __name__ == '__main__':
    sys.exit(main())
