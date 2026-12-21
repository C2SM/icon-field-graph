"""Check the rules for reads and writes on a small program."""

from icon_field_graph.source import SourceTree
from icon_field_graph.trace import Tracer

SOURCE = """
MODULE mo_small
  IMPLICIT NONE
  TYPE t_state
    REAL, POINTER :: a(:), b(:), c(:), d(:)
  END TYPE t_state
  TYPE(t_state), TARGET :: state
  LOGICAL :: loff
CONTAINS
  SUBROUTINE step()
    CALL first(state%a, state%b)
    CALL second(state)
    CALL helper(state%a)
  END SUBROUTINE step
  SUBROUTINE helper(x)
    REAL, INTENT(INOUT) :: x(:)
    x(:) = 0.
  END SUBROUTINE helper
  SUBROUTINE first(x, y)
    REAL, INTENT(IN)  :: x(:)
    REAL, INTENT(OUT) :: y(:)
    y(:) = x(:)
    y(:) = y(:) + 1.
  END SUBROUTINE first
  SUBROUTINE second(s)
    TYPE(t_state), INTENT(INOUT) :: s
    REAL, POINTER :: p(:)
    INTEGER :: i
    p => s%c
    DO i = 1, 2
      IF (loff) CYCLE
      p(i) = s%b(i)
    END DO
    IF (loff) s%d(:) = 0.
  END SUBROUTINE second
END MODULE mo_small
"""


def test_reads_and_writes(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mo_small.f90").write_text(SOURCE)
    tree = SourceTree(tmp_path, ["src"], [], tmp_path / "cache")
    config = {
        "assume": {"loff": False},
        "species": {},
        "keyed_components": [],
        "dispatch": {},
        "unroll": {},
        "ignore_calls": "timer_.*",
        "report_at_caller": "mo_small.helper",
        "effects": {},
        "states": {"state": {"path": ["state"]}},
        "processes": [{"id": "one", "enter": ["first"]}, {"id": "two", "enter": ["second"]}],
    }
    tracer = Tracer(tree, config)
    tracer.run(module="mo_small", routine="step", process="other")
    found = {(e.process, e.kind, e.location.path[-1]) for e in tracer.events if len(e.location.path) == 2 and not e.served}
    # b is read back after it was overwritten, d is switched off
    assert found == {
        ("one", "read", "a"),
        ("one", "write", "b"),
        ("two", "read", "b"),
        ("two", "write", "c"),
        ("other", "write", "a"),
    }
    # A helper's writes are reported at the line that calls it
    helper = next(e for e in tracer.events if e.process == "other" and e.location.path[-1] == "a")
    assert (helper.routine, helper.line) == ("step", 13)
