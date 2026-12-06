"""Import bots and secrets from an old setup.

    robutton-import data.json
    robutton-import - < data.json       # from stdin (ansible: secrets never touch the disk)

Only fills what does not exist yet: never overwrites a bot or a secret, and fails without importing
anything if a bot's id or mac is taken by another bot. With "replace_bots": true the list is the
complete list of bots instead: the stored bots are replaced by it (unless they already match).

    {
        "bots": {                          # old db.json: keep the ids, clients address bots by id
            "1": {"mac": "aa:bb:cc:dd:ee:ff", "name": "Licht", "password": "..."}   # password optional
        },
        "login_password_hash": "$2b$...",  # optional, bcrypt (old keyring)
        "jwt_secret_key": "...",           # optional, keeps already issued tokens valid
        "replace_bots": false              # optional, true: "bots" is the complete list
    }
"""
import argparse
import json
import re
import sys

from tinydb.table import Document

from robutton import lookup, secret_store
from robutton.configmodule import SECRETS_PATH, Config

MAC_RE = re.compile(r'^([0-9A-F]{2}:){5}[0-9A-F]{2}$')
KNOWN_KEYS = {'bots', 'login_password_hash', 'jwt_secret_key', 'replace_bots'}


def fail(message: str):
    sys.exit(f'Error: {message}')


def validate(data) -> dict:
    if not isinstance(data, dict):
        fail('expected a JSON object')
    unknown = set(data) - KNOWN_KEYS
    if unknown:
        fail(f'unknown keys: {", ".join(sorted(unknown))} (expected: {", ".join(sorted(KNOWN_KEYS))})')

    bots = {}
    for bot_id, bot in (data.get('bots') or {}).items():
        if not str(bot_id).isdigit() or int(bot_id) < 1:
            fail(f'bot id {bot_id!r} must be a positive number')
        if not isinstance(bot, dict) or not bot.get('mac'):
            fail(f'bot {bot_id}: "mac" is missing')
        # the scanner reports upper-case macs (the old setup stored lower-case ones)
        mac = str(bot['mac']).strip().upper()
        if not MAC_RE.match(mac):
            fail(f'bot {bot_id}: invalid mac {bot["mac"]!r}')
        if mac in (b['mac'] for b in bots.values()):
            fail(f'bot {bot_id}: mac {mac} is listed twice')
        bots[int(bot_id)] = {'mac': mac, 'name': str(bot.get('name') or 'Unknown'), 'password': bot.get('password')}

    pw_hash = data.get('login_password_hash') or None  # empty = not given
    if pw_hash is not None and not re.match(r'^\$2[aby]\$\d\d\$.{53}$', pw_hash):
        fail('login_password_hash is not a bcrypt hash ($2b$12$...)')

    replace_bots = data.get('replace_bots') or False
    if not isinstance(replace_bots, bool):
        fail('replace_bots must be true or false')
    if replace_bots and not bots:
        fail('replace_bots without bots would delete all bots')

    return {'bots': bots, 'login_password_hash': pw_hash, 'jwt_secret_key': data.get('jwt_secret_key') or None,
            'replace_bots': replace_bots}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('file', help='JSON file, - for stdin')
    args = parser.parse_args()

    try:
        if args.file == '-':
            raw = json.load(sys.stdin)
        else:
            with open(args.file, encoding='utf-8') as f:
                raw = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        fail(f'cannot read {args.file}: {e}')
    data = validate(raw)

    imported, skipped = [], []

    if data['replace_bots']:
        wanted = {bot_id: {'mac': bot['mac'], 'name': bot['name']} for bot_id, bot in data['bots'].items()}
        stored = {d.doc_id: dict(d) for d in lookup.db.all()}
        if stored == wanted:
            skipped.append('bots: match the list')
        else:
            removed = [f'bot {i} ({b["name"]}, {b["mac"]})' for i, b in sorted(stored.items()) if wanted.get(i) != b]
            lookup.db.truncate()
            for bot_id, bot in sorted(wanted.items()):
                lookup.db.insert(Document(bot, doc_id=bot_id))
            imported.append(f'bots replaced by the list (removed or changed: {", ".join(removed) or "none"})')

    # a bot whose id or mac is already taken by another bot: imports nothing, the conflict must be
    # resolved by hand (e.g. a bot found by a scan before the import got the id)
    conflicts = []
    for bot_id, bot in sorted(data['bots'].items()):
        label = f'bot {bot_id} ({bot["name"]}, {bot["mac"]})'
        existing = lookup.find_device_by_mac(bot['mac'])
        if existing is None and lookup.db.contains(doc_id=bot_id):
            other = lookup.find_device_by_id(bot_id)
            conflicts.append(f'{label}: id {bot_id} is used by another bot ({other["name"]}, {other["mac"]})')
        elif existing is not None and existing['id'] != bot_id:
            conflicts.append(f'{label}: the mac is stored as bot {existing["id"]}')
    if conflicts:
        fail('conflicts with the bots on the pi, nothing imported:\n  ' + '\n  '.join(conflicts) + '\n'
             f'resolve them in {Config.DB_PATH} (service stopped), or set replace_bots, then run again')

    for bot_id, bot in sorted(data['bots'].items()):
        label = f'bot {bot_id} ({bot["name"]})'
        if lookup.find_device_by_mac(bot['mac']) is None:
            lookup.db.insert(Document({'mac': bot['mac'], 'name': bot['name']}, doc_id=bot_id))
            imported.append(label)
        else:
            skipped.append(f'{label}: exists')

        if bot['password']:
            if secret_store.get_bot_password(bot['mac']) is None:
                secret_store.set_bot_password(bot['mac'], bot['password'])
                imported.append(f'password of bot {bot_id}')
            else:
                skipped.append(f'password of bot {bot_id}: exists')

    for key in ('login_password_hash', 'jwt_secret_key'):
        if data[key]:
            if secret_store.get(key) is None:
                secret_store.set(key, data[key])
                imported.append(key)
            else:
                skipped.append(f'{key}: exists')

    print(f'Imported into {Config.DB_PATH} / {SECRETS_PATH}: {", ".join(imported) or "nothing"}')
    if skipped:
        print('Skipped (never overwritten): ' + '; '.join(skipped))


if __name__ == '__main__':
    main()
