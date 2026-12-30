# SPDX-License-Identifier: Apache-2.0
"""Neuro-Symbolic Physical-Engineering Verification, Dimensional Algebra & Deliverable Audit Engine.

Provides deterministic hard-gate (`G=1` in `s = 0.4*p + 0.6*G*O'`) verifiers for PLE:
  1. Buckingham-Pi `[L, M, T, Theta, I]` dimensional homogeneity & unit scale-slip diagnostics
     (`2.54x`, `25.4x`, `12x`, `144x`, `1728x`, `0.3048x`, `1000x`, `sqrt(3)`).
  2. Closed-form 4-discipline engineering code verifiers:
     - Structural (`AISC 360-16 LRFD` flexure, web shear, and `L/360` live-load deflection),
     - Electrical (`NEC 2023` feeder voltage drop, `Neher-McGrath` thermal derating, `75C` lug cap),
     - Mechanical (`ASHRAE 90.1` / `Darcy-Weisbach` Swamee-Jain & laminar friction + velocity bounds),
     - 3D Spatial BIM/MEP (`mep_3d_clash` all-pairs AABB clashes + `2500 mm` portal `2.54x`/`1000x` slip guard).
  3. Multi-pass self-consistency & Pareto consensus selector (`select_pareto_consensus_candidate`).
  4. Pure-stdlib recursive deliverable auditor (`audit_deliverable_bytes`) for `.xlsx`/`.xlsm`
     (formula errors `#REF!`/`#DIV/0!`/`#VALUE!` & uncached `data_only=True` `None` cells),
     `.ifc` (`ISO-10303-21`/`END-ISO-10303-21`/`IFCPROJECT` & unit-scale sanity), `.zip`, `.docx`,
     `.csv`, `.json` (NaN/Infinity rejection), `.py` (stub AST rejection), `.dxf`, and `.pdf`.
"""

from __future__ import annotations

import ast
import contextlib
import csv
from dataclasses import dataclass
import io
import json
import math
import posixpath
import re
from typing import Any, Mapping, Sequence
import xml.etree.ElementTree as ET
import zipfile


@dataclass(frozen=True)
class DimensionVector:
    """Exponent vector over SI base dimensions [L, M, T, Theta, I]."""

    L: float = 0.0
    M: float = 0.0
    T: float = 0.0
    Theta: float = 0.0
    I: float = 0.0

    def __add__(self, other: DimensionVector) -> DimensionVector:
        if not self.matches(other):
            raise ValueError(f"Dimensional mismatch in addition/subtraction: {self.symbol()} vs {other.symbol()}")
        return self

    def __sub__(self, other: DimensionVector) -> DimensionVector:
        if not self.matches(other):
            raise ValueError(f"Dimensional mismatch in addition/subtraction: {self.symbol()} vs {other.symbol()}")
        return self

    def __mul__(self, other: DimensionVector) -> DimensionVector:
        return DimensionVector(
            self.L + other.L,
            self.M + other.M,
            self.T + other.T,
            self.Theta + other.Theta,
            self.I + other.I,
        )

    def __truediv__(self, other: DimensionVector) -> DimensionVector:
        return DimensionVector(
            self.L - other.L,
            self.M - other.M,
            self.T - other.T,
            self.Theta - other.Theta,
            self.I - other.I,
        )

    def __pow__(self, p: float) -> DimensionVector:
        if not math.isfinite(p):
            raise ValueError("Exponent must be finite")
        return DimensionVector(self.L * p, self.M * p, self.T * p, self.Theta * p, self.I * p)

    def matches(self, other: DimensionVector, tol: float = 1e-6) -> bool:
        return (
            abs(self.L - other.L) <= tol
            and abs(self.M - other.M) <= tol
            and abs(self.T - other.T) <= tol
            and abs(self.Theta - other.Theta) <= tol
            and abs(self.I - other.I) <= tol
        )

    def is_dimensionless(self, tol: float = 1e-6) -> bool:
        return self.matches(DimensionVector(), tol=tol)

    def symbol(self) -> str:
        parts: list[str] = []
        for name, val in (("L", self.L), ("M", self.M), ("T", self.T), ("Theta", self.Theta), ("I", self.I)):
            if abs(val) <= 1e-6:
                continue
            iv = int(round(val))
            if abs(val - iv) <= 1e-6:
                parts.append(name if iv == 1 else f"{name}^{iv}")
            else:
                parts.append(f"{name}^{val:.2f}")
        return " * ".join(parts) if parts else "1"


D_ONE = DimensionVector()
D_LEN = DimensionVector(L=1)
D_AREA = DimensionVector(L=2)
D_VOL = DimensionVector(L=3)
D_INERTIA = DimensionVector(L=4)
D_SEC_MOD = DimensionVector(L=3)
D_MASS = DimensionVector(M=1)
D_TIME = DimensionVector(T=1)
D_FREQ = DimensionVector(T=-1)
D_TEMP_DIFF = DimensionVector(Theta=1)
D_CURR = DimensionVector(I=1)
D_VEL = DimensionVector(L=1, T=-1)
D_ACC = DimensionVector(L=1, T=-2)
D_FLOW = DimensionVector(L=3, T=-1)
D_FORCE = DimensionVector(L=1, M=1, T=-2)
D_MOMENT = DimensionVector(L=2, M=1, T=-2)
D_LINE_LOAD = DimensionVector(M=1, T=-2)
D_PRESSURE = DimensionVector(L=-1, M=1, T=-2)
D_DENSITY = DimensionVector(L=-3, M=1)
D_UNIT_WEIGHT = DimensionVector(L=-2, M=1, T=-2)
D_VISC_DYN = DimensionVector(L=-1, M=1, T=-1)
D_POWER = DimensionVector(L=2, M=1, T=-3)
D_VOLT = DimensionVector(L=2, M=1, T=-3, I=-1)
D_OHM = DimensionVector(L=2, M=1, T=-3, I=-2)
D_OHM_PER_LEN = DimensionVector(L=1, M=1, T=-3, I=-2)

