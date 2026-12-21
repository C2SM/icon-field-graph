"""Check the committed graph against accesses confirmed in the code."""

import json
from pathlib import Path

import pytest
import yaml

from icon_field_graph import verify

ROOT = Path(__file__).parents[1]
GRAPH = json.loads((ROOT / "docs" / "graph.json").read_text())

WRITERS = {
    "prog.vn": {"predictor", "corrector", "diffusion", "phy2dyn"},
    "prog.w": {"predictor", "corrector", "diffusion", "phy2dyn"},
    "prog.rho": {"predictor", "corrector"},
    "prog.theta_v": {"predictor", "corrector", "solve_nh", "diffusion", "phy2dyn"},
    "prog.exner": {"predictor", "corrector", "diffusion", "phy2dyn"},
    "diag.temp": {"diag_state", "phy2dyn", "output_dyn"},
    "phys.ta": {"dyn2phy", "mig", "radheat", "tmx"},
    "phys.qtrc_phy[qv]": {"dyn2phy", "mig", "tmx"},
    "phys.qtrc_phy[qc]": {"dyn2phy", "mig", "tmx"},
    "phys.qtrc_phy[qi]": {"dyn2phy", "mig", "tmx"},
    "prog.tracer[qv]": {"advection", "dyn2phy", "phy2dyn"},
    "phys.ts_tile": {"phys_setup", "tmx"},
    "phys.rlds": {"radiation"},
    "phys.rsds": {"radiation"},
    "phys.shflx": {"surface"},
    "phys.evap": {"surface"},
}
READERS = {
    "phys.ta": {"energy", "mig", "radiation", "radheat", "tmx_coefficients", "surface", "jsbach"}
    | {"tmx_diffusion", "tmx_screen", "tmx", "cloud_cover"},
    "phys.rlds": {"surface", "jsbach", "global_means"},
    "phys.shflx": {"tmx_diffusion"},
    "phys.evap": {"tmx_diffusion", "global_means"},
    "phys.ts_tile": {"phys_setup", "surface", "tmx"},
    "prog.tracer[qv]": {"diag_state", "energy", "advection", "column", "dyn2phy", "phy2dyn"}
    | {"output_dyn", "global_means"},
}


def processes(field: str, kind: str) -> set[str]:
    return {e["process"] for e in GRAPH["edges"] if e["field"] == field and e["kind"] == kind}


@pytest.mark.parametrize("field", WRITERS)
def test_writers(field):
    assert processes(field, "write") == WRITERS[field]


@pytest.mark.parametrize("field", READERS)
def test_readers(field):
    assert processes(field, "read") == READERS[field]


def test_processes_follow_the_time_step():
    order = [p["id"] for p in GRAPH["processes"]]
    expected = ["predictor", "corrector", "diffusion", "advection", "dyn2phy", "mig", "radiation", "radheat"]
    expected += ["tmx_coefficients", "surface", "jsbach", "tmx_diffusion", "tmx_screen", "phy2dyn"]
    assert [p for p in order if p in expected] == expected


def test_every_field_has_a_writer_and_a_description():
    model = {f: v for f, v in GRAPH["fields"].items() if "scope" not in v}
    assert all(processes(f, "write") and v["description"] for f, v in model.items())


def test_every_local_array_is_passed_between_steps():
    written = {e["field"] for e in GRAPH["step_edges"] if e["kind"] == "write"}
    read = {e["field"] for e in GRAPH["step_edges"] if e["kind"] == "read"}
    local = {f for f, v in GRAPH["fields"].items() if "scope" in v}
    assert local <= written & read


def test_readings_agree():
    settled = yaml.safe_load((ROOT / "verification" / "settled.yaml").read_text())
    differences = verify.mismatches(GRAPH, ROOT / "verification" / "readings", settled)
    assert {p: d for p, d in differences.items() if d} == {}
