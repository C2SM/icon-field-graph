"""Lower fparser trees to the small statement and expression forms the tracer needs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fparser.two import Fortran2003 as f03
from fparser.two import Fortran2008 as f08
from fparser.two.utils import BinaryOpBase, UnaryOpBase, walk


@dataclass(frozen=True)
class Part:
    """One `name(args)` component of a reference, args is None without parentheses."""

    name: str
    args: tuple[tuple[str | None, Any], ...] | None = None


@dataclass(frozen=True)
class Ref:
    parts: tuple[Part, ...]


@dataclass(frozen=True)
class Literal:
    value: Any


@dataclass(frozen=True)
class Op:
    """Operator or intrinsic applied to operands."""

    name: str
    operands: tuple[Any, ...]


@dataclass(frozen=True)
class Slice:
    bounds: tuple[Any, ...]


@dataclass
class Assign:
    line: int
    target: Ref
    value: Any


@dataclass
class Associate:
    """Pointer assignment, or an ASSOCIATE name binding."""

    line: int
    target: Ref
    value: Any


@dataclass
class Call:
    line: int
    callee: Ref
    args: tuple[tuple[str | None, Any], ...]


@dataclass
class Branch:
    """IF or SELECT CASE, conditions are None for ELSE and DEFAULT."""

    line: int
    arms: list[tuple[Any, list]]


@dataclass
class Loop:
    line: int
    variable: str | None
    bounds: tuple[Any, ...]
    body: list


@dataclass
class Return:
    line: int


@dataclass
class Dummy:
    intent: str | None = None
    optional: bool = False


@dataclass
class Routine:
    name: str
    module: str
    path: str
    line: int
    dummies: list[str]
    attributes: dict[str, Dummy]
    result: str | None
    locals: dict[str, str | None]  # Name -> derived type
    imports: dict[str, tuple[str, str]]
    wildcard_imports: list[str]
    body: list
    contains: dict[str, Routine] = field(default_factory=dict)
    parent: Routine | None = None
    # Local arrays of intrinsic type that own their memory -> line of the declaration
    arrays: dict[str, int] = field(default_factory=dict)


@dataclass
class DerivedType:
    name: str
    extends: str | None
    components: dict[str, str | None]
    methods: dict[str, list[str]]


def lower_file(tree: Any, path: str) -> dict[str, Any]:
    from icon_field_graph.source import Module

    modules = {}
    for node in walk(tree, f03.Module):
        name = str(node.children[0].items[1]).lower()
        module = Module(name=name, path=path)
        for child in node.children:
            if isinstance(child, f03.Specification_Part):
                module.imports, module.wildcard_imports = _imports(child)
                module.variable_types = _declarations(child)[0]
                module.types = {t.name: t for t in map(_derived_type, walk(child, f03.Derived_Type_Def))}
                module.interfaces = _interfaces(child)
            elif isinstance(child, f03.Module_Subprogram_Part):
                for routine in _subprograms(child, name, path):
                    module.routines[routine.name] = routine
        modules[name] = module
    return modules


def _line(node: Any) -> int:
    while node is not None:
        item = getattr(node, "item", None)
        if item is not None:
            return item.span[0]
        node = node.parent
    return 0


def _first_line(node: Any) -> int:
    for child in walk(node):
        if getattr(child, "item", None) is not None:
            return child.item.span[0]
    return _line(node)


def _imports(spec: Any) -> tuple[dict[str, tuple[str, str]], list[str]]:
    imports, wildcard = {}, []
    for use in (c for c in spec.children if isinstance(c, f03.Use_Stmt)):
        module = str(use.items[2]).lower()
        only = use.items[4]
        if "only" not in str(use.items[3]).lower():
            wildcard.append(module)
        for item in getattr(only, "items", None) or ():
            if isinstance(item, f03.Rename):
                imports[str(item.items[1]).lower()] = (module, str(item.items[2]).lower())
            else:
                imports[str(item).lower()] = (module, str(item).lower())
    return imports, wildcard


def _type_name(type_spec: Any) -> str | None:
    if isinstance(type_spec, f03.Declaration_Type_Spec):
        return str(type_spec.items[1]).lower()
    return None


def _declarations(spec: Any) -> tuple[dict[str, str | None], dict[str, Dummy], dict[str, int]]:
    types: dict[str, str | None] = {}
    attributes: dict[str, Dummy] = {}
    arrays: dict[str, int] = {}
    for declaration in spec.children:
        if not isinstance(declaration, f03.Type_Declaration_Stmt):
            continue
        type_spec, attrs, entities = declaration.items
        text = str(attrs).lower().replace(" ", "") if attrs else ""
        intent = next((i for i in ("inout", "in", "out") if f"intent({i})" in text), None)
        owns_memory = _type_name(type_spec) is None and "pointer" not in text and "parameter" not in text
        for entity in entities.items:
            name = str(entity.items[0] if hasattr(entity, "items") else entity).lower()
            types[name] = _type_name(type_spec)
            attributes[name] = Dummy(intent=intent, optional="optional" in text)
            shaped = "dimension(" in text or (hasattr(entity, "items") and entity.items[1] is not None)
            if owns_memory and shaped:
                arrays[name] = _first_line(declaration)
    return types, attributes, arrays


def _derived_type(node: Any) -> DerivedType:
    statement = node.children[0]
    extends = next(
        (str(a.items[1]).lower() for a in walk(statement, f03.Type_Attr_Spec) if str(a.items[0]).upper() == "EXTENDS"),
        None,
    )
    components: dict[str, str | None] = {}
    for declaration in walk(node, f03.Data_Component_Def_Stmt):
        for entity in walk(declaration, f03.Component_Decl):
            components[str(entity.items[0]).lower()] = _type_name(declaration.items[0])
    methods: dict[str, list[str]] = {}
    for binding in walk(node, f03.Specific_Binding):
        name = str(binding.items[3]).lower()
        methods[name] = [str(binding.items[4] or name).lower()]
    for binding in walk(node, f03.Generic_Binding):
        names = [str(n).lower() for n in walk(binding.items[2], f03.Name)]
        methods.setdefault(str(binding.items[1]).lower(), []).extend(names)
    return DerivedType(str(statement.items[1]).lower(), extends, components, methods)


def _interfaces(spec: Any) -> dict[str, list[str]]:
    interfaces: dict[str, list[str]] = {}
    for block in walk(spec, f03.Interface_Block):
        generic = block.children[0].items[0]
        if generic is None or generic == "ABSTRACT":
            continue
        for statement in walk(block, (f03.Procedure_Stmt, f08.Procedure_Stmt)):
            names = [str(n).lower() for n in walk(statement, f03.Name)]
            interfaces.setdefault(str(generic).lower(), []).extend(names)
    return interfaces


def _subprograms(part: Any, module: str, path: str) -> list[Routine]:
    kinds = (f03.Subroutine_Subprogram, f03.Function_Subprogram)
    return [_routine(node, module, path) for node in part.children if isinstance(node, kinds)]


def _routine(node: Any, module: str, path: str) -> Routine:
    statement = node.children[0]
    name = str(statement.items[1]).lower()
    dummy_list = statement.items[2]
    dummies = [str(d).lower() for d in getattr(dummy_list, "items", None) or ()]
    result = None
    if isinstance(node, f03.Function_Subprogram):
        suffix = walk(statement.items[3], f03.Name) if statement.items[3] else []
        result = str(suffix[-1]).lower() if suffix else name
    routine = Routine(
        name=name,
        module=module,
        path=path,
        line=_first_line(statement),
        dummies=dummies,
        attributes={},
        result=result,
        locals={},
        imports={},
        wildcard_imports=[],
        body=[],
    )
    for child in node.children:
        if isinstance(child, f03.Specification_Part):
            routine.imports, routine.wildcard_imports = _imports(child)
            routine.locals, routine.attributes, arrays = _declarations(child)
            routine.arrays = {n: line for n, line in arrays.items() if n not in routine.dummies}
        elif isinstance(child, f03.Execution_Part):
            routine.body = _block(child.children)
        elif isinstance(child, f03.Internal_Subprogram_Part):
            for inner in _subprograms(child, module, path):
                inner.parent = routine
                routine.contains[inner.name] = inner
    return routine


def _block(nodes: Any) -> list:
    statements: list = []
    for node in nodes:
        statements.extend(_statement(node))
    return statements


def _statement(node: Any) -> list:
    line = _first_line(node)
    if isinstance(node, f03.Assignment_Stmt):
        return [Assign(line, expression(node.items[0]), expression(node.items[2]))]
    if isinstance(node, f03.Pointer_Assignment_Stmt):
        return [Associate(line, expression(node.items[0]), expression(node.items[2]))]
    if isinstance(node, f03.Call_Stmt):
        return [Call(line, expression(node.items[0]), _arguments(node.items[1]))]
    # Leaving a loop body early, the caller of the loop does not see the difference
    if isinstance(node, (f03.Return_Stmt, f03.Cycle_Stmt, f03.Exit_Stmt)):
        return [Return(line)]
    if isinstance(node, f03.If_Stmt):
        return [Branch(line, [(expression(node.items[0]), _statement(node.items[1]))])]
    if isinstance(node, f03.Where_Stmt):
        return [Branch(line, [(expression(node.items[0]), _statement(node.items[1]))])]
    if isinstance(node, f03.If_Construct):
        return [_branch(node, (f03.If_Then_Stmt, f03.Else_If_Stmt), f03.Else_Stmt, line)]
    if isinstance(node, f03.Where_Construct):
        starts = (f03.Where_Construct_Stmt, f03.Masked_Elsewhere_Stmt)
        return [_branch(node, starts, f03.Elsewhere_Stmt, line)]
    if isinstance(node, f03.Case_Construct):
        return [_select(node, line)]
    if isinstance(node, (f03.Block_Nonlabel_Do_Construct, f03.Block_Label_Do_Construct)):
        return [_loop(node, line)]
    if isinstance(node, f03.Associate_Construct):
        bindings = [
            Associate(line, Ref((Part(str(a.items[0]).lower()),)), expression(a.items[2]))
            for a in walk(node.children[0], f03.Association)
        ]
        return bindings + _block(node.children[1:-1])
    if isinstance(node, f03.Select_Type_Construct):
        arms: list = []
        for child in node.children[1:-1]:
            if isinstance(child, f03.Type_Guard_Stmt):
                arms.append((Literal(None), []))
            elif arms:
                arms[-1][1].extend(_statement(child))
        return [Branch(line, arms)]
    if isinstance(node, (f03.Execution_Part, f03.Block)):
        return _block(node.children)
    return []


def _branch(node: Any, conditional: tuple, default: type, line: int) -> Branch:
    arms: list = []
    for child in node.children[:-1]:
        if isinstance(child, conditional):
            condition = child.items[0]
            arms.append((expression(condition), []))
        elif isinstance(child, default):
            arms.append((None, []))
        else:
            arms[-1][1].extend(_statement(child))
    return Branch(line, arms)


def _select(node: Any, line: int) -> Branch:
    selector = expression(node.children[0].items[0])
    arms: list = []
    for child in node.children[1:-1]:
        if isinstance(child, f03.Case_Stmt):
            cases = child.items[0].items[0]
            if cases is None:
                arms.append((None, []))
                continue
            values = tuple(expression(c) for c in getattr(cases, "items", (cases,)))
            arms.append((Op("case", (selector, *values)), []))
        elif arms:
            arms[-1][1].extend(_statement(child))
    # DEFAULT applies when no other case matches, wherever it is written
    arms.sort(key=lambda arm: arm[0] is None)
    return Branch(line, arms)


def _loop(node: Any, line: int) -> Loop:
    variable, bounds = None, ()
    for control in walk(node.children[0], f03.Loop_Control):
        counter = control.items[1]
        if counter is not None:
            variable = str(counter[0]).lower()
            bounds = tuple(expression(b) for b in counter[1])
        elif control.items[0] is not None:
            bounds = (expression(control.items[0]),)
    return Loop(line, variable, bounds, _block(node.children[1:-1]))


def _arguments(node: Any) -> tuple[tuple[str | None, Any], ...]:
    if node is None:
        return ()
    arguments = []
    for item in getattr(node, "items", (node,)):
        if isinstance(item, (f03.Actual_Arg_Spec, f03.Component_Spec)):
            arguments.append((str(item.items[0]).lower(), expression(item.items[1])))
        else:
            arguments.append((None, expression(item)))
    return tuple(arguments)


def expression(node: Any) -> Any:
    if node is None:
        return Literal(None)
    if isinstance(node, (f03.Name, f03.Type_Name, f03.Intrinsic_Name)):
        return Ref((Part(str(node).lower()),))
    if isinstance(node, (f03.Part_Ref, f03.Structure_Constructor)):
        return Ref((Part(str(node.items[0]).lower(), _arguments(node.items[1])),))
    if isinstance(node, f03.Function_Reference):
        base = expression(node.items[0])
        return Ref((*base.parts[:-1], Part(base.parts[-1].name, _arguments(node.items[1]))))
    if isinstance(node, (f03.Data_Ref, f03.Procedure_Designator, f03.Proc_Component_Ref, f03.Data_Pointer_Object)):
        parts: list[Part] = []
        for item in node.items:
            if item is None or isinstance(item, str):
                continue
            parts.extend(expression(item).parts)
        return Ref(tuple(parts))
    if isinstance(node, f03.Intrinsic_Function_Reference):
        return Op(str(node.items[0]).lower(), tuple(e for _, e in _arguments(node.items[1])))
    if isinstance(node, (f03.Subscript_Triplet, f03.Bounds_Spec)):
        return Slice(tuple(expression(i) for i in node.items))
    if isinstance(node, f03.Parenthesis):
        return expression(node.items[1])
    if isinstance(node, f03.Logical_Literal_Constant):
        return Literal(str(node.items[0]).lower().startswith(".t"))
    if isinstance(node, f03.Int_Literal_Constant):
        return Literal(int(node.items[0]))
    if isinstance(node, f03.Real_Literal_Constant):
        return Literal(float(str(node.items[0]).lower().replace("d", "e")))
    if isinstance(node, f03.Char_Literal_Constant):
        return Literal(str(node.items[0]).strip("'\""))
    if isinstance(node, UnaryOpBase):
        return Op(str(node.items[0]).lower(), (expression(node.items[1]),))
    if isinstance(node, BinaryOpBase):
        return Op(str(node.items[1]).lower(), (expression(node.items[0]), expression(node.items[2])))
    children = [c for c in getattr(node, "items", None) or () if c is not None and not isinstance(c, str)]
    return Op(type(node).__name__.lower(), tuple(expression(c) for c in children))
