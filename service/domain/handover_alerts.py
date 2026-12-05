"""Lowest-price handover subscriptions for payment clauses.

A subscription remembers which suppliers currently hold the lowest visible USD
quote for a payment clause on a contract date.  A handover notice is issued only
when that set of suppliers changes.  Late revision records can re-shape an
already-issued notice: splitting one handover into two steps, or restoring the
original representation.  Each notice has a receipt.  Signed receipts are never
rewritten; corrections are delivered as separate notices.  A revision is applied
once per identifier, so retries never emit duplicate notices.
"""

from decimal import Decimal
import json
import re

from ..errors import ServiceError
from . import buyer_access, clause_editions, term_comparison
from .clause_editions import identifier, integer

RECEIPT = re.compile(r"[a-z0-9][a-z0-9._:-]{0,127}\Z")
MAX_SUPPLIERS = 8


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS handover_subscription(
            subscription TEXT PRIMARY KEY,
            desk TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind='payment'),
            suppliers TEXT NOT NULL,
            as_of TEXT NOT NULL,
            roster TEXT NOT NULL,
            next_sequence INTEGER NOT NULL CHECK(next_sequence>0),
            created_at INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS handover_notice(
            notice TEXT PRIMARY KEY,
            subscription TEXT NOT NULL,
            desk TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('handover','correction')),
            origin TEXT NOT NULL,
            from_roster TEXT NOT NULL,
            to_roster TEXT NOT NULL,
            base_roster TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','signed','withdrawn')),
            revision TEXT,
            detail TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            signed_at INTEGER,
            UNIQUE(subscription,sequence),
            FOREIGN KEY(subscription) REFERENCES handover_subscription(subscription)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS handover_notice_branch "
               "ON handover_notice(subscription,origin,sequence)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS handover_revision(
            subscription TEXT NOT NULL,
            revision TEXT NOT NULL,
            digest TEXT NOT NULL,
            result TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY(subscription,revision)
        )
    """)


def _dumps(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _loads(value):
    return json.loads(value)


def roster_value(value, field="roster"):
    if not isinstance(value, list) or len(value) > MAX_SUPPLIERS:
        raise ValueError(f"{field} must be an array of at most {MAX_SUPPLIERS} identifiers")
    items = sorted(identifier(item) for item in value)
    if len(items) != len(set(items)):
        raise ValueError(f"{field} contains duplicates")
    return items


def step_values(value):
    if not isinstance(value, list) or not value or len(value) > MAX_SUPPLIERS:
        raise ValueError("steps must be a nonempty array of rosters")
    return [roster_value(item, "steps item") for item in value]


def receipt_value(value):
    if not isinstance(value, str) or not RECEIPT.fullmatch(value):
        raise ValueError("Use a lowercase receipt identifier containing at most 128 characters")
    return value


def subscription_view(row):
    return {
        "subscription": row["subscription"],
        "desk": row["desk"],
        "kind": row["kind"],
        "suppliers": _loads(row["suppliers"]),
        "as_of": row["as_of"],
        "roster": _loads(row["roster"]),
    }


def notice_view(row):
    return {
        "receipt": row["notice"],
        "subscription": row["subscription"],
        "desk": row["desk"],
        "sequence": row["sequence"],
        "kind": row["kind"],
        "origin": row["origin"],
        "from_roster": _loads(row["from_roster"]),
        "to_roster": _loads(row["to_roster"]),
        "base_roster": _loads(row["base_roster"]),
        "status": row["status"],
        "revision": row["revision"],
        "detail": _loads(row["detail"]),
        "created_at": row["created_at"],
        "signed_at": row["signed_at"],
    }


def owned(db, desk, name):
    row = db.execute("SELECT * FROM handover_subscription WHERE subscription=?",
                     (name,)).fetchone()
    if row is None or row["desk"] != desk:
        raise ServiceError(404, "subscription_missing", "No handover subscription in this desk")
    return row


def notice_row(db, desk, value):
    row = db.execute("SELECT * FROM handover_notice WHERE notice=? AND desk=?",
                     (receipt_value(value), desk)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_missing", "No handover receipt in this desk")
    return row


def lowest_usd(entries, query):
    """Return the suppliers tied for the lowest visible USD payment quote."""
    candidates, quotes = {}, {}
    for supplier in query["suppliers"]:
        matching = [
            item for item in entries
            if item["details"]["supplier"] == supplier
            and item["details"]["kind"] == query["kind"]
            and item["details"]["starts"] <= query["as_of"] < item["details"]["ends"]
            and item["details"]["unit"] == "usd"
        ]
        if not matching:
            continue
        greatest = max((item["details"]["priority"], item["details"]["starts"])
                       for item in matching)
        winning = [item for item in matching
                   if (item["details"]["priority"], item["details"]["starts"]) == greatest]
        amounts = {item["details"]["amount"] for item in winning}
        if len(amounts) != 1:
            continue  # Same-rank clauses disagree; no unambiguous quote.
        candidates[supplier] = Decimal(next(iter(amounts)))
        quotes[supplier] = format(candidates[supplier].normalize(), "f")
    if not candidates:
        return [], {}
    minimum = min(candidates.values())
    return sorted(name for name, value in candidates.items() if value == minimum), quotes


def query_of(row):
    return {"suppliers": _loads(row["suppliers"]), "kind": row["kind"], "as_of": row["as_of"]}


def current_roster(db, row, at):
    policy = buyer_access.effective(db, row["desk"], at)
    entries = clause_editions.eligible(db, policy["audiences"], at)
    return lowest_usd(entries, query_of(row))


def subscribe(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    name = identifier(data["subscription"])
    raw = data["query"]
    if not isinstance(raw, dict):
        raise ValueError("query must be a JSON object")
    query = term_comparison.parse_query(raw)
    if query["kind"] != "payment":
        raise ValueError("Handover alerts track payment clauses")
    buyer_access.effective(db, desk, at)
    existing = db.execute("SELECT * FROM handover_subscription WHERE subscription=?",
                          (name,)).fetchone()
    if existing is not None:
        if existing["desk"] != desk:
            raise ServiceError(404, "subscription_missing", "No handover subscription in this desk")
        if (_loads(existing["suppliers"]) != sorted(query["suppliers"])
                or existing["kind"] != query["kind"] or existing["as_of"] != query["as_of"]):
            raise ServiceError(409, "subscription_conflict",
                               "A different handover subscription already uses this name")
        return subscription_view(existing)
    roster, _ = lowest_usd(clause_editions.eligible(
        db, buyer_access.effective(db, desk, at)["audiences"], at), query)
    db.execute("""
        INSERT INTO handover_subscription
        (subscription,desk,kind,suppliers,as_of,roster,next_sequence,created_at)
        VALUES (?,?,?,?,?,?,1,?)
    """, (name, desk, query["kind"], _dumps(sorted(query["suppliers"])),
          query["as_of"], _dumps(roster), at))
    return subscription_view(owned(db, desk, name))


def _insert(db, sub, sequence, kind, origin, from_roster, to_roster, base,
            status, revision, detail, at):
    receipt = f"{sub['subscription']}-{sequence}"
    db.execute("""
        INSERT INTO handover_notice
        (notice,subscription,desk,sequence,kind,origin,from_roster,to_roster,base_roster,
         status,revision,detail,created_at,signed_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (receipt, sub["subscription"], sub["desk"], sequence, kind, origin,
          _dumps(from_roster), _dumps(to_roster), _dumps(base), status, revision,
          _dumps(detail), at, at if status == "signed" else None))
    db.execute("UPDATE handover_subscription SET next_sequence=? WHERE subscription=?",
               (sequence + 1, sub["subscription"]))
    return db.execute("SELECT * FROM handover_notice WHERE notice=?", (receipt,)).fetchone()


