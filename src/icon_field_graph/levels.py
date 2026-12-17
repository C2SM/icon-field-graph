"""Work out what is only of interest inside a scheme."""

from __future__ import annotations

from typing import Any


def mark(graph: dict[str, Any]) -> None:
    """
    Mark reads served inside a scheme as `inner`, and scheme-internal fields.

    A field is internal if one scheme alone touches it, does not need its value
    from before, and passes it on between its own parts. A field that nothing
    reads is there for output, unless it was never registered.
    """
    order = {p["id"]: i for i, p in enumerate(graph["processes"])}
    scheme = {p["id"]: p["parent"] or p["id"] for p in graph["processes"]}
    writes: dict[str, list[str]] = {}
    for edge in graph["edges"]:
        if edge["kind"] == "write":
            writes.setdefault(edge["field"], []).append(edge["process"])

    first_read: dict[tuple[str, str], int] = {}
    for edge in graph["edges"]:
        if edge["kind"] == "read":
            key = (scheme[edge["process"]], edge["field"])
            first_read[key] = min(first_read.get(key, len(order)), order[edge["process"]])

    for edge in graph["edges"]:
        process, field = edge["process"], edge["field"]
        family = scheme[process]
        if edge["kind"] == "read" and any(
            scheme[w] == family and order[w] < order[process] and order[w] < first_read[family, field]
            for w in writes.get(field, ())
        ):
            edge["inner"] = True

    users: dict[str, set[str]] = {}
    for item in graph["edges"]:
        users.setdefault(item["field"], set()).add(scheme[item["process"]])
    outer = {e["field"] for e in graph["edges"] if e["kind"] == "read" and not e.get("inner")}
    inner = {e["field"] for e in graph["edges"] if e.get("inner")}
    for field_id, values in graph["fields"].items():
        alone = len(users[field_id]) == 1 and field_id not in outer
        if alone and (field_id in inner or not values["place"]):
            values["internal_to"] = next(iter(users[field_id]))
