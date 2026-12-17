"""Find, preprocess and parse ICON Fortran modules on demand."""

from __future__ import annotations

import hashlib
import pickle
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from fparser.common.readfortran import FortranStringReader
from fparser.two.parser import ParserFactory
from fparser.two.utils import FortranSyntaxError

from icon_field_graph import lower

_MODULE = re.compile(r"^\s*module\s+(?!procedure\b)(\w+)\s*(?:!.*)?$", re.IGNORECASE | re.MULTILINE)
_LINE_MARKER = re.compile(r'^# (\d+) "([^"]*)"')
# Macros whose definitions live in includes we drop
_MACRO_CALL = re.compile(r"^\s*__acc_attach\w*\s*\(.*$", re.IGNORECASE)


@dataclass
class Module:
    name: str
    path: str
    routines: dict[str, lower.Routine] = field(default_factory=dict)
    types: dict[str, lower.DerivedType] = field(default_factory=dict)
    interfaces: dict[str, list[str]] = field(default_factory=dict)
    # Local name -> (module, original name)
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Modules used without ONLY
    wildcard_imports: list[str] = field(default_factory=list)
    variable_types: dict[str, str] = field(default_factory=dict)


def preprocess(path: Path, defines: list[str]) -> str:
    """Run cpp and return text whose line numbers match the original file."""
    text = path.read_text(errors="replace")
    text = re.sub(r"^[ \t]*#[ \t]*include.*$", "", text, flags=re.MULTILINE)
    result = subprocess.run(
        ["gfortran", "-cpp", "-E", *(f"-D{d}" for d in defines), "-x", "f95-cpp-input", "-"],
        input=text,
        capture_output=True,
        text=True,
        check=True,
    )
    lines: list[str] = []
    in_file = True
    for line in result.stdout.splitlines():
        if marker := _LINE_MARKER.match(line):
            in_file = marker[2] == "<stdin>"
            if in_file:
                target = int(marker[1]) - 1
                lines.extend([""] * (target - len(lines)))
                del lines[target:]
        elif in_file:
            lines.append("" if _MACRO_CALL.match(line) else line)
    return "\n".join(lines) + "\n"


class SourceTree:
    """Modules of an ICON checkout, parsed on first access and cached on disk."""

    def __init__(self, root: Path, directories: list[str], defines: list[str], cache: Path):
        self.root = root
        self.defines = defines
        self.cache = cache
        self.parser = ParserFactory().create(std="f2008")
        self.paths: dict[str, Path] = {}
        self.modules: dict[str, Module | None] = {}
        self.failures: dict[str, str] = {}
        for directory in directories:
            for path in sorted((root / directory).rglob("*.[fF]90")):
                for name in _MODULE.findall(path.read_text(errors="replace")):
                    self.paths.setdefault(name.lower(), path)

    def module(self, name: str) -> Module | None:
        """Return the parsed module, or None if it is not part of the tree."""
        name = name.lower()
        if name not in self.modules:
            path = self.paths.get(name)
            self.modules[name] = None
            if path is not None:
                self.modules.update(self._load(path))
        return self.modules[name]

    def _load(self, path: Path) -> dict[str, Module]:
        key = hashlib.sha256(
            b"\0".join(
                [
                    path.read_bytes(),
                    str(path.relative_to(self.root)).encode(),
                    " ".join(self.defines).encode(),
                    Path(lower.__file__).read_bytes(),
                    Path(__file__).read_bytes(),
                ]
            )
        ).hexdigest()
        cached = self.cache / f"{path.stem}-{key[:16]}.pickle"
        if cached.exists():
            return pickle.loads(cached.read_bytes())
        text = preprocess(path, self.defines)
        try:
            tree = self.parser(FortranStringReader(text, ignore_comments=True))
        except FortranSyntaxError as error:
            self.failures[str(path.relative_to(self.root))] = str(error)
            return {}
        modules = lower.lower_file(tree, str(path.relative_to(self.root)))
        self.cache.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(pickle.dumps(modules))
        return modules
