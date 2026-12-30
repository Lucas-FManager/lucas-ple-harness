"""Unit, container-gate, and Hypothesis property tests for Neuro-Symbolic PLE verifiers."""

from __future__ import annotations

import asyncio
import io
import json
import math
from pathlib import Path
import subprocess
from typing import Any
import zipfile

from hypothesis import given, settings
from hypothesis import strategies as st
import pytest

import harness
import symbolic_physics_engine as spe


def _build_minimal_xlsx(cells_xml: str, shared_strings: list[str] | None = None, sheet_name: str = "Calcs") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheets><sheet name="{sheet_name}" sheetId="1" id="rId1"/></sheets>'
                "</workbook>"
            ),
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData><row r=\"1\">{cells_xml}</row></sheetData>"
                "</worksheet>"
            ),
        )
        if shared_strings is not None:
            si_xml = "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
            zf.writestr(
                "xl/sharedStrings.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{si_xml}</sst>'
                ),
            )
    return buf.getvalue()


def _build_minimal_docx(body_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"<w:body><w:p><w:r><w:t>{body_text}</w:t></w:r></w:p></w:body>"
                "</w:document>"
            ),
        )
    return buf.getvalue()


def test_buckingham_pi_dimensional_homogeneity_and_all_scale_slips() -> None:
    # 1. Mixed US-Customary & SI valid flexural moment equation
    r_ok = spe.verify_dimensional_equation(
        expr="w * L**2 / 8",
        variables={"w": {"value": 2.0, "unit": "klf"}, "L": {"value": 20.0, "unit": "ft"}},
        claimed_value=100.0,
        claimed_unit="kip*ft",
        hard_max=103.0,
    )
    assert r_ok["passed"] is True
    assert r_ok["gate_G"] == 1
    assert r_ok["dimension"] == "L^2 * M * T^-2"
    assert any("Razor-edge" in w for w in r_ok["warnings"])

    # 2. Dimensional inhomogeneity in addition/subtraction fails closed (G=0)
    r_bad_add = spe.verify_dimensional_equation(
        expr="F + P",
        variables={"F": {"value": 50.0, "unit": "kN"}, "P": {"value": 100.0, "unit": "kPa"}},
        claimed_value=150.0,
        claimed_unit="kN",
    )
    assert r_bad_add["passed"] is False and r_bad_add["gate_G"] == 0
    assert "Buckingham-Pi violation" in r_bad_add["errors"][0]

    # 3. Non-dimensionless trig/exp arguments fail closed (G=0)
    r_bad_trig = spe.verify_dimensional_equation(
        expr="sin(L)",
        variables={"L": {"value": 1.0, "unit": "m"}},
        claimed_value=0.84147,
        claimed_unit="1",
    )
    assert r_bad_trig["passed"] is False and r_bad_trig["gate_G"] == 0

    # 4. All classic engineering unit/coordinate scale slips (2.54x, 25.4x, 12x, 1000x, sqrt(3))
    slip_cases = [
        (4909.45, 12470.0, "mm", "2.54"),
        (100.0, 2540.0, "mm", "25.4"),
        (15.0, 180.0, "ft", "12"),
        (4.5, 4500.0, "kN", "1000"),
        (100.0, 100.0 * math.sqrt(3.0), "A", "sqrt(3)"),
    ]
    for base_v, claimed_v, unit, expected_tag in slip_cases:
        res = spe.verify_dimensional_equation(
            expr="x",
            variables={"x": {"value": base_v, "unit": unit}},
            claimed_value=claimed_v,
            claimed_unit=unit,
        )
        assert res["passed"] is False and res["gate_G"] == 0
        assert expected_tag in res["errors"][0]


