"""Grants: giving, changing, pausing and revoking them."""

from __future__ import annotations

import datetime

import pytest

from leash_kit import KEEP, Principal

from helpers import AGENT, USER, WHO, FlakyStore, allowed, bookkeeper, denied, fails, setup

UTC = datetime.timezone.utc


def ids(grants):
    return [grant.id for grant in grants]


def append_fails(operation: str, target: str) -> bool:
    return operation == "append"


class TestCreatingAGrant:
    def test_stores_it_in_normal_form_and_puts_it_on_record(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(
            **bookkeeper(limits=[{"max": 100, "per": "day"}], expires_at="2027-01-31T00:00:00+01:00")
        )
        assert grant.to_dict() == {
            "v": 1,
            "id": "gr_0001",
            "agentId": AGENT,
            "userId": USER,
            "label": "Bookkeeping assistant",
            "rules": [
                {"action": ["invoices.read", "transactions.categorise"], "effect": "allow"},
                {"action": ["payments.create"], "effect": "allow"},
                {
                    "action": ["payments.create"],
                    "effect": "approve",
                    "when": [{"arg": "amount", "op": "gt", "value": 500}],
                    "note": "Payments above 500 need a person.",
                },
                {"action": ["payments.create"], "effect": "deny", "when": [{"arg": "amount", "op": "gt", "value": 10000}]},
                {"action": ["payroll.*"], "effect": "deny", "note": "Payroll is off limits."},
            ],
            "limits": [{"action": ["*"], "max": 100, "per": "day"}],
            "status": "active",
            "expiresAt": "2027-01-30T23:00:00.000Z",
            "createdAt": "2026-12-11T09:00:00.000Z",
            "createdBy": USER,
            "updatedAt": "2026-12-11T09:00:00.000Z",
        }
        assert list(grant.to_dict()) == [
            "v", "id", "agentId", "userId", "label", "rules", "limits", "status", "expiresAt", "createdAt",
            "createdBy", "updatedAt",
        ]  # fmt: skip
        assert (grant.agent_id, grant.user_id, grant.tenant_id) == (AGENT, USER, None)
        assert grant.principal == WHO
        assert (grant.status, grant.expires_at, grant.created_by) == ("active", "2027-01-30T23:00:00.000Z", USER)
        assert (grant.status_by, grant.status_at, grant.status_reason) == (None, None, None)
        assert leash.grants.get(grant.id) == grant
        assert leash.grants.find(WHO) == grant
        assert leash.grants.find({"agent_id": AGENT, "user_id": USER}) == grant

        (entry,) = kit.entries()
        assert entry["type"] == "grant.created"
        assert (entry["agent"], entry["user"], entry["grant"], entry["by"]) == (AGENT, USER, grant.id, USER)
        assert "tenant" not in entry
        assert entry["detail"] == {
            "label": grant.label,
            "rules": grant.rules,
            "limits": grant.limits,
            "expiresAt": grant.expires_at,
        }

    def test_takes_the_expiry_as_a_datetime_too(self):
        kit = setup()
        east = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        grant = kit.leash.grants.create(**bookkeeper(expires_at=datetime.datetime(2027, 1, 31, 5, 30, tzinfo=east)))
        assert grant.expires_at == "2027-01-31T00:00:00.000Z"
        with fails("invalid_request", "time zone"):
            kit.leash.grants.create(**bookkeeper(user_id="user-bob", expires_at=datetime.datetime(2027, 1, 31)))

    def test_hands_back_a_copy_that_cannot_change_what_is_stored(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 1, "per": "day"}]))
        grant.rules.clear()
        grant.limits[0]["max"] = 1_000_000
        grant.to_dict()["rules"].append("nonsense")
        again = kit.leash.grants.get(grant.id)
        assert len(again.rules) == 5
        assert again.limits == [{"action": ["*"], "max": 1, "per": "day"}]
        with pytest.raises(AttributeError):
            again.status = "revoked"  # type: ignore[misc]
        allowed(kit.leash.authorize(WHO, "invoices.read"))
        assert denied(kit.leash.authorize(WHO, "invoices.read")).code == "limit_exceeded"

    def test_does_not_keep_hold_of_the_rules_it_was_given(self):
        kit = setup()
        rules = [{"action": "invoices.read", "effect": "allow"}]
        kit.leash.grants.create(**bookkeeper(rules=rules))
        rules[0]["effect"] = "deny"
        rules.append({"action": "*", "effect": "deny"})
        allowed(kit.leash.authorize(WHO, "invoices.read"))

    def test_records_who_gave_it_when_that_is_someone_else(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(), by="admin-grace")
        assert grant.created_by == "admin-grace"
        assert kit.entries()[0]["by"] == "admin-grace"

    def test_refuses_a_second_live_grant_for_the_same_agent_and_person(self):
        kit = setup()
        leash = kit.leash
        first = leash.grants.create(**bookkeeper())
        with fails("grant_exists", first.id):
            leash.grants.create(**bookkeeper())
        leash.grants.suspend(first.id, by=USER)
        with fails("grant_exists"):
            leash.grants.create(**bookkeeper())
        assert kit.types() == ["grant.created", "grant.suspended"]

    def test_keeps_grants_of_different_agents_people_and_tenants_apart(self):
        leash = setup().leash
        a = leash.grants.create(**bookkeeper())
        b = leash.grants.create(**bookkeeper(agent_id="agent-other"))
        c = leash.grants.create(**bookkeeper(user_id="user-bob"))
        d = leash.grants.create(**bookkeeper(tenant_id="acme"))
        e = leash.grants.create(**bookkeeper(tenant_id="globex"))
        assert len({a.id, b.id, c.id, d.id, e.id}) == 5
        assert d.tenant_id == "acme" and d.to_dict()["tenantId"] == "acme"
        assert d.principal == Principal(AGENT, USER, "acme")
        assert leash.grants.find(Principal(AGENT, USER, "acme")).id == d.id
        assert leash.grants.find(WHO).id == a.id
        assert leash.grants.find(Principal(AGENT, USER, "initech")) is None

        assert ids(leash.grants.list()) == [a.id, b.id, c.id, d.id, e.id]
        assert ids(leash.grants.list(tenant_id="acme")) == [d.id]
        assert ids(leash.grants.list(agent_id=AGENT)) == [a.id, c.id, d.id, e.id]
        assert ids(leash.grants.list(tenant_id="globex", agent_id=AGENT)) == [e.id]
        assert ids(leash.grants.list(user_id="user-bob")) == [c.id]
        assert leash.grants.list(status="revoked") == []

    def test_puts_each_tenants_grants_in_that_tenants_record(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        acme = kit.leash.grants.create(**bookkeeper(tenant_id="acme"))
        assert kit.types() == ["grant.created"]
        (entry,) = kit.entries("acme")
        assert (entry["tenant"], entry["grant"], entry["seq"]) == ("acme", acme.id, 1)
        assert kit.leash.record.tenants() == ["", "acme"]

    def test_does_not_confuse_ids_that_contain_the_separator_used_in_keys(self):
        leash = setup().leash
        one = leash.grants.create(**bookkeeper(agent_id="a/b", user_id="c"))
        two = leash.grants.create(**bookkeeper(agent_id="a", user_id="b/c"))
        three = leash.grants.create(**bookkeeper(agent_id="a%2Fb", user_id="c"))
        four = leash.grants.create(**bookkeeper(tenant_id="a/b", agent_id="x", user_id="y"))
        assert leash.grants.find(Principal("a/b", "c")).id == one.id
        assert leash.grants.find(Principal("a", "b/c")).id == two.id
        assert leash.grants.find(Principal("a%2Fb", "c")).id == three.id
        assert leash.grants.find(Principal("x", "y", "a/b")).id == four.id
        assert leash.grants.list(tenant_id="a") == [], 'tenant "a" must not see the grants of tenant "a/b"'
        assert ids(leash.grants.list(tenant_id="a/b")) == [four.id]

    def test_refuses_what_is_malformed_and_records_nothing(self):
        kit = setup()
        create = kit.leash.grants.create
        with fails("invalid_request", "agent_id"):
            create(**bookkeeper(agent_id=""))
        with fails("invalid_request", "agent_id"):
            create(**bookkeeper(agent_id=7))
        with fails("invalid_request", "user_id"):
            create(**bookkeeper(user_id="line\nbreak"))
        with fails("invalid_request", "tenant_id"):
            create(**bookkeeper(tenant_id="x" * 201))
        with fails("invalid_request", "tenant_id"):
            create(**bookkeeper(tenant_id=""))
        with fails("invalid_grant", r"rules\[0\]\.effect"):
            create(**bookkeeper(rules=[{"action": "a", "effect": "maybe"}]))
        with fails("invalid_grant", "rules"):
            create(**bookkeeper(rules=None))
        with fails("invalid_grant", r"limits\[0\]\.max"):
            create(**bookkeeper(limits=[{"max": -1, "per": "day"}]))
        with fails("invalid_grant", "expires_at: must be in the future"):
            create(**bookkeeper(expires_at="2020-01-01T00:00:00Z"))
        with fails("invalid_grant", "expires_at: must be in the future"):
            create(**bookkeeper(expires_at="2026-12-11T09:00:00Z"))
        with fails("invalid_request", "time zone"):
            create(**bookkeeper(expires_at="2027-01-01"))
        with fails("invalid_request", "not a valid time"):
            create(**bookkeeper(expires_at="2027-02-30T00:00:00Z"))
        with fails("invalid_request", "expires_at"):
            create(**bookkeeper(expires_at=1798761600))
        with fails("invalid_request", "label"):
            create(**bookkeeper(label=5))
        with fails("invalid_request", "label"):
            create(**bookkeeper(label="x" * 201))
        with fails("invalid_request", "by"):
            create(**bookkeeper(), by="")
        with pytest.raises(TypeError):
            create()  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            create(bookkeeper())  # type: ignore[misc]
        assert kit.types() == []
        assert kit.leash.grants.list() == []
        assert kit.store.list("") == []

    def test_catches_a_misspelt_action_once_the_product_has_defined_its_actions(self):
        leash = setup().leash
        for action in ["invoices.read", "transactions.categorise", "payments.create", "payroll.run"]:
            leash.define_action(action)
        assert leash.actions == ["invoices.read", "transactions.categorise", "payments.create", "payroll.run"]
        leash.grants.create(**bookkeeper())
        typo = bookkeeper(user_id="user-bob", rules=[{"action": "paymnts.create", "effect": "deny"}])
        with fails("invalid_grant", r'"paymnts\.create" matches none of the actions this product defines'):
            leash.grants.create(**typo)
        with fails("invalid_grant", "matches none"):
            leash.grants.create(**bookkeeper(user_id="user-bob", limits=[{"action": "paymnts.*", "max": 1, "per": "day"}]))
        grant = leash.grants.create(**typo, allow_unknown_actions=True)
        with fails("invalid_grant", "matches none"):
            leash.grants.update(grant.id, rules=[{"action": "nope", "effect": "allow"}], by=USER)
        leash.grants.update(grant.id, rules=[{"action": "nope", "effect": "allow"}], by=USER, allow_unknown_actions=True)

    def test_is_undone_when_it_cannot_be_recorded(self):
        store = FlakyStore()
        kit = setup(store)
        store.down(append_fails)
        with pytest.raises(OSError, match="the database is down"):
            kit.leash.grants.create(**bookkeeper())
        store.up()
        assert kit.leash.grants.find(WHO) is None, "a grant that is not on record must not exist"
        assert store.list("") == [], "nothing is left behind"
        kit.leash.grants.create(**bookkeeper())

    def test_leaves_the_earlier_grant_in_place_when_its_replacement_cannot_be_recorded(self):
        store = FlakyStore()
        kit = setup(store)
        first = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        allowed(kit.leash.authorize(WHO, "invoices.read"))
        revoked = kit.leash.grants.revoke(first.id, by=USER)
        before = [(item.key, item.value) for item in store.list("")]
        store.down(append_fails)
        with pytest.raises(OSError, match="the database is down"):
            kit.leash.grants.create(**bookkeeper())
        store.up()
        assert kit.leash.grants.find(WHO) == revoked, "the revoked grant is still what is stored"
        assert kit.leash.grants.get(first.id) == revoked
        assert [(item.key, item.value) for item in store.list("")] == before
        assert denied(kit.leash.authorize(WHO, "invoices.read")).code == "grant_revoked"


class TestChangingAGrant:
    def test_replaces_what_is_given_keeps_the_rest_and_puts_the_change_on_record(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper(limits=[{"max": 100, "per": "day"}]))
        kit.clock.forward(60)
        changed = leash.grants.update(
            grant.id,
            rules=[{"action": "invoices.read", "effect": "allow"}],
            label="Read only",
            expires_at=datetime.datetime(2027, 6, 1, tzinfo=UTC),
            by="admin-grace",
        )
        assert changed.to_dict() == {
            **grant.to_dict(),
            "label": "Read only",
            "rules": [{"action": ["invoices.read"], "effect": "allow"}],
            "expiresAt": "2027-06-01T00:00:00.000Z",
            "updatedAt": "2026-12-11T09:01:00.000Z",
        }
        assert leash.grants.get(grant.id) == changed
        entry = kit.entries()[-1]
        assert entry["type"] == "grant.updated"
        assert entry["by"] == "admin-grace"
        assert entry["detail"] == {
            "label": "Read only",
            "rules": changed.rules,
            "limits": changed.limits,
            "expiresAt": changed.expires_at,
        }

        cleared = leash.grants.update(grant.id, label=None, expires_at=None, limits=[], by=USER)
        assert cleared.label is None and cleared.expires_at is None
        assert "label" not in cleared.to_dict() and "expiresAt" not in cleared.to_dict()
        assert cleared.limits == []
        assert cleared.rules == changed.rules
        assert kit.entries()[-1]["detail"] == {"rules": changed.rules, "limits": []}

    def test_leaves_alone_what_is_not_passed(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper(limits=[{"max": 100, "per": "day"}], expires_at="2027-01-01T00:00:00Z"))
        kit.clock.forward(1)
        same = leash.grants.update(grant.id, by=USER)
        assert same.to_dict() == {**grant.to_dict(), "updatedAt": "2026-12-11T09:00:01.000Z"}
        kept = leash.grants.update(grant.id, by=USER, rules=KEEP, limits=KEEP, label=KEEP, expires_at=KEEP)
        assert kept == same
        assert repr(KEEP) == "KEEP"
        # No limits at all can be said with None as well as with an empty list.
        assert leash.grants.update(grant.id, by=USER, limits=None).limits == []
        assert leash.grants.get(grant.id).label == "Bookkeeping assistant"
        assert leash.grants.get(grant.id).expires_at == "2027-01-01T00:00:00.000Z"
        assert kit.types() == ["grant.created", "grant.updated", "grant.updated", "grant.updated"]

    def test_takes_effect_on_the_very_next_call(self):
        leash = setup().leash
        grant = leash.grants.create(**bookkeeper())
        allowed(leash.authorize(WHO, "invoices.read"))
        leash.grants.update(grant.id, rules=[], by=USER)
        assert denied(leash.authorize(WHO, "invoices.read")).code == "not_allowed"

    def test_changes_a_suspended_grant_without_waking_it(self):
        leash = setup().leash
        grant = leash.grants.create(**bookkeeper())
        suspended = leash.grants.suspend(grant.id, by="admin-grace", reason="Checking something.")
        changed = leash.grants.update(grant.id, label="Still paused", by=USER)
        assert (changed.status, changed.status_by, changed.status_reason) == (
            "suspended",
            "admin-grace",
            "Checking something.",
        )
        assert changed.status_at == suspended.status_at
        assert denied(leash.authorize(WHO, "invoices.read")).code == "grant_suspended"

    def test_refuses_bad_changes_unknown_grants_and_revoked_grants(self):
        leash = setup().leash
        grant = leash.grants.create(**bookkeeper())
        with fails("invalid_grant"):
            leash.grants.update(grant.id, rules="all", by=USER)
        with fails("invalid_grant"):
            leash.grants.update(grant.id, rules=None, by=USER)
        with fails("invalid_grant", r"limits\[0\]\.per"):
            leash.grants.update(grant.id, limits=[{"max": 1, "per": "week"}], by=USER)
        with fails("invalid_grant", "in the future"):
            leash.grants.update(grant.id, expires_at="2020-01-01T00:00:00Z", by=USER)
        with fails("invalid_request", "label"):
            leash.grants.update(grant.id, label=5, by=USER)
        with fails("invalid_request", "by"):
            leash.grants.update(grant.id, by=None)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            leash.grants.update(grant.id)  # type: ignore[call-arg]
        with fails("invalid_request", "id"):
            leash.grants.update("", by=USER)
        with fails("not_found"):
            leash.grants.update("gr_missing", by=USER)
        assert leash.grants.get(grant.id) == grant
        leash.grants.revoke(grant.id, by=USER)
        with fails("wrong_state", "revoked and cannot be changed"):
            leash.grants.update(grant.id, label="x", by=USER)

    def test_is_undone_when_it_cannot_be_recorded(self):
        store = FlakyStore()
        kit = setup(store)
        grant = kit.leash.grants.create(**bookkeeper())
        store.down(append_fails)
        with pytest.raises(OSError, match="the database is down"):
            kit.leash.grants.update(grant.id, rules=[{"action": "*", "effect": "allow"}], by=USER)
        store.up()
        assert kit.leash.grants.get(grant.id) == grant, "wider rules that are not on record must not apply"
        assert denied(kit.leash.authorize(WHO, "payroll.run")).code == "rule_denied"


class TestTheOffSwitch:
    def test_stops_the_agent_at_once_and_leaves_a_record_of_who_pulled_it(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper())
        allowed(leash.authorize(WHO, "invoices.read"))
        kit.clock.forward(5)
        revoked = leash.grants.revoke(grant.id, by="admin-grace", reason="The agent behaved oddly.")
        assert (revoked.status, revoked.status_by, revoked.status_at, revoked.status_reason) == (
            "revoked",
            "admin-grace",
            "2026-12-11T09:00:05.000Z",
            "The agent behaved oddly.",
        )
        decision = leash.authorize(WHO, "invoices.read")
        assert decision.to_dict() == {
            "status": "denied",
            "action": "invoices.read",
            "code": "grant_revoked",
            "message": 'The grant of agent "%s" was revoked.' % AGENT,
            "grantId": grant.id,
        }
        record = kit.entries()
        entry = next(item for item in record if item["type"] == "grant.revoked")
        assert (entry["by"], entry["note"], entry["grant"]) == ("admin-grace", "The agent behaved oddly.", grant.id)
        assert record[-1]["reason"]["code"] == "grant_revoked"

    def test_cannot_be_undone_and_can_be_pulled_twice_without_harm(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper())
        revoked = leash.grants.revoke(grant.id, by=USER)
        assert leash.grants.revoke(grant.id, by="someone-else") == revoked
        with fails("wrong_state", "cannot be undone"):
            leash.grants.resume(grant.id, by=USER)
        with fails("wrong_state"):
            leash.grants.suspend(grant.id, by=USER)
        assert kit.types() == ["grant.created", "grant.revoked"]

    def test_makes_room_for_a_new_grant_which_starts_from_nothing(self):
        leash = setup().leash
        first = leash.grants.create(**bookkeeper(limits=[{"max": 2, "per": "day"}]))
        leash.authorize(WHO, "invoices.read")
        leash.authorize(WHO, "invoices.read")
        assert leash.grants.usage(first.id)[0].used == 2
        leash.grants.revoke(first.id, by=USER)

        second = leash.grants.create(**bookkeeper(limits=[{"max": 2, "per": "day"}]))
        assert second.id != first.id
        assert leash.grants.get(first.id) is None, "the revoked grant is replaced; its history is in the record"
        assert leash.grants.usage(second.id)[0].used == 0, "the new grant does not inherit what the old one used"
        allowed(leash.authorize(WHO, "invoices.read"))

    def test_pauses_and_resumes(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper())
        suspended = leash.grants.suspend(grant.id, by=USER, reason="Checking something.")
        assert suspended.status == "suspended"
        assert leash.grants.suspend(grant.id, by=USER) == suspended
        assert denied(leash.authorize(WHO, "invoices.read")).code == "grant_suspended"

        resumed = leash.grants.resume(grant.id, by="admin-grace")
        assert resumed.status == "active"
        assert resumed.status_by == "admin-grace"
        assert resumed.status_reason is None, "the reason for the pause does not linger"
        assert "statusReason" not in resumed.to_dict()
        assert leash.grants.resume(grant.id, by=USER) == resumed
        allowed(leash.authorize(WHO, "invoices.read"))
        assert kit.types() == ["grant.created", "grant.suspended", "action.denied", "grant.resumed", "action.allowed"]

    def test_stops_one_agent_everywhere(self):
        kit = setup()
        leash = kit.leash
        mine = leash.grants.create(**bookkeeper())
        acme = leash.grants.create(**bookkeeper(tenant_id="acme"))
        globex = leash.grants.create(**bookkeeper(tenant_id="globex", user_id="user-bob"))
        other = leash.grants.create(**bookkeeper(agent_id="agent-other"))

        in_acme = leash.grants.revoke_agent(AGENT, by="security", tenant_id="acme", reason="Incident 42")
        assert ids(in_acme) == [acme.id]
        assert (in_acme[0].status, in_acme[0].status_by, in_acme[0].status_reason) == ("revoked", "security", "Incident 42")
        everywhere = leash.grants.revoke_agent(AGENT, by="security", reason="Incident 42")
        assert sorted(ids(everywhere)) == sorted([mine.id, globex.id])
        assert leash.grants.get(other.id).status == "active", "other agents are not touched"
        assert leash.grants.revoke_agent(AGENT, by="security") == []
        assert kit.types("globex") == ["grant.created", "grant.revoked"]
        with fails("invalid_request", "agent_id"):
            leash.grants.revoke_agent("", by="security")
        with fails("invalid_request", "by"):
            leash.grants.revoke_agent(AGENT, by="")

    def test_holds_even_when_the_record_cannot_be_written_while_resuming_does_not(self):
        store = FlakyStore()
        kit = setup(store)
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper())

        store.down(append_fails)
        with pytest.raises(OSError, match="the database is down"):
            leash.grants.suspend(grant.id, by=USER)
        store.up()
        assert leash.grants.get(grant.id).status == "suspended", "stopping the agent comes first"

        store.down(append_fails)
        with pytest.raises(OSError, match="the database is down"):
            leash.grants.resume(grant.id, by=USER)
        store.up()
        assert leash.grants.get(grant.id).status == "suspended", "a resume that is not on record must not count"

        store.down(append_fails)
        with pytest.raises(OSError, match="the database is down"):
            leash.grants.revoke(grant.id, by=USER)
        store.up()
        assert leash.grants.get(grant.id).status == "revoked"
        assert denied(leash.authorize(WHO, "invoices.read")).code == "grant_revoked"

    def test_needs_to_know_who(self):
        leash = setup().leash
        grant = leash.grants.create(**bookkeeper())
        with fails("invalid_request", "by"):
            leash.grants.revoke(grant.id, by=None)  # type: ignore[arg-type]
        with fails("invalid_request", "by"):
            leash.grants.revoke(grant.id, by="")
        with pytest.raises(TypeError):
            leash.grants.revoke(grant.id)  # type: ignore[call-arg]
        with fails("not_found"):
            leash.grants.revoke("gr_missing", by=USER)
        with fails("invalid_request", "reason"):
            leash.grants.revoke(grant.id, by=USER, reason="x" * 501)
        with fails("invalid_request", "id"):
            leash.grants.get("")
        assert leash.grants.get("gr_missing") is None
        assert leash.grants.get(grant.id).status == "active"


