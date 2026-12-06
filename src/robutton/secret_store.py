"""Minimal secret storage: a single JSON file only readable by the service user.

Replaces python-keyring (with the keyrings.alt PlaintextKeyring backend), which stored the same
secrets unencrypted as well. Security relies on file permissions (0600) and the service user.

File layout:
    {
        "jwt_secret_key": "...",
        "login_password_hash": "...",   # bcrypt
        "bot_passwords": {"<MAC, upper-case>": "..."}
    }
"""
import json
import os
import tempfile
import threading

from robutton.configmodule import SECRETS_PATH

_lock = threading.Lock()


def _load() -> dict:
    try:
        with open(SECRETS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save(data: dict) -> None:
    directory = os.path.dirname(os.path.abspath(SECRETS_PATH))
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".secrets-")  # created with mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, SECRETS_PATH)  # atomic: never leaves a half written file
    except BaseException:
        os.unlink(tmp_path)
        raise


def get(name: str):
    with _lock:
        return _load().get(name)


def set(name: str, value) -> None:  # pylint: disable=redefined-builtin
    with _lock:
        data = _load()
        data[name] = value
        _save(data)


def delete(name: str) -> None:
    with _lock:
        data = _load()
        if data.pop(name, None) is not None:
            _save(data)


def get_bot_password(mac: str):
    with _lock:
        return _load().get("bot_passwords", {}).get(mac.upper())


def set_bot_password(mac: str, password: str) -> None:
    if not password:
        raise ValueError("empty bot password")
    with _lock:
        data = _load()
        data.setdefault("bot_passwords", {})[mac.upper()] = password
        _save(data)
