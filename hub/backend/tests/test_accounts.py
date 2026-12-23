"""Passwords, two-step sign-in and household members."""

import asyncio
import sys
import time

import httpx
from conftest import PASSWORD, until

from custodian.sim import SimAlert, SimPhone
from custodian.two_step import STEP, matching_step, totp

OTHER = "another long password"


def browser(live):
    return httpx.AsyncClient(base_url=live.url)


async def post(client, path, **body):
    response = await client.post(f"/api{path}", json=body)
    if "csrf_token" in response.text:
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response


def code_now(key, offset=0):
    return totp(key, int(time.time()) // STEP + offset)


def test_totp_matches_the_rfc():
    key = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # The RFC's test key, "12345678901234567890".
    for seconds, code in ((59, "287082"), (1111111109, "081804"), (2000000000, "279037"), (20000000000, "353130")):
        assert totp(key, seconds // STEP) == code
    step = int(time.time()) // STEP
    assert matching_step(key, totp(key, step - 1), 0) == step - 1
    assert matching_step(key, totp(key, step - 1), step - 1) is None
    assert matching_step(key, totp(key, step - 5), 0) is None
    assert matching_step(key, "é" * 6, 0) is None


async def test_two_step_sign_in(live):
    await live.setup()
    assert (await post(live.client, "/account/two-step", password="wrong")).status_code == 403
    setup = await live.call("POST", "/account/two-step", json={"password": PASSWORD})
    key = setup["key"]
    assert setup["qr"].startswith("data:image/svg+xml;base64,")
    assert key.encode() not in b"".join(p.read_bytes() for p in live.settings.data_dir.glob("custodian.db*"))
    async with browser(live) as client:  # It isn't on before the first code.
        assert (await post(client, "/login", username="me", password=PASSWORD)).status_code == 200
    assert (await post(live.client, "/account/two-step/confirm", code="000000")).status_code == 403
    used = code_now(key)
    recovery = (await live.call("POST", "/account/two-step/confirm", json={"code": used}))["recovery_codes"]
    assert len(set(recovery)) == 8

    async with browser(live) as client:
        login = {"username": "me", "password": PASSWORD}
        assert (await post(client, "/login", **{**login, "password": "nope"}, code=code_now(key, 1))).status_code == 401
        asked = await post(client, "/login", **login)
        assert asked.status_code == 403 and "authenticator" in asked.json()["detail"]
        assert (await post(client, "/login", **login, code=used)).status_code == 403  # Once only.
        assert (await post(client, "/login", **login, code=code_now(key, 1))).status_code == 200
        assert (await post(client, "/login", **login, code=recovery[0].lower())).status_code == 200
        assert (await post(client, "/login", **login, code=recovery[0])).status_code == 403
    account = await live.call("GET", "/account")
    assert account == {"two_step": True, "recovery_codes": 7, "other_sessions": 3}
    await live.call("POST", "/account/two-step/off", json={"password": PASSWORD})
    async with browser(live) as client:
        assert (await post(client, "/login", **login)).status_code == 200


async def test_changing_the_password_signs_out_other_browsers(live):
    await live.setup()
    async with browser(live) as client:
        await post(client, "/login", username="me", password=PASSWORD)
        assert (await client.get("/api/me")).status_code == 200
        body = {"password": PASSWORD, "new_password": OTHER}
        await live.call("POST", "/account/password", json=body)
        assert (await client.get("/api/me")).status_code == 401
        assert (await post(client, "/login", username="me", password=PASSWORD)).status_code == 401
        assert (await post(client, "/login", username="me", password=OTHER)).status_code == 200
        await live.call("DELETE", "/account/other-sessions")
        assert (await client.get("/api/me")).status_code == 401
    await live.call("GET", "/me")


async def test_household(live, phone):
    await live.setup()
    await phone.add(SimAlert("com.example.a", "Mine"))
    await live.relay(phone)
    await live.alerts(1)
    invite = (await live.call("POST", "/household/invites"))["code"]
    async with browser(live) as client:
        new = {"username": "sam", "password": OTHER, "timezone": "UTC"}
        assert (await post(client, "/join", **new, code="WRONG-CODES")).status_code == 403
        assert (await post(client, "/join", **new, code=invite)).status_code == 200
        assert (await post(client, "/join", **{**new, "username": "x"}, code=invite)).status_code == 403
        me = (await client.get("/api/me")).json()
        assert me["role"] == "member"
        for method, path in (("GET", ""), ("POST", "/invites"), ("DELETE", "/someone"), ("POST", "/someone/reset")):
            assert (await client.request(method, f"/api/household{path}")).status_code == 403
        assert [(await client.get(f"/api/{x}")).json() for x in ("alerts", "phones", "relays", "rules")] == [[]] * 4

        # Sam connects a phone of their own.
        admin, live.client = live.client, client
        theirs = SimPhone(name="Sam's", peer_id="sam")
        await theirs.add(SimAlert("com.example.b", "Private"))
        relay = await live.relay(theirs)
        await live.alerts(1)
        live.client = admin
        assert [a["title"] for a in await live.call("GET", "/alerts")] == ["Mine"]

        rows = {r["username"]: r for r in await live.call("GET", "/household")}
        assert rows["sam"]["phones"] == 1 and rows["me"]["role"] == "admin"
        assert (await live.client.delete(f"/api/household/{rows['me']['id']}")).status_code == 409

        # A forgotten password.
        code = (await live.call("POST", f"/household/{rows['sam']['id']}/reset"))["code"]
        assert (await post(client, "/join", **{**new, "username": "y"}, code=code)).status_code == 403
        code = (await live.call("POST", f"/household/{rows['sam']['id']}/reset"))["code"]
        assert (await post(client, "/reset-password", code=code, password="a third password")).status_code == 200
        assert (await client.get("/api/me")).json()["username"] == "sam"

        await live.call("DELETE", f"/household/{rows['sam']['id']}")
        assert (await client.get("/api/me")).status_code == 401
        await until(lambda: relay.hub_id not in live.hub.relays)
        assert {a.title for a in live.hub.book.alerts.values()} == {"Mine"}
        assert list(live.hub.phones) == [phone.hub_id]


async def test_reset_from_the_command_line(live):
    await live.setup()
    env = {"CUSTODIAN_DATA_DIR": str(live.settings.data_dir), "CUSTODIAN_SECRET_KEY": live.settings.secret_key}
    for name, status in (("nobody", 1), ("me", 0)):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "custodian", "reset-password", name, env=env, stdout=asyncio.subprocess.PIPE
        )
        output = (await process.communicate())[0].decode()
        assert process.returncode == status
    async with browser(live) as client:
        code = output.split()[1]
        assert (await post(client, "/reset-password", code=code, password=OTHER)).status_code == 200
