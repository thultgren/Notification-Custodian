import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import jsonschema
import pytest
from pydantic import ValidationError

from custodian import protocol
from custodian.alerts import Alert, AlertBook, SessionKey, alert_from_event, parse_date
from custodian.config import Settings, is_private
from custodian.privacy import Policy, preset, resolve
from custodian.rules import Condition, Match, Rule, RuleBody, Schedule, evaluate
from custodian.security import RateLimiter, hash_password, new_code, normalize_code, verify_password

ROOT = Path(__file__).parents[3]
NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 23, 17, 0, tzinfo=UTC)
A, B = SessionKey("relayA", "p", "s1"), SessionKey("relayB", "p", "s1")


def event(uid=1, title="Hi", **extra):
    base = {"peer_id": "p", "session_id": "s1", "event": "added", "app_id": "com.x", "date": "20261223T115900"}
    return protocol.AncsEvent(uid=uid, title=title, **{**base, **extra})


def alert(uid=1, title="Hi", now=NOW, **extra):
    return alert_from_event(event(uid, title, **extra), "phone", "user", b"k", NY, None, now)


def book(*keys):
    result = AlertBook()
    for key in keys:
        result.begin_session(key, "phone", NOW - timedelta(minutes=1))
    return result


# --- Protocol ---


def test_schemas_are_current():
    for name, text in protocol.schemas().items():
        assert (ROOT / "protocol/schemas" / name).read_text() == text, "Run: python -m custodian.protocol"


@pytest.mark.parametrize("path", sorted((ROOT / "protocol/fixtures").glob("*.json")), ids=lambda p: p.stem)
def test_fixtures(path):
    fixture = json.loads(path.read_text())
    schema = json.loads(protocol.schemas()[f"{fixture['direction']}.schema.json"])
    adapter = protocol.relay_messages if fixture["direction"] == "relay-to-hub" else protocol.hub_messages
    for message in fixture["valid"]:
        jsonschema.validate(message, schema)
        adapter.validate_python(message)
    for message in fixture["invalid"]:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(message, schema)
        with pytest.raises(ValidationError):
            adapter.validate_python(message)


def test_unknown_message_types_are_ignored():
    assert protocol.parse_relay_message('{"type": "future.thing"}') is None
    for bad in ("[]", "{}", "nope", '{"type": 1}'):
        with pytest.raises(ValueError):
            protocol.parse_relay_message(bad)


# --- Alert identity ---


def test_two_relays_make_one_alert():
    b = book(A, B)
    assert b.upsert(A, 10, alert()).kind == "added"
    assert b.upsert(B, 99, alert()).kind == "rebound"
    assert [a.bindings for a in b.alerts.values()] == [{A: 10, B: 99}]


def test_equal_alerts_in_one_session_stay_separate_and_pair_up():
    b = book(A, B)
    for key, uid in ((A, 1), (A, 2), (B, 7), (B, 8)):
        b.upsert(key, uid, alert())
    assert sorted(len(a.bindings) for a in b.alerts.values()) == [2, 2]


def test_same_uid_from_another_relay_is_not_the_same_alert():
    b = book(A, B)
    b.upsert(A, 5, alert(title="One"))
    b.upsert(B, 5, alert(title="Two"))
    b.removed(B, 5)
    assert [a.title for a in b.alerts.values()] == ["One"]


def test_modification_keeps_identity_on_both_relays():
    b = book(A, B)
    first = b.upsert(A, 1, alert()).alert
    b.upsert(B, 2, alert())
    assert b.upsert(A, 1, alert(title="New")).kind == "modified"
    assert b.upsert(B, 2, alert(title="New")).kind == "rebound"
    assert list(b.alerts.values()) == [first] and first.title == "New"


def test_reconcile_needs_proof():
    b = book(A, B)
    gone = b.upsert(A, 1, alert(now=NOW)).alert
    later = NOW + timedelta(minutes=5)
    b.begin_session(SessionKey("relayA", "p", "s2"), "phone", later)
    assert b.reconcile("phone", later) == []  # The snapshot hasn't finished.
    b.end_snapshot(SessionKey("relayA", "p", "s2"), complete=False)
    assert b.reconcile("phone", later) == []  # It is incomplete.
    b.begin_session(SessionKey("relayA", "p", "s3"), "phone", later)
    b.end_snapshot(SessionKey("relayA", "p", "s3"), complete=True)
    assert [c.alert for c in b.reconcile("phone", later)] == [gone]
    assert gone.resolution == "ios_cleared"


def test_reconcile_keeps_alerts_another_relay_still_has():
    b = book(A, B)
    b.upsert(B, 1, alert())
    key = SessionKey("relayA", "p", "s2")
    b.begin_session(key, "phone", NOW + timedelta(minutes=5))
    b.end_snapshot(key, complete=True)
    assert b.reconcile("phone", NOW + timedelta(minutes=5)) == []


def test_reconcile_ignores_snapshots_older_than_the_alert():
    b = book(A, B)
    b.end_snapshot(A, complete=True)
    b.upsert(B, 1, alert(now=NOW))
    b.end_sessions("relayB")
    assert b.reconcile("phone", NOW + timedelta(hours=1)) == []


# --- Time ---


@pytest.mark.parametrize(
    ("raw", "offset", "expected"),
    [
        ("20261223T120000", None, "2026-12-23T17:00:00+00:00"),
        ("20261223T120000", -300, "2026-12-23T17:00:00+00:00"),
        ("20261015T120000", -300, "2026-10-15T16:00:00+00:00"),  # At home, from before the DST change.
        ("20261223T120000", 60, "2026-12-23T11:00:00+00:00"),  # Traveling in Paris.
    ],
)
def test_parse_date(raw, offset, expected):
    assert parse_date(raw, NY, offset, NOW).isoformat() == expected


