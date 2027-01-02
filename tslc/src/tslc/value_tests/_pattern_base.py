"""Shared protocols and base classes for value-test patterns."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from tslc.catalog.model import Catalog, Primitive, PrimitiveValueMode, TestCase
from tslc.catalog.signatures import parse_signature
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests._case_differential import (
    constant_cases,
    differential_cases,
    differential_fuzz_cases,
)
from tslc.value_tests._case_conversion_fuzz import conversion_fuzz_cases
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestBackendSupport,
    ValueTestCasePlan,
)


@dataclass(frozen=True, slots=True)
class ValueTestCaseContext:
    backend: ValueTestBackendSupport
    emitted_name: str
    index: int
    case: TestCase
    specs: tuple[LoweredSpecialization, ...]
    catalog: Catalog
    harness: HarnessPrimitiveNames


@dataclass(frozen=True, slots=True)
class ValueTestPrimitiveContext:
    """Facts for cases that need no authored test."""

    backend: ValueTestBackendSupport
    emitted_name: str
    specs: tuple[LoweredSpecialization, ...]
    catalog: Catalog
    harness: HarnessPrimitiveNames
    fuzz_iterations: int
    primitive: Primitive


class CasePlanBuilder(Protocol):
    def __call__(
        self,
        name: str,
        index: int,
        case: TestCase,
        specs: tuple[LoweredSpecialization, ...],
    ) -> ValueTestCasePlan | None:
        ...


class PointerLayoutCasePlanBuilder(Protocol):
    def __call__(
        self,
        name: str,
        index: int,
        case: TestCase,
        specs: tuple[LoweredSpecialization, ...],
        primitive: Primitive,
    ) -> ValueTestCasePlan | None:
        ...


class HardwareCaseBuilder(Protocol):
    def __call__(
        self,
        name: str,
        specs: tuple[LoweredSpecialization, ...],
        catalog: Catalog,
        harness: HarnessPrimitiveNames,
        backend_id: str,
        primitive: Primitive,
    ) -> list[ValueTestCasePlan]:
        ...


class ValueTestPattern(Protocol):
    """A typed test-shape planner."""

    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        ...

    def source_primitive(
        self,
        catalog: Catalog,
        source_name: str,
        spec: LoweredSpecialization,
    ) -> Primitive | None:
        ...

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        ...

    def unplanned_reason(self, context: ValueTestCaseContext) -> str | None:
        """An actionable reason when this pattern matched but planned nothing."""
        ...

    def hardware_cases(
        self, context: ValueTestPrimitiveContext
    ) -> tuple[ValueTestCasePlan, ...]:
        """Synthetic fixed-input cases that fill each hardware type."""
        ...

    def fuzz_cases(self, context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
        """Synthetic random-input cases independent of authored tests."""
        ...


class _BasePattern:
    def source_primitive(
        self,
        catalog: Catalog,
        source_name: str,
        spec: LoweredSpecialization,
    ) -> Primitive | None:
        for primitive in catalog.primitives_named(source_name, unmasked=True):
            shape = parse_signature(primitive.signature)
            if shape is None:
                continue
            if (
                shape.result_kind == spec.result_kind
                and shape.param_kinds == spec.param_kinds
            ):
                return primitive
        return None

    def unplanned_reason(self, context: ValueTestCaseContext) -> str | None:
        del context
        return None

    def hardware_cases(
        self, context: ValueTestPrimitiveContext
    ) -> tuple[ValueTestCasePlan, ...]:
        del context
        return ()

    def fuzz_cases(self, context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
        del context
        return ()


def fixed_input_hardware_cases(
    context: ValueTestPrimitiveContext,
    build_cases: HardwareCaseBuilder,
    specs: tuple[LoweredSpecialization, ...] | None = None,
) -> tuple[ValueTestCasePlan, ...]:
    """Run one planner of synthetic fixed-input cases, if the backend renders them."""

    if not context.backend.supports_differential:
        return ()
    return tuple(
        build_cases(
            context.emitted_name,
            context.specs if specs is None else specs,
            context.catalog,
            context.harness,
            context.backend.backend_id,
            context.primitive,
        )
    )


def hardware_constant_cases(
    context: ValueTestPrimitiveContext,
) -> tuple[ValueTestCasePlan, ...]:
    """Compare a result without operands once on each hardware type, unless it is undefined."""

    if context.primitive.value_mode is PrimitiveValueMode.UNDEFINED:
        return ()
    return fixed_input_hardware_cases(context, constant_cases)


def hardware_differential_cases(
    context: ValueTestCaseContext,
    specs: tuple[LoweredSpecialization, ...] | None = None,
) -> tuple[ValueTestCasePlan, ...]:
    """Run one authored case on each matching hardware extension, not only on ``generic``."""

    if not (context.backend.supports_differential and context.harness.round_trip_ready):
        return ()
    return tuple(
        differential_cases(
            context.emitted_name,
            context.index,
            context.case,
            context.specs if specs is None else specs,
            context.catalog,
            context.harness,
            context.backend.backend_id,
        )
    )


def hardware_fuzz_cases(context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
    """Random-input differential cases; independent of authored tests, so even an untested
    primitive gets a runtime hardware-vs-generic sweep."""

    if not (context.backend.supports_differential and context.harness.round_trip_ready):
        return ()
    return tuple(
        differential_fuzz_cases(
            context.emitted_name,
            context.specs,
            context.catalog,
            context.harness,
            context.backend.backend_id,
            primitive=context.primitive,
            iterations=context.fuzz_iterations,
        )
    )


def hardware_conversion_fuzz_cases(
    context: ValueTestPrimitiveContext,
) -> tuple[ValueTestCasePlan, ...]:
    if not (context.backend.supports_differential and context.harness.round_trip_ready):
        return ()
    return tuple(
        conversion_fuzz_cases(
            context.emitted_name,
            context.specs,
            context.catalog,
            context.harness,
            context.backend.backend_id,
            context.fuzz_iterations,
        )
    )


def unplanned_case_reason(
    pattern: ValueTestPattern | None,
    planned: tuple[ValueTestCasePlan, ...],
    context: ValueTestCaseContext,
) -> str | None:
    if pattern is None or planned:
        return None
    return pattern.unplanned_reason(context)


__all__ = (
    "CasePlanBuilder",
    "HardwareCaseBuilder",
    "PointerLayoutCasePlanBuilder",
    "ValueTestCaseContext",
    "ValueTestPrimitiveContext",
    "ValueTestPattern",
    "_BasePattern",
    "fixed_input_hardware_cases",
    "hardware_conversion_fuzz_cases",
    "hardware_differential_cases",
    "hardware_fuzz_cases",
    "unplanned_case_reason",
)
