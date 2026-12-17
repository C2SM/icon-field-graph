"""Read field metadata from the add_var and add_ref calls of the state modules."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from icon_field_graph.lower import Assign, Branch, Call, Literal, Loop, Op, Ref, Routine
from icon_field_graph.source import SourceTree


@dataclass
class Registered:
    """A variable list entry. `target` is the list name of the array an add_ref points into."""

    id: str
    names: list[str] = field(default_factory=list)
    target: str | None = None
    standard_name: str = ""
    units: str = ""
    long_name: str = ""
    grid: str = ""
    levels: str = ""
    path: str = ""
    line: int = 0


def read(tree: SourceTree, states: dict[str, dict]) -> dict[str, Registered]:
    """Return all registered fields by id, e.g. `diag.temp`."""
    registered: dict[str, Registered] = {}
    for module_name in dict.fromkeys(s["module"] for s in states.values() if "module" in s):
        module = tree.module(module_name)
        variables = {s["variable"]: name for name, s in states.items() if s.get("module") == module_name}
        for routine in module.routines.values():
            _read_routine(routine, variables, registered)
    for entry in registered.values():
        prefix = states[entry.id.split(".")[0]].get("prefix", "")
        entry.names = [prefix + n for n in entry.names]
    return registered


def _read_routine(routine: Routine, variables: dict[str, str], registered: dict[str, Registered]) -> None:
    description: list[str] = ["", "", ""]
    for statement in statements(routine.body):
        if isinstance(statement, Assign) and statement.target.parts[0].name == "cf_desc":
            arguments = statement.value.parts[-1].args or ()
            description = [text(a).strip() for _, a in arguments[:3]]
        if not isinstance(statement, Call) or statement.callee.parts[-1].name not in ("add_var", "add_ref"):
            continue
        is_reference = statement.callee.parts[-1].name == "add_ref"
        positional = [a for k, a in statement.args if k is None]
        keywords = {k: a for k, a in statement.args if k}
        if "cf" in keywords and isinstance(keywords["cf"], Ref):
            description = [text(a).strip() for _, a in (keywords["cf"].parts[-1].args or ())[:3]]
        if not positional:
            positional = [keywords.get(k) for k in ("this_list", "varname", "ptr", "hgrid", "vgrid")]
        if len(positional) < 4:
            continue
        pointer = positional[3 if is_reference else 2]
        if not isinstance(pointer, Ref) or pointer.parts[0].name not in variables or len(pointer.parts) < 2:
            continue
        component = pointer.parts[1].name
        key = f"{variables[pointer.parts[0].name]}.{component.removesuffix('_ptr')}"
        name = text(positional[2 if is_reference else 1]).strip()
        entry = registered.setdefault(key, Registered(key))
        if name and name not in entry.names:
            entry.names.append(name)
        # Per-species and per-tile references only contribute their names
        if entry.path or component.endswith("_ptr"):
            continue
        entry.standard_name, entry.units, entry.long_name = description
        entry.path, entry.line = routine.path, statement.line
        entry.target = text(positional[1]).strip() if is_reference else None
        symbols = [a.parts[-1].name for a in positional if isinstance(a, Ref)]
        entry.grid = next((s.rsplit("_", 1)[-1] for s in symbols if s.startswith("grid_unstructured")), "")
        entry.levels = next((s.removeprefix("za_") for s in symbols if s.startswith("za_")), "")


def statements(body: list) -> Iterator[Any]:
    """Iterate over all statements including nested ones."""
    for statement in body:
        yield statement
        if isinstance(statement, Branch):
            for _, arm in statement.arms:
                yield from statements(arm)
        elif isinstance(statement, Loop):
            yield from statements(statement.body)


def text(expression: Any) -> str:
    """Evaluate a string expression, dropping the parts only known at run time."""
    if isinstance(expression, Literal):
        return str(expression.value or "")
    if isinstance(expression, Op) and expression.name == "//":
        return "".join(text(o) for o in expression.operands)
    if isinstance(expression, Op) and expression.name == "trim":
        return text(expression.operands[0])
    return ""
