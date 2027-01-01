"""Conversion-oriented value-test shape patterns."""

from __future__ import annotations

from dataclasses import dataclass

from tslc.catalog.model import PrimitiveValueMode
from tslc.lower.lowerer import LoweredSpecialization
from tslc.support_policy import SupportPolicy
from tslc.value_tests._case_conversion import (
    convert_case,
    extension_harness_available,
    extension_repr_case,
    extension_result_case,
    lane_convert_case,
    load_convert_case,
    repr_cast_case,
    target_imask_case,
)
from tslc.value_tests._case_scalable import (
    scalable_lane_convert_cases,
    scalable_repr_cast_cases,
)
from tslc.value_tests._case_hardware_resize import (
    hardware_resize_cases,
    hardware_target_imask_cases,
)
from tslc.value_tests._pattern_base import (
    ValueTestCaseContext,
    ValueTestPrimitiveContext,
    _BasePattern,
    fixed_input_hardware_cases,
    hardware_conversion_fuzz_cases,
)
from tslc.value_tests.model import ValueTestCasePlan


class _LoadConvertPattern(_BasePattern):
    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "v"
            and spec.target is not None
            and tuple(spec.param_kinds) == ("cptr+",)
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        plan = load_convert_case(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.harness,
        )
        return (plan,) if plan is not None else ()

    def fuzz_cases(self, context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
        return hardware_conversion_fuzz_cases(context)


@dataclass(frozen=True, slots=True)
class _ConvertPattern(_BasePattern):
    support: SupportPolicy

    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "v"
            and spec.target is not None
            and spec.target.uses_sized_vector
            and spec.immediate is not None
            and tuple(spec.param_kinds) == ("v", self.support.immediate_kind)
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        plan = convert_case(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
        )
        return (plan,) if plan is not None else ()

    def fuzz_cases(self, context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
        return hardware_conversion_fuzz_cases(context)


class _ReprCastPattern(_BasePattern):
    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "v"
            and spec.target is not None
            and spec.target.base_tag != spec.type_tag
            and spec.immediate is None
            and tuple(spec.param_kinds) == ("v",)
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        scalable = scalable_repr_cast_cases(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.catalog,
            context.harness,
            context.backend,
        )
        if scalable:
            return scalable
        plan = repr_cast_case(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.harness,
        )
        return (plan,) if plan is not None else ()

    def fuzz_cases(self, context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
        return hardware_conversion_fuzz_cases(context)


class _LaneConvertPattern(_BasePattern):
    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "v"
            and spec.result_vector_param is not None
            and spec.param_kinds == ("v",)
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        scalable = scalable_lane_convert_cases(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.catalog,
            context.harness,
            context.backend,
        )
        if scalable:
            return scalable
        plan = lane_convert_case(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.harness,
            context.catalog,
            context.backend.backend_id,
        )
        return (plan,) if plan is not None else ()

    def unplanned_reason(self, context: ValueTestCaseContext) -> str | None:
        del context
        return (
            "lane-preserving conversion tests require one vector input, an equal-length "
            "expected result, a target scalar type, and an admitted target SIMD base binding"
        )

    def fuzz_cases(self, context: ValueTestPrimitiveContext) -> tuple[ValueTestCasePlan, ...]:
        return hardware_conversion_fuzz_cases(context)


class _TargetImaskPattern(_BasePattern):
    """Integral-mask operations whose result and an operand belong to ToVec."""

    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "im"
            and spec.target is not None
            and tuple(spec.param_kinds) in {("imt", "im", "usize"), ("im", "usize")}
            and spec.immediate is None
            and spec.mask_policy is None
            and not spec.axis
            and not spec.generic_params
            and not spec.type_params
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        plan = target_imask_case(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.catalog,
            context.backend,
        )
        return (plan,) if plan is not None else ()

    def hardware_cases(
        self, context: ValueTestPrimitiveContext
    ) -> tuple[ValueTestCasePlan, ...]:
        return fixed_input_hardware_cases(context, hardware_target_imask_cases)

    def unplanned_reason(self, context: ValueTestCaseContext) -> str | None:
        del context
        return (
            "target integral-mask tests require one fixed-width source extension, "
            "exactly one of `to_type`/`to_extension`, mask operands matching the "
            "signature, one runtime position, and one expected integral mask"
        )


class _ExtensionResultPattern(_BasePattern):
    """Same-base fixed-extension results without an immediate operand."""

    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "v"
            and spec.target is not None
            and not spec.target.uses_sized_vector
            and spec.target.base_tag == spec.type_tag
            and spec.immediate is None
            and bool(spec.param_kinds)
            and all(kind == "v" for kind in spec.param_kinds)
            and spec.mask_policy is None
            and not spec.axis
            and not spec.generic_params
            and not spec.type_params
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        primitive = self.source_primitive(
            context.catalog,
            context.specs[0].source_primitive_name,
            context.specs[0],
        )
        plan = extension_result_case(
            context.emitted_name,
            context.index,
            context.case,
            context.specs,
            context.catalog,
            context.harness,
            undefined_upper=(
                primitive is not None
                and primitive.value_mode is PrimitiveValueMode.UNDEFINED
            ),
        )
        return (plan,) if plan is not None else ()

    def hardware_cases(
        self, context: ValueTestPrimitiveContext
    ) -> tuple[ValueTestCasePlan, ...]:
        return fixed_input_hardware_cases(context, hardware_resize_cases)

    def unplanned_reason(self, context: ValueTestCaseContext) -> str | None:
        del context
        return (
            "fixed-extension result tests require matching `extension`/"
            "`to_extension`, source-width vector inputs, round-trip helpers, and "
            "either a full expected result or the defined source-width prefix for "
            "`[value=undef]`"
        )

@dataclass(frozen=True, slots=True)
class _ExtensionReprPattern(_BasePattern):
    support: SupportPolicy

    def matches(self, specs: tuple[LoweredSpecialization, ...]) -> bool:
        return any(
            spec.result_kind == "v"
            and spec.target is not None
            and not spec.target.uses_sized_vector
            and spec.immediate is not None
            and spec.target.base_tag == spec.type_tag
            and self.support.immediate_kind in spec.param_kinds
            for spec in specs
        )

    def plan_case(self, context: ValueTestCaseContext) -> tuple[ValueTestCasePlan, ...]:
        harness = context.harness
        if not harness.round_trip_ready:
            return ()
        specs = context.specs
        case = context.case
        if not extension_harness_available(case, specs):
            return ()
        kind = "extension_insert" if "vt" in specs[0].param_kinds else "extension_extract"
        plan = extension_repr_case(
            kind, context.emitted_name, context.index, case, specs, harness
        )
        return (plan,) if plan is not None else ()

    def hardware_cases(
        self, context: ValueTestPrimitiveContext
    ) -> tuple[ValueTestCasePlan, ...]:
        return fixed_input_hardware_cases(context, hardware_resize_cases)


__all__ = (
    "_LoadConvertPattern",
    "_ConvertPattern",
    "_ReprCastPattern",
    "_LaneConvertPattern",
    "_TargetImaskPattern",
    "_ExtensionResultPattern",
    "_ExtensionReprPattern",
)