UNIT_CATALOG: dict[str, tuple[float, DimensionVector]] = {
    "1": (1.0, D_ONE),
    "dimensionless": (1.0, D_ONE),
    "ratio": (1.0, D_ONE),
    "rad": (1.0, D_ONE),
    "deg": (math.pi / 180.0, D_ONE),
    "%": (0.01, D_ONE),
    # Length
    "m": (1.0, D_LEN),
    "mm": (1e-3, D_LEN),
    "cm": (1e-2, D_LEN),
    "km": (1e3, D_LEN),
    "in": (0.0254, D_LEN),
    "ft": (0.3048, D_LEN),
    "yd": (0.9144, D_LEN),
    # Area & section properties
    "m2": (1.0, D_AREA),
    "mm2": (1e-6, D_AREA),
    "cm2": (1e-4, D_AREA),
    "in2": (0.0254**2, D_AREA),
    "ft2": (0.3048**2, D_AREA),
    "kcmil": (5.06707479e-7, D_AREA),
    "m3": (1.0, D_VOL),
    "L": (1e-3, D_VOL),
    "gal": (0.003785411784, D_VOL),
    "in3": (0.0254**3, D_SEC_MOD),
    "mm3": (1e-9, D_SEC_MOD),
    "ft3": (0.3048**3, D_VOL),
    "m4": (1.0, D_INERTIA),
    "cm4": (1e-8, D_INERTIA),
    "mm4": (1e-12, D_INERTIA),
    "in4": (0.0254**4, D_INERTIA),
    # Mass, time, frequency
    "kg": (1.0, D_MASS),
    "g": (1e-3, D_MASS),
    "tonne": (1e3, D_MASS),
    "lbm": (0.45359237, D_MASS),
    "s": (1.0, D_TIME),
    "min": (60.0, D_TIME),
    "h": (3600.0, D_TIME),
    "hr": (3600.0, D_TIME),
    "Hz": (1.0, D_FREQ),
    # Velocity & volumetric flow
    "m/s": (1.0, D_VEL),
    "ft/s": (0.3048, D_VEL),
    "m/s2": (1.0, D_ACC),
    "ft/s2": (0.3048, D_ACC),
    "m3/s": (1.0, D_FLOW),
    "m3/h": (1.0 / 3600.0, D_FLOW),
    "L/s": (1e-3, D_FLOW),
    "gpm": (6.30901964e-5, D_FLOW),
    "cfs": (0.0283168466, D_FLOW),
    "cfm": (0.0283168466 / 60.0, D_FLOW),
    # Force, line load, moment/energy
    "N": (1.0, D_FORCE),
    "kN": (1e3, D_FORCE),
    "MN": (1e6, D_FORCE),
    "lbf": (4.4482216152605, D_FORCE),
    "kip": (4448.2216152605, D_FORCE),
    "N/m": (1.0, D_LINE_LOAD),
    "kN/m": (1e3, D_LINE_LOAD),
    "plf": (4.4482216152605 / 0.3048, D_LINE_LOAD),
    "klf": (4448.2216152605 / 0.3048, D_LINE_LOAD),
    "J": (1.0, D_MOMENT),
    "kJ": (1e3, D_MOMENT),
    "N*m": (1.0, D_MOMENT),
    "kN*m": (1e3, D_MOMENT),
    "lb*ft": (4.4482216152605 * 0.3048, D_MOMENT),
    "lbf*ft": (4.4482216152605 * 0.3048, D_MOMENT),
    "kip*ft": (4448.2216152605 * 0.3048, D_MOMENT),
    "kip*in": (4448.2216152605 * 0.0254, D_MOMENT),
    # Pressure & stress
    "Pa": (1.0, D_PRESSURE),
    "kPa": (1e3, D_PRESSURE),
    "MPa": (1e6, D_PRESSURE),
    "GPa": (1e9, D_PRESSURE),
    "bar": (1e5, D_PRESSURE),
    "psi": (6894.757293168, D_PRESSURE),
    "ksi": (6894757.293168, D_PRESSURE),
    "psf": (47.88025898, D_PRESSURE),
    "ksf": (47880.25898, D_PRESSURE),
    # Density, unit weight, dynamic viscosity
    "kg/m3": (1.0, D_DENSITY),
    "N/m3": (1.0, D_UNIT_WEIGHT),
    "kN/m3": (1e3, D_UNIT_WEIGHT),
    "pcf": (4.4482216152605 / (0.3048**3), D_UNIT_WEIGHT),
    "Pa*s": (1.0, D_VISC_DYN),
    "cP": (1e-3, D_VISC_DYN),
    # Thermal & power (apparent power shares SI base dimensions L^2*M*T^-3)
    "K": (1.0, D_TEMP_DIFF),
    "deltaC": (1.0, D_TEMP_DIFF),
    "deltaF": (5.0 / 9.0, D_TEMP_DIFF),
    "W": (1.0, D_POWER),
    "kW": (1e3, D_POWER),
    "MW": (1e6, D_POWER),
    "VA": (1.0, D_POWER),
    "kVA": (1e3, D_POWER),
    "MVA": (1e6, D_POWER),
    "hp": (745.699872, D_POWER),
    "ton_ref": (3516.85284, D_POWER),
    "Btu/hr": (0.29307107, D_POWER),
    # Electrical
    "A": (1.0, D_CURR),
    "mA": (1e-3, D_CURR),
    "kA": (1e3, D_CURR),
    "V": (1.0, D_VOLT),
    "kV": (1e3, D_VOLT),
    "ohm": (1.0, D_OHM),
    "mohm": (1e-3, D_OHM),
    "ohm/m": (1.0, D_OHM_PER_LEN),
    "ohm/km": (1e-3, D_OHM_PER_LEN),
    "ohm/kft": (1.0 / 304.8, D_OHM_PER_LEN),
}

COMMON_SLIP_FACTORS: tuple[tuple[float, str], ...] = (
    (2.54, "cm <-> in (2.54x coordinate/unit slip)"),
    (1.0 / 2.54, "in <-> cm (1/2.54x coordinate/unit slip)"),
    (25.4, "mm <-> in (25.4x scale slip)"),
    (1.0 / 25.4, "in <-> mm (1/25.4x scale slip)"),
    (12.0, "in <-> ft (12x US-Customary slip)"),
    (1.0 / 12.0, "ft <-> in (1/12x US-Customary slip)"),
    (144.0, "in^2 <-> ft^2 (144x area slip)"),
    (1.0 / 144.0, "ft^2 <-> in^2 (1/144x area slip)"),
    (1728.0, "in^3 <-> ft^3 (1728x section/volume slip)"),
    (0.3048, "ft <-> m (0.3048x length slip)"),
    (1.0 / 0.3048, "m <-> ft (3.28084x length slip)"),
    (1000.0, "kilo/milli prefix (1000x slip)"),
    (1e-3, "milli/kilo prefix (0.001x slip)"),
    (1e6, "mega/micro prefix (1e6x slip)"),
    (1e-6, "micro/mega prefix (1e-6x slip)"),
    (math.sqrt(3.0), "3-phase sqrt(3) vs single-phase factor slip"),
    (1.0 / math.sqrt(3.0), "single-phase vs 3-phase 1/sqrt(3) factor slip"),
    (2.0 / math.sqrt(3.0), "1-phase 2*L vs 3-phase sqrt(3)*L voltage-drop slip"),
    (4.4482216152605, "lbf <-> N force slip"),
)


def parse_unit(unit_str: str) -> tuple[float, DimensionVector]:
    """Resolve a unit token to `(to_SI_multiplier, DimensionVector)`."""
    u = str(unit_str).strip()
    if u in UNIT_CATALOG:
        return UNIT_CATALOG[u]
    raise ValueError(f"Unsupported unit {unit_str!r}. Supported units: {sorted(UNIT_CATALOG)}")


