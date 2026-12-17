"""Compare the extracted edges with lists made by reading the code."""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Any


def mismatches(
    graph: dict[str, Any], readings: Path, settled: dict[str, dict[str, str]]
) -> dict[str, list[str]]:
    """
    Return per process the accesses only one side has, and entries of `settled` without a use.

    `settled` maps process and "kind field" to the reason why a difference is fine.
    """
    ids = {i.lower(): i for i in graph["fields"]}
    by_alias = {f["label"]: i for i, f in graph["fields"].items() if "[" not in i}
    by_alias |= {a: i for i, f in graph["fields"].items() for a in f["aliases"]}
    species = [f["label"] for i, f in graph["fields"].items() if i.startswith("prog.tracer[")]
    result = {}
    for path in sorted(readings.glob("*.json")):
        for process, reading in json.loads(path.read_text()).items():
            if process in ("descriptions", "prescribed_inputs"):
                continue
            theirs = {
                (kind, _identify(f, ids, by_alias)): place
                for kind in ("read", "write")
                for name, place in reading[f"{kind}s"].items()
                for f in _expand(name, species)
            } | {
                ("halo", _identify(f, ids, by_alias)): halo["place"]
                for halo in reading["halos"]
                for name in halo["fields"]
                for f in _expand(name, species)
            }
            ours = {
                (e["kind"], e["field"]): e["places"][0]["place"]
                for e in graph["edges"]
                if e["process"] == process
            } | {
                ("halo", f["field"]): h["place"]
                for h in graph["halos"]
                if h["process"] == process
                for f in h["fields"]
            }
            reasons = settled.get(process) or {}
            used = set()
            lines = []
            for side, one, other in (("by hand", theirs, ours), ("extracted", ours, theirs)):
                for kind, field in sorted(one.keys() - other.keys()):
                    entry = next((r for r in reasons if _covers(r, kind, field)), None)
                    used.add(entry)
                    if entry is None:
                        lines.append(f"only {side}: {kind} {field}  {one[kind, field]}")
            lines += [f"settled, but there is no difference: {r}" for r in reasons if r not in used]
            result[process] = lines
    return result


def _identify(name: str, ids: dict[str, str], by_alias: dict[str, str]) -> str:
    """Return the id of the graph for a name that may be an alias."""
    if name.lower() in ids:
        return ids[name.lower()]
    if name.startswith("cloud_mig_input."):
        return name
    base, bracket, species = name.partition(".")[2].partition("[")
    home = by_alias.get(base)
    if home is None:
        return name
    return f"{home.partition('[')[0]}[{species}" if bracket else home


def _expand(name: str, species: list[str]) -> list[str]:
    return [name.replace("[all]", f"[{s}]") for s in species] if "[all]" in name else [name]


def _covers(entry: str, kind: str, field: str) -> bool:
    return fnmatch.fnmatchcase(f"{kind} {field}", entry.replace("[", "[[]"))
