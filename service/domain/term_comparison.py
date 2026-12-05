"""Search effective, audience-scoped evidence and explain the business decision."""

import re
import unicodedata

from . import buyer_access, clause_editions
from .clause_editions import identifier, integer, label


def normalized(value):
    return "".join(character for character in unicodedata.normalize("NFKD", value).casefold()
                   if not unicodedata.combining(character))


def terms(value):
    return set(re.findall(r"[^\W_]+", normalized(value), re.UNICODE))


def enum(value, options, field):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"Unknown {field}")
    return value


def identifiers(value, field, limit=32):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{field} must be an array of at most {limit} identifiers")
    items = [identifier(item) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"{field} contains duplicates")
    return items


def request(data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    raw_query = data["query"]
    if not isinstance(raw_query, dict):
        raise ValueError("query must be a JSON object")
    return desk, at, parse_query(raw_query)


def retrieval(db, desk, at, query):
    policy = buyer_access.effective(db, desk, at)
    entries = clause_editions.eligible(db, policy["audiences"], at)
    matches, report = evaluate(entries, query)
    return {
        "desk": desk,
        "policy_revision": policy["revision"],
        "source_generation": clause_editions.current_generation(db),
        "report": report,
        "citations": [clause_editions.citation(item) for item in matches],
    }


def search(db, data):
    desk, at, query = request(data)
    result = retrieval(db, desk, at, query)
    result["query"] = query
    return result


def search_explain(db, data):
    result = search(db, data)
    return {
        "desk": result["desk"],
        "policy_revision": result["policy_revision"],
        "sources_used": [item["id"] for item in result["citations"]],
        "decision": result["report"].get("status"),
    }

from decimal import Decimal, InvalidOperation
from datetime import date

CLAUSES = {"termination", "payment", "escalation", "warranty"}
UNITS = {"days", "pct", "usd"}


def amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,9}(?:\.\d{1,4})?", value):
        raise ValueError("Clause amounts must be decimal strings with explicit units")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Invalid clause amount") from exc
    if parsed > 100_000_000:
        raise ValueError("Clause amount exceeds supported range")
    return format(parsed.normalize(), "f")


def date_value(value):
    if not isinstance(value, str):
        raise ValueError("Business dates use YYYY-MM-DD")
    day = date.fromisoformat(value)
    if value != day.isoformat():
        raise ValueError("Business dates use YYYY-MM-DD")
    return value


def parse_record(value):
    unit = enum(value["unit"], UNITS, "clause unit")
    parsed = amount(value["amount"])
    if unit == "pct" and Decimal(parsed) > 100:
        raise ValueError("A percentage exceeds 100")
    if unit == "days" and Decimal(parsed) != Decimal(parsed).to_integral_value():
        raise ValueError("Day counts must be whole")
    start = date_value(value["starts"])
    finish = date_value(value["ends"])
    if finish <= start:
        raise ValueError("Clause window must be nonempty")
    return {
        "supplier": identifier(value["supplier"]),
        "kind": enum(value["kind"], CLAUSES, "clause kind"),
        "unit": unit,
        "amount": parsed,
        "starts": start,
        "ends": finish,
        "priority": integer(value.get("priority", 0), "priority", 0, 9),
        "section": label(value["section"], 96),
    }


def parse_query(value):
    suppliers = identifiers(value["suppliers"], "suppliers", 8)
    if len(suppliers) < 2:
        raise ValueError("Compare at least two suppliers")
    return {"suppliers": suppliers, "kind": enum(value["kind"], CLAUSES, "clause kind"),
            "as_of": date_value(value["as_of"])}


def clause_group(entries, supplier, query):
    matching = [item for item in entries if item["details"]["supplier"] == supplier
                and item["details"]["kind"] == query["kind"]
                and item["details"]["starts"] <= query["as_of"] < item["details"]["ends"]]
    if not matching:
        return []
    greatest = max((item["details"]["priority"], item["details"]["starts"]) for item in matching)
    return [item for item in matching
            if (item["details"]["priority"], item["details"]["starts"]) == greatest]


def row_report(supplier, winning):
    if not winning:
        return {"supplier": supplier, "state": "unverified"}
    distinct = {(item["details"]["unit"], item["details"]["amount"]) for item in winning}
    if len(distinct) > 1:
        return {"supplier": supplier, "state": "conflict",
                "sections": [item["details"]["section"] for item in winning]}
    unit, value = next(iter(distinct))
    return {"supplier": supplier, "state": "comparable", "unit": unit,
            "amount": value, "section": winning[0]["details"]["section"]}


def compare(rows):
    if any(row["state"] != "comparable" for row in rows):
        return {"basis": None, "smallest": []}
    units = {row["unit"] for row in rows}
    if len(units) != 1:
        return {"basis": None, "smallest": []}
    minimum = min(Decimal(row["amount"]) for row in rows)
    return {"basis": next(iter(units)), "smallest": [row["supplier"] for row in rows
                                                   if Decimal(row["amount"]) == minimum]}


def evaluate(entries, query):
    matches = []
    rows = []
    for supplier in query["suppliers"]:
        winning = clause_group(entries, supplier, query)
        rows.append(row_report(supplier, winning))
        matches.extend(winning)
    report = compare(rows)
    if report["basis"] is not None:
        state = "complete"
    elif matches:
        state = "incomparable"
    else:
        state = "unknown"
    return matches, {"status": state, "clauses": rows, **report}