def convert_to_si(value: float, unit_str: str) -> tuple[float, DimensionVector]:
    """Convert finite numeric `value` in `unit_str` into canonical SI units."""
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite numeric value: {value!r}")
    scale, dim = parse_unit(unit_str)
    return val * scale, dim


def detect_scale_slip(computed_si: float, claimed_si: float, rel_tol: float = 0.015) -> str | None:
    """Identify classic engineering unit/coordinate scale slips from `claimed_si / computed_si`."""
    if not (math.isfinite(computed_si) and math.isfinite(claimed_si)):
        return None
    if abs(computed_si) <= 1e-15 or abs(claimed_si) <= 1e-15:
        return None
    ratio = claimed_si / computed_si
    if ratio <= 0.0:
        return None
    for factor, label in COMMON_SLIP_FACTORS:
        if abs(ratio - factor) / factor <= rel_tol:
            return f"Detected likely {label} (claimed/expected ratio = {ratio:.5g} ~ {factor:.5g})"
    return None


# ==================== 1. SYMBOLIC BUCKINGHAM-PI EXPRESSION VERIFIER ====================

_SAFE_FUNCS: dict[str, tuple[Any, str]] = {
    "sqrt": (math.sqrt, "sqrt"),
    "sin": (math.sin, "trig"),
    "cos": (math.cos, "trig"),
    "tan": (math.tan, "trig"),
    "atan": (math.atan, "trig"),
    "log": (math.log, "trans"),
    "log10": (math.log10, "trans"),
    "exp": (math.exp, "trans"),
    "abs": (abs, "abs"),
    "min": (min, "minmax"),
    "max": (max, "minmax"),
}