def refresh(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    buyer_access.effective(db, desk, at)
    name = data.get("subscription")
    if name is None:
        rows = db.execute("SELECT * FROM handover_subscription WHERE desk=? "
                          "ORDER BY subscription", (desk,)).fetchall()
    else:
        rows = [owned(db, desk, identifier(name))]
    changes, notices = [], []
    for row in rows:
        roster, quotes = current_roster(db, row, at)
        previous = _loads(row["roster"])
        entry = {"subscription": row["subscription"], "previous": previous,
                 "roster": roster, "changed": roster != previous, "quotes": quotes,
                 "receipt": None}
        if roster != previous:
            sequence = row["next_sequence"]
            origin = f"{row['subscription']}-{sequence}"
            inserted = _insert(db, row, sequence, "handover", origin, previous, roster,
                               previous, "pending", None, {"quotes": quotes}, at)
            # A pending notice from an earlier handover can no longer be signed
            # once a newer one exists.  Signed receipts are left untouched.
            superseded = db.execute("""
                SELECT notice FROM handover_notice
                WHERE subscription=? AND status='pending' AND origin!=?
            """, (row["subscription"], origin)).fetchall()
            for old in superseded:
                db.execute("UPDATE handover_notice SET status='withdrawn' WHERE notice=?",
                           (old["notice"],))
            db.execute("UPDATE handover_subscription SET roster=? WHERE subscription=?",
                       (_dumps(roster), row["subscription"]))
            entry["receipt"] = inserted["notice"]
            entry["superseded"] = [old["notice"] for old in superseded]
            notices.append(notice_view(inserted))
        changes.append(entry)
    return {"desk": desk, "at": at, "subscriptions": changes, "notices": notices}


def _branch(db, subscription, origin):
    return db.execute("""
        SELECT * FROM handover_notice WHERE subscription=? AND origin=? ORDER BY sequence
    """, (subscription, origin)).fetchall()


def _latest_signed(branch):
    signed = [row for row in branch if row["status"] == "signed"]
    return signed[-1] if signed else None


def _withdraw_pending(db, branch):
    for row in branch:
        if row["status"] == "pending":
            db.execute("UPDATE handover_notice SET status='withdrawn' WHERE notice=?",
                       (row["notice"],))


def _reactivate(db, root):
    db.execute("UPDATE handover_notice SET status='pending',signed_at=NULL WHERE notice=?",
               (root["notice"],))


def _correction(db, sub, origin, root, final, revision, detail, at):
    sequence = sub["next_sequence"]
    row = _insert(db, sub, sequence, "correction", origin, _loads(root["from_roster"]),
                  final, _loads(root["base_roster"]), "pending", revision, detail, at)
    db.execute("UPDATE handover_subscription SET roster=? WHERE subscription=?",
               (_dumps(final), sub["subscription"]))
    return notice_view(row)


def _resolve(db, desk, sub, data):
    supplied = data.get("original", data.get("receipt"))
    if supplied is None:
        row = db.execute("""
            SELECT * FROM handover_notice WHERE subscription=? AND status!='withdrawn'
            ORDER BY sequence DESC LIMIT 1
        """, (sub["subscription"],)).fetchone()
        if row is None:
            raise ServiceError(409, "revision_conflict", "No live notice can be revised")
        return row
    row = notice_row(db, desk, supplied)
    if row["subscription"] != sub["subscription"]:
        raise ServiceError(404, "receipt_missing", "Receipt belongs to another subscription")
    return row


def record_revision(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    name = identifier(data["subscription"])
    sub = owned(db, desk, name)
    revision = identifier(data["revision"])
    kind = data.get("kind", "split")
    if kind not in ("split", "restore"):
        raise ValueError("Unknown handover revision kind")
    steps = step_values(data["steps"]) if kind == "split" else []
    digest = _dumps({"kind": kind, "steps": steps,
                     "original": data.get("original", data.get("receipt"))})
    cached = db.execute("SELECT * FROM handover_revision WHERE subscription=? AND revision=?",
                        (name, revision)).fetchone()
    if cached is not None:
        if cached["digest"] != digest:
            raise ServiceError(409, "revision_conflict",
                               "Revision identifier was used for different input")
        result = _loads(cached["result"])
        result["duplicate"] = True
        return result
    buyer_access.effective(db, desk, at)
    target = _resolve(db, desk, sub, data)
    origin = target["origin"]
    root = db.execute("SELECT * FROM handover_notice WHERE notice=?", (origin,)).fetchone()
    later = db.execute("""
        SELECT 1 FROM handover_notice
        WHERE subscription=? AND origin!=? AND sequence>?
        LIMIT 1
    """, (name, origin, root["sequence"])).fetchone()
    if later is not None:
        raise ServiceError(409, "revision_superseded",
                           "A later handover superseded this notice")
    branch = _branch(db, name, origin)
    base = _loads(root["base_roster"])

    if kind == "split":
        final = steps[-1]
        detail = {"path": [_loads(root["from_roster"])] + steps}
    else:
        final = _loads(root["to_roster"])
        detail = {"restored": origin}

    notices = []
    if kind == "restore":
        amendments = [row for row in branch if row["notice"] != root["notice"]]
        live = [row for row in amendments if row["status"] != "withdrawn"]
        signed_amendment = _latest_signed(amendments)
        if signed_amendment is not None:
            # The correction was already acknowledged.  Restoring the same
            # original twice is a no-op; otherwise send a correcting notice.
            _withdraw_pending(db, branch)
            if _loads(signed_amendment["to_roster"]) == final:
                outcome = "unchanged"
            else:
                notices.append(_correction(db, sub, origin, root, final,
                                           revision, detail, at))
                outcome = "restored"
        elif live:
            # The first correction was never acknowledged: simply withdraw it.
            # Retrying the revision leaves the signed original in force.
            _withdraw_pending(db, branch)
            if root["status"] == "withdrawn":
                _reactivate(db, root)
            db.execute("UPDATE handover_subscription SET roster=? WHERE subscription=?",
                       (_dumps(final), name))
            outcome = "withdrawn"
        else:
            outcome = "unchanged"
    elif root["status"] == "signed":
        # A signed receipt is retained verbatim; the split becomes a correction.
        _withdraw_pending(db, branch)
        notices.append(_correction(db, sub, origin, root, final, revision, detail, at))
        outcome = "correction"
    else:
        # Nothing acknowledged yet: withdraw the original (and any pending
        # corrections) and deliver only the revision's own steps.
        _withdraw_pending(db, branch)
        sequence = sub["next_sequence"]
        from_value = _loads(root["from_roster"])
        for index, to_value in enumerate(steps):
            inserted = _insert(db, sub, sequence + index, "handover", origin,
                               from_value, to_value, base, "pending", revision, detail, at)
            notices.append(notice_view(inserted))
            from_value = to_value
        db.execute("UPDATE handover_subscription SET roster=? WHERE subscription=?",
                   (_dumps(final), name))
        outcome = "split" if len(steps) > 1 else "replaced"

    sub = owned(db, desk, name)
    result = {"subscription": name, "revision": revision, "original": origin,
              "outcome": outcome, "roster": _loads(sub["roster"]), "notices": notices,
              "duplicate": False}
    db.execute("INSERT INTO handover_revision VALUES(?,?,?,?,?)",
               (name, revision, digest, _dumps(result), at))
    return result


def acknowledge(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    buyer_access.effective(db, desk, at)
    row = notice_row(db, desk, data["receipt"])
    if at < row["created_at"]:
        raise ServiceError(409, "acknowledge_backdated",
                           "A notice cannot be signed before it was issued")
    if row["status"] == "withdrawn":
        raise ServiceError(409, "receipt_withdrawn", "The notice was withdrawn before signing")
    if row["status"] == "signed":
        return notice_view(row)
    db.execute("UPDATE handover_notice SET status='signed',signed_at=? "
               "WHERE notice=? AND status='pending'", (at, row["notice"]))
    return notice_view(db.execute("SELECT * FROM handover_notice WHERE notice=?",
                                  (row["notice"],)).fetchone())


def current_notice(db, subscription):
    """The live notice belonging to the subscription's latest handover origin."""
    row = db.execute("""
        SELECT * FROM handover_notice
        WHERE subscription=? AND status!='withdrawn'
        ORDER BY sequence DESC LIMIT 1
    """, (subscription,)).fetchone()
    return row


def read(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    buyer_access.effective(db, desk, at)
    row = notice_row(db, desk, data["receipt"])
    sub = owned(db, desk, row["subscription"])
    branch = _branch(db, sub["subscription"], row["origin"])
    live = [item for item in branch if item["status"] != "withdrawn"]
    current = current_notice(db, sub["subscription"]) or (live[-1] if live else None)
    return {
        "receipt": row["notice"],
        "subscription": sub["subscription"],
        "desk": desk,
        "roster": _loads(sub["roster"]),
        "current": notice_view(current) if current else None,
        "notices": [notice_view(item) for item in branch],
    }


def history(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    buyer_access.effective(db, desk, at)
    name = identifier(data["subscription"])
    owned(db, desk, name)
    limit = integer(data.get("limit", 20), "limit", 1, 100)
    rows = db.execute("SELECT * FROM handover_notice WHERE subscription=? "
                      "ORDER BY sequence DESC LIMIT ?", (name, limit))
    return {"subscription": name, "notices": [notice_view(row) for row in rows]}
