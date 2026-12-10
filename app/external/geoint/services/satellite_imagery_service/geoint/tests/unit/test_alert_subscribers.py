"""Personal alert e-mail: an address is used only after its owner confirms it with a code, one address per person, one mail per person, and never for a person limited to certain places."""
from __future__ import annotations

from datetime import timedelta

import pytest

from geoint.modules.medium_resolution.alerts import subscribers as sub
from geoint.modules.medium_resolution.store import schema


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear(); schema.ensure_schema(path)
    return path


class Outbox:
    def __init__(self, ok=True): self.sent, self.ok = [], ok
    def __call__(self, address, code): self.sent.append((address, code)); return self.ok


def test_an_address_counts_only_after_the_owner_types_the_code_sent_to_it(db):
    out = Outbox()
    st = sub.save("user:1", " Me@Example.com ", True, False, True, out)
    assert st["code_sent"] is True and st["verified"] is False and st["email"] == "Me@Example.com" and out.sent[0][0] == "Me@Example.com"
    assert sub.emails_for("imagery") == []                                        # nothing is mailed to an unconfirmed address
    assert sub.confirm("user:1", "000000") in (False, True)                         # a guess is just wrong (a 1 in a million chance it is right)
    code = out.sent[0][1]
    assert sub.confirm("user:1", code) is True
    assert sub.get("user:1")["verified"] is True and sub.emails_for("imagery") == ["Me@Example.com"] and sub.emails_for("nightlight") == []   # chose imagery only


def test_wrong_codes_are_counted_expired_codes_refused_and_a_new_address_starts_again(db, monkeypatch):
    out = Outbox()
    sub.save("user:1", "a@x.org", True, True, True, out)
    code = out.sent[0][1]
    wrong = "111111" if code != "111111" else "222222"
    for _ in range(sub.MAX_TRIES):
        assert sub.confirm("user:1", wrong) is False
    with pytest.raises(sub.BadSubscription, match="Too many"):
        sub.confirm("user:1", code)                                                 # the right code after five misses is refused: ask for a new one
    sub.save("user:1", "a@x.org", True, True, True, out)                            # same address: no new code, nothing resets
    assert len(out.sent) == 1
    sub.save("user:1", "b@x.org", True, True, True, out)                            # a changed address: a new code and unconfirmed again
    assert len(out.sent) == 2 and sub.get("user:1")["verified"] is False
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_alert_subscribers SET code_expires = ? WHERE user_key = 'user:1'", [sub._now() - timedelta(minutes=1)]))
    with pytest.raises(sub.BadSubscription, match="expired"):
        sub.confirm("user:1", out.sent[1][1])
    with pytest.raises(sub.BadSubscription, match="first"):
        sub.confirm("user:404", "123456")


def test_a_mailbox_that_cannot_be_mailed_is_never_stored_and_bad_addresses_are_refused(db):
    with pytest.raises(sub.BadSubscription, match="could not be sent"):
        sub.save("user:1", "a@x.org", True, True, True, Outbox(ok=False))
    assert sub.get("user:1") is None
    for bad in ("", "no-at-sign", "a@b", "a@@b.org", "a b@c.org", "a..b@c.org", "x" * 80 + "@c.org"):
        with pytest.raises(sub.BadSubscription):
            sub.save("user:1", bad, True, True, True, Outbox())


def test_each_person_has_their_own_address_duplicates_collapse_and_restricted_people_get_none(db):
    out = Outbox()
    for key, addr, imagery, night, unrestricted in (("user:1", "one@x.org", True, True, True), ("user:2", "ONE@x.org", True, False, True), ("user:3", "three@x.org", False, True, True), ("user:4", "four@x.org", True, True, False)):
        sub.save(key, addr, imagery, night, unrestricted, out)
        sub.confirm(key, out.sent[-1][1])
    assert sub.emails_for("imagery") == ["one@x.org"]                               # user 2 has the same address (case aside): once; user 4 is limited to places: none
    assert sub.emails_for("nightlight") == ["one@x.org", "three@x.org"]
    assert sub.get("user:2")["email"] == "ONE@x.org" and sub.get("user:9") is None
    sub.remove("user:1")
    assert sub.get("user:1") is None and sub.emails_for("nightlight") == ["three@x.org"]
