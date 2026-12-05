"""Import bots and secrets from an old setup.

    robutton-import data.json
    robutton-import - < data.json       # from stdin (ansible: secrets never touch the disk)

Only fills what does not exist yet: never overwrites a bot (same id or mac) or a secret.

    {
        "bots": {                          # old db.json: keep the ids, clients address bots by id
            "1": {"mac": "aa:bb:cc:dd:ee:ff", "name": "Licht", "password": "..."}   # password optional
        },
        "login_password_hash": "$2b$...",  # optional, bcrypt (old keyring)
        "jwt_secret_key": "..."            # optional, keeps already issued tokens valid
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
KNOWN_KEYS = {'bots', 'login_password_hash', 'jwt_secret_key'}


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

    return {'bots': bots, 'login_password_hash': pw_hash, 'jwt_secret_key': data.get('jwt_secret_key') or None}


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

    for bot_id, bot in sorted(data['bots'].items()):
        label = f'bot {bot_id} ({bot["name"]})'
        existing = lookup.find_device_by_mac(bot['mac'])
        if existing is None and lookup.db.contains(doc_id=bot_id):
            skipped.append(f'{label}: id {bot_id} is used by another bot')
            continue
        if existing is None:
            lookup.db.insert(Document({'mac': bot['mac'], 'name': bot['name']}, doc_id=bot_id))
            imported.append(label)
        elif existing['id'] != bot_id:
            skipped.append(f'{label}: mac already stored as bot {existing["id"]}')
            continue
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
