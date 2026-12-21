"""Turn trace events into the graph: fields, processes, halo exchanges and edges."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from icon_field_graph.lower import Call, Literal, Ref
from icon_field_graph.registry import Registered, statements, text
from icon_field_graph.source import SourceTree
from icon_field_graph.trace import Event

_MAX_PLACES = 8


@dataclass(frozen=True)
class Access:
    """An event expressed in graph terms."""

    kind: str
    process: str
    field: str
    time: str | None
    path: str
    line: int
    routine: str
    certain: bool


class FieldNames:
    """Map memory locations to field ids, merging pointers to the same quantity."""

    def __init__(self, tree: SourceTree, config: dict, registered: dict[str, Registered]):
        self.states = {name: tuple(s["path"]) for name, s in config["states"].items()}
        self.scratch = config["scratch"]
        self.split = set(config["split_species"])
        self.subsets = [(re.compile(s["pattern"]), tuple(s["species"])) for s in config["species_of"]]
        self.species_index = config["species"]
        self.registered = registered
        self.by_name = {n: r.id for r in registered.values() for n in reversed(r.names)}
        # Dynamics names win, AES registers its own names for the same arrays
        for entry in registered.values():
            if entry.target is None:
                self.by_name.update({n: entry.id for n in entry.names})
        self.tmx = self._tmx_bindings(tree, config["tmx_bindings"])
        self.aliases = self._aliases()

    def _tmx_bindings(self, tree: SourceTree, config: dict) -> dict[str, str]:
        """Find which registered variable each tmx variable is bound to."""
        bindings = {}
        routine = tree.module(config["module"]).routines[config["routine"]]
        for statement in statements(routine.body):
            if not isinstance(statement, Call):
                continue
            names = [p.name for p in statement.callee.parts]
            if names[0] != "vdf" or len(names) < 3:
                continue
            owner = f"tmx_{names[1]}"
            if names[-1] == "update" and isinstance(statement.args[0][1], Literal):
                bound, component = text(statement.args[0][1]), ".".join(names[2:-1])
            elif names[-1] == "add_state":
                descriptor = next((a for k, a in statement.args if k == "var_desc"), None)
                if descriptor is None:
                    continue
                bound = text(descriptor.parts[0].args[0][1])
                component = f"states[{statement.args[0][1].parts[-1].name}]"
            else:
                continue
            target = config["names"].get(bound, self.by_name.get(bound))
            for _, argument in statement.args:
                if isinstance(argument, Ref) and argument.parts[-1].name in self.species_index:
                    target = f"{target}[{self.species_index[argument.parts[-1].name]}]"
            if target is not None:
                bindings[f"{owner}.{component}"] = target
        return bindings

    def resolve(self, event: Event) -> list[str]:
        """Return the ids of the fields an event touches, empty if it is not a field."""
        path = event.location.path
        state = next((n for n, root in self.states.items() if path[: len(root)] == root), None)
        rest = path[len(self.states[state]) :] if state else ()
        # Wrapper around a pointer, not a field of its own
        rest = rest[:-1] if rest[-1:] == ("ptr",) else rest
        if not rest or rest[0] in ("domain", "config", "dt", "graphs", "is_initial_time"):
            return []
        name = f"{state}.{'.'.join(rest)}"
        species = event.location.species
        for pattern, subset in self.subsets:
            if species is None and pattern.fullmatch(name):
                species = subset
        name = self.tmx.get(name, name)
        if name.partition("[")[0] in self.split and "[" in name:
            return [name]
        name = self._identity(name, event)
        if name in self.split:
            return [f"{name}[{s}]" for s in species or self.species_index.values()]
        return [name]

    def _identity(self, name: str, event: Event) -> str:
        if name in self.scratch:
            outside = self.scratch[name].get("outside")
            redirected = event.pointee is not None and event.pointee.path[-2:-1] == ("prog",)
            in_tmx = event.location.path[0] == "vdf_dom"
            return outside if outside and not redirected and not in_tmx else name
        entry = self.registered.get(name)
        if entry is not None and entry.target is not None:
            return self.by_name.get(entry.target, name)
        return name

    def _aliases(self) -> dict[str, set[str]]:
        """Other names of each field: list entries, AES pointers and tmx variables."""
        aliases: dict[str, set[str]] = {}
        for entry in self.registered.values():
            home = entry.id
            if entry.target in self.by_name and entry.id not in self.scratch:
                home = self.by_name[entry.target]
            names = {n for n in entry.names if not n.endswith("_")} | {entry.id.split(".", 1)[1]}
            aliases.setdefault(home, set()).update(names)
        for variable, home in self.tmx.items():
            if "[" not in variable:
                aliases.setdefault(home, set()).add(f"tmx {variable.split('.')[-1]}")
        return aliases


def accesses(events: list[Event], names: FieldNames) -> list[Access]:
    return [
        Access(e.kind, e.process, f, e.location.time, e.path, e.line, e.routine, e.certain)
        for e in events
        if not e.served
        for f in names.resolve(e)
    ]


def build(events: list[Event], names: FieldNames, config: dict) -> dict[str, Any]:
    """Assemble the extracted graph, before corrections."""
    hidden = {p["id"] for p in config["processes"] if p.get("hidden")}
    passing = {p: re.compile(c["pattern"]) for p, c in config["prescribed"].items()}
    touched = [
        a
        for a in accesses(events, names)
        if a.process not in passing or not passing[a.process].fullmatch(a.field)
    ]
    written = {a.field for a in touched if a.kind == "write" and a.process not in hidden}
    prescribed = {a.field for a in touched if a.kind == "write" and a.process in hidden} - written

    edges: dict[tuple[str, str, str], dict] = {}
    halos: dict[tuple[str, str, int], dict] = {}
    inputs: dict[str, set[str]] = {}
    for a in touched:
        if a.process in hidden:
            continue
        if a.field in prescribed and a.kind == "read":
            inputs.setdefault(a.process, set()).add(a.field)
        if a.field not in written:
            continue
        place = f"{a.path}:{a.line}"
        if a.kind == "halo":
            halo = halos.setdefault(
                (a.process, a.path, a.line),
                {"process": a.process, "place": place, "routine": a.routine, "fields": []},
            )
            label = {"field": a.field, "time": a.time}
            if label not in halo["fields"]:
                halo["fields"].append(label)
            continue
        edge = edges.setdefault(
            (a.process, a.field, a.kind),
            {
                "process": a.process,
                "field": a.field,
                "kind": a.kind,
                "times": [],
                "places": [],
                "status": "uncertain",
            },
        )
        if a.time and a.time not in edge["times"]:
            edge["times"].append(a.time)
        entry = {"place": place, "routine": a.routine}
        if entry not in edge["places"] and len(edge["places"]) < _MAX_PLACES:
            edge["places"].append(entry)
        if a.certain:
            edge["status"] = "extracted"

    used = {e["field"] for e in edges.values()} | {f["field"] for h in halos.values() for f in h["fields"]}
    return {
        "fields": {f: describe_field(f, names, config) for f in sorted(used)},
        "processes": _processes([a.process for a in touched], inputs, config, hidden),
        "halos": [
            {"id": f"halo:{process}:{i}", **halo}
            for i, ((process, _, _), halo) in enumerate(halos.items(), start=1)
        ],
        "edges": list(edges.values()),
    }


def describe_field(field_id: str, names: FieldNames, config: dict) -> dict[str, Any]:
    """Return what the code says about a field."""
    base, _, species = field_id.partition("[")
    state, _, component = base.partition(".")
    if base.startswith("tmx"):
        label = field_id.rpartition(".")[2]
    else:
        label = species.rstrip("]") or component
    entry = names.registered.get(base, Registered(base))
    return {
        "state": state,
        "label": label,
        "aliases": sorted(names.aliases.get(base, set()) - {label}),
        "units": entry.units,
        "long_name": entry.long_name,
        "standard_name": entry.standard_name,
        "grid": entry.grid,
        "levels": entry.levels,
        "place": f"{entry.path}:{entry.line}" if entry.path else "",
        "shares_memory_with": config["scratch"].get(base, {}).get("shares", ""),
    }


def _processes(sequence: list[str], inputs: dict[str, set[str]], config: dict, hidden: set[str]) -> list[dict]:
    """Order processes as they run, children after their parent."""
    definitions = {p["id"]: p for p in config["processes"] if p["id"] not in hidden}
    first = {p: i for i, p in reversed(list(enumerate(sequence)))}
    last = {p: i for i, p in enumerate(sequence)}
    position: dict[str, float] = {
        p: last[p] if d.get("repeats") == "last" else first[p] for p, d in definitions.items() if p in first
    }
    for process, definition in definitions.items():
        parent = definition.get("parent")
        if parent and process in position:
            position[parent] = min(position.get(parent, position[process]), position[process] - 0.5)
    return [
        {
            "id": p,
            "name": definitions[p]["name"],
            "group": definitions[p]["group"],
            "parent": definitions[p].get("parent"),
            "summary": definitions[p].get("summary", ""),
            "cadence": definitions[p].get("cadence", ""),
            "repeats": "repeats" in definitions[p],
            "prescribed_inputs": sorted(f.partition(".")[2] for f in inputs.get(p, set())),
        }
        for p in sorted(position, key=position.get)
    ]