def test_four_discipline_closed_form_code_and_spatial_verifiers() -> None:
    # 1. Structural AISC 360-16 LRFD
    st_ok = spe.verify_aisc360_beam_lrfd(
        span_m=8.0,
        w_dead_kn_m=12.0,
        w_live_kn_m=18.0,
        fy_mpa=345.0,
        zx_mm3=1.45e6,
        ix_mm4=2.90e8,
        area_web_mm2=2800.0,
    )
    assert st_ok["passed"] is True and st_ok["gate_G"] == 1 and st_ok["max_dcr"] < 1.0

    st_fail = spe.verify_aisc360_beam_lrfd(
        span_m=12.0,
        w_dead_kn_m=20.0,
        w_live_kn_m=30.0,
        fy_mpa=345.0,
        zx_mm3=0.6e6,
        ix_mm4=1.1e8,
        area_web_mm2=1800.0,
    )
    assert st_fail["passed"] is False and st_fail["gate_G"] == 0 and st_fail["max_dcr"] > 1.0

    # 2. Electrical NEC 2023 + Neher-McGrath + 75C terminal lug cap
    el_lug_fail = spe.verify_nec_feeder_and_neher_mcgrath(
        load_kva=250.0,
        voltage_ll_v=480.0,
        power_factor=0.90,
        length_m=85.0,
        r_ohm_per_km=0.16,
        x_ohm_per_km=0.09,
        base_ampacity_a=420.0,
        t_conductor_max_c=90.0,
        t_ambient_c=35.0,
        mutual_heating_rise_c=8.0,
        lug_temp_cap_a=350.0,
    )
    assert el_lug_fail["passed"] is False and el_lug_fail["gate_G"] == 0

    el_ok = spe.verify_nec_feeder_and_neher_mcgrath(
        load_kva=250.0,
        voltage_ll_v=480.0,
        power_factor=0.90,
        length_m=85.0,
        r_ohm_per_km=0.11,
        x_ohm_per_km=0.08,
        base_ampacity_a=475.0,
        t_conductor_max_c=90.0,
        t_ambient_c=35.0,
        mutual_heating_rise_c=8.0,
        lug_temp_cap_a=420.0,
    )
    assert el_ok["passed"] is True and el_ok["gate_G"] == 1

    # 3. Mechanical ASHRAE 90.1 / Darcy-Weisbach hydraulic loop (turbulent + laminar)
    hy_turb = spe.verify_hydraulic_loop_darcy_weisbach(
        flow_m3_s=0.045,
        diameter_m=0.150,
        length_m=120.0,
        roughness_m=4.5e-5,
        minor_loss_k=6.5,
        max_dp_kpa=120.0,
    )
    assert hy_turb["passed"] is True and hy_turb["gate_G"] == 1
    assert 0.5 <= hy_turb["velocity_m_s"] <= 3.0

    hy_erosion = spe.verify_hydraulic_loop_darcy_weisbach(
        flow_m3_s=0.120,
        diameter_m=0.150,
        length_m=120.0,
        roughness_m=4.5e-5,
    )
    assert hy_erosion["passed"] is False and hy_erosion["gate_G"] == 0 and hy_erosion["vel_ok"] is False

    # 4. 3D Spatial BIM/MEP AABB clashes + 2.54x / 1000x portal slip diagnostics
    mep_bad = spe.verify_mep_3d_routing_and_entry_gates(
        segments=[
            {"service": "CHWS", "p1": [0, 0, 3000], "p2": [5000, 0, 3000], "width_mm": 200, "height_mm": 200},
            {"service": "ELEC", "p1": [2500, -1000, 3000], "p2": [2500, 1000, 3000], "width_mm": 200, "height_mm": 200},
        ],
        entry_portals=[{"service": "ELEC", "target_mm": [6350.0, 2540.0, 3000.0]}],
        entry_gate_tol_mm=500.0,
    )
    assert mep_bad["passed"] is False and mep_bad["gate_G"] == 0
    assert len(mep_bad["clashes"]) == 1
    assert "2.54x" in mep_bad["portal_slips"][0]

    # Connected same-service elbows sharing an endpoint pass cleanly when vertically separated from other services
    mep_ok = spe.verify_mep_3d_routing_and_entry_gates(
        segments=[
            {"service": "CHWS", "p1": [0, 0, 3000], "p2": [5000, 0, 3000], "width_mm": 200, "height_mm": 200},
            {"service": "CHWS", "p1": [5000, 0, 3000], "p2": [5000, 4000, 3000], "width_mm": 200, "height_mm": 200},
            {"service": "ELEC", "p1": [2500, -1000, 3600], "p2": [2500, 4000, 3600], "width_mm": 200, "height_mm": 200},
        ],
        entry_portals=[{"service": "CHWS", "target_mm": [5000, 4100, 3000]}],
    )
    assert mep_ok["passed"] is True and mep_ok["gate_G"] == 1


