"""End-to-end tests: a real hub, real WebSockets, pretend phones."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from conftest import PASSWORD, LiveHub, until
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from custodian import engine
from custodian.app import create_app
from custodian.config import Settings
from custodian.db import Base
from custodian.sim import SimAlert, SimPhone

LOSEIT = {"field": "app_id", "value": "com.fitnow.loseit"}


def loseit(title="Log dinner", **extra):
    return SimAlert("com.fitnow.loseit", title, "Don't forget!", app_name="Lose It!", **extra)


def database_bytes(live):
    return b"".join(path.read_bytes() for path in live.settings.data_dir.glob("custodian.db*"))


async def test_two_relays_and_two_phones(live):
    await live.setup()
    a, b = SimPhone(name="A"), SimPhone(name="B")
    await a.add(loseit())
    await b.add(loseit())
    first, second = await live.relay(a, b), await live.relay(a, b)
    alerts = await live.alerts(2)
    assert {x["phone_name"] for x in alerts} == {"A", "B"}
    assert all(len(x.bindings) == 2 for x in live.hub.book.alerts.values())

    await live.rule("dismiss_now", [LOSEIT], phone_id=a.hub_id)
    remaining = await live.alerts(1)
    assert remaining[0]["phone_name"] == "B" and a.alerts == []
    assert len(first.dismissals) + len(second.dismissals) == 1


async def test_strongest_relay_goes_first_and_failure_moves_on(live, phone):
    await live.setup()
    await phone.add(loseit())
    far, near = await live.relay(phone, rssi=-90), await live.relay(phone, rssi=-40)
    near.silent = True
    await until(lambda: all(len(a.bindings) == 2 for a in live.hub.book.alerts.values()))
    alert = (await live.alerts(1))[0]
    await live.call("POST", f"/alerts/{alert['id']}/dismiss")
    await live.alerts(0)
    assert len(far.dismissals) == 1 and near.dismissals == []


async def test_uid_gone_asks_for_a_resync_and_does_not_fail_over(live, phone):
    await live.setup()
    alert = await phone.add(loseit())
    far, near = await live.relay(phone, rssi=-90), await live.relay(phone, rssi=-40)
    near.refuse_with = "uid_gone"
    await until(lambda: all(len(a.bindings) == 2 for a in live.hub.book.alerts.values()))
    before = near.resyncs
    live.hub.relays[near.hub_id].resynced.clear()
    row = (await live.alerts(1))[0]
    response = await live.client.post(f"/api/alerts/{row['id']}/dismiss")
    assert response.status_code == 502 and "uid gone" in response.text
    await until(lambda: near.resyncs == before + 1)
    assert far.dismissals == [] and phone.alerts == [alert]


async def test_ttl_counts_from_when_the_phone_got_the_alert(live, phone):
    await live.setup()
    await phone.add(loseit("Old"), age=timedelta(hours=19))
    await phone.add(loseit("Fresh"), age=timedelta(hours=1))
    await live.rule("dismiss_after_ttl", [LOSEIT], ttl_minutes=18 * 60)
    relay = await live.relay(phone)
    assert [a["title"] for a in await live.alerts(1)] == ["Fresh"]
    assert relay.dismissals == [("com.fitnow.loseit", "Old")]


async def test_dry_run_is_the_default_and_dismisses_nothing(live, phone):
    await live.setup(live=False)
    await live.rule("dismiss_now", [LOSEIT])
    await phone.add(loseit())
    relay = await live.relay(phone)
    await until(live.alerts, lambda a: a and a[0]["dry_run_logged"])
    assert relay.dismissals == []
    await live.call("PATCH", "/settings", json={"global_dry_run": False})
    await live.alerts(0)
    assert len(relay.dismissals) == 1


async def test_calls_and_unknown_labels_are_never_dismissed(live, phone):
    await live.setup()
    await live.call("PATCH", "/settings", json={"dismiss_labels": ["Clear", "Decline"]})
    await live.rule("dismiss_now")
    await phone.add(SimAlert("com.apple.mobilephone", "Mom", category=1, negative_label="Decline"))
    await phone.add(SimAlert("com.example.mail", "Mail", negative_label="Delete"))
    await phone.add(SimAlert("com.example.none", "No action", negative_label=None))
    relay = await live.relay(phone)
    for alert in await live.alerts(3):
        assert alert["dismiss_block"] and alert["decision"]["action"] == "keep"
        response = await live.client.post(f"/api/alerts/{alert['id']}/dismiss")
        assert response.status_code == 409
    assert relay.dismissals == []


async def test_privacy_blocks_rules_but_not_the_user(live, phone):
    await live.setup()
    await live.rule("dismiss_now")
    await phone.add(SimAlert("com.apple.MobileSMS", "Sam", "Dinner?", category=4))
    await live.relay(phone)
    alert = (await live.alerts(1))[0]
    assert "privacy" in alert["decision"]["reason"]
    await live.call("POST", f"/alerts/{alert['id']}/dismiss")
    await live.alerts(0)


async def test_text_only_reaches_disk_when_allowed(live, phone):
    await live.setup(history_enabled=True)
    policy = {"scope": "app", "key": "com.example.meta", "storage": "metadata_only"}
    await live.call("PUT", "/privacy", json=policy)
    await phone.add(SimAlert("com.google.Authenticator", "CODE-SECRET-1", "MSG-SECRET-1"))
    await phone.add(SimAlert("com.example.meta", "META-SECRET-2", "MSG-SECRET-2"))
    await phone.add(SimAlert("com.example.open", "OPEN-3", "OPEN-MSG-3"))
    await live.relay(phone)
    assert len([a for a in await live.alerts(3) if a["title"]]) == 3  # All are visible while live.
    stored = database_bytes(live)
    assert b"OPEN-MSG-3" in stored
    assert b"SECRET" not in stored and b"com.google.Authenticator" in stored  # Only as a policy.
    history = await live.call("GET", "/history")
    assert {h["app_id"]: h["title"] for h in history} == {"com.example.meta": None, "com.example.open": "OPEN-3"}


async def test_without_history_no_text_reaches_disk(live, phone):
    await live.setup(history_enabled=False)
    await phone.add(SimAlert("com.example.open", "TITLE-SECRET", "BODY-SECRET"))
    await live.relay(phone)
    await live.alerts(1)
    assert b"SECRET" not in database_bytes(live) and await live.call("GET", "/history") == []


async def test_stricter_storage_removes_what_was_saved(live, phone):
    await live.setup(history_enabled=True)
    await phone.add(SimAlert("com.example.open", "Title", "Body"))
    await live.relay(phone)
    await until(lambda: live.call("GET", "/history"))
    await live.call("PUT", "/privacy", json={"scope": "app", "key": "com.example.open", "storage": "none"})
    assert await live.call("GET", "/history") == []


async def test_history_records_how_alerts_ended(live, phone):
    await live.setup(history_enabled=True)
    await live.rule("archive_to_digest", [LOSEIT])
    news = await phone.add(SimAlert("com.cnn.iphone", "News"))
    await phone.add(loseit())
    await live.relay(phone)
    await live.alerts(1)
    await phone.remove(news)
    await live.alerts(0)
    rows = await until(lambda: live.call("GET", "/history"), lambda h: all(r["resolved_at"] for r in h))
    assert {r["app_id"]: (r["resolution"], r["digest"]) for r in rows} == {
        "com.cnn.iphone": ("ios_cleared", False),
        "com.fitnow.loseit": ("auto_dismissed", True),
    }
    assert [r["title"] for r in await live.call("GET", "/history?digest_only=true")] == ["Log dinner"]
    assert [r["title"] for r in await live.call("GET", "/history?q=new")] == ["News"]


async def test_alerts_cleared_while_offline_disappear(live, phone, monkeypatch):
    monkeypatch.setattr("custodian.alerts.ABSENCE_GRACE", timedelta())
    await live.setup()
    gone, kept = await phone.add(loseit("Gone")), await phone.add(loseit("Kept"))
    relay = await live.relay(phone)
    ids = {a["title"]: a["id"] for a in await live.alerts(2)}
    await relay.stop()
    await until(live.alerts, lambda alerts: not any(a["reachable"] for a in alerts))
    phone.alerts.remove(gone)
    await relay.start()
    assert [a["id"] for a in await live.alerts(1)] == [ids[kept.title]]


async def test_hub_restart_keeps_identity(tmp_path, fast, phone):
    live = LiveHub(tmp_path)
    await live.start()
    await live.setup()
    await phone.add(loseit())
    await phone.add(SimAlert("com.google.Authenticator", "123456"))
    relay = await live.relay(phone)
    before = {a["app_id"]: a["id"] for a in await live.alerts(2)}
    await live.stop()
    await live.start()
    waiting = await live.alerts(1)  # The excluded app was never saved.
    assert waiting[0]["title"] is None and not waiting[0]["reachable"]
    relay.url = live.url.replace("http", "ws") + "/ws/relay"
    await relay.start()
    after = {a["app_id"]: a["id"] for a in await live.alerts(2)}
    assert after["com.fitnow.loseit"] == before["com.fitnow.loseit"]
    assert all(a["title"] for a in await until(live.alerts, lambda x: all(a["title"] for a in x)))
    await relay.stop()
    await live.stop()


async def test_unconfirmed_dismissal_is_retried(live, phone, monkeypatch):
    monkeypatch.setattr(engine, "CONFIRM_TIMEOUT", timedelta(seconds=0.1))
    await live.setup()
    await phone.add(loseit())
    relay = await live.relay(phone)
    relay.confirm = False
    await live.rule("dismiss_now", [LOSEIT])
    await until(lambda: len(relay.dismissals) == engine.MAX_ATTEMPTS, seconds=10)
    alert = (await until(live.alerts, lambda a: a[0]["status"] == "active"))[0]
    assert "didn't confirm" in alert["last_error"]


async def test_unclaimed_phones_are_ignored_until_claimed(live, phone):
    await live.setup()
    await phone.add(loseit("SECRET"))
    relay = await live.relay(phone, claim=False)
    await until(lambda: live.call("GET", "/relays"), lambda r: r[0]["peers"])
    assert await live.alerts() == [] and b"SECRET" not in database_bytes(live)
    await live.claim(relay, phone)
    await live.alerts(1)


async def test_modified_alert_runs_rules_again(live, phone):
    await live.setup()
    await live.rule("dismiss_now", [{"field": "title", "value": "Final score"}])
    alert = await phone.add(SimAlert("com.espn", "3rd quarter"))
    await live.relay(phone)
    await live.alerts(1)
    await phone.modify(alert, title="Final score")
    await live.alerts(0)


async def test_clean_history_after_stricter_settings(live, phone):
    await live.setup(history_enabled=True)
    for app in ("a", "b", "c"):
        await phone.add(SimAlert(f"com.example.{app}", f"Secret {app}"))
    await live.relay(phone)
    await live.alerts(3)
    for alert in list(phone.alerts):
        await phone.remove(alert)
    await live.alerts(0)
    assert (await live.call("GET", "/privacy"))["history_beyond"] == 0
    for app, storage in (("a", "none"), ("b", "metadata_only")):
        await live.call("PUT", "/privacy", json={"scope": "app", "key": f"com.example.{app}", "storage": storage})
    assert (await live.call("GET", "/privacy"))["history_beyond"] == 2
    await live.call("POST", "/privacy/clean-history")
    assert (await live.call("GET", "/privacy"))["history_beyond"] == 0
    kept = {h["app_id"][-1]: h["title"] for h in await live.call("GET", "/history")}
    assert kept == {"b": None, "c": "Secret c"}


async def test_webhook_respects_storage(live, phone):
    await live.setup()
    sent = []

    async def capture(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    live.hub.http = httpx.AsyncClient(transport=httpx.MockTransport(capture))
    await live.rule("escalate_webhook", webhook_url="http://ha.local/hook")
    await phone.add(SimAlert("com.google.Authenticator", "Code", "123456"))
    await phone.add(SimAlert("com.example.open", "Door", "Open"))
    await live.relay(phone)
    await until(lambda: len(sent) == 2)
    by_app = {s["app_id"]: s.get("message") for s in sent}
    assert by_app == {"com.google.Authenticator": None, "com.example.open": "Open"}


# --- Security ---


async def test_everything_needs_a_session_and_csrf_token(live):
    await live.setup()
    async with httpx.AsyncClient(base_url=live.url) as stranger:
        for path in ("me", "alerts", "history", "rules", "privacy", "relays", "phones", "events", "audit"):
            assert (await stranger.get(f"/api/{path}")).status_code == 401
        assert (await stranger.post("/api/setup", json={"username": "x", "password": PASSWORD})).status_code == 409
    del live.client.headers["X-CSRF-Token"]
    assert (await live.client.delete("/api/history")).status_code == 403


async def test_login_limits_and_logout(live):
    await live.setup()
    await live.call("POST", "/logout")
    assert (await live.client.get("/api/me")).status_code == 401
    good = {"username": "me", "password": PASSWORD}
    assert (await live.client.post("/api/login", json=good)).status_code == 200
    for _ in range(10):
        assert (await live.client.post("/api/login", json={**good, "password": "no"})).status_code == 401
    assert (await live.client.post("/api/login", json=good)).status_code == 429


async def test_pairing_codes_work_once(live):
    await live.setup()
    body = {"code": (await live.call("POST", "/pairing-codes"))["code"], "name": "R", "relay_type": "windows"}
    answers = await asyncio.gather(*(live.client.post("/api/pair", json=body) for _ in range(5)))
    assert sorted(a.status_code for a in answers) == [201, 403, 403, 403, 403]


async def close_code(url, token, *messages):
    async with connect(
        url.replace("http", "ws") + "/ws/relay", additional_headers={"Authorization": f"Bearer {token}"}
    ) as s:
        with pytest.raises(ConnectionClosed):
            for message in messages:
                await s.send(message)
            while True:
                await asyncio.wait_for(s.recv(), 5)
        return s.close_code


async def test_bad_relays_are_refused(live, phone):
    await live.setup()
    token = await live.pair()
    hello = {"type": "relay.hello", "protocol_version": 1, "relay_type": "windows", "firmware_version": "1"}
    assert await close_code(live.url, "wrong") == 4401
    assert await close_code(live.url, token, "nonsense") == 4400
    assert await close_code(live.url, token, json.dumps({**hello, "protocol_version": 9})) == 4426
    relay = await live.relay(phone)
    await live.call("DELETE", f"/relays/{relay.hub_id}")
    await until(lambda: relay.close_code == 4401)
    assert await close_code(live.url, relay.token) == 4401


async def test_users_cannot_touch_each_other(live, phone):
    from custodian.db import User
    from custodian.security import hash_password

    await live.setup()
    await phone.add(loseit())
    relay = await live.relay(phone)
    alert = (await live.alerts(1))[0]
    rule = await live.rule("keep")
    async with live.hub.db() as db:
        db.add(User(username="other", password_hash=hash_password(PASSWORD)))
        await db.commit()
    async with httpx.AsyncClient(base_url=live.url) as other:
        me = (await other.post("/api/login", json={"username": "other", "password": PASSWORD})).json()
        other.headers["X-CSRF-Token"] = me["csrf_token"]
        await live.hub.reload_user(next(iter({u for u in await user_ids(live)} - set(live.hub.users))))
        for path in ("alerts", "history", "rules", "relays", "phones"):
            assert (await other.get(f"/api/{path}")).json() == []
        link = {"relay_id": relay.hub_id, "peer_id": phone.peer_id, "phone_id": None}
        attempts = [
            other.post(f"/api/alerts/{alert['id']}/dismiss"),
            other.delete(f"/api/rules/{rule['id']}"),
            other.delete(f"/api/relays/{relay.hub_id}"),
            other.delete(f"/api/phones/{phone.hub_id}"),
            other.put("/api/phone-links", json=link),
            other.post("/api/rules", json={"name": "x", "action": "keep", "phone_id": phone.hub_id}),
        ]
        assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * 6


async def user_ids(live):
    from sqlalchemy import select

    from custodian.db import User

    async with live.hub.db() as db:
        return list(await db.scalars(select(User.id)))


async def request(app, client, **options):
    transport = httpx.ASGITransport(app=app, client=(client, 1))
    async with httpx.AsyncClient(transport=transport, base_url=options.get("base", "http://hub")) as http:
        return await http.get(options.get("path", "/api/status"))


async def test_network_policy(tmp_path):
    local = create_app(Settings(data_dir=tmp_path / "a"))
    public = create_app(Settings(data_dir=tmp_path / "b", deployment_mode="public", public_url="https://hub.example"))
    async with local.router.lifespan_context(local), public.router.lifespan_context(public):
        assert (await request(local, "192.168.1.9")).status_code == 200
        assert (await request(local, "8.8.8.8")).status_code == 403
        assert (await request(public, "192.168.1.9")).status_code == 403
        answer = await request(public, "8.8.8.8", base="https://hub.example")
        assert answer.json() == {"needs_setup": True, "needs_setup_code": True}


async def test_migrations_match_models(live):
    def differences(connection):
        return compare_metadata(MigrationContext.configure(connection), Base.metadata)

    async with live.hub.db() as db:
        assert await (await db.connection()).run_sync(differences) == []
