"""JSON view semantics for reader payloads (H1/J1).

A records array — a JSON file whose top level is a list of flat objects — is
what an experiment's scores or a run's manifest looks like, and it is read by
its columns, not by scrolling raw text. The view ships both readings and the
page offers the toggle.
"""

import json

# The payload budget a JSON view is willing to build a table for. A records
# array over this stays raw text with a notice and a download.
MAX_TABLE_BUDGET_BYTES = 4_000_000


def parse_json_records(text):
    """Classify a JSON document for the reader: a records array is a table.

    Returns a dict with ``mode`` ("table" or "raw"), and for tables the
    ``columns`` and ``rows``; invalid JSON is raw with ``invalid`` set.
    """
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return {"mode": "raw", "invalid": True}
    if (
        isinstance(parsed, list)
        and parsed
        and all(isinstance(item, dict) for item in parsed)
    ):
        columns = []
        for item in parsed:
            for key in item:
                if key not in columns:
                    columns.append(key)
        rows = [[item.get(c) for c in columns] for item in parsed]
        return {"mode": "table", "columns": columns, "rows": rows, "invalid": False}
    return {"mode": "raw", "invalid": False}


def build_view(text, budget=MAX_TABLE_BUDGET_BYTES):
    """The full view descriptor: records table, truncation and download notices."""
    over_budget = len(text.encode("utf-8")) > budget
    parsed = parse_json_records(text)
    view = {
        "truncated": over_budget,
        "downloadable": over_budget,
    }
    if over_budget:
        # Over budget the table is not built; the raw text stays and the
        # notice says so. The download link is the way to read the file.
        view["mode"] = "raw"
        view["invalid"] = parsed.get("invalid", False)
        return view
    view.update(parsed)
    return view
