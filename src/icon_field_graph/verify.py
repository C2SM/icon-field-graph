"""Compare the extracted edges with lists made by reading the code."""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any


def mismatches(
    graph: dict[str, Any], readings: Path, settled: dict[str, dict[str, str]]
) -> dict[str, list[str]]:
    """
    Return per process the accesses only one side has, and entries of `settled` without a use.

    `settled` maps process and "kind field" to the reason why a difference is fine.
    """
    identify, species = _naming(graph)
    result = {}
    for path in sorted(readings.glob("*.json")):
        for process, reading in json.loads(path.read_text()).items():
            if process in ("descriptions", "prescribed_inputs"):
                continue
            ours = {
                (e["kind"], e["field"]): e["places"][0]["place"]
                for e in graph["edges"]
                if e["process"] == process
            } | {
                ("halo", f["field"]): h["place"]
                for h in graph["halos"]
                if h["process"] == process
                for f in h["fields"]
                if not graph["fields"][f["field"]].get("scope")
            }
            result[process] = _differences(_theirs(reading, identify, species), ours, settled.get(process) or {})
    return result


def step_mismatches(
    graph: dict[str, Any], readings: Path, settled: dict[str, dict[str, str]]
) -> dict[str, list[str]]:
    """The same for steps, with readings that list steps instead of processes."""
    identify, species = _naming(graph, local=True)
    result = {}
    for path in sorted(readings.glob("*.json")):
        for step, reading in json.loads(path.read_text()).items():
            if "." not in step:
                # Notes about the whole process
                continue
            ours = {
                (e["kind"], e["field"]): e["places"][0]["place"]
                for e in graph["step_edges"]
                if e["step"] == step
            } | {
                ("halo", f["field"]): h["place"]
                for h in graph["halos"]
                if h.get("step") == step
                for f in h["fields"]
            }
            result[step] = _differences(_theirs(reading, identify, species), ours, settled.get(step) or {})
    return result


def _naming(graph: dict[str, Any], local: bool = False) -> tuple[Callable[[str], str], list[str]]:
    # Arrays local to a process are only in the readings of steps
    fields = {i: f for i, f in graph["fields"].items() if local or not f.get("scope")}
    ids = {i.lower(): i for i in fields}
    by_alias = {f["label"]: i for i, f in fields.items() if "[" not in i and not f.get("scope")}
    by_alias |= {a: i for i, f in fields.items() for a in f["aliases"]}
    species = [f["label"] for i, f in fields.items() if i.startswith("prog.tracer[")]
    return lambda name: _identify(name, ids, by_alias), species


def _theirs(reading: dict, identify: Callable[[str], str], species: list[str]) -> dict[tuple[str, str], str]:
    return {
        (kind, identify(f)): place
        for kind in ("read", "write")
        for name, place in reading[f"{kind}s"].items()
        for f in _expand(name, species)
    } | {
        ("halo", identify(f)): halo["place"]
        for halo in reading["halos"]
        for name in halo["fields"]
        for f in _expand(name, species)
    }


def _differences(theirs: dict, ours: dict, reasons: dict[str, str]) -> list[str]:
    used = set()
    lines = []
    for side, one, other in (("by hand", theirs, ours), ("extracted", ours, theirs)):
        for kind, field in sorted(one.keys() - other.keys()):
            entry = next((r for r in reasons if _covers(r, kind, field)), None)
            used.add(entry)
            if entry is None:
                lines.append(f"only {side}: {kind} {field}  {one[kind, field]}")
    return lines + [f"settled, but there is no difference: {r}" for r in reasons if r not in used]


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
