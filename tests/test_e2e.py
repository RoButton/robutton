"""End-to-end tests against a deployed pi, see conftest.py."""

from collections.abc import Callable
from typing import Any

Confirm = Callable[[str], None]
TIMER = {"action": "press", "enabled": True, "weekdays": [1, 3, 5], "hour": 6, "min": 45}


# --- server (no bot needed) -----------------------------------------------------------------

def test_openapi_spec(anonymous: Any) -> None:
    status, spec = anonymous.request("GET", "/doc/openapi.json", prefix="")
    assert status == 200
    assert "/switchbot/api/v1/bot/{bot_id}/actions" in spec["paths"]


def test_token_required(anonymous: Any) -> None:
    assert anonymous.request("GET", "/bots")[0] == 401


def test_login(api: Any) -> None:
    assert api.token  # the api fixture logged in
    assert api.login("certainly-not-the-password")[0] == 400


def test_scan(api: Any) -> None:
    bots = api("GET", "/bots")
    print(f"\n  bots in range: {bots}")
    assert all({"id", "mac", "name"} <= set(b) for b in bots)


# --- bot (with --bot): moves the bot, asks for confirmation ---------------------------------

def test_scan_finds_bot(api: Any, bot: int) -> None:
    assert bot in [b["id"] for b in api("GET", "/bots")]


def test_get_settings(api: Any, bot: int) -> None:
    settings = api("GET", f"/bot/{bot}")
    print(f"\n  settings: {settings}")
    assert settings["id"] == bot
    assert 0 <= settings["battery"] <= 100


def test_press(api: Any, bot: int, confirm: Confirm) -> None:
    api("PATCH", f"/bot/{bot}", {"dual_state_mode": False, "inverse_direction": False, "hold_seconds": 0})
    api("POST", f"/bot/{bot}/actions", {"action": "press"}, expect=204)
    confirm("Did the arm press and retract right away?")


def test_switch(api: Any, bot: int, confirm: Confirm) -> None:
    api("PATCH", f"/bot/{bot}", {"dual_state_mode": True, "inverse_direction": False})
    api("POST", f"/bot/{bot}/actions", {"action": "turn_on"}, expect=204)
    confirm("Did the arm extend (switch on) and stay there?")
    api("POST", f"/bot/{bot}/actions", {"action": "turn_off"}, expect=204)
    confirm("Did the arm retract (switch off)?")


def _timers(api: Any, bot: int) -> list[tuple]:
    return [(t["id"], t["action"], t["enabled"], t["hour"], t["min"]) for t in api("GET", f"/bot/{bot}/timers")]


def test_timers(api: Any, bot: int) -> None:
    """add, change one, change several, delete: each step read back from the bot"""
    api("PATCH", f"/bot/{bot}", {"dual_state_mode": False, "inverse_direction": False})  # deletes all timers
    assert _timers(api, bot) == []

    api("POST", f"/bot/{bot}/timers", TIMER, expect=201)
    api("POST", f"/bot/{bot}/timers", {**TIMER, "hour": 7, "action": "turn_on"}, expect=201)
    api("POST", f"/bot/{bot}/timers", {**TIMER, "hour": 8, "enabled": False}, expect=201)
    assert _timers(api, bot) == [(0, "press", True, 6, 45), (1, "turn_on", True, 7, 45), (2, "press", False, 8, 45)]

    api("PATCH", f"/bot/{bot}/timer/1", {"hour": 21, "min": 5})
    api("PATCH", f"/bot/{bot}/timers", [{"id": 0, "enabled": False}, {"id": 2, "enabled": True}])
    assert _timers(api, bot) == [(0, "press", False, 6, 45), (1, "turn_on", True, 21, 5), (2, "press", True, 8, 45)]

    api("DELETE", f"/bot/{bot}/timer/0", expect=204)
    assert _timers(api, bot) == [(0, "turn_on", True, 21, 5), (1, "press", True, 8, 45)]


def test_bot_password(api: Any, bot: int, bot_password: str) -> None:
    """change the password on the bot, use it, change it back"""
    api("PUT", f"/bot/{bot}/password", {"new_password": "robutton-test-pw"}, expect=204)
    try:
        api("GET", f"/bot/{bot}")  # works: the pi stored the new password
    finally:
        api("PUT", f"/bot/{bot}/password", {"new_password": bot_password, "current_password": "robutton-test-pw"},
            expect=204)
    api("GET", f"/bot/{bot}")
