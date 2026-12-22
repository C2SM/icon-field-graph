"""Split processes into steps and find the arrays the steps pass to each other."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from icon_field_graph.graph import FieldNames
from icon_field_graph.lower import Call, Loop, Routine
from icon_field_graph.registry import statements
from icon_field_graph.trace import LOCAL, Event

_MAX_PLACES = 8
# Loops over blocks are everywhere and say nothing about a step
_QUIET_LOOPS = {"jb"}


@dataclass
class Step:
    slug: str
    name: str
    place: str
    # Line where the step starts in the routine that is split
    start: int = 0
    repeats: str = ""
    events: list[tuple[int, Event]] = field(default_factory=list)
    process: str = ""

    @property
    def id(self) -> str:
        return f"{self.process}.{self.slug}"


def add(
    graph: dict[str, Any],
    events: list[Event],
    names: FieldNames,
    config: dict,
    root: Path,
    corrections: dict | None = None,
) -> None:
    """Add steps, their edges and the arrays passed between steps to the graph.

    `corrections` are those of the process graph, see `corrections.yaml`: removed reads leave the steps too, and
    added edges with a `step` join it.
    """
    corrections = corrections or {}
    definitions = {p["id"]: p["steps"] for p in config["processes"] if "steps" in p}
    parents = {p["id"]: p.get("parent") for p in config["processes"]}
    graph["steps"], graph["step_edges"] = [], []
    # Processes that split the same routine, like the two passes of the dycore, share its local arrays
    groups: dict[str, list[str]] = {}
    for process in graph["processes"]:
        if (id_ := process["id"]) in definitions:
            parent, routine = parents[id_], definitions[id_].get("routine")
            groups.setdefault((parent, routine) if parent and routine else id_, []).append(id_)
    for members in groups.values():
        shared = {parents[m] for m in members}
        scope = shared.pop() if len(members) > 1 and len(shared) == 1 and None not in shared else members[0]
        steps: list[Step] = []
        for process in members:
            own = [(i, e) for i, e in enumerate(events) if e.process == process]
            split, depth = _split(own, definitions[process], root)
            for step in split:
                step.process = process
            steps += split
        _connect(graph, scope, steps, depth, names, root, corrections.get("remove_edges", []))
    known = {s["id"] for s in graph["steps"]}
    for added in corrections.get("add_edges", []):
        if "step" not in added:
            continue
        if added["step"] not in known:
            raise ValueError(f"Corrections: step {added['step']} does not exist")
        place = {"place": added["place"], "routine": ""}
        for kind in added["kind"].split("+"):
            if any(
                e["step"] == added["step"] and e["field"] == added["field"] and e["kind"] == kind
                for e in graph["step_edges"]
            ):
                continue
            graph["step_edges"].append(
                {
                    "step": added["step"],
                    "field": added["field"],
                    "kind": kind,
                    "places": [place],
                    "status": "manual",
                }
            )


def _split(own: list[tuple[int, Event]], definition: dict, root: Path) -> tuple[list[Step], int]:
    """Assign every event of a process to a step, in the order the steps run.

    Also return how deep in the calls the routine is that is split.
    """
    if "ranges" in definition:
        depth, routine = _depth_of(own, definition["routine"])
    else:
        depth, routine = _branching_depth(own)
    inside = [(i, e) for i, e in own if len(e.context) > depth and e.context[depth][0] is routine]
    if not inside:
        raise ValueError(f"Steps: {definition.get('routine', 'no routine')} is never reached")

    if "ranges" in definition:
        starts = [_anchor(routine, r["start"], root) for r in definition["ranges"]]
        steps = [Step(r["id"], r["name"], f"{routine.path}:{s}", s) for r, s in zip(definition["ranges"], starts)]

        def find(line: int, _call: bool) -> Step | None:
            found = [s for s, start in zip(steps, starts) if start <= line]
            return found[-1] if found else None
    else:
        steps, at = _call_steps(inside, depth, routine, definition.get("names", {}))
        calls = sorted(at)

        def find(line: int, call: bool) -> Step | None:
            # Code between two calls belongs to the step before it
            before = [c for c in calls if c <= line]
            if not before or (not call and line > calls[-1]):
                return None
            return at[before[-1]]

    prepare, finish = Step("prepare", "Prepare", ""), Step("finish", "Finish", "")
    first_inside = inside[0][0]
    inside_ids = {i for i, _ in inside}
    for i, e in own:
        if i in inside_ids:
            line = e.context[depth][1]
            step = find(line, len(e.context) > depth + 1)
            if step is None:
                step = prepare if line < steps[0].start else finish
        else:
            step = prepare if i < first_inside else finish
        step.events.append((i, e))
    for step in (prepare, finish):
        if step.events:
            first = step.events[0][1]
            step.place = f"{first.path}:{first.line}"
    return [s for s in [prepare, *steps, finish] if s.events], depth


def _depth_of(own: list[tuple[int, Event]], name: str) -> tuple[int, Routine]:
    for _, event in own:
        for depth, (routine, _) in enumerate(event.context):
            if name in (routine.name, f"{routine.module}.{routine.name}"):
                return depth, routine
    raise ValueError(f"Steps: {name} is never reached")


def _branching_depth(own: list[tuple[int, Event]]) -> tuple[int, Routine]:
    """Go down through routines that make one call until one makes several."""
    depth, members = 0, own
    while True:
        calls = {e.context[depth][1] for _, e in members if len(e.context) > depth + 1}
        if len(calls) != 1:
            break
        line = calls.pop()
        members = [(i, e) for i, e in members if len(e.context) > depth + 1 and e.context[depth][1] == line]
        depth += 1
    if not calls:
        raise ValueError(f"Steps: {members[0][1].process} has no routine that makes several calls")
    return depth, members[0][1].context[depth][0]


def _call_steps(
    inside: list[tuple[int, Event]], depth: int, routine: Routine, names: dict[str, str]
) -> tuple[list[Step], dict[int, Step]]:
    callees: dict[int, Routine] = {}
    for _, e in inside:
        if len(e.context) > depth + 1:
            callees.setdefault(e.context[depth][1], e.context[depth + 1][0])
    loops = _loops(routine)
    count: dict[str, int] = {}
    for callee in callees.values():
        count[callee.name] = count.get(callee.name, 0) + 1
    seen: dict[str, int] = {}
    at: dict[int, Step] = {}
    for line in sorted(callees):
        callee = callees[line]
        slug, name = callee.name, names.get(callee.name, callee.name)
        if count[callee.name] > 1:
            seen[callee.name] = seen.get(callee.name, 0) + 1
            slug, name = f"{slug}_{seen[callee.name]}", f"{name} ({seen[callee.name]})"
        quiet = [v for v in loops.get(line, []) if v not in _QUIET_LOOPS]
        repeats = f"in a loop over {', '.join(quiet)}" if quiet else ""
        at[line] = Step(slug, name, f"{routine.path}:{line}", line, repeats)
    return list(at.values()), at


def _loops(routine: Routine) -> dict[int, list[str]]:
    """Loop variables around each call of a routine."""
    found: dict[int, list[str]] = {}

    def walk(body: list, variables: list[str]) -> None:
        for statement in body:
            if isinstance(statement, Call):
                found[statement.line] = variables
            elif isinstance(statement, Loop):
                walk(statement.body, [*variables, statement.variable or "?"])
            else:
                for _, arm in getattr(statement, "arms", ()):
                    walk(arm, variables)

    walk(routine.body, [])
    return found


def _anchor(routine: Routine, pattern: str, root: Path) -> int:
    lines = _source(root, routine.path)
    end = max((s.line for s in statements(routine.body)), default=routine.line)
    found = [n for n in range(routine.line, end + 1) if re.search(pattern, lines[n - 1])]
    if len(found) != 1:
        raise ValueError(f"Steps: {pattern!r} matches {len(found)} lines of {routine.name}, not one")
    return found[0]


_SOURCES: dict[Path, list[str]] = {}


def _source(root: Path, path: str) -> list[str]:
    if root / path not in _SOURCES:
        _SOURCES[root / path] = (root / path).read_text(errors="replace").splitlines()
    return _SOURCES[root / path]


def _connect(
    graph: dict[str, Any],
    scope: str,
    steps: list[Step],
    depth: int,
    names: FieldNames,
    root: Path,
    removed: list[dict],
) -> None:
    """Add the step edges of a group of steps, with the local arrays one step passes to a later one."""
    order = {id(s): n for n, s in enumerate(steps)}
    timeline = sorted(((i, e, s) for s in steps for i, e in s.events), key=lambda t: t[0])
    last_write: dict[Any, int] = {}
    touches: list[tuple[Step, Event]] = []
    for _, e, step in timeline:
        if e.kind == "write":
            last_write[e.location] = id(step)
        elif e.kind == "read" and e.served:
            writer = last_write.get(e.location, last_write.get(replace(e.location, species=None)))
            if writer == id(step):
                continue
        touches.append((step, e))

    process_edges = {(e["process"], e["field"], e["kind"]) for e in graph["edges"]}
    fields = {f for f, v in graph["fields"].items() if not v.get("scope")}
    owners: dict[tuple, Routine] = {}
    local_steps: dict[tuple, dict[str, set[int]]] = {}
    edges: dict[tuple[str, str, str], dict] = {}
    halo_steps: dict[tuple[str, str], Step] = {}

    def edge(step: Step, field_id: str, e: Event) -> None:
        item = edges.setdefault(
            (step.id, field_id, e.kind),
            {
                "step": step.id,
                "field": field_id,
                "kind": e.kind,
                "places": [],
                "status": "uncertain",
            },
        )
        entry = {"place": f"{e.path}:{e.line}", "routine": e.routine}
        if entry not in item["places"] and len(item["places"]) < _MAX_PLACES:
            item["places"].append(entry)
        if e.certain:
            item["status"] = "extracted"

    locals_seen: list[tuple[Step, Event, tuple]] = []
    for step, e in touches:
        if e.kind == "halo":
            halo_steps[(step.process, f"{e.path}:{e.line}")] = step
        if e.location.path[0] == LOCAL:
            key = (*e.location.path[1:], e.location.species)
            # Arrays of the routines inside a step are new in each call, helpers are reported where called
            owner = next(
                (r for r, _ in e.context[: depth + 1] if (r.module, r.name) == key[:2]),
                None,
            )
            if owner is None:
                continue
            owners.setdefault(key, owner)
            local_steps.setdefault(key, {"write": set(), "read": set(), "halo": set()})[e.kind].add(order[id(step)])
            locals_seen.append((step, e, key))
            continue
        if e.kind == "halo":
            # The graph has these halo exchanges already
            continue
        for field_id in names.resolve(e):
            known = (step.process, field_id, e.kind) in process_edges or (
                e.kind == "read" and (step.process, field_id, "write") in process_edges
            )
            if field_id in fields and known:
                edge(step, field_id, e)

    passed = {key for key, kinds in local_steps.items() if any(r > w for r in kinds["read"] for w in kinds["write"])}
    short = {key: f"{key[2]}[{','.join(key[3])}]" if key[3] else key[2] for key in passed}
    clashes = {label for label in short.values() if list(short.values()).count(label) > 1}
    labels = {
        key: f"{scope}/{key[1]}.{label}" if label in clashes else f"{scope}/{label}" for key, label in short.items()
    }
    reads: dict[str, list[Event]] = {}
    for step in steps:
        for _, e in step.events:
            if e.kind == "read":
                reads.setdefault(f"{e.path}:{e.line}", []).append(e)
    origins = {key: _origin(key, owners[key], locals_seen, short, names, reads) for key in passed}
    for key in sorted(passed, key=str):
        owner = owners[key]
        line = owner.arrays[key[2]]
        made_in, copy_of, sources = origins[key]
        description = _comment(_source(root, owner.path), line)
        if not description and copy_of:
            description = f"Copy of {copy_of}, made in {made_in.name}"
        elif not description and sources:
            description = f"Computed in {made_in.name} from {_listing(sources)}"
        graph["fields"][labels[key]] = {
            "state": "local",
            "scope": scope,
            "label": short[key],
            "aliases": [],
            "units": "",
            "long_name": "",
            "standard_name": "",
            "grid": "",
            "levels": "",
            "place": f"{owner.path}:{line}",
            "shares_memory_with": "",
            "routine": owner.name,
            "description": description,
            "made_in": made_in.id if made_in else "",
            "copy_of": copy_of,
        }
    local_halos: dict[str, dict] = {}
    for step, e, key in locals_seen:
        if key not in passed:
            continue
        if e.kind == "halo":
            place = f"{e.path}:{e.line}"
            halo = local_halos.setdefault(
                place,
                {
                    "id": f"halo:{step.process}:{step.slug}:{len(local_halos) + 1}",
                    "process": step.process,
                    "place": place,
                    "routine": e.routine,
                    "fields": [],
                    "step": step.id,
                },
            )
            if {"field": labels[key], "time": None} not in halo["fields"]:
                halo["fields"].append({"field": labels[key], "time": None})
        # A local array holds nothing a step could read before some step of the call wrote it
        elif e.kind == "write" or any(w < order[id(step)] for w in local_steps[key]["write"]):
            edge(step, labels[key], e)
    graph["halos"].extend(local_halos.values())

    for halo in graph["halos"]:
        if (halo["process"], halo["place"]) in halo_steps:
            halo["step"] = halo_steps[(halo["process"], halo["place"])].id
    # A read the corrections remove from the process is wrong for its steps too, unless an earlier step wrote it
    # and the correction does not say that the value comes from the same step. One naming a step touches only that.
    position = {s.id: n for n, s in enumerate(steps)}
    process_of = {s.id: s.process for s in steps}
    for step_id, field_id, kind in list(edges):
        matches = [
            r
            for r in removed
            if r["process"] == process_of[step_id]
            and r.get("step", step_id) == step_id
            and "read" in r["kind"]
            and (field_id == r["field"] or "*" in r["field"] and fnmatchcase(field_id, r["field"]))
        ]
        if kind != "read" or not matches:
            continue
        if any(r.get("same_step") or "step" in r for r in matches) or not any(
            k == "write" and f == field_id and process_of[s] == process_of[step_id] and position[s] < position[step_id]
            for s, f, k in edges
        ):
            del edges[(step_id, field_id, kind)]
    used = {e["step"] for e in edges.values()} | {h.get("step") for h in graph["halos"]}
    graph["steps"] += [
        {
            "id": s.id,
            "process": s.process,
            "scope": scope,
            "name": s.name,
            "place": s.place,
            "repeats": s.repeats,
        }
        for s in steps
        if s.id in used
    ]
    graph["step_edges"].extend(edges.values())


def _comment(lines: list[str], line: int) -> str:
    """The comment at the end of a declaration line."""
    _, mark, comment = lines[line - 1].partition("!")
    return comment.lstrip("<").strip() if mark else ""


def _origin(
    key: tuple,
    owner: Routine,
    seen: list[tuple[Step, Event, tuple]],
    labels: dict[tuple, str],
    names: FieldNames,
    reads: dict[str, list[Event]],
) -> tuple[Step | None, str, list[str]]:
    """Where a local array gets its values: the step, the field it copies, the fields it is computed from.

    The first step that computes all of it from memory counts, else the first that sets it at all.
    """
    mine = [(step, e) for step, e, other in seen if other == key and e.kind == "write"]
    computed = [(step, e) for step, e in mine if e.sources]
    made_in = next(
        (step for step, e in computed if e.whole),
        computed[0][0] if computed else mine[0][0] if mine else None,
    )
    writes = [e for step, e in computed if step is made_in]
    sources: dict[str, None] = {}
    inside_helper = False
    for e in writes:
        at = reads.get(f"{e.path}:{e.line}", [])
        for location in e.sources:
            if location.path[0] != LOCAL:
                # The read on the same line knows where a redirected pointer pointed
                read = next(
                    (r for r in at if r.location == location),
                    replace(e, location=location, pointee=None),
                )
                sources.update(dict.fromkeys(names.resolve(read)))
            elif location.path[1:3] != (owner.module, owner.name):
                # Work array of a helper: what the helper reads is where the values come from
                inside_helper = True
                for read in at:
                    if read.location.path[0] != LOCAL:
                        sources.update(dict.fromkeys(names.resolve(read)))
            elif (other := (*location.path[1:], location.species)) != key:
                sources[labels.get(other, location.path[-1])] = None
    copy_of = ""
    if writes and not inside_helper and all(e.copy for e in writes) and len(sources) == 1:
        copy_of = next(iter(sources))
    return made_in, copy_of, list(sources)


def _listing(items: list[str], most: int = 5) -> str:
    shown = items[:most] if len(items) > most else items
    rest = len(items) - len(shown)
    if rest:
        return f"{', '.join(shown)} and {rest} more"
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"
