"""Resolve named audiences from versioned, optionally expiring grants."""

import json

from ..errors import ServiceError
from .clause_editions import identifier, integer


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS access_policy(
            desk TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision>0),
            allow_list TEXT NOT NULL,
            deny_list TEXT NOT NULL,
            active_at INTEGER NOT NULL,
            expires INTEGER,
            PRIMARY KEY(desk,revision),
            CHECK(expires IS NULL OR expires>active_at)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS policy_block(
            desk TEXT PRIMARY KEY,
            blocked_revision INTEGER NOT NULL,
            reason TEXT NOT NULL,
            FOREIGN KEY(desk,blocked_revision) REFERENCES access_policy(desk,revision)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS access_policy_date ON access_policy(desk,active_at)")


def groups(value):
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError("Audience lists must be arrays of at most 32 identifiers")
    result = sorted(set(identifier(group) for group in value))
    if len(result) != len(value):
        raise ValueError("Audience identifiers must be unique")
    return result


def public_view(row):
    return {
        "desk": row["desk"],
        "revision": row["revision"],
        "allow": json.loads(row["allow_list"]),
        "deny": json.loads(row["deny_list"]),
        "active_at": row["active_at"],
        "expires": row["expires"],
    }


def latest(db, desk):
    return db.execute("""
        SELECT * FROM access_policy WHERE desk=?
        ORDER BY revision DESC LIMIT 1
    """, (desk,)).fetchone()


def grant(db, data):
    desk = identifier(data["desk"])
    allow = groups(data["allow"])
    deny = groups(data.get("deny", []))
    now = integer(data.get("active_at", 0), "active_at")
    expires = data.get("expires")
    if expires is not None:
        integer(expires, "expires", now+1)
    previous = latest(db, desk)
    expected = 1 if previous is None else previous["revision"] + 1
    version = integer(data["revision"], "revision", 1)
    if version != expected:
        raise ServiceError(409, "grant_conflict", f"Next access revision is {expected}")
    if previous and now < previous["active_at"]:
        raise ServiceError(409, "backdated_grant", "Activation time must be nondecreasing")
    db.execute("INSERT INTO access_policy VALUES(?,?,?,?,?,?)",
               (desk, version, json.dumps(allow), json.dumps(deny), now, expires))
    return public_view(latest(db, desk))


def effective(db, desk, now):
    # Expiry of the newest effective grant never resurrects an older grant.
    row = db.execute("""
        SELECT * FROM access_policy WHERE desk=? AND active_at<=?
        ORDER BY revision DESC LIMIT 1
    """, (desk, now)).fetchone()
    blocked = db.execute("SELECT blocked_revision FROM policy_block WHERE desk=?", (desk,)).fetchone()
    if row is None or (row["expires"] is not None and now >= row["expires"]):
        raise ServiceError(403, "access_inactive", "No effective access grant")
    if blocked and blocked["blocked_revision"] >= row["revision"]:
        raise ServiceError(403, "access_blocked", "Access grant was blocked")
    view = public_view(row)
    view["audiences"] = sorted(set(view["allow"]) - set(view["deny"]))
    return view


def inspect(db, data):
    return effective(db, identifier(data["desk"]), integer(data["at"], "at"))


def freeze(db, data):
    desk = identifier(data["desk"])
    revision = integer(data["revision"], "revision", 1)
    when = integer(data["at"], "at")
    reason = data.get("reason", "operator hold")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 256:
        raise ValueError("Block reason must contain between 1 and 256 characters")
    row = effective(db, desk, when)
    if row["revision"] != revision:
        raise ServiceError(409, "block_conflict", "Grant version changed before hold")
    db.execute("""
        INSERT INTO policy_block VALUES(?,?,?)
        ON CONFLICT(desk) DO UPDATE SET blocked_revision=excluded.blocked_revision,
          reason=excluded.reason
    """, (desk, revision, reason.strip()))
    return {"desk": desk, "revision": revision, "blocked": True}


def history(db, data):
    desk = identifier(data["desk"])
    limit = integer(data.get("limit", 20), "limit", 1, 100)
    rows = db.execute("""
        SELECT * FROM access_policy WHERE desk=? ORDER BY revision DESC LIMIT ?
    """, (desk, limit))
    return {"desk": desk, "policies": [public_view(row) for row in rows]}


def preview_change(db, data):
    desk = identifier(data["desk"])
    requested = groups(data["allow"])
    deny = set(groups(data.get("deny", [])))
    when = integer(data["at"], "at")
    try:
        old = set(effective(db, desk, when)["audiences"])
    except ServiceError as exc:
        if exc.status != 403:
            raise
        old = set()
    new = set(requested) - deny
    return {"desk": desk, "added": sorted(new-old), "removed": sorted(old-new),
            "unchanged": sorted(new & old)}


def version_status(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    staged = latest(db, desk)
    active = effective(db, desk, at)
    if staged["revision"] == active["revision"]:
        return {"desk": desk, "effective": active["revision"], "scheduled": None}
    return {"desk": desk, "effective": active["revision"],
            "scheduled": {"revision": staged["revision"], "activates": staged["active_at"]}}
