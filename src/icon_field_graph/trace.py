"""Follow one model time step and record which fields each process reads, writes and syncs.

The walk is a symbolic execution: it enters every call with its actual arguments, so a field keeps
its identity however often it is renamed on the way down. Conditions are decided from the
configuration where possible, otherwise all arms are visited.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from icon_field_graph.lower import (
    Assign,
    Associate,
    Branch,
    Call,
    Literal,
    Loop,
    Op,
    Part,
    Ref,
    Return,
    Routine,
    Slice,
)
from icon_field_graph.source import SourceTree

_TIME_LEVEL = re.compile(r"^n_?(now|new|save)(_|$)")
_COMPARISONS = {
    "==": "==", ".eq.": "==", "/=": "/=", ".ne.": "/=", "<": "<", ".lt.": "<",
    ">": ">", ".gt.": ">", "<=": "<=", ".le.": "<=", ">=": ">=", ".ge.": ">=",
}  # fmt: skip
# Intrinsics that look at the shape or status of an argument, not at its data
_INQUIRY = {"associated", "present", "allocated", "size", "lbound", "ubound", "shape", "kind"}
_MAX_DEPTH = 40


@dataclass(frozen=True)
class Location:
    """Memory reached from a module variable, array indices dropped."""

    path: tuple[str, ...]
    time: str | None = None
    species: tuple[str, ...] | None = None
    partial: bool = False
    type: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Constant:
    value: Any


@dataclass(frozen=True)
class TimeLevel:
    name: str


ABSENT = Constant(None)
# First element of the path of a local array
LOCAL = "<local>"


def _slot(ref: Ref) -> str:
    """Name a pointer component of a local object, like `q(lqv)%x`, with `*` for an unknown index."""
    head = ref.parts[0]
    index = head.args[0][1] if head.args and len(head.args) == 1 else None
    if isinstance(index, Ref) and len(index.parts) == 1 and index.parts[0].args is None:
        label = index.parts[0].name
    elif isinstance(index, Literal):
        label = str(index.value)
    else:
        label = "*"
    return f"{head.name}({label})%" + "%".join(p.name for p in ref.parts[1:])


@dataclass(frozen=True)
class Event:
    kind: str  # "read", "write" or "halo"
    process: str
    location: Location
    path: str
    line: int
    routine: str
    certain: bool = True
    # What the component points to at this moment, if it was redirected during the step
    pointee: Location | None = None
    # A read of memory the same process wrote before on every path
    served: bool = False
    # Routines from the entry down, each with the line where it calls the next or, last, the event
    context: tuple[tuple[Routine, int], ...] = ()
    # For a write of a local array: the memory on the right-hand side, whether it is copied as it is, and
    # whether the write covers the whole array rather than one level or element
    sources: tuple[Location, ...] = ()
    copy: bool = False
    whole: bool = True


@dataclass
class Frame:
    routine: Routine
    process: str
    variables: dict[str, Any]
    host: Frame | None = None
    # Calls that led here, as (routine, line of the call)
    chain: tuple[tuple[Routine, int], ...] = ()
    # Where the accesses of a helper are reported: the call into it
    site: tuple[Routine, int] | None = None
    # Memory each local scalar was computed from, so arrays set from scalars know their sources
    scalar_sources: dict[str, tuple[Location, ...]] = field(default_factory=dict)


class Tracer:
    def __init__(self, tree: SourceTree, config: dict):
        self.tree = tree
        self.assume = {k.lower(): v for k, v in config["assume"].items()}
        self.effects = {k.lower(): v for k, v in config["effects"].items()}
        self.ignore = re.compile(config["ignore_calls"].replace(" ", ""), re.IGNORECASE)
        self.helpers = re.compile(config.get("report_at_caller", "(?!)").replace(" ", ""), re.IGNORECASE)
        self.species = {k.lower(): v for k, v in config["species"].items()}
        self.keyed = set(config["keyed_components"])
        self.dispatch = config["dispatch"]
        self.unroll = config["unroll"]
        self.enter = [(re.compile(r), p["id"]) for p in config["processes"] for r in p.get("enter", ())]
        self.calls = {tuple(c.split(">")): p["id"] for p in config["processes"] for c in p.get("calls", ())}
        self.roots = {s["path"][0] for s in config["states"].values()}
        self.after = {(a["routine"], a["call"]): p["id"] for p in config["processes"] for a in p.get("after", ())}
        self.events: list[Event] = []
        self.unresolved: dict[str, str] = {}
        self.pointees: dict[tuple[str, ...], Location] = {}
        self.written: dict[str, set[Location]] = {}
        self.stack: list[Routine] = []

    def run(self, module: str, routine: str, process: str) -> None:
        """Trace a routine whose arguments are all unknown."""
        target = self.tree.module(module).routines[routine]
        self._enter(target, {}, process, None, (), None)

    # Lookup

    def _lookup(self, name: str, frame: Frame) -> tuple[str, str] | None:
        """Return (module, original name) for a name that is not local to the routine."""
        module = self.tree.module(frame.routine.module)
        scopes: list[Any] = []
        routine: Routine | None = frame.routine
        while routine is not None:
            scopes.append(routine)
            routine = routine.parent
        for scope in scopes:
            if name in scope.imports:
                return scope.imports[name]
        if name in module.routines or name in module.interfaces or name in module.variable_types:
            return module.name, name
        if name in module.imports:
            return module.imports[name]
        for wildcard in [w for s in (*scopes, module) for w in s.wildcard_imports]:
            if found := self._exported(wildcard, name):
                return found
        return None

    def _exported(self, module_name: str, name: str, depth: int = 0) -> tuple[str, str] | None:
        module = self.tree.module(module_name)
        if module is None or depth > 5:
            return None
        if name in module.routines or name in module.interfaces or name in module.variable_types:
            return module.name, name
        if name in module.imports:
            return self._exported(*module.imports[name], depth + 1) or module.imports[name]
        return None

    def _routines(self, module_name: str, name: str, depth: int = 0) -> list[Routine]:
        module = self.tree.module(module_name)
        if module is None or depth > 5:
            return []
        if name in module.interfaces:
            return [r for n in module.interfaces[name] for r in self._routines(module_name, n, depth + 1)]
        if name in module.routines:
            return [module.routines[name]]
        if name in module.imports:
            return self._routines(*module.imports[name], depth + 1)
        for wildcard in module.wildcard_imports:
            if found := self._routines(wildcard, name, depth + 1):
                return found
        return []

    def _type(self, name: str | None, frame_module: str) -> tuple[Any, str] | None:
        """Find a derived type and its module, starting from where it is mentioned."""
        if name is None:
            return None
        module = self.tree.module(frame_module)
        if module is None:
            return None
        if name in module.types:
            return module.types[name], module.name
        if name in module.imports:
            return self._type(module.imports[name][1], module.imports[name][0])
        for wildcard in module.wildcard_imports:
            other = self.tree.module(wildcard)
            if other and name in other.types:
                return other.types[name], other.name
        return None

    def _component_type(self, type_key: str | None, component: str) -> str | None:
        """Types are carried as "module:type" so that they resolve in any scope."""
        while type_key:
            module, name = type_key.split(":")
            found = self._type(name, module)
            if found is None:
                return None
            definition, home = found
            if component in definition.components:
                component_type = definition.components[component]
                return f"{home}:{component_type}" if component_type else None
            type_key = f"{home}:{definition.extends}" if definition.extends else None
        return None

    def _method(self, type_key: str | None, name: str) -> list[Routine]:
        while type_key:
            module, type_name = type_key.split(":")
            found = self._type(type_name, module)
            if found is None:
                return []
            definition, home = found
            if name in definition.methods:
                targets = []
                for procedure in definition.methods[name]:
                    if procedure != name and procedure in definition.methods:
                        targets.extend(self._method(type_key, procedure))
                    else:
                        targets.extend(self._routines(home, procedure))
                return targets
            type_key = f"{home}:{definition.extends}" if definition.extends else None
        return []

    # Values

    def _variable(self, name: str, frame: Frame) -> tuple[bool, Any]:
        scope: Frame | None = frame
        while scope is not None:
            if name in scope.variables:
                return True, scope.variables[name]
            if name in scope.routine.locals or name in scope.routine.dummies:
                return True, None
            scope = scope.host
        return False, None

    def _slots(self, ref: Ref, frame: Frame) -> list[Location]:
        """Memory behind a pointer component of a local object, all of them for an unknown index."""
        key = _slot(ref)
        head, rest = key.partition("(")[0], key.partition(")")[2]
        scopes: list[Frame] = []
        scope: Frame | None = frame
        while scope is not None:
            if isinstance(scope.variables.get(key), tuple):
                return list(scope.variables[key])
            scopes.append(scope)
            scope = scope.host
        found = [
            location
            for scope in scopes
            for name, value in scope.variables.items()
            if isinstance(value, tuple) and name.startswith(f"{head}(") and name.partition(")")[2] == rest
            for location in value
        ]
        return list(dict.fromkeys(found))

    def _value(self, expression: Any, frame: Frame) -> Any:
        """Evaluate to a tuple of locations, a Constant, a TimeLevel, or None if unknown."""
        if isinstance(expression, Literal):
            return Constant(expression.value)
        if isinstance(expression, Ref):
            return self._resolve(expression, frame)
        if isinstance(expression, Op):
            decided = self._decide(expression, frame)
            if decided is not None:
                return Constant(decided)
        return None

    def _resolve(self, ref: Ref, frame: Frame) -> Any:
        head = ref.parts[0]
        key = "%".join(p.name for p in ref.parts)
        local, value = self._variable(head.name, frame)
        if not local:
            if key in self.assume:
                return Constant(self.assume[key])
            found = self._lookup(head.name, frame)
            if len(ref.parts) == 1 and (level := _TIME_LEVEL.match(head.name)):
                return TimeLevel(level[1])
            if found is None:
                return None
            module = self.tree.module(found[0])
            if module and (found[1] in module.routines or found[1] in module.interfaces):
                return None
            type_name = module.variable_types.get(found[1]) if module else None
            value = (Location((found[1],), type=f"{found[0]}:{type_name}" if type_name else None),)
        elif value is None and len(ref.parts) == 1 and (level := _TIME_LEVEL.match(head.name)):
            return TimeLevel(level[1])
        elif value is None and len(ref.parts) > 1:
            slots = self._slots(ref, frame)
            return tuple(self._index(s, ref.parts[-1], frame) for s in slots) or None
        if not isinstance(value, tuple):
            return value if len(ref.parts) == 1 else None
        locations = [self._index(v, head, frame) for v in value]
        for part in ref.parts[1:]:
            locations = [n for v in locations for n in self._component(v, part, frame)]
        for location in locations:
            if "%".join(location.path) in self.assume:
                return Constant(self.assume["%".join(location.path)])
        return tuple(locations) or None

    def _component(self, base: Location, part: Part, frame: Frame) -> list[Location]:
        name = part.name
        if name.startswith("get_ptr"):
            return [self._index(base, part, frame)]
        if name.startswith("get_tendency"):
            name = "tendencies"
        if name in self.dispatch:
            return [
                replace(base, path=(*base.path, n), type=self._component_type(base.type, n))
                for n in self.dispatch[name]
            ]
        component_type = self._component_type(base.type, part.name)
        if name == "p":
            return [replace(base, type=component_type or base.type)]
        name = name.removesuffix("_ptr")
        if name in self.keyed and part.args:
            key = part.args[0][1]
            name = f"{name}[{key.parts[-1].name if isinstance(key, Ref) else '?'}]"
            return [replace(base, path=(*base.path, name), type=component_type)]
        # A state reached through a pointer in some other object is still that state
        path = (name,) if name in self.roots else (*base.path, name)
        return [self._index(replace(base, path=path, type=component_type), part, frame)]

    def _index(self, location: Location, part: Part, frame: Frame) -> Location:
        if part.args is None:
            return location
        changes: dict[str, Any] = {}
        for _, argument in part.args:
            if isinstance(argument, Ref):
                name = argument.parts[-1].name
                value = self._value(argument, frame)
                if isinstance(value, TimeLevel):
                    changes["time"] = value.name
                elif name in self.species:
                    changes["species"] = (self.species[name],)
                elif name.startswith(("nlev", "n_lev")) or name in ("kbot", "klev"):
                    changes["partial"] = True
            elif isinstance(argument, Literal) and location.type is None:
                changes["partial"] = True
            elif isinstance(argument, Op) and argument.name in ("+", "-") and location.type is None:
                names = [o.parts[-1].name for o in argument.operands if isinstance(o, Ref)]
                if any(n.startswith("nlev") for n in names):
                    changes["partial"] = True
        return replace(location, **changes) if changes else location

    # Conditions

    def _decide(self, expression: Any, frame: Frame) -> bool | None:
        if isinstance(expression, Literal):
            return expression.value if isinstance(expression.value, bool) else None
        if isinstance(expression, Ref):
            value = self._resolve(expression, frame)
            if isinstance(value, Constant) and isinstance(value.value, bool):
                return value.value
            # Optional diagnostics are all considered switched on
            if expression.parts[-1].name.endswith("_is_associated"):
                return True
            return None
        if not isinstance(expression, Op):
            return None
        name, operands = expression.name, expression.operands
        if name == ".not.":
            inner = self._decide(operands[0], frame)
            return None if inner is None else not inner
        if name in (".and.", ".or."):
            sides = [self._decide(o, frame) for o in operands]
            decisive = name == ".or."
            if decisive in sides:
                return decisive
            return None if None in sides else not decisive
        if name == "present":
            found, value = self._variable(operands[0].parts[0].name, frame)
            return value != ABSENT if found else None
        if name == "associated":
            return True if len(operands) == 1 and self._value(operands[0], frame) else None
        if name == "case":
            results = [self._compare("==", operands[0], o, frame) for o in operands[1:]]
            if True in results:
                return True
            return None if None in results else False
        if name in _COMPARISONS:
            return self._compare(_COMPARISONS[name], *operands, frame)
        return None

    def _compare(self, operator: str, left: Any, right: Any, frame: Frame) -> bool | None:
        sides = []
        for side in (left, right):
            value = self._value(side, frame)
            if isinstance(value, Constant):
                sides.append(value.value)
            elif isinstance(side, Ref) and len(side.parts) == 1:
                sides.append(Ref)
                symbol = side.parts[0].name
            else:
                return None
        if Ref in sides:
            # An assumed symbolic value such as iforcing = iaes against a named constant
            other = sides[1 - sides.index(Ref)]
            if not isinstance(other, str) or operator not in ("==", "/="):
                return None
            return (other == symbol) == (operator == "==")
        if any(s is None for s in sides) or isinstance(sides[0], str) != isinstance(sides[1], str):
            return None
        a, b = sides
        return {"==": a == b, "/=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[operator]

    # Recording

    def _record(
        self,
        kind: str,
        location: Location,
        line: int,
        frame: Frame,
        certain: bool = True,
        sources: tuple[Location, ...] = (),
        copy: bool = False,
        whole: bool = True,
    ) -> None:
        process = frame.process
        written = self.written.setdefault(process, set())
        memory = replace(location, partial=False, type=None)
        served = kind == "read" and (memory in written or replace(memory, species=None) in written)
        if kind == "write":
            for other, locations in self.written.items():
                if other != process:
                    locations.discard(memory)
            if not location.partial:
                written.add(memory)
        routine, line = frame.site or (frame.routine, line)
        pointee = self.pointees.get(memory.path)
        context = (*frame.chain, (routine, line))
        self.events.append(
            Event(
                kind, process, memory, routine.path, line, routine.name, certain, pointee, served, context, sources, copy,
                whole and not location.partial,
            )
        )

    def _read(self, expression: Any, line: int, frame: Frame, certain: bool = True) -> None:
        if isinstance(expression, Op):
            if expression.name not in _INQUIRY:
                for operand in expression.operands:
                    self._read(operand, line, frame, certain)
        elif isinstance(expression, Slice):
            for bound in expression.bounds:
                self._read(bound, line, frame, certain)
        elif isinstance(expression, Ref):
            self._read_indices(expression, line, frame)
            value = self._resolve(expression, frame)
            if isinstance(value, tuple):
                for location in value:
                    self._record("read", location, line, frame, certain)

    def _sources(self, expression: Any, frame: Frame) -> list[Location]:
        """Memory whose data an expression uses, indices left out."""
        if isinstance(expression, Op) and expression.name not in _INQUIRY:
            return [s for operand in expression.operands for s in self._sources(operand, frame)]
        if isinstance(expression, Ref):
            if len(expression.parts) == 1 and expression.parts[0].name in frame.scalar_sources:
                return list(frame.scalar_sources[expression.parts[0].name])
            value = self._resolve(expression, frame)
            if isinstance(value, tuple):
                return [replace(v, partial=False, type=None) for v in value]
        return []

    def _read_indices(self, ref: Ref, line: int, frame: Frame) -> None:
        for part in ref.parts:
            for _, argument in part.args or ():
                self._read(argument, line, frame)

    # Statements

    def _enter(
        self,
        routine: Routine,
        variables: dict,
        process: str,
        host: Frame | None,
        chain: tuple[tuple[Routine, int], ...],
        site: tuple[Routine, int] | None,
    ) -> None:
        for pattern, entered in self.enter:
            if pattern.fullmatch(routine.name) or pattern.fullmatch(f"{routine.module}.{routine.name}"):
                process = entered
        for name in routine.arrays:
            variables.setdefault(name, (Location((LOCAL, routine.module, routine.name, name)),))
        self.stack.append(routine)
        self._block(routine.body, Frame(routine, process, variables, host, chain, site))
        self.stack.pop()

    def _block(self, statements: list, frame: Frame) -> bool:
        """Return True if the routine definitely returned."""
        for statement in statements:
            if isinstance(statement, Return):
                return True
            if isinstance(statement, Branch):
                if self._branch(statement, frame):
                    return True
            elif isinstance(statement, Assign):
                self._assign(statement, frame)
            elif isinstance(statement, Associate):
                self._associate(statement, frame)
            elif isinstance(statement, Loop):
                self._loop(statement, frame)
            elif isinstance(statement, Call):
                self._call(statement, frame)
        return False

    def _assign(self, statement: Assign, frame: Frame) -> None:
        self._read(statement.value, statement.line, frame)
        self._read_indices(statement.target, statement.line, frame)
        head = statement.target.parts[0]
        local, value = self._variable(head.name, frame)
        if local and not isinstance(value, tuple) and len(statement.target.parts) == 1:
            if head.args is None:
                # Every assignment adds, as branches and loops may each set the scalar
                known_sources = (*frame.scalar_sources.get(head.name, ()), *self._sources(statement.value, frame))
                frame.scalar_sources[head.name] = tuple(dict.fromkeys(known_sources))
                result = self._value(statement.value, frame)
                known = isinstance(result, (Constant, TimeLevel))
                frame.variables[head.name] = result if known else None
            return
        target = self._resolve(statement.target, frame)
        if not isinstance(target, tuple):
            return
        sources: tuple[Location, ...] = ()
        copy = False
        whole = not any(isinstance(argument, Literal) for _, argument in statement.target.parts[-1].args or ())
        if any(location.path[0] == LOCAL for location in target):
            sources = tuple(dict.fromkeys(self._sources(statement.value, frame)))
            value = statement.value
            copy = bool(sources) and isinstance(value, Ref) and value.parts[-1].args == statement.target.parts[-1].args
        for location in target:
            self._record("write", location, statement.line, frame, sources=sources, copy=copy and whole, whole=whole)

    def _associate(self, statement: Associate, frame: Frame) -> None:
        value = self._value(statement.value, frame)
        head = statement.target.parts[0]
        if len(statement.target.parts) == 1:
            frame.variables[head.name] = value
            return
        local, own = self._variable(head.name, frame)
        if local and not isinstance(own, tuple):
            key = _slot(statement.target)
            if "*" not in key:
                frame.variables[key] = value
            return
        target = self._resolve(statement.target, frame)
        if isinstance(target, tuple) and isinstance(value, tuple):
            self.pointees[target[0].path] = value[0]

    def _branch(self, statement: Branch, frame: Frame) -> bool:
        before_written = {p: set(w) for p, w in self.written.items()}
        before_variables = dict(frame.variables)
        outcomes: list[tuple[dict, dict]] = []
        complete = False
        for condition, body in statement.arms:
            if condition is not None:
                self._read(condition, statement.line, frame)
            decision = True if condition is None else self._decide(condition, frame)
            if decision is False:
                continue
            self.written = {p: set(w) for p, w in before_written.items()}
            frame.variables = dict(before_variables)
            returned = self._block(body, frame)
            if decision is True and returned and not outcomes:
                return True
            if not returned:
                outcomes.append((self.written, frame.variables))
            if decision is True:
                complete = True
                break
        if not complete:
            outcomes.append((before_written, before_variables))
        if not outcomes:
            return True
        self.written = outcomes[0][0]
        for written, _ in outcomes[1:]:
            self.written = {
                p: self.written.get(p, set()) & written.get(p, set()) for p in self.written.keys() | written.keys()
            }
        frame.variables = self._merge([v for _, v in outcomes])
        return False

    @staticmethod
    def _merge(candidates: list[dict]) -> dict:
        merged = {}
        # In order, the slots of a local object are looked up in it
        for name in dict.fromkeys(n for c in candidates for n in c):
            values = [c.get(name) for c in candidates]
            if all(v == values[0] for v in values):
                merged[name] = values[0]
            else:
                locations = [loc for v in values if isinstance(v, tuple) for loc in v]
                merged[name] = tuple(dict.fromkeys(locations)) or None
        return merged

    def _loop(self, statement: Loop, frame: Frame) -> None:
        for bound in statement.bounds:
            self._read(bound, statement.line, frame)
        unrolled = self.unroll.get(f"{frame.routine.name}.{statement.variable}")
        if unrolled is None:
            if statement.variable:
                frame.variables.pop(statement.variable, None)
            self._block(statement.body, frame)
            return
        process = frame.process
        for value, name in unrolled.items():
            frame.variables[statement.variable] = Constant(value)
            frame.process = name
            self._block(statement.body, frame)
        frame.process = process
        frame.variables[statement.variable] = None

    # Calls

    def _call(self, statement: Call, frame: Frame) -> None:
        name = statement.callee.parts[-1].name
        if not self.ignore.fullmatch(name):
            process = frame.process
            frame.process = self.calls.get((frame.routine.name, name), process)
            self._dispatch_call(statement, name, frame)
            frame.process = process
        if process := self.after.get((frame.routine.name, name)):
            frame.process = process

    def _dispatch_call(self, statement: Call, name: str, frame: Frame) -> None:
        # A module of its own may define a routine with the name of a helper
        if name in self.effects and not self._candidates(name, None, frame):
            self._apply_effects(statement, self.effects[name], frame)
            return
        if name == "omp_block_loop_cell":
            procedure = statement.args[1][1]
            statement = Call(statement.line, procedure, ())
            name = procedure.parts[-1].name
        receivers: list[Location | None] = [None]
        if len(statement.callee.parts) > 1:
            receiver = self._resolve(Ref(statement.callee.parts[:-1]), frame)
            receivers = list(receiver) if isinstance(receiver, tuple) else []
            head = statement.callee.parts[0].name
            if not receivers:
                self._call_on_local(statement, name, head, frame)
                return
        for receiver in receivers:
            candidates = self._candidates(name, receiver, frame)
            self._invoke(statement, name, candidates, receiver, frame)

    def _call_on_local(self, statement: Call, name: str, head: str, frame: Frame) -> None:
        """Call a method of an object that lives in the routine itself."""
        type_name = frame.routine.locals.get(head)
        type_key = f"{frame.routine.module}:{type_name}" if type_name else None
        for part in statement.callee.parts[1:-1]:
            type_key = self._component_type(type_key, part.name)
        self._invoke(statement, name, self._method(type_key, name), None, frame, bound=True)

    def _candidates(self, name: str, receiver: Location | None, frame: Frame) -> list[Routine]:
        if receiver is not None:
            return self._method(receiver.type, name)
        routine: Routine | None = frame.routine
        while routine is not None:
            if name in routine.contains:
                return [routine.contains[name]]
            routine = routine.parent
        found = self._lookup(name, frame)
        return self._routines(*found) if found else []

    def _invoke(
        self,
        statement: Call,
        name: str,
        candidates: list[Routine],
        receiver: Location | None,
        frame: Frame,
        bound: bool = False,
    ) -> None:
        offset = 1 if receiver is not None or bound else 0
        matching = [r for r in candidates if self._accepts(r, statement, offset)]
        if not matching:
            if candidates:
                matching = candidates[:1]
            else:
                self._unknown_call(statement, name, frame)
                return
        routine = matching[0]
        variables: dict[str, Any] = {d: ABSENT for d in routine.dummies}
        for d in routine.dummies:
            if not routine.attributes.get(d) or not routine.attributes[d].optional:
                variables[d] = None
        if offset and routine.dummies:
            variables[routine.dummies[0]] = (receiver,) if receiver is not None else None
        for position, (keyword, argument) in enumerate(statement.args):
            dummy = keyword or (
                routine.dummies[position + offset] if position + offset < len(routine.dummies) else None
            )
            value = self._value(argument, frame)
            if isinstance(argument, Ref):
                self._read_indices(argument, statement.line, frame)
            if not isinstance(value, tuple):
                self._read(argument, statement.line, frame)
            if dummy is not None:
                # A forwarded optional stays absent
                variables[dummy] = value
        if len(self.stack) > _MAX_DEPTH or routine in self.stack:
            self.unresolved[f"{name} (recursion)"] = f"{frame.routine.path}:{statement.line}"
            return
        host = None
        scope: Frame | None = frame
        while scope is not None and routine.parent is not None:
            if scope.routine is routine.parent:
                host = scope
            scope = scope.host
        site, chain = frame.site, frame.chain
        if site is None and self.helpers.fullmatch(f"{routine.module}.{routine.name}"):
            site = (frame.routine, statement.line)
        elif site is None:
            chain = (*chain, (frame.routine, statement.line))
        self._enter(routine, variables, frame.process, host, chain, site)

    @staticmethod
    def _accepts(routine: Routine, statement: Call, offset: int) -> bool:
        keywords = {k for k, _ in statement.args if k}
        required = [
            d for d in routine.dummies[offset:] if not (routine.attributes.get(d) and routine.attributes[d].optional)
        ]
        positional = [a for k, a in statement.args if not k]
        supplied = set(routine.dummies[offset : offset + len(positional)]) | keywords
        return (
            len(statement.args) <= len(routine.dummies) - offset
            and keywords <= set(routine.dummies)
            and set(required) <= supplied
        )

    def _unknown_call(self, statement: Call, name: str, frame: Frame) -> None:
        touched = False
        for _, argument in statement.args:
            value = self._value(argument, frame)
            if isinstance(value, tuple):
                for location in value:
                    touched = touched or location.path[0] != LOCAL
                    self._record("read", location, statement.line, frame, certain=False)
                    self._record("write", location, statement.line, frame, certain=False)
            else:
                self._read(argument, statement.line, frame)
        if touched:
            self.unresolved.setdefault(name, f"{frame.routine.path}:{statement.line}")

    def _apply_effects(self, statement: Call, effects: dict, frame: Frame) -> None:
        """Effects map argument positions or keyword patterns to what happens to them.

        "alias N" makes the argument a pointer to argument N.
        """
        for position, (keyword, argument) in enumerate(statement.args):
            effect = None
            for key, candidate in effects.items():
                if keyword is not None:
                    matches = isinstance(key, str) and re.fullmatch(key, keyword)
                else:
                    matches = key == position
                if matches:
                    effect = candidate
            if isinstance(argument, Ref):
                self._read_indices(argument, statement.line, frame)
            if effect is None:
                continue
            if effect.startswith("alias"):
                source = statement.args[int(effect.split()[1])][1]
                frame.variables[argument.parts[0].name] = self._value(source, frame)
                continue
            value = self._value(argument, frame)
            if not isinstance(value, tuple):
                if "read" in effect:
                    self._read(argument, statement.line, frame)
                continue
            for location in value:
                for kind in effect.split("+"):
                    self._record(kind, location, statement.line, frame)
