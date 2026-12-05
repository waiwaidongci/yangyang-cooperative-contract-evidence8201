"""Persist editable source records and publish immutable revisions."""

import json
import re

from ..errors import ServiceError

IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
MAX_TEXT = 4000


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_revision(
            source TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version > 0),
            audience TEXT NOT NULL,
            caption TEXT NOT NULL,
            details TEXT NOT NULL,
            effective INTEGER NOT NULL,
            expires INTEGER,
            PRIMARY KEY(source,version),
            CHECK(expires IS NULL OR expires > effective)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_head(
            source TEXT PRIMARY KEY,
            version INTEGER NOT NULL,
            enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
            generation INTEGER NOT NULL,
            FOREIGN KEY(source,version) REFERENCES source_revision(source,version)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_change(
            generation INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            version INTEGER NOT NULL,
            change TEXT NOT NULL,
            FOREIGN KEY(source,version) REFERENCES source_revision(source,version)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS revision_audience ON source_revision(audience,effective)")


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("Use a lowercase identifier containing at most 64 characters")
    return value


def integer(value, label, minimum=0, maximum=2_000_000_000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer between {minimum} and {maximum}")
    return value


def label(value, maximum=MAX_TEXT):
    if not isinstance(value, str):
        raise ValueError("Text must be a string")
    value = " ".join(value.split())
    if not value or len(value) > maximum:
        raise ValueError(f"Text must contain between 1 and {maximum} characters")
    return value


def current_generation(db):
    return db.execute("SELECT COALESCE(MAX(generation),0) FROM source_change").fetchone()[0]


def _change(db, source, version, kind, enabled):
    event = db.execute(
        "INSERT INTO source_change(source,version,change) VALUES(?,?,?)",
        (source, version, kind),
    )
    db.execute("""
        INSERT INTO source_head VALUES(?,?,?,?)
        ON CONFLICT(source) DO UPDATE SET version=excluded.version,enabled=excluded.enabled,
          generation=excluded.generation
    """, (source, version, enabled, event.lastrowid))
    return {"source": source, "version": version, "generation": event.lastrowid, "enabled": bool(enabled)}


def publish(db, data):
    source = identifier(data["source"])
    version = integer(data["version"], "version", 1)
    audience = identifier(data["audience"])
    caption = label(data["caption"])
    effective = integer(data["effective"], "effective")
    expires = data.get("expires")
    if expires is not None:
        integer(expires, "expires", effective + 1)
    from . import term_comparison

    details = term_comparison.parse_record(data["details"])
    expected = db.execute("SELECT COALESCE(MAX(version),0)+1 FROM source_revision WHERE source=?",
                          (source,)).fetchone()[0]
    if version != expected:
        raise ServiceError(409, "outdated_revision", f"Next version is {expected}")
    db.execute("INSERT INTO source_revision VALUES(?,?,?,?,?,?,?)",
               (source, version, audience, caption, json.dumps(details, sort_keys=True), effective, expires))
    return _change(db, source, version, "publish", 1)


def withdraw(db, data):
    source = identifier(data["source"])
    version = integer(data["version"], "version", 1)
    head = db.execute("SELECT * FROM source_head WHERE source=?", (source,)).fetchone()
    if head is None:
        raise ServiceError(404, "source_missing", "Source was never published")
    if head["version"] != version or not head["enabled"]:
        raise ServiceError(409, "withdraw_conflict", "Only the live head can be withdrawn")
    return _change(db, source, version, "withdraw", 0)


def eligible(db, audiences, now):
    if audiences == []:
        return []
    if audiences is not None and len(audiences) > 32:
        raise ValueError("Too many audience groups")
    terms = [now, now]
    audience_filter = ""
    if audiences is not None:
        placeholders = ",".join("?" for _ in audiences)
        audience_filter = f"AND r.audience IN ({placeholders})"
        terms.extend(audiences)
    result = []
    for row in db.execute(f"""
        SELECT r.*,h.generation FROM source_revision r
        JOIN source_head h ON h.source=r.source AND h.version=r.version
        WHERE h.enabled=1 AND r.effective<=? AND (r.expires IS NULL OR r.expires>?)
          {audience_filter}
        ORDER BY r.source
    """, terms):
        entry = dict(row)
        entry["details"] = json.loads(entry["details"])
        result.append(entry)
    return result


def history(db, data):
    source = identifier(data["source"])
    limit = integer(data.get("limit", 20), "limit", 1, 100)
    records = db.execute("""
        SELECT s.generation,s.version,s.change,r.audience,r.effective,r.expires
        FROM source_change s JOIN source_revision r
        ON s.source=r.source AND s.version=r.version
        WHERE s.source=? ORDER BY s.generation DESC LIMIT ?
    """, (source, limit))
    return {"source": source, "changes": [dict(row) for row in records]}


def citation(entry):
    return {
        "id": entry["source"],
        "version": entry["version"],
        "generation": entry["generation"],
        "caption": entry["caption"],
        "expires": entry["expires"],
    }
