"""Unified engineering calculation framework with typed inputs, SI unit conversion,
intermediate values, assumptions, provenance, and extensible domain registration.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Literal

from pint import UnitRegistry
from pydantic import BaseModel, ConfigDict, Field

ureg = UnitRegistry()


class CalculationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    value: float
    unit: str
    si_value: float
    si_unit: str
    source: str = "design"


class CalculationStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    symbol: str
    value: float
    unit: str
    formula: str


class CalculationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    name: str
    domain: str
    method: str
    formula: str
    inputs: list[CalculationInput] = Field(default_factory=list)
    intermediates: list[CalculationStep] = Field(default_factory=list)
    value: float | None = None
    unit: str
    status: Literal["CALCULATED", "UNSUPPORTED", "MISSING_INPUTS", "INVALID_INPUT"]
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    reference: str
    revision: int
    load_case_id: str = "LC-STATIC-NOMINAL"
    material_ids: list[str] = Field(default_factory=list)


class CalculationDomainReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    family_id: str
    revision: int
    framework_version: str = "calc-framework-1.0"
    results: list[CalculationResult]
    summary: dict[str, Any] = Field(default_factory=dict)


def convert_to_si(value: float, unit: str, target_si_unit: str) -> float:
    """Convert a finite numeric quantity to the requested SI unit using Pint."""
    if not math.isfinite(value):
        raise ValueError(f"Non-finite value {value} for unit {unit}.")
    q = value * ureg(unit)
    return float(q.to(ureg(target_si_unit)).magnitude)


def make_input(name: str, value: float, unit: str, si_unit: str, source: str = "design") -> CalculationInput:
    """Validate and convert an input parameter to SI."""
    si_val = convert_to_si(value, unit, si_unit)
    return CalculationInput(
        name=name,
        value=round(value, 6),
        unit=unit,
        si_value=round(si_val, 8),
        si_unit=si_unit,
        source=source,
    )


CalculationProvider = Callable[[Any], list[CalculationResult]]
_DOMAIN_PROVIDERS: dict[str, CalculationProvider] = {}


def register_calculation_provider(family_id: str, provider: CalculationProvider) -> None:
    """Register a calculation provider for an engineering domain family."""
    _DOMAIN_PROVIDERS[family_id] = provider


def registered_domains() -> list[str]:
    return sorted(_DOMAIN_PROVIDERS.keys())


def run_project_calculations(design: Any) -> CalculationDomainReport:
    """Run all registered calculations for the given design revision."""
    family_id = getattr(design, "family", "unknown")
    provider = _DOMAIN_PROVIDERS.get(family_id)
    results = provider(design) if provider is not None else []
    material_ids = sorted({getattr(design, "material_id", None), *(getattr(component, "material_id", None) for component in getattr(design, "components", []))} - {None})
    case_id = "LC-CRUISE-80-KMH" if family_id == "electric_vehicle" else "LC-STATIC-NOMINAL"
    results = [result.model_copy(update={"material_ids": material_ids, "load_case_id": case_id}) for result in results]
    calculated = sum(1 for r in results if r.status == "CALCULATED")
    missing = sum(1 for r in results if r.status == "MISSING_INPUTS")
    unsupported = sum(1 for r in results if r.status == "UNSUPPORTED")
    invalid = sum(1 for r in results if r.status == "INVALID_INPUT")
    return CalculationDomainReport(
        project_id=getattr(design, "id", "unknown"),
        family_id=family_id,
        revision=getattr(design, "revision", 1),
        results=results,
        summary={
            "total": len(results),
            "calculated": calculated,
            "missing_inputs": missing,
            "unsupported": unsupported,
            "invalid_input": invalid,
        },
    )
