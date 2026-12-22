"""Apply the hand-written corrections and report those that no longer fit the code."""

from __future__ import annotations

import fnmatch
from collections.abc import Callable
from typing import Any


def apply(
    graph: dict[str, Any],
    corrections: dict[str, Any],
    descriptions: dict[str, str],
    describe_field: Callable[[str], dict[str, Any]],
) -> list[str]:
    """Change the graph in place, return one message per stale correction."""
    stale: list[str] = []
    edges = {(e["process"], e["field"], e["kind"]): e for e in graph["edges"]}
    processes = {p["id"]: p for p in graph["processes"]}

    for item in corrections.get("remove_edges") or ():
        if "step" in item:
            # Only for the steps, see `steps.add`
            continue
        matches = [k for k in edges if _matches(k, item)]
        if not matches:
            stale.append(f"remove_edges: nothing to remove for {_label(item)}")
        for key in matches:
            del edges[key]

    for item in corrections.get("add_edges") or ():
        if item["process"] not in processes:
            stale.append(f"add_edges: no process {item['process']}")
            continue
        for kind in item["kind"].split("+"):
            key = (item["process"], item["field"], kind)
            if key in edges and edges[key]["status"] == "extracted":
                stale.append(f"add_edges: {_label(item)} is now extracted, drop the correction")
                continue
            edges[key] = {
                "process": item["process"],
                "field": item["field"],
                "kind": kind,
                "times": item.get("times", []),
                "places": [{"place": item["place"], "routine": item.get("routine", "")}],
                "status": "manual",
                "note": item.get("note", ""),
            }

    for item in corrections.get("uncertain_edges") or ():
        matches = [k for k in edges if _matches(k, item)]
        if not matches:
            stale.append(f"uncertain_edges: no edge {_label(item)}")
        for key in matches:
            edges[key].update(status="uncertain", note=item["note"])

    for process, inputs in (corrections.get("prescribed_inputs") or {}).items():
        if process in processes:
            processes[process]["prescribed_inputs"] = inputs
        else:
            stale.append(f"prescribed_inputs: no process {process}")

    graph["edges"] = list(edges.values())
    for edge in graph["edges"]:
        if edge["field"] not in graph["fields"]:
            graph["fields"][edge["field"]] = describe_field(edge["field"])
    for field_id, values in (corrections.get("fields") or {}).items():
        if field_id in graph["fields"]:
            graph["fields"][field_id].update(values)
        else:
            stale.append(f"fields: no field {field_id}")

    _drop_unwritten(graph)
    stale += _describe(graph["fields"], descriptions)
    return stale


def _matches(key: tuple[str, str, str], item: dict) -> bool:
    # [ starts a character class in fnmatch, but is part of our ids
    pattern = item["field"].replace("[", "[[]")
    return key[0] == item["process"] and fnmatch.fnmatchcase(key[1], pattern) and key[2] in item["kind"].split("+")


def _label(item: dict) -> str:
    return f"{item['process']} {item['kind']} {item['field']}"


def _drop_unwritten(graph: dict[str, Any]) -> None:
    """A field that nothing writes any more is static and leaves the graph."""
    written = {e["field"] for e in graph["edges"] if e["kind"] == "write"}
    graph["edges"] = [e for e in graph["edges"] if e["field"] in written]
    for halo in graph["halos"]:
        halo["fields"] = [f for f in halo["fields"] if f["field"] in written]
    graph["halos"] = [h for h in graph["halos"] if h["fields"]]
    graph["fields"] = {f: v for f, v in sorted(graph["fields"].items()) if f in written}


def _describe(fields: dict[str, dict], descriptions: dict[str, str]) -> list[str]:
    stale = []
    for pattern, description in descriptions.items():
        matches = fnmatch.filter(fields, pattern.replace("[", "[[]")) if pattern not in fields else [pattern]
        if not matches:
            stale.append(f"descriptions: no field {pattern}")
        for field_id in matches:
            # An exact id wins over a pattern
            if pattern == field_id or pattern not in fields and field_id not in descriptions:
                fields[field_id]["description"] = description
    for values in fields.values():
        values.setdefault("description", "")
    return stale


def changes(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Describe the difference between two builds in terms of fields, processes and edges."""
    lines = []
    for name, ids in {
        "field": lambda g: set(g["fields"]),
        "process": lambda g: {p["id"] for p in g["processes"]},
        "edge": lambda g: {f"{e['process']} {e['kind']} {e['field']}" for e in g["edges"]},
        "halo exchange": lambda g: {
            f"{h['process']} {h['routine']} {f['field']}" for h in g["halos"] for f in h["fields"]
        },
    }.items():
        before, after = ids(old), ids(new)
        lines += [f"+ {name} {i}" for i in sorted(after - before)]
        lines += [f"- {name} {i}" for i in sorted(before - after)]
    return lines
