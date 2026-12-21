"""Build the field graph from an ICON source tree."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import yaml

from icon_field_graph import corrections, graph, levels, page, registry, steps, verify
from icon_field_graph.source import SourceTree
from icon_field_graph.trace import Tracer

_ROOT = Path(__file__).parents[2]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)

    build = commands.add_parser("build", help="extract the graph and write the page")
    build.add_argument("icon", type=Path, help="ICON source tree")
    build.add_argument("--tag", help="release the links point to, default: the one in config/icon.yaml")
    build.add_argument("--output", type=Path, default=_ROOT / "docs")
    build.set_defaults(run=_build)

    compare = commands.add_parser("compare", help="compare the graph with the lists in verification/")
    compare.add_argument("--graph", type=Path, default=_ROOT / "docs" / "graph.json")
    compare.add_argument("--readings", type=Path, default=_ROOT / "verification" / "readings")
    compare.add_argument("--steps", action="store_true", help="compare steps with verification/step_readings")
    compare.set_defaults(run=_compare)

    arguments = parser.parse_args()
    arguments.run(arguments)


def extract(icon: Path, tag: str | None = None) -> tuple[dict[str, Any], list[str], list[str]]:
    """Return the corrected graph, the stale corrections and the calls that were not followed."""
    config = _load("icon.yaml")
    source = config["source"]
    tree = SourceTree(icon, source["directories"], source["defines"], _ROOT / ".cache" / "parsed")
    tracer = Tracer(tree, config)
    tracer.run(**config["entry"])
    names = graph.FieldNames(tree, config, registry.read(tree, config["states"]))
    result = graph.build(tracer.events, names, config)
    stale = corrections.apply(
        result,
        _load("corrections.yaml"),
        _load("descriptions.yaml"),
        lambda field: graph.describe_field(field, names, config),
    )
    levels.mark(result)
    steps.add(result, tracer.events, names, config, icon, _load("corrections.yaml"))
    links = {prefix: url.format(tag=tag or source["tag"]) for prefix, url in source["links"].items()}
    result = {"release": tag or source["tag"], "commit": _commit(icon), "links": links, **result}
    return result, stale, sorted(tracer.unresolved)


def _build(arguments: argparse.Namespace) -> None:
    result, stale, unresolved = extract(arguments.icon, arguments.tag)
    target = arguments.output / "graph.json"
    if target.exists():
        _report("Changes", corrections.changes(json.loads(target.read_text()), result))
    _report("Corrections that no longer match the code", stale)
    _report("Calls not followed", unresolved)
    _report("Fields without a description", [f for f, v in result["fields"].items() if not v["description"]])

    arguments.output.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=1) + "\n")
    (arguments.output / "index.html").write_text(page.render(result))
    print(
        f"{len(result['fields'])} fields, {len(result['processes'])} processes, "
        f"{len(result['halos'])} halo exchanges, {len(result['edges'])} edges, "
        f"{len(result['steps'])} steps in {arguments.output}"
    )


def _compare(arguments: argparse.Namespace) -> None:
    settled = yaml.safe_load((_ROOT / "verification" / "settled.yaml").read_text()) or {}
    graph_data = json.loads(arguments.graph.read_text())
    if arguments.steps:
        result = verify.step_mismatches(graph_data, _ROOT / "verification" / "step_readings", settled)
    else:
        result = verify.mismatches(graph_data, arguments.readings, settled)
    for name, lines in result.items():
        _report(name, lines)
    what = "steps" if arguments.steps else "processes"
    print(f"{len(result)} {what} compared, {sum(map(bool, result.values()))} with open differences")


def _report(title: str, lines: list[str]) -> None:
    if lines:
        print(f"{title} ({len(lines)})")
        print("".join(f"  {line}\n" for line in lines))


def _load(name: str) -> dict[str, Any]:
    return yaml.safe_load((_ROOT / "config" / name).read_text()) or {}


def _commit(icon: Path) -> str:
    result = subprocess.run(["git", "-C", icon, "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return result.stdout.strip()


if __name__ == "__main__":
    main()