def test_bad_or_future_dates_fall_back_to_now():
    assert parse_date("soon", NY, None, NOW) is None
    assert alert(date="").created_at == NOW
    assert alert(date="20301223T115900").created_at == NOW


def test_travel_does_not_change_identity():
    home = alert_from_event(event(date="20261223T115900"), "phone", "user", b"k", NY, -300, NOW)
    away = alert_from_event(event(date="20261223T175900"), "phone", "user", b"k", NY, 60, NOW)
    assert home.fingerprint == away.fingerprint


# --- Privacy ---


def test_most_specific_wins_per_setting():
    policies = [
        Policy("default", storage="full", ai="cloud_allowed", redaction="on", automatic_dismissal="allowed"),
        Policy("category", "4", ai="local_only"),
        Policy("pattern", "com.chat.*", storage="metadata_only"),
        Policy("pattern", "com.chat.work*", storage="none"),
        Policy("app", "com.chat.home", storage="full"),
    ]
    work = resolve(policies, "com.chat.work", 4)
    assert (work.storage, work.ai, work.redaction) == ("none", "local_only", "on")
    assert work.sources["storage"] == "pattern:com.chat.work*"
    assert resolve(policies, "com.chat.home", 0).storage == "full"


def test_no_policy_means_strictest():
    r = resolve([], "com.x", 0)
    assert (r.storage, r.ai, r.redaction, r.automatic_dismissal) == ("none", "none", "on", "blocked")


def test_balanced_preset():
    p = preset("balanced")
    sms, bank = resolve(p, "com.apple.MobileSMS", 4), resolve(p, "com.chase", 0)
    assert (sms.storage, sms.ai, sms.automatic_dismissal) == ("full", "local_only", "blocked")
    assert (bank.storage, bank.ai, bank.automatic_dismissal) == ("none", "none", "blocked")


# --- Rules ---


def rule(action="keep", conditions=(), id="r", **extra):
    return Rule(id=id, name=id, action=action, match=Match(conditions=list(conditions)), **extra)


def test_conditions():
    a = Alert("p", "u", "com.espn.app", NOW, NOW, "", title="Injury Report", message="Allen questionable", category=7)
    yes = [
        {"field": "title", "value": "injury report"},
        {"field": "text", "op": "contains", "value": "QUESTION"},
        {"field": "app_id", "op": "starts_with", "value": "com.espn."},
        {"field": "message", "op": "regex", "value": r"\bquestionable$"},
        {"field": "category", "value": 7},
        {"field": "pre_existing", "value": True, "negate": True},
    ]
    assert all(Condition(**c).matches(a) for c in yes)
    assert not Condition(field="title", value="injury report", case_sensitive=True).matches(a)


@pytest.mark.parametrize(
    "bad",
    [
        {"field": "title", "op": "regex", "value": "(?=x)"},
        {"field": "title", "op": "regex", "value": r"(a)\1"},
        {"field": "title", "value": ""},
        {"field": "category", "value": "7"},
        {"field": "category", "op": "contains", "value": 7},
        {"field": "category", "value": True},
    ],
)
def test_bad_conditions(bad):
    with pytest.raises(ValidationError):
        Condition(**bad)


def test_schedule_crosses_midnight():
    friday_night = Schedule(days=[4], start="22:00", end="07:00")
    assert friday_night.contains(datetime(2026, 12, 25, 23, 0))  # Friday
    assert friday_night.contains(datetime(2026, 12, 26, 6, 59))  # Saturday morning
    assert not friday_night.contains(datetime(2026, 12, 25, 6, 0))  # Belongs to Thursday
    assert not friday_night.contains(datetime(2026, 12, 26, 7, 0))


def test_first_decision_wins_and_webhooks_add_up():
    a = alert()
    hook = rule("escalate_webhook", id="hook", webhook_url="http://x")
    ttl = rule("dismiss_after_ttl", id="ttl", ttl_minutes=60)
    decision, hooks = evaluate([hook, ttl, rule("dismiss_now", id="late")], a, NY)
    assert (decision.rule_id, decision.expires_at) == ("ttl", a.created_at + timedelta(hours=1))
    assert [h.id for h in hooks] == ["hook"]
    assert evaluate([rule(stop_processing=True), hook], a, NY)[1] == []


def test_rule_needs_its_options():
    for body in ({"action": "dismiss_after_ttl"}, {"action": "escalate_webhook"}):
        with pytest.raises(ValidationError):
            RuleBody(name="x", **body)


# --- Security ---


def test_passwords_and_codes():
    stored = hash_password("secret password")
    assert verify_password("secret password", stored)
    assert not verify_password("wrong", stored) and not verify_password("x", None)
    code = new_code()
    assert normalize_code(f" {code.lower()} ") == code.replace("-", "")


def test_rate_limiter():
    limiter = RateLimiter(2, 60)
    limiter.fail("a")
    assert not limiter.blocked("a")
    limiter.fail("a")
    assert limiter.blocked("a") and not limiter.blocked("b")


def test_private_addresses():
    assert all(map(is_private, ["127.0.0.1", "192.168.1.5", "100.100.1.1", "fd00::1", "::1", "::ffff:10.0.0.1"]))
    assert not any(map(is_private, ["8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "example.com", None]))


def test_settings_refuse_unsafe_values():
    for bad in ({"deployment_mode": "public"}, {"trusted_proxies": "*"}, {"secret_key": "short"}):
        with pytest.raises(ValidationError):
            Settings(**bad)
