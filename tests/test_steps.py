"""Check how processes are split into steps on a small program."""

from icon_field_graph import steps
from icon_field_graph.source import SourceTree
from icon_field_graph.trace import Tracer

SOURCE = """
MODULE mo_steps
  IMPLICIT NONE
  TYPE t_state
    REAL, POINTER :: a(:), b(:), c(:)
  END TYPE t_state
  TYPE(t_state), TARGET :: state
CONTAINS
  SUBROUTINE step()
    CALL wrapper()
    CALL ranged()
  END SUBROUTINE step
  SUBROUTINE wrapper()
    CALL scheme()
  END SUBROUTINE wrapper
  SUBROUTINE scheme()
    REAL :: work(10), scratch(10) ! work between the steps
    CALL first(work, scratch)
    CALL second(work)
  END SUBROUTINE scheme
  SUBROUTINE first(x, y)
    REAL, INTENT(OUT) :: x(:), y(:)
    y(:) = state%a(:)
    x(:) = y(:)
  END SUBROUTINE first
  SUBROUTINE second(x)
    REAL, INTENT(IN) :: x(:)
    state%b(:) = x(:)
  END SUBROUTINE second
  SUBROUTINE ranged()
    ! Part one
    state%c(:) = state%a(:)
    ! Part two
    state%a(:) = state%c(:)
  END SUBROUTINE ranged
END MODULE mo_steps
"""


class Names:
    def resolve(self, event):
        path = event.location.path
        return [f"state.{path[-1]}"] if path[0] == "state" else []


def test_steps(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mo_steps.f90").write_text(SOURCE)
    tree = SourceTree(tmp_path, ["src"], [], tmp_path / "cache")
    config = {
        "assume": {},
        "species": {},
        "keyed_components": [],
        "dispatch": {},
        "unroll": {},
        "ignore_calls": "timer_.*",
        "effects": {},
        "states": {"state": {"path": ["state"]}},
        "processes": [
            {"id": "auto", "enter": ["wrapper"], "steps": {"names": {"first": "First"}}},
            {
                "id": "hand",
                "enter": ["ranged"],
                "steps": {
                    "routine": "ranged",
                    "ranges": [{"id": "one", "name": "One", "start": "Part one"}, {"id": "two", "name": "Two", "start": "Part two"}],
                },
            },
        ],
    }
    tracer = Tracer(tree, config)
    tracer.run(module="mo_steps", routine="step", process="other")
    edges = [
        {"process": "auto", "field": "state.a", "kind": "read"},
        {"process": "auto", "field": "state.b", "kind": "write"},
        {"process": "hand", "field": "state.a", "kind": "read"},
        {"process": "hand", "field": "state.a", "kind": "write"},
        {"process": "hand", "field": "state.c", "kind": "write"},
    ]
    graph = {
        "processes": [{"id": "auto"}, {"id": "hand"}],
        "fields": {f: {} for f in ("state.a", "state.b", "state.c")},
        "edges": edges,
        "halos": [],
    }
    steps.add(graph, tracer.events, Names(), config, tmp_path)

    assert [(s["id"], s["name"]) for s in graph["steps"]] == [
        ("auto.first", "First"),
        ("auto.second", "second"),
        ("hand.one", "One"),
        ("hand.two", "Two"),
    ]
    found = {(e["step"], e["kind"], e["field"]) for e in graph["step_edges"]}
    # Only `work` goes from one step to the next, and c is passed on inside the process
    assert found == {
        ("auto.first", "read", "state.a"),
        ("auto.first", "write", "auto/work"),
        ("auto.second", "read", "auto/work"),
        ("auto.second", "write", "state.b"),
        ("hand.one", "read", "state.a"),
        ("hand.one", "write", "state.c"),
        ("hand.two", "read", "state.c"),
        ("hand.two", "write", "state.a"),
    }
    work = graph["fields"]["auto/work"]
    assert (work["scope"], work["routine"], work["description"]) == ("auto", "scheme", "work between the steps")
    assert work["place"] == "src/mo_steps.f90:17"
