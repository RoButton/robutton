"""End-to-end tests against a deployed pi: https -> nginx -> gunicorn -> bluetooth -> bot.

Skipped unless a pi is given:

    scp <pi>:/etc/ssl/certs/pi-switchbot.crt ~/pi.crt    # the pi's certificate, pinned (keep it outside the repo)
    uv run pytest -v --url=https://raspberrypi.local --cert=~/pi.crt                        # login, auth, scan
    uv run pytest -v -s --url=https://raspberrypi.local --cert=~/pi.crt --bot-id=1           # + a real bot

Write the options with "=": pytest reads them only after loading this file, before that it would
take a path given as "--cert ~/pi.crt" for a test path (and not find this file).

With --bot-id the bot tests run too: they move the bot and ask you to confirm what it did (y/n,
needs -s). The bot's name, mode, hold time and timers are restored after the run. The password
test only runs with --bot-password (the bot's password as stored on the pi): it changes it and back.
"""

import getpass
import json
import os
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

import pytest

BASE = "/switchbot/api/v1"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("robutton e2e tests (against a deployed pi)")
    group.addoption("--url", help="base url of the pi, e.g. https://raspberrypi.local (enables the tests)")
    group.addoption("--cert", help="the pi's certificate (pinned): scp <pi>:/etc/ssl/certs/pi-switchbot.crt .")
    group.addoption("--login-password", help="api login password (asked for if not given)")
    group.addoption("--bot-id", type=int, help="id of a bot to test (enables the bot tests, ids: GET /bots)")
    group.addoption("--bot-password", help="the bot's password as stored on the pi (enables the password test)")


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("--bot-id") is not None and config.getoption("capture") != "no":
        raise pytest.UsageError("the bot tests ask for confirmations: run pytest with -s")


class Api:
    """minimal json client for the robutton api, the pi's certificate pinned"""

    def __init__(self, url: str, cert: str):
        context = ssl.create_default_context(cafile=os.path.expanduser(cert))  # "~" after "=": not expanded by the shell
        # python >= 3.13 also requires CA extensions from a trusted certificate, which an older
        # self-signed one may not have: the certificate is pinned, the exact match is enough
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        self.url = url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
        self.token: str | None = None

    def request(self, method: str, path: str, body: Any = None, prefix: str = BASE) -> tuple[int, Any]:
        """(status, parsed json); path is below the api prefix; the bluetooth endpoints can take a while"""
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.url + prefix + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=90) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        return status, json.loads(raw) if raw else None

    def __call__(self, method: str, path: str, body: Any = None, expect: int = 200) -> Any:
        """a request that must succeed with the expected status"""
        status, result = self.request(method, path, body)
        assert status == expect, f"{method} {path}: {status} {result}"
        return result

    def login(self, password: str) -> tuple[int, Any]:
        return self.request("POST", "/login", {"name": "e2e-tests", "password": password})


@pytest.fixture(scope="session")
def url(pytestconfig: pytest.Config) -> str:
    value: str | None = pytestconfig.getoption("--url")
    if not value:
        pytest.skip("e2e test: pass --url https://<pi> --cert <pi.crt> to run")
    return value


@pytest.fixture(scope="session")
def anonymous(pytestconfig: pytest.Config, url: str) -> Api:
    """client without a token"""
    cert: str | None = pytestconfig.getoption("--cert")
    if not cert:
        raise pytest.UsageError("--cert is required: scp <pi>:/etc/ssl/certs/pi-switchbot.crt pi.crt")
    return Api(url, cert)


@pytest.fixture(scope="session")
def api(pytestconfig: pytest.Config, url: str, anonymous: Api) -> Api:
    """client with a valid token"""
    password = pytestconfig.getoption("--login-password") or getpass.getpass(f"\napi login password for {url}: ")
    client = Api(url, pytestconfig.getoption("--cert"))
    status, result = client.login(password)
    assert status == 201, f"login failed: {status} {result}"
    client.token = result["token"]
    return client


@pytest.fixture(scope="session")
def bot(pytestconfig: pytest.Config, api: Api) -> Iterator[int]:
    """id of the bot under test; its name, mode, hold time and timers are restored after the run"""
    bot_id: int | None = pytestconfig.getoption("--bot-id")
    if bot_id is None:
        pytest.skip("bot test: pass --bot-id <id> (and -s) to run, ids: GET /bots")
    settings = api("GET", f"/bot/{bot_id}")
    timers = api("GET", f"/bot/{bot_id}/timers")
    print(f"\nbot {bot_id} before the tests: {settings}, timers: {timers}")

    yield bot_id

    print(f"\nrestoring bot {bot_id}")
    api("PATCH", f"/bot/{bot_id}", {  # a mode change deletes the timers: they are restored after it
        "name": settings["name"], "hold_seconds": settings["hold_seconds"],
        "dual_state_mode": settings["dual_state_mode"], "inverse_direction": settings["inverse_direction"]})
    for timer in timers:
        api("POST", f"/bot/{bot_id}/timers", {k: timer[k] for k in ("action", "enabled", "weekdays", "hour", "min")},
            expect=201)


@pytest.fixture(scope="session")
def bot_password(pytestconfig: pytest.Config) -> str:
    value: str | None = pytestconfig.getoption("--bot-password")
    if not value:
        pytest.skip("password test: pass --bot-password <the bot's password stored on the pi>")
    return value


@pytest.fixture
def confirm() -> Callable[[str], None]:
    """ask the person running the tests whether the bot did what was expected"""
    def ask(question: str) -> None:
        answer = ""
        while answer not in ("y", "n"):
            answer = input(f"\n  >>> {question} [y/n] ").strip().lower()
        if answer == "n":
            pytest.fail(f"not confirmed: {question}", pytrace=False)
    return ask
