"""Utility script to set the password required to receive a bearer token.

    robutton-login-password                      # interactive
    robutton-login-password --invalidate-tokens  # also rotate the jwt secret (all tokens invalid)
    ROBUTTON_LOGIN_PASSWORD=... robutton-login-password --from-env  # non-interactive (ansible)
    robutton-login-password --check              # exit code 1 if no password is set
"""
import argparse
import getpass
import os
import sys

import bcrypt

from robutton import secret_store
from robutton.configmodule import SECRETS_PATH


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--from-env', action='store_true', help='read the password from ROBUTTON_LOGIN_PASSWORD')
    parser.add_argument('--invalidate-tokens', action='store_true', help='rotate the jwt secret')
    parser.add_argument('--check', action='store_true', help='only check if a password is set')
    args = parser.parse_args()

    if args.check:
        sys.exit(0 if secret_store.get('login_password_hash') else 1)

    if args.from_env:
        pw = os.environ.get('ROBUTTON_LOGIN_PASSWORD', '')
    else:
        pw = getpass.getpass(prompt='Login Password (required for receiving bearer token): ')
    if not pw:
        sys.exit('Error: empty password')

    # bcrypt only uses the first 72 bytes (and bcrypt>=5 raises on longer input), same as in app.py
    pw_hash = bcrypt.hashpw(pw.encode('utf-8')[:72], bcrypt.gensalt(rounds=12)).decode('utf-8')
    secret_store.set('login_password_hash', pw_hash)

    invalidate = args.invalidate_tokens
    if not invalidate and not args.from_env:
        invalidate = input("Do you want to invalidate all login tokens? (y/n): ").lower().strip()[:1] == "y"
    if invalidate:
        print("Deleting jwt secret...")
        secret_store.delete('jwt_secret_key')

    print(f"Changes applied to {SECRETS_PATH}. Restart the webserver (e.g. systemctl restart robutton) for them to become active.")


if __name__ == '__main__':
    main()