def test_deliverable_byte_auditor_and_phase3a_container_gate(tmp_path: Path) -> None:
    # 1. Excel formula error (#REF! / #DIV/0! / t='e') and uncached formula (None in data_only=True)
    xlsx_err = _build_minimal_xlsx('<c r="B2" t="e"><f>1/0</f><v>#DIV/0!</v></c>')
    assert any("Excel formula error" in d for d in spe.audit_deliverable_bytes("calc.xlsx", xlsx_err))

    xlsx_uncached = _build_minimal_xlsx('<c r="C4"><f>SUM(A1:A3)</f></c>')
    assert any("uncached Excel formula" in d for d in spe.audit_deliverable_bytes("calc.xlsx", xlsx_uncached))

    xlsx_none_str = _build_minimal_xlsx('<c r="D2" t="s"><v>0</v></c>', shared_strings=["None"])
    assert any("error/null" in d for d in spe.audit_deliverable_bytes("calc.xlsx", xlsx_none_str))

    xlsx_clean = _build_minimal_xlsx('<c r="C4"><f>SUM(A1:A3)</f><v>42.5</v></c>')
    assert spe.audit_deliverable_bytes("calc.xlsx", xlsx_clean) == []

    # 2. IFC structural completeness check
    ifc_incomplete = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=IFCWALL('x');\nENDSEC;\n"
    ifc_defects = spe.audit_deliverable_bytes("model.ifc", ifc_incomplete)
    assert any("END-ISO-10303-21" in d for d in ifc_defects)
    assert any("IFCPROJECT" in d for d in ifc_defects)

    ifc_clean = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=IFCPROJECT('0123',$,'Proj',$,$,$,$,$,$);\nENDSEC;\nEND-ISO-10303-21;\n"
    assert spe.audit_deliverable_bytes("model.ifc", ifc_clean) == []

    # 3. Recursive .zip deliverable check + Phase 3a run_deterministic_gate inside real subprocess
    bad_zip_path = tmp_path / "bad_submission.zip"
    with zipfile.ZipFile(bad_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("schedule.xlsx", xlsx_uncached)
        zf.writestr("model.ifc", ifc_clean)

    good_zip_path = tmp_path / "good_submission.zip"
    with zipfile.ZipFile(good_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("schedule.xlsx", xlsx_clean)
        zf.writestr("model.ifc", ifc_clean)
        zf.writestr("report.docx", _build_minimal_docx("Verified structural and electrical calculations complete."))
        zf.writestr("solver.py", "def compute_margin() -> float:\n    return 0.84\n")
        zf.writestr("summary.json", '{"dcr": 0.84, "status": "PASS"}')

    stub_py_path = tmp_path / "stub.py"
    stub_py_path.write_text('"""Docstring only stub."""\npass\n', encoding="utf-8")

    class _LocalExecSession:
        async def exec(self, command: str, timeout_sec: int = 30) -> dict[str, Any]:
            proc = subprocess.run(
                ["bash", "-c", command],
                cwd=str(tmp_path),
                capture_output=True,
                timeout=timeout_sec,
            )
            return {
                "exit_code": proc.returncode,
                "output": (proc.stdout + proc.stderr).decode("utf-8", errors="replace"),
                "truncated": False,
                "timed_out": False,
            }

    async def _check_gates() -> None:
        sess = _LocalExecSession()
        ok_bad, rep_bad = await harness.run_deterministic_gate(sess, [str(bad_zip_path), str(stub_py_path)])  # type: ignore[arg-type]
        assert ok_bad is False
        assert "uncached Excel formula" in rep_bad
        assert "empty/pass stub" in rep_bad

        ok_good, rep_good = await harness.run_deterministic_gate(sess, [str(good_zip_path)])  # type: ignore[arg-type]
        assert ok_good is True
        parsed_good = json.loads(rep_good)
        assert parsed_good["hard_ok"] is True
        assert parsed_good["checked"][0]["zip_members"] == 5

    asyncio.run(_check_gates())


def test_harness_verify_physics_tool_dispatch_and_select_tools() -> None:
    ro_tools = harness.select_tools(has_mcp=True, read_only=True)
    ro_names = [t["function"]["name"] for t in ro_tools]
    assert "write_file" not in ro_names
    assert "verify_physics" in ro_names
    assert "mcp_call" in ro_names

    rw_tools = harness.select_tools(has_mcp=False, read_only=False)
    rw_names = [t["function"]["name"] for t in rw_tools]
    assert rw_names == ["bash_exec", "read_file", "write_file", "verify_physics"]

    clean_xlsx = _build_minimal_xlsx('<c r="A1"><v>125.0</v></c>')

    class _MemSession:
        async def read_file(self, path: str) -> bytes:
            if path == "/app/ok.xlsx":
                return clean_xlsx
            raise FileNotFoundError(path)

    async def _run_calls() -> None:
        sess = _MemSession()
        # Mode 1: dimensional_eq via dict `payload`
        out_dim = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {
                "name": "verify_physics",
                "arguments": json.dumps({
                    "mode": "dimensional_eq",
                    "payload": {
                        "expr": "sqrt(3) * V * I",
                        "variables": {"V": {"value": 480.0, "unit": "V"}, "I": {"value": 300.0, "unit": "A"}},
                        "claimed_value": 249.4153,
                        "claimed_unit": "kW",
                    },
                }),
            },
            {},
        )
        assert json.loads(out_dim)["gate_G"] == 1

        # Mode 2: pareto_consensus via string `payload_json`
        out_par = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {
                "name": "verify_physics",
                "arguments": json.dumps({
                    "mode": "pareto_consensus",
                    "payload_json": json.dumps({
                        "candidates": [
                            {"id": "cheap_violator", "gate_G": 0, "soft_p": 0.95, "cost": 80.0, "metrics": {"m": 10.0}},
                            {"id": "overbuilt", "gate_G": 1, "soft_p": 0.95, "cost": 130.0, "metrics": {"m": 8.0}},
                            {"id": "optimal", "gate_G": 1, "soft_p": 0.95, "cost": 102.0, "metrics": {"m": 8.05}},
                        ]
                    }),
                }),
            },
            {},
        )
        parsed_par = json.loads(out_par)
        assert parsed_par["selected_id"] == "optimal" and parsed_par["gate_G"] == 1

        # Mode 3: audit_deliverable
        out_aud = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {
                "name": "verify_physics",
                "arguments": json.dumps({"mode": "audit_deliverable", "payload": {"paths": ["/app/ok.xlsx"]}}),
            },
            {},
        )
        assert json.loads(out_aud)["gate_G"] == 1

    asyncio.run(_run_calls())