class TestAGrantThatExpires:
    def test_stops_working_at_its_time_and_can_then_be_replaced(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(**bookkeeper(expires_at="2026-12-11T10:00:00Z"))
        kit.clock.set("2026-12-11T09:59:59.999Z")
        allowed(leash.authorize(WHO, "invoices.read"))
        kit.clock.set("2026-12-11T10:00:00.000Z")
        decision = leash.authorize(WHO, "invoices.read")
        assert decision.to_dict() == {
            "status": "denied",
            "action": "invoices.read",
            "code": "grant_expired",
            "message": 'The grant of agent "%s" expired on 2026-12-11T10:00:00.000Z.' % AGENT,
            "grantId": grant.id,
        }
        following = leash.grants.create(**bookkeeper())
        assert following.id != grant.id
        allowed(leash.authorize(WHO, "invoices.read"))


class TestUsage:
    def test_reports_each_limit_for_the_current_period(self):
        kit = setup()
        leash = kit.leash
        grant = leash.grants.create(
            **bookkeeper(
                limits=[
                    {"max": 100, "per": "day"},
                    {"action": "payments.create", "max": 1000, "per": "month", "sum": "amount"},
                ]
            )
        )
        leash.authorize(WHO, "invoices.read")
        leash.authorize(WHO, "payments.create", {"amount": 199.99})
        leash.authorize(WHO, "payments.create", {"amount": 0.01})
        assert [usage.to_dict() for usage in leash.grants.usage(grant.id)] == [
            {
                "limit": 1,
                "description": "at most 100 actions per day (UTC)",
                "window": "2026-12-11",
                "used": 3,
                "max": 100,
                "remaining": 97,
            },
            {
                "limit": 2,
                "description": 'a total "amount" of at most 1000 per month (UTC) for actions matching "payments.create"',
                "window": "2026-12",
                "used": 200,
                "max": 1000,
                "remaining": 800,
            },
        ]
        first = leash.grants.usage(grant.id)[0]
        assert (first.limit, first.used, first.max, first.remaining) == (1, 3, 100, 97)
        assert all(type(value) is int for value in (first.used, first.max, first.remaining))
        kit.clock.set("2026-12-12T00:00:00.000Z")
        tomorrow = leash.grants.usage(grant.id)
        assert [tomorrow[0].used, tomorrow[0].window, tomorrow[1].used] == [0, "2026-12-12", 200]
        with fails("not_found"):
            leash.grants.usage("gr_missing")

    def test_survives_a_change_of_the_maximum_and_of_the_other_limits(self):
        leash = setup().leash
        grant = leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        for _ in range(3):
            leash.authorize(WHO, "invoices.read")
        leash.grants.update(
            grant.id,
            limits=[{"action": "payments.create", "max": 9, "per": "day"}, {"max": 3, "per": "day"}],
            by=USER,
        )
        usage = leash.grants.usage(grant.id)
        assert [[item.limit, item.used, item.max, item.remaining] for item in usage] == [[1, 0, 9, 9], [2, 3, 3, 0]]
        assert denied(leash.authorize(WHO, "invoices.read")).code == "limit_exceeded"