def _eval_dimensional_ast(
    node: ast.AST,
    env: Mapping[str, tuple[float, DimensionVector]],
) -> tuple[float, DimensionVector]:
    if isinstance(node, ast.Expression):
        return _eval_dimensional_ast(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        val = float(node.value)
        if not math.isfinite(val):
            raise ValueError("Non-finite constant in expression")
        return val, D_ONE
    if isinstance(node, ast.Name):
        if node.id == "pi":
            return math.pi, D_ONE
        if node.id == "e":
            return math.e, D_ONE
        if node.id in env:
            return env[node.id]
        raise KeyError(f"Unknown variable '{node.id}' in symbolic expression")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val, dim = _eval_dimensional_ast(node.operand, env)
        return (val if isinstance(node.op, ast.UAdd) else -val), dim
    if isinstance(node, ast.BinOp):
        lv, ld = _eval_dimensional_ast(node.left, env)
        rv, rd = _eval_dimensional_ast(node.right, env)
        if isinstance(node.op, ast.Add):
            if not ld.matches(rd):
                raise ValueError(f"Buckingham-Pi violation in '+': {ld.symbol()} + {rd.symbol()}")
            return lv + rv, ld
        if isinstance(node.op, ast.Sub):
            if not ld.matches(rd):
                raise ValueError(f"Buckingham-Pi violation in '-': {ld.symbol()} - {rd.symbol()}")
            return lv - rv, ld
        if isinstance(node.op, ast.Mult):
            return lv * rv, ld * rd
        if isinstance(node.op, ast.Div):
            if abs(rv) <= 1e-300:
                raise ZeroDivisionError("Division by zero in symbolic expression")
            return lv / rv, ld / rd
        if isinstance(node.op, ast.Pow):
            if not rd.is_dimensionless():
                raise ValueError(f"Exponent must be dimensionless, got {rd.symbol()}")
            out_v = float(lv**rv)
            if not math.isfinite(out_v):
                raise ValueError("Non-finite power result")
            return out_v, ld**rv
    if isinstance(node, ast.Call) and not node.keywords and isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCS:
        fn, kind = _SAFE_FUNCS[node.func.id]
        args_eval = [_eval_dimensional_ast(a, env) for a in node.args]
        if kind == "sqrt":
            if len(args_eval) != 1:
                raise ValueError("sqrt expects 1 argument")
            v, d = args_eval[0]
            return float(fn(v)), d**0.5
        if kind in ("trig", "trans"):
            if len(args_eval) != 1 or not args_eval[0][1].is_dimensionless():
                got = args_eval[0][1].symbol() if args_eval else "empty"
                raise ValueError(f"{node.func.id}() requires a dimensionless argument, got {got}")
            return float(fn(args_eval[0][0])), D_ONE
        if kind == "abs":
            if len(args_eval) != 1:
                raise ValueError("abs expects 1 argument")
            return float(abs(args_eval[0][0])), args_eval[0][1]
        if kind == "minmax":
            if len(args_eval) < 2:
                raise ValueError(f"{node.func.id}() expects at least 2 arguments")
            d0 = args_eval[0][1]
            for _, di in args_eval[1:]:
                if not d0.matches(di):
                    raise ValueError(f"{node.func.id}() arguments have mismatched dimensions: {d0.symbol()} vs {di.symbol()}")
            return float(fn(*(v for v, _ in args_eval))), d0
    raise ValueError(f"Disallowed AST node in symbolic engineering verifier: {type(node).__name__}")


def verify_dimensional_equation(
    *,
    expr: str,
    variables: Mapping[str, Mapping[str, Any]],
    claimed_value: float,
    claimed_unit: str,
    rel_tol: float = 1e-3,
    hard_min: float | None = None,
    hard_max: float | None = None,
) -> dict[str, Any]:
    """Verify Buckingham-Pi dimensional homogeneity, SI value match, scale slips, and safety bounds."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        claimed_f = float(claimed_value)
        if not math.isfinite(claimed_f):
            return {"passed": False, "gate_G": 0, "errors": ["claimed_value must be finite"], "warnings": []}
        target_scale, target_dim = parse_unit(claimed_unit)
        claimed_si = claimed_f * target_scale
    except Exception as exc:
        return {"passed": False, "gate_G": 0, "errors": [str(exc)], "warnings": []}

    env: dict[str, tuple[float, DimensionVector]] = {}
    for k, spec in variables.items():
        try:
            v_si, v_dim = convert_to_si(float(spec["value"]), str(spec.get("unit", "1")))
            env[str(k)] = (v_si, v_dim)
        except Exception as exc:
            errors.append(f"Variable '{k}': {exc}")

    if errors:
        return {"passed": False, "gate_G": 0, "errors": errors, "warnings": warnings}

    try:
        tree = ast.parse(expr, mode="eval")
        computed_si, computed_dim = _eval_dimensional_ast(tree, env)
        if not math.isfinite(computed_si):
            return {"passed": False, "gate_G": 0, "errors": ["Expression evaluated to non-finite float"], "warnings": warnings}
    except Exception as exc:
        return {"passed": False, "gate_G": 0, "errors": [f"Dimensional/symbolic error: {exc}"], "warnings": warnings}

    if not computed_dim.matches(target_dim):
        errors.append(
            f"Target unit '{claimed_unit}' has dimension [{target_dim.symbol()}], "
            f"but expression '{expr}' evaluates to [{computed_dim.symbol()}]"
        )
        return {"passed": False, "gate_G": 0, "errors": errors, "warnings": warnings}

    expected_in_claimed_unit = computed_si / target_scale
    denom = max(abs(expected_in_claimed_unit), 1e-12)
    rel_err = abs(claimed_f - expected_in_claimed_unit) / denom
    if rel_err > rel_tol:
        slip = detect_scale_slip(computed_si, claimed_si)
        msg = (
            f"Numerical discrepancy: claimed {claimed_f:.6g} {claimed_unit} vs "
            f"SI-verified {expected_in_claimed_unit:.6g} {claimed_unit} (rel_err={rel_err:.4%})"
        )
        if slip:
            msg += f" -> {slip}"
        errors.append(msg)

    if hard_min is not None:
        hmin = float(hard_min)
        if claimed_f < hmin:
            errors.append(f"Hard lower-bound breach: {claimed_f:.6g} < {hmin:.6g} {claimed_unit}")
        elif hmin > 0 and (hmin / max(claimed_f, 1e-12)) >= 0.95:
            warnings.append(f"Razor-edge lower safety margin (DCR >= 0.95): {claimed_f:.6g} vs min {hmin:.6g}")

    if hard_max is not None:
        hmax = float(hard_max)
        if claimed_f > hmax:
            errors.append(f"Hard upper-bound breach: {claimed_f:.6g} > {hmax:.6g} {claimed_unit}")
        elif hmax > 0 and (claimed_f / hmax) >= 0.95:
            warnings.append(f"Razor-edge upper safety margin (DCR >= 0.95): {claimed_f:.6g} vs max {hmax:.6g}")

    return {
        "passed": len(errors) == 0,
        "gate_G": 1 if len(errors) == 0 else 0,
        "expected_value": round(expected_in_claimed_unit, 8),
        "claimed_value": claimed_f,
        "unit": claimed_unit,
        "dimension": computed_dim.symbol(),
        "rel_error": round(rel_err, 8),
        "errors": errors,
        "warnings": warnings,
    }


# ==================== 2. CLOSED-FORM 4-DISCIPLINE CODE & 3D SPATIAL VERIFIERS ====================


def verify_aisc360_beam_lrfd(
    *,
    span_m: float,
    w_dead_kn_m: float,
    w_live_kn_m: float,
    fy_mpa: float,
    zx_mm3: float,
    ix_mm4: float,
    area_web_mm2: float,
    e_mpa: float = 200_000.0,
    deflection_limit_ratio: float = 360.0,
) -> dict[str, Any]:
    """AISC 360-16 LRFD flexural, web shear, and live-load serviceability deflection verifier."""
    if any(
        not math.isfinite(float(x)) or float(x) <= 0.0
        for x in (span_m, fy_mpa, zx_mm3, ix_mm4, area_web_mm2, e_mpa, deflection_limit_ratio)
    ) or any(not math.isfinite(float(w)) or float(w) < 0.0 for w in (w_dead_kn_m, w_live_kn_m)):
        return {"passed": False, "gate_G": 0, "errors": ["Invalid or non-positive structural beam parameters"]}

    w_u = max(1.4 * float(w_dead_kn_m), 1.2 * float(w_dead_kn_m) + 1.6 * float(w_live_kn_m))
    m_u_knm = w_u * (float(span_m) ** 2) / 8.0
    v_u_kn = w_u * float(span_m) / 2.0

    phi_b_mn_knm = 0.90 * float(fy_mpa) * float(zx_mm3) * 1e-6  # N*mm -> kN*m
    phi_v_vn_kn = 1.00 * 0.60 * float(fy_mpa) * float(area_web_mm2) * 1e-3  # N -> kN

    l_mm = float(span_m) * 1000.0
    delta_live_mm = (5.0 * float(w_live_kn_m) * (l_mm**4)) / (384.0 * float(e_mpa) * float(ix_mm4))
    delta_allow_mm = l_mm / float(deflection_limit_ratio)

    dcr_flex = m_u_knm / max(phi_b_mn_knm, 1e-12)
    dcr_shear = v_u_kn / max(phi_v_vn_kn, 1e-12)
    dcr_defl = delta_live_mm / max(delta_allow_mm, 1e-12)
    max_dcr = max(dcr_flex, dcr_shear, dcr_defl)
    passed = max_dcr <= 1.0 + 1e-9
    warnings = ["Razor-edge structural utilization (max_dcr >= 0.95)"] if passed and max_dcr >= 0.95 else []
    return {
        "passed": passed,
        "gate_G": 1 if passed else 0,
        "w_u_kn_m": round(w_u, 4),
        "m_u_knm": round(m_u_knm, 4),
        "phi_b_mn_knm": round(phi_b_mn_knm, 4),
        "phi_v_vn_kn": round(phi_v_vn_kn, 4),
        "delta_live_mm": round(delta_live_mm, 4),
        "delta_allow_mm": round(delta_allow_mm, 4),
        "dcr_flexure": round(dcr_flex, 5),
        "dcr_shear": round(dcr_shear, 5),
        "dcr_deflection": round(dcr_defl, 5),
        "max_dcr": round(max_dcr, 5),
        "warnings": warnings,
    }


def verify_nec_feeder_and_neher_mcgrath(
    *,
    load_kva: float,
    voltage_ll_v: float,
    power_factor: float,
    length_m: float,
    r_ohm_per_km: float,
    x_ohm_per_km: float,
    base_ampacity_a: float,
    t_conductor_max_c: float,
    t_ambient_c: float,
    t_ref_ambient_c: float = 30.0,
    mutual_heating_rise_c: float = 0.0,
    continuous_factor: float = 1.25,
    max_vd_pct: float = 3.0,
    lug_temp_cap_a: float | None = None,
    phases: int = 3,
) -> dict[str, Any]:
    """NEC 2023 feeder ampacity (Neher-McGrath ambient + duct-bank mutual heating + 75C lug cap) & VD verifier."""
    pf = float(power_factor)
    if (
        phases not in (1, 3)
        or float(voltage_ll_v) <= 0.0
        or float(base_ampacity_a) <= 0.0
        or float(max_vd_pct) <= 0.0
        or not (0.0 < pf <= 1.0)
        or float(load_kva) < 0.0
        or float(length_m) < 0.0
    ):
        return {"passed": False, "gate_G": 0, "errors": ["Invalid NEC feeder parameters"]}

    phase_mult = math.sqrt(3.0) if phases == 3 else 1.0
    vd_mult = math.sqrt(3.0) if phases == 3 else 2.0
    i_load = (float(load_kva) * 1000.0) / (phase_mult * float(voltage_ll_v))
    i_design = i_load * float(continuous_factor)
    eff_ambient = float(t_ambient_c) + float(mutual_heating_rise_c)
    if eff_ambient >= float(t_conductor_max_c):
        derate = 0.0
    else:
        derate = math.sqrt(
            (float(t_conductor_max_c) - eff_ambient) / max(float(t_conductor_max_c) - float(t_ref_ambient_c), 1e-6)
        )
    derated_ampacity = float(base_ampacity_a) * derate
    if lug_temp_cap_a is not None:
        derated_ampacity = min(derated_ampacity, float(lug_temp_cap_a))

    sin_phi = math.sqrt(max(0.0, 1.0 - pf**2))
    z_eff_per_m = (float(r_ohm_per_km) * pf + float(x_ohm_per_km) * sin_phi) / 1000.0
    vd_volts = vd_mult * i_load * float(length_m) * z_eff_per_m
    vd_pct = 100.0 * vd_volts / float(voltage_ll_v)

    amp_ok = derated_ampacity >= i_design - 1e-9
    vd_ok = vd_pct <= float(max_vd_pct) + 1e-9
    passed = amp_ok and vd_ok
    dcr_amp = i_design / max(derated_ampacity, 1e-9)
    dcr_vd = vd_pct / max(float(max_vd_pct), 1e-9)
    warnings = ["Razor-edge feeder utilization (DCR >= 0.95)"] if passed and max(dcr_amp, dcr_vd) >= 0.95 else []
    return {
        "passed": passed,
        "gate_G": 1 if passed else 0,
        "i_load_a": round(i_load, 3),
        "i_required_a": round(i_design, 3),
        "derated_ampacity_a": round(derated_ampacity, 3),
        "vd_pct": round(vd_pct, 4),
        "dcr_ampacity": round(dcr_amp, 5),
        "dcr_vd": round(dcr_vd, 5),
        "warnings": warnings,
    }


def verify_hydraulic_loop_darcy_weisbach(
    *,
    flow_m3_s: float,
    diameter_m: float,
    length_m: float,
    roughness_m: float,
    minor_loss_k: float = 0.0,
    rho_kg_m3: float = 998.0,
    mu_pa_s: float = 1.002e-3,
    v_min_m_s: float = 0.5,
    v_max_m_s: float = 3.0,
    max_dp_kpa: float | None = None,
) -> dict[str, Any]:
    """ASHRAE 90.1 / Swamee-Jain Darcy-Weisbach hydraulic pressure-drop & velocity gate."""
    if (
        float(diameter_m) <= 0.0
        or float(flow_m3_s) < 0.0
        or float(length_m) < 0.0
        or float(roughness_m) < 0.0
        or float(rho_kg_m3) <= 0.0
        or float(mu_pa_s) <= 0.0
    ):
        return {"passed": False, "gate_G": 0, "errors": ["Invalid hydraulic pipe parameters"]}

    area = 0.25 * math.pi * (float(diameter_m) ** 2)
    velocity = float(flow_m3_s) / max(area, 1e-12)
    re = (float(rho_kg_m3) * velocity * float(diameter_m)) / max(float(mu_pa_s), 1e-12)
    if re < 1e-9:
        f = 0.0
    elif re < 2300.0:
        f = 64.0 / re
    else:
        term = (float(roughness_m) / (3.7 * float(diameter_m))) + (5.74 / (re**0.9))
        f = 0.25 / (math.log10(term) ** 2)
    dp_pa = (f * (float(length_m) / float(diameter_m)) + float(minor_loss_k)) * 0.5 * float(rho_kg_m3) * (velocity**2)
    dp_kpa = dp_pa / 1000.0

    vel_ok = (float(v_min_m_s) - 1e-9) <= velocity <= (float(v_max_m_s) + 1e-9)
    dp_ok = True if max_dp_kpa is None else (dp_kpa <= float(max_dp_kpa) + 1e-9)
    passed = vel_ok and dp_ok
    return {
        "passed": passed,
        "gate_G": 1 if passed else 0,
        "velocity_m_s": round(velocity, 4),
        "reynolds": round(re, 1),
        "friction_factor": round(f, 6),
        "dp_kpa": round(dp_kpa, 4),
        "vel_ok": vel_ok,
        "dp_ok": dp_ok,
    }


def verify_mep_3d_routing_and_entry_gates(
    *,
    segments: Sequence[Mapping[str, Any]],
    obstacles: Sequence[Mapping[str, Any]] = (),
    entry_portals: Sequence[Mapping[str, Any]] = (),
    min_clearance_mm: float = 25.0,
    entry_gate_tol_mm: float = 2500.0,
) -> dict[str, Any]:
    """3D AABB Clash + Non-Adjacent Same-Service Self-Clash + 2.54x/1000x Portal Frame-Slip Auditor."""
    clashes: list[str] = []
    portal_slips: list[str] = []

    def seg_aabb(seg: Mapping[str, Any], pad: float = 0.0) -> tuple[float, float, float, float, float, float]:
        x1, y1, z1 = map(float, seg["p1"])
        x2, y2, z2 = map(float, seg["p2"])
        hw = 0.5 * float(seg.get("width_mm", 100.0)) + pad
        hh = 0.5 * float(seg.get("height_mm", 100.0)) + pad
        return (
            min(x1, x2) - hw,
            max(x1, x2) + hw,
            min(y1, y2) - hw,
            max(y1, y2) + hw,
            min(z1, z2) - hh,
            max(z1, z2) + hh,
        )

    def boxes_overlap(
        a: tuple[float, float, float, float, float, float],
        b: tuple[float, float, float, float, float, float],
    ) -> bool:
        return (a[0] < b[1]) and (a[1] > b[0]) and (a[2] < b[3]) and (a[3] > b[2]) and (a[4] < b[5]) and (a[5] > b[4])

    def endpoints_touch(s1: Mapping[str, Any], s2: Mapping[str, Any], tol: float = 1e-3) -> bool:
        pts1 = (tuple(map(float, s1["p1"])), tuple(map(float, s1["p2"])))
        pts2 = (tuple(map(float, s2["p1"])), tuple(map(float, s2["p2"])))
        return any(math.dist(a, b) <= tol for a in pts1 for b in pts2)

    for idx, seg in enumerate(segments):
        sb = seg_aabb(seg, pad=float(min_clearance_mm))
        for o_idx, obs in enumerate(obstacles):
            ob = tuple(map(float, obs["aabb_mm"]))
            if len(ob) == 6 and boxes_overlap(sb, ob):  # type: ignore[arg-type]
                clashes.append(f"Segment {idx} ({seg.get('service', 'mep')}) clashes with obstacle {obs.get('id', o_idx)}")

    for i in range(len(segments)):
        for j in range(i + 1, len(segments)):
            si, sj = segments[i], segments[j]
            if si.get("service") == sj.get("service") and endpoints_touch(si, sj):
                continue
            pad = 0.5 * float(min_clearance_mm)
            if boxes_overlap(seg_aabb(si, pad=pad), seg_aabb(sj, pad=pad)):
                clashes.append(f"Segment {i} ({si.get('service')}) clashes with Segment {j} ({sj.get('service')})")

    for ep in entry_portals:
        srv = ep["service"]
        target_pt = tuple(map(float, ep["target_mm"]))
        srv_pts = [
            tuple(map(float, pt))
            for s in segments
            if s.get("service") == srv
            for pt in (s["p1"], s["p2"])
        ]
        if not srv_pts:
            portal_slips.append(f"Service '{srv}' has zero routed segments reaching portal {target_pt}")
            continue
        best_pt = min(srv_pts, key=lambda p: math.dist(p, target_pt))
        d_mm = math.dist(best_pt, target_pt)
        if d_mm > float(entry_gate_tol_mm):
            scaled_254 = (best_pt[0] * 2.54, best_pt[1] * 2.54, best_pt[2])
            scaled_1000 = (best_pt[0] * 1000.0, best_pt[1] * 1000.0, best_pt[2] * 1000.0)
            hint = ""
            if math.dist(scaled_254, target_pt) <= float(entry_gate_tol_mm):
                hint = " [DETECTED 2.54x INCH-CM COORDINATE SLIP! Multiply XY drawing coordinates by 2.54]"
            elif math.dist(scaled_1000, target_pt) <= float(entry_gate_tol_mm):
                hint = " [DETECTED 1000x METRE-MM SCALE SLIP! Convert m coordinates to mm]"
            portal_slips.append(
                f"Service '{srv}' closest endpoint {best_pt} is {d_mm:.1f} mm from portal {target_pt} (> {float(entry_gate_tol_mm):.0f} mm){hint}"
            )

    passed = len(clashes) == 0 and len(portal_slips) == 0
    return {
        "passed": passed,
        "gate_G": 1 if passed else 0,
        "clashes": clashes,
        "portal_slips": portal_slips,
    }


# ==================== 3. MULTI-PASS SELF-CONSISTENCY & PARETO SELECTOR ====================


def compute_ple_paper_score(
    *,
    soft_fraction_p: float,
    hard_gate_G: int,
    candidate_cost: float,
    certified_lower_bound_cost: float,
    naive_baseline_cost: float | None = None,
) -> float:
    """Exact PLE scoring formula: `s = 0.4 * p + 0.6 * G * O'`."""
    p = min(1.0, max(0.0, float(soft_fraction_p)))
    g = 1 if int(hard_gate_G) == 1 else 0
    if g == 0 or float(candidate_cost) <= 0.0:
        return round(0.4 * p, 6)
    o_raw = min(1.0, max(0.0, float(certified_lower_bound_cost) / float(candidate_cost)))
    if naive_baseline_cost is not None and float(naive_baseline_cost) > float(certified_lower_bound_cost):
        o_naive = float(certified_lower_bound_cost) / float(naive_baseline_cost)
        o_prime = min(1.0, max(0.0, (o_raw - o_naive) / max(1.0 - o_naive, 1e-12)))
    else:
        o_prime = o_raw
    return round(0.4 * p + 0.6 * g * o_prime, 6)


def select_pareto_consensus_candidate(
    candidates: Sequence[Mapping[str, Any]],
    *,
    consensus_rel_tol: float = 0.02,
) -> dict[str, Any]:
    """Filter strictly to `gate_G == 1` feasible designs, rank by physical consensus, and pick lowest cost (`max O'`)."""
    if not candidates:
        raise ValueError("No candidate passes provided to select_pareto_consensus_candidate")

    feasible = [dict(c, pass_index=i) for i, c in enumerate(candidates) if int(c.get("gate_G", 0)) == 1]
    pool = feasible if feasible else [dict(c, pass_index=i) for i, c in enumerate(candidates)]

    scored: list[tuple[tuple[int, int, float, float], dict[str, Any]]] = []
    for cand in pool:
        metrics = cand.get("metrics") or {}
        agree_votes = 0
        for other in pool:
            if other["pass_index"] == cand["pass_index"]:
                continue
            o_metrics = other.get("metrics") or {}
            shared = [k for k in metrics if k in o_metrics]
            if not shared:
                continue
            all_close = all(
                abs(float(metrics[k]) - float(o_metrics[k])) <= float(consensus_rel_tol) * max(abs(float(metrics[k])), 1e-9)
                for k in shared
            )
            if all_close:
                agree_votes += 1
        g = int(cand.get("gate_G", 0))
        p = float(cand.get("soft_p", 1.0 if g == 1 else 0.5))
        cost = float(cand.get("cost", float("inf")))
        rank_key = (g, agree_votes, round(p, 4), -cost)
        scored.append((rank_key, dict(cand, consensus_votes=agree_votes)))

    scored.sort(key=lambda item: item[0], reverse=True)
    winner = scored[0][1]
    return {
        "selected_pass_index": winner["pass_index"],
        "selected_id": winner.get("id", f"pass_{winner['pass_index']}"),
        "gate_G": int(winner.get("gate_G", 0)),
        "consensus_votes": winner["consensus_votes"],
        "total_passes": len(candidates),
        "feasible_passes": len(feasible),
        "cost": float(winner.get("cost", 0.0)),
        "soft_p": float(winner.get("soft_p", 1.0)),
        "winner": winner,
    }


# ==================== 4. DETERMINISTIC OOXML / IFC / ARCHIVE DELIVERABLE AUDITOR ====================

EXCEL_ERROR_TOKENS: tuple[str, ...] = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
_PLACEHOLDER_RE = re.compile(r"\b(?:TBD|TODO|FIXME|XXX)\b|<INSERT[^>]*>", re.IGNORECASE)
_REG_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_SUPERSEDED_RE = re.compile(r"\b(?:supersed(?:ed|es|ing)|obsolete|replaced\s+by|void(?:ed)?)\b", re.IGNORECASE)


def _reject_nonfinite_json(tok: str) -> None:
    raise ValueError(f"non-finite JSON constant {tok!r}")


def _is_stub_python_ast(tree: ast.Module) -> bool:
    stmts = list(tree.body)
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
        stmts = stmts[1:]
    return not stmts or all(
        isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis)
        for s in stmts
    )


def _col_ref_to_idx(ref: str) -> int | None:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    if not letters:
        return None
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _extract_xlsx_shared_strings(xz: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in xz.namelist():
        return []
    try:
        root = ET.fromstring(xz.read("xl/sharedStrings.xml"))
    except ET.ParseError:
        return []
    out: list[str] = []
    for si in root:
        if si.tag.rsplit("}", 1)[-1] == "si":
            out.append("".join((t.text or "") for t in si.iter() if t.tag.rsplit("}", 1)[-1] == "t"))
    return out


def _extract_xlsx_sheet_rows(root: ET.Element, shared_strings: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] != "row":
            continue
        row_vals: list[str] = []
        for c in elem:
            if c.tag.rsplit("}", 1)[-1] != "c":
                continue
            c_type = c.attrib.get("t", "")
            val_txt = ""
            for child in c:
                ctag = child.tag.rsplit("}", 1)[-1]
                if ctag == "v" and child.text is not None:
                    if c_type == "s":
                        try:
                            s_idx = int(child.text)
                            val_txt = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else child.text
                        except ValueError:
                            val_txt = child.text
                    else:
                        val_txt = child.text
                elif ctag == "is":
                    val_txt = "".join((t.text or "") for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "t")
            col_idx = _col_ref_to_idx(c.attrib.get("r", ""))
            if col_idx is not None:
                while len(row_vals) <= col_idx:
                    row_vals.append("")
                row_vals[col_idx] = val_txt
            else:
                row_vals.append(val_txt)
        rows.append(row_vals)
    return rows


def _audit_register_rows(label: str, rows: list[list[str]]) -> list[str]:
    defects: list[str] = []
    non_empty = [[str(c or "").strip() for c in r] for r in rows if any(str(c or "").strip() for c in r)]
    if len(non_empty) < 2:
        return [f"{label}: constraint register has fewer than 2 rows"]
    header = [c.lower().strip() for c in non_empty[0]]
    doc_idx = next((i for i, h in enumerate(header) if "doc" in h or "source" in h), None)
    clause_idx = next((i for i, h in enumerate(header) if "clause" in h or "sec" in h), None)
    val_idx = next((i for i, h in enumerate(header) if h in ("value", "limit", "threshold")), None)
    type_idx = next((i for i, h in enumerate(header) if h in ("type", "hardness", "severity", "category", "kind")), None)
    sweep_rows, superseded_rows, empty_hard_rows, total_hard = [], [], [], 0
    for r_idx, row in enumerate(non_empty[1:], start=2):
        if len(_REG_NUM_RE.findall(" | ".join(row))) > 8:
            sweep_rows.append(r_idx)
        doc_txt = row[doc_idx] if doc_idx is not None and doc_idx < len(row) else ""
        cl_txt = row[clause_idx] if clause_idx is not None and clause_idx < len(row) else ""
        if _SUPERSEDED_RE.search(f"{doc_txt} {cl_txt}"):
            superseded_rows.append(r_idx)
        t_txt = row[type_idx].lower() if type_idx is not None and type_idx < len(row) else "hard"
        if "hard" in t_txt:
            total_hard += 1
            if val_idx is not None and not (row[val_idx] if val_idx < len(row) else ""):
                empty_hard_rows.append(r_idx)
    if len(non_empty) - 1 > 150:
        defects.append(f"{label}: register has {len(non_empty) - 1} data rows (>150 cap)")
    if sweep_rows:
        defects.append(f"{label}: row(s) {sweep_rows[:5]} contain >8 numbers (split into atomic rows)")
    if superseded_rows:
        defects.append(f"{label}: row(s) {superseded_rows[:5]} cite superseded/obsolete documents")
    if (len(empty_hard_rows) >= 5 and len(empty_hard_rows) / max(1, total_hard) > 0.40) or (
        total_hard >= 2 and len(empty_hard_rows) == total_hard
    ):
        defects.append(f"{label}: {len(empty_hard_rows)}/{total_hard} hard rows have empty value cells")
    return defects


def audit_deliverable_bytes(label: str, data: bytes, depth: int = 0) -> list[str]:
    """Pure-stdlib byte-level audit for PLE engineering deliverables and nested `.zip` archives."""
    defects: list[str] = []
    if len(data) == 0:
        return [f"{label}: empty file"]
    inner_name = label.rsplit("!", 1)[-1]
    dot = inner_name.rfind(".")
    ext = inner_name[dot:].lower() if dot >= 0 else ""

    if ext == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                bad = zf.testzip()
                entries = [i for i in zf.infolist() if not i.is_dir()]
                if bad is not None:
                    return [f"{label}: bad zip member {bad}"]
                if not entries:
                    return [f"{label}: archive has zero files"]
                if depth < 2:
                    total_read = 0
                    for info in entries[:128]:
                        if info.file_size > (16 << 20) or total_read + max(0, info.file_size) > (64 << 20):
                            continue
                        raw_inner = zf.read(info.filename)
                        total_read += len(raw_inner)
                        defects.extend(audit_deliverable_bytes(f"{label}!{info.filename}", raw_inner, depth + 1))
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt ZIP archive ({type(exc).__name__})")
    elif ext in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as xz:
                bad = xz.testzip()
                if bad is not None:
                    return [f"{label}: bad zip member {bad}"]
                names = set(xz.namelist())
                if "xl/workbook.xml" not in names:
                    return [f"{label}: missing xl/workbook.xml"]
                shared_strings = _extract_xlsx_shared_strings(xz)
                is_reg_book = "register" in inner_name.lower()
                reg_sheets: set[str] = set()
                rel_map: dict[str, str] = {}
                if "xl/_rels/workbook.xml.rels" in names:
                    with contextlib.suppress(ET.ParseError, KeyError):
                        rels_root = ET.fromstring(xz.read("xl/_rels/workbook.xml.rels"))
                        for rel in rels_root.iter():
                            if rel.tag.rsplit("}", 1)[-1] == "Relationship":
                                rid, tgt = rel.attrib.get("Id"), rel.attrib.get("Target") or ""
                                if rid and tgt:
                                    norm = tgt.lstrip("/")
                                    rel_map[rid] = posixpath.normpath(norm if norm.startswith("xl/") else f"xl/{norm}")
                with contextlib.suppress(ET.ParseError, KeyError):
                    wb_root = ET.fromstring(xz.read("xl/workbook.xml"))
                    sheets = [e for e in wb_root.iter() if e.tag.rsplit("}", 1)[-1] == "sheet"]
                    for idx, sh in enumerate(sheets, start=1):
                        sh_name = (sh.attrib.get("name") or "").lower()
                        if "register" in sh_name or (is_reg_book and idx == 1):
                            rid = next((v for k, v in sh.attrib.items() if k == "id" or k.endswith("}id")), "")
                            reg_sheets.add(rel_map.get(rid) or f"xl/worksheets/sheet{idx}.xml")
                for nm in sorted(names):
                    if not (nm.startswith("xl/worksheets/") and nm.endswith(".xml")):
                        continue
                    try:
                        root = ET.fromstring(xz.read(nm))
                    except ET.ParseError as exc:
                        defects.append(f"{label} ({nm}): malformed worksheet XML ({exc})")
                        continue
                    for elem in root.iter():
                        if elem.tag.rsplit("}", 1)[-1] != "c":
                            continue
                        ref = elem.attrib.get("r") or "?"
                        c_type = elem.attrib.get("t", "")
                        if c_type == "e":
                            err_val = next(
                                ((ch.text or "").strip() for ch in elem if ch.tag.rsplit("}", 1)[-1] == "v"),
                                "t='e'",
                            )
                            defects.append(f"{label} ({nm} {ref}): Excel formula error ({err_val})")
                            break
                        has_formula, has_cached_val, cell_txt = False, False, ""
                        for child in elem:
                            ctag = child.tag.rsplit("}", 1)[-1]
                            if ctag == "f" and ((child.text or "").strip() or child.attrib.get("t") == "shared"):
                                has_formula = True
                            elif ctag == "v" and child.text is not None:
                                raw_v = child.text.strip()
                                if raw_v:
                                    has_cached_val = True
                                if c_type == "s":
                                    with contextlib.suppress(ValueError):
                                        si = int(raw_v)
                                        if 0 <= si < len(shared_strings):
                                            cell_txt = shared_strings[si].strip()
                                else:
                                    cell_txt = raw_v
                            elif ctag == "is":
                                cell_txt = "".join((t.text or "") for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "t").strip()
                                if cell_txt:
                                    has_cached_val = True
                        if cell_txt in EXCEL_ERROR_TOKENS or cell_txt in ("None", "NaN", "nan"):
                            defects.append(f"{label} ({nm} {ref}): Excel cell contains error/null token {cell_txt!r}")
                            break
                        if has_formula and not has_cached_val:
                            defects.append(
                                f"{label} ({nm} {ref}): uncached Excel formula (openpyxl data_only=True reads None; write evaluated values)"
                            )
                            break
                    if nm in reg_sheets:
                        defects.extend(_audit_register_rows(f"{label} ({nm})", _extract_xlsx_sheet_rows(root, shared_strings)))
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt OOXML workbook ({type(exc).__name__})")
    elif ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as dz:
                bad = dz.testzip()
                if bad is not None:
                    return [f"{label}: bad zip member {bad}"]
                if "word/document.xml" not in set(dz.namelist()):
                    defects.append(f"{label}: missing word/document.xml")
                else:
                    doc_root = ET.fromstring(dz.read("word/document.xml"))
                    doc_text = "".join((t.text or "") for t in doc_root.iter() if t.tag.rsplit("}", 1)[-1] == "t").strip()
                    if len(doc_text) < 10:
                        defects.append(f"{label}: Word deliverable body is empty (<10 chars)")
                    elif _PLACEHOLDER_RE.search(doc_text[:200_000]):
                        defects.append(f"{label}: contains placeholder token")
        except (zipfile.BadZipFile, ET.ParseError, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt DOCX document ({type(exc).__name__})")
    elif ext == ".pptx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as pz:
                if (bad := pz.testzip()) is not None:
                    defects.append(f"{label}: bad zip member {bad}")
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt PPTX ({type(exc).__name__})")
    elif ext == ".pdf":
        if not data[:5].startswith(b"%PDF-"):
            defects.append(f"{label}: invalid PDF header")
    elif ext == ".ifc":
        txt = data.decode("utf-8", errors="replace")
        s_pos = txt.find("ISO-10303-21")
        e_pos = txt.find("END-ISO-10303-21")
        if s_pos < 0:
            defects.append(f"{label}: missing ISO-10303-21 IFC header")
        elif e_pos < s_pos:
            defects.append(f"{label}: incomplete IFC (missing END-ISO-10303-21 footer)")
        if "IFCPROJECT(" not in txt.upper():
            defects.append(f"{label}: IFC deliverable missing IFCPROJECT root entity")
        if _PLACEHOLDER_RE.search(txt[:200_000]):
            defects.append(f"{label}: contains placeholder token")
    elif ext == ".py":
        try:
            src = data.decode("utf-8")
            tree = ast.parse(src, filename=label)
            if _is_stub_python_ast(tree):
                defects.append(f"{label}: Python deliverable is an empty or pass/Ellipsis stub")
        except (UnicodeDecodeError, SyntaxError) as exc:
            defects.append(f"{label}: {type(exc).__name__}: {exc}")
    elif ext == ".json":
        try:
            txt = data.decode("utf-8")
            json.loads(txt, parse_constant=_reject_nonfinite_json)
            if _PLACEHOLDER_RE.search(txt[:200_000]):
                defects.append(f"{label}: contains placeholder token")
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            defects.append(f"{label}: {type(exc).__name__}: {exc}")
    elif ext == ".csv":
        try:
            txt = data.decode("utf-8")
            rows = list(csv.reader(io.StringIO(txt)))
            if not any(any(cell.strip() for cell in r) for r in rows):
                defects.append(f"{label}: CSV contains no non-empty rows")
            else:
                for r in rows:
                    tok = next((c.strip() for c in r if c.strip() in EXCEL_ERROR_TOKENS or c.strip() in ("NaN", "Infinity", "-Infinity")), None)
                    if tok is not None:
                        defects.append(f"{label}: CSV contains error/non-finite token {tok!r}")
                        break
                if "register" in inner_name.lower():
                    defects.extend(_audit_register_rows(label, rows))
            if _PLACEHOLDER_RE.search(txt[:200_000]):
                defects.append(f"{label}: contains placeholder token")
        except (UnicodeDecodeError, csv.Error) as exc:
            defects.append(f"{label}: invalid CSV ({exc})")
    elif ext == ".dxf":
        txt = data.decode("utf-8", errors="replace")
        if "SECTION" not in txt or "EOF" not in txt:
            defects.append(f"{label}: incomplete DXF (missing SECTION/EOF)")
    elif ext in (".txt", ".md", ".yaml", ".yml"):
        txt = data.decode("utf-8", errors="replace")
        if _PLACEHOLDER_RE.search(txt[:200_000]):
            defects.append(f"{label}: contains placeholder token")
    return defects


def dispatch_verify_physics(mode: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Dispatch `verify_physics` tool calls cleanly across all supported neuro-symbolic modes."""
    m = str(mode or "dimensional_eq").strip()
    pld = dict(payload)
    if m == "dimensional_eq":
        return verify_dimensional_equation(**pld)
    if m == "aisc360_beam":
        return verify_aisc360_beam_lrfd(**pld)
    if m == "nec_feeder":
        return verify_nec_feeder_and_neher_mcgrath(**pld)
    if m == "hydraulic_loop":
        return verify_hydraulic_loop_darcy_weisbach(**pld)
    if m == "mep_3d_clash":
        return verify_mep_3d_routing_and_entry_gates(**pld)
    if m == "pareto_consensus":
        return select_pareto_consensus_candidate(
            pld.get("candidates", []),
            consensus_rel_tol=float(pld.get("consensus_rel_tol", 0.02)),
        )
    raise ValueError(
        f"Unknown verify_physics mode {m!r}; expected one of: "
        "dimensional_eq, aisc360_beam, nec_feeder, hydraulic_loop, mep_3d_clash, pareto_consensus, audit_deliverable"
    )