@given(
    p=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    gate_g=st.sampled_from([0, 1]),
    lb_cost=st.floats(min_value=10.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    cost_mult=st.floats(min_value=1.0, max_value=5.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=100)
def test_prop_ple_score_hard_gate_ceiling_and_pareto_dominance(
    p: float,
    gate_g: int,
    lb_cost: float,
    cost_mult: float,
) -> None:
    cand_cost = lb_cost * cost_mult
    s = spe.compute_ple_paper_score(
        soft_fraction_p=p,
        hard_gate_G=gate_g,
        candidate_cost=cand_cost,
        certified_lower_bound_cost=lb_cost,
    )
    assert 0.0 <= s <= 1.0
    if gate_g == 0:
        assert s <= 0.4 + 1e-6
    else:
        s_g0 = spe.compute_ple_paper_score(
            soft_fraction_p=p,
            hard_gate_G=0,
            candidate_cost=cand_cost,
            certified_lower_bound_cost=lb_cost,
        )
        assert s >= s_g0

    # Any G=1 candidate must strictly dominate a cheaper G=0 violator in select_pareto_consensus_candidate
    winner = spe.select_pareto_consensus_candidate([
        {"id": "violator", "gate_G": 0, "soft_p": 1.0, "cost": lb_cost * 0.5, "metrics": {"x": 1.0}},
        {"id": "compliant", "gate_G": 1, "soft_p": p, "cost": cand_cost, "metrics": {"x": 2.0}},
    ])
    assert winner["selected_id"] == "compliant"
    assert winner["gate_G"] == 1
