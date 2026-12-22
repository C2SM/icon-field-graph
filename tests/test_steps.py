"""Check how processes are split into steps on a small program."""

import copy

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
    REAL :: copied(10), summed(10), top(10)
    REAL :: s
    copied(:) = 0.
    copied(:) = state%a(:)
    s = state%a(1)
    summed(:) = s + copied(:)
    top(1) = state%a(1)
    CALL first(work, scratch, top)
    CALL second(work, copied, summed, top)
  END SUBROUTINE scheme
  SUBROUTINE first(x, y, t)
    REAL, INTENT(OUT) :: x(:), y(:), t(:)
    y(:) = state%a(:)
    x(:) = y(:)
    t(:) = 2. * state%a(:)
  END SUBROUTINE first
  SUBROUTINE second(x, y, z, t)
    REAL, INTENT(IN) :: x(:), y(:), z(:), t(:)
    state%b(:) = x(:) + y(:) + z(:) + t(:)
  END SUBROUTINE second
  SUBROUTINE ranged()
    ! Part one
    state%c(:) = state%a(:)
    CALL inner()
    ! Part two
    state%a(:) = state%c(:)
    CALL inner()
  END SUBROUTINE ranged
  SUBROUTINE inner()
    REAL :: fresh(10)
    fresh(1) = 1.
    state%b(:) = fresh(:)
  END SUBROUTINE inner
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
        {"process": "hand", "field": "state.b", "kind": "write"},
        {"process": "hand", "field": "state.c", "kind": "write"},
    ]
    graph = {
        "processes": [{"id": "auto"}, {"id": "hand"}],
        "fields": {f: {} for f in ("state.a", "state.b", "state.c")},
        "edges": edges,
        "halos": [],
    }
    corrected = copy.deepcopy(graph)
    steps.add(graph, tracer.events, Names(), config, tmp_path)
    removed = {"process": "auto", "step": "auto.first", "field": "state.a", "kind": "read"}
    steps.add(corrected, tracer.events, Names(), config, tmp_path, {"remove_edges": [removed]})
    # A removal that names a step leaves the other steps alone
    reads = {e["step"] for e in corrected["step_edges"] if e["field"] == "state.a" and e["kind"] == "read"}
    assert reads == {"auto.prepare", "hand.one"}

    assert [(s["id"], s["name"]) for s in graph["steps"]] == [
        ("auto.prepare", "Prepare"),
        ("auto.first", "First"),
        ("auto.second", "second"),
        ("hand.one", "One"),
        ("hand.two", "Two"),
    ]
    found = {(e["step"], e["kind"], e["field"]) for e in graph["step_edges"]}
    # Only `work` goes from one step to the next, c is passed on inside the process, `fresh` is new in each call
    assert found == {
        ("auto.prepare", "read", "state.a"),
        ("auto.prepare", "write", "auto/copied"),
        ("auto.prepare", "write", "auto/summed"),
        ("auto.second", "read", "auto/copied"),
        ("auto.second", "read", "auto/summed"),
        ("auto.prepare", "write", "auto/top"),
        ("auto.first", "write", "auto/top"),
        ("auto.second", "read", "auto/top"),
        ("auto.first", "read", "state.a"),
        ("auto.first", "write", "auto/work"),
        ("auto.second", "read", "auto/work"),
        ("auto.second", "write", "state.b"),
        ("hand.one", "read", "state.a"),
        ("hand.one", "write", "state.c"),
        ("hand.one", "write", "state.b"),
        ("hand.two", "read", "state.c"),
        ("hand.two", "write", "state.b"),
        ("hand.two", "write", "state.a"),
    }
    work = graph["fields"]["auto/work"]
    assert (work["scope"], work["routine"], work["description"]) == ("auto", "scheme", "work between the steps")
    assert work["place"] == "src/mo_steps.f90:17"
    copied, summed = graph["fields"]["auto/copied"], graph["fields"]["auto/summed"]
    assert (copied["copy_of"], copied["made_in"], copied["description"]) == (
        "state.a",
        "auto.prepare",
        "Copy of state.a, made in Prepare",
    )
    # Through the scalar s
    assert (summed["copy_of"], summed["description"]) == ("", "Computed in Prepare from state.a and copied")
    # Setting one level is not making the array
    top = graph["fields"]["auto/top"]
    assert (top["copy_of"], top["made_in"], top["description"]) == ("", "auto.first", "Computed in First from state.a")


PASSES = """
MODULE mo_passes
  IMPLICIT NONE
  TYPE t_state
    REAL, POINTER :: a(:), b(:)
  END TYPE t_state
  TYPE(t_state), TARGET :: state
CONTAINS
  SUBROUTINE solve()
    REAL :: shared(10)
    INTEGER :: istep
    DO istep = 1, 2
      ! First part
      IF (istep == 1) THEN
        shared(:) = state%a(:)
      ENDIF
      ! Second part
      IF (istep == 2) THEN
        state%b(:) = shared(:)
      ENDIF
    END DO
  END SUBROUTINE solve
END MODULE mo_passes
"""


def test_passes_of_one_routine_share_its_arrays(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mo_passes.f90").write_text(PASSES)
    tree = SourceTree(tmp_path, ["src"], [], tmp_path / "cache")
    ranges = {
        "routine": "solve",
        "ranges": [{"id": "one", "name": "One", "start": "First part"}, {"id": "two", "name": "Two", "start": "Second part"}],
    }
    config = {
        "assume": {},
        "species": {},
        "keyed_components": [],
        "dispatch": {},
        "unroll": {"solve.istep": {1: "first", 2: "second"}},
        "ignore_calls": "timer_.*",
        "effects": {},
        "states": {"state": {"path": ["state"]}},
        "processes": [
            {"id": "solver", "enter": ["solve"]},
            {"id": "first", "parent": "solver", "steps": ranges},
            {"id": "second", "parent": "solver", "steps": ranges},
        ],
    }
    tracer = Tracer(tree, config)
    tracer.run(module="mo_passes", routine="solve", process="other")
    graph = {
        "processes": [{"id": "solver"}, {"id": "first"}, {"id": "second"}],
        "fields": {"state.a": {}, "state.b": {}},
        "edges": [
            {"process": "first", "field": "state.a", "kind": "read"},
            {"process": "second", "field": "state.b", "kind": "write"},
        ],
        "halos": [],
    }
    steps.add(graph, tracer.events, Names(), config, tmp_path)

    found = {(e["step"], e["kind"], e["field"]) for e in graph["step_edges"]}
    assert found == {
        ("first.one", "read", "state.a"),
        ("first.one", "write", "solver/shared"),
        ("second.two", "read", "solver/shared"),
        ("second.two", "write", "state.b"),
    }
    assert {s["scope"] for s in graph["steps"]} == {"solver"}
