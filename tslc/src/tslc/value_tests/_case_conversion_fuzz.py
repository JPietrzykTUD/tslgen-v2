"""Random-input numeric conversions: a hardware conversion against the generic one."""

from __future__ import annotations

from dataclasses import replace

from tslc.catalog.conversion import (
    ConversionKind,
    LaneCountRelation,
    PrimitiveConversionContract,
)
from tslc.catalog.model import Catalog
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests._case_conversion import fuzz_seed
from tslc.value_tests._case_hardware_common import hardware_targets
from tslc.value_tests.case_helpers import (
    public_call_requires_unsafe,
    sanitize,
    valid_generic_lanes,
)
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestCasePlan,
    ValueTestConversionFuzz,
    ValueTestInvocation,
    ValueTestTarget,
)


def conversion_fuzz_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    iterations: int,
) -> list[ValueTestCasePlan]:
    """One loop per hardware extension, source type, and target type.

    A lane-preserving conversion returns whatever vector the caller names, so it runs with a
    generic result and, where the widths match, with a result of the hardware type."""

    contract = specs[0].primitive_semantics.conversion
    if (
        contract is None
        or contract.kind is not ConversionKind.NUMERIC
        or harness.from_array is None
        or harness.to_array is None
    ):
        return []
    keeps_lanes = contract.lane_count is LaneCountRelation.PRESERVE_LANE_COUNT
    emitted: list[ValueTestCasePlan] = []
    for hardware in hardware_targets(specs, catalog, harness, backend_id):
        spec = hardware.spec
        target = _target_type(spec)
        lanes = hardware.lanes(spec.type_tag)
        if target is None or lanes is None:
            continue
        target_tag, target_spelling = target
        register_lanes = hardware.lanes(target_tag)
        if register_lanes is None:
            continue
        target_lanes = lanes if keeps_lanes else register_lanes
        # The generic conversion keeps its lane count, and both of its vectors must be at least
        # 16 bytes long. Extra reference lanes stay zero and are not compared.
        reference_lanes = max(
            valid_generic_lanes(spec.type_tag, lanes), valid_generic_lanes(target_tag, lanes)
        )
        result_types = {
            False: keeps_lanes and valid_generic_lanes(target_tag, lanes) == lanes,
            True: target_lanes == register_lanes,
        }
        for hardware_target, available in result_types.items():
            if not available:
                continue
            function_name = (
                f"fuzz_convert_{hardware.name}_{sanitize(name)}"
                f"_{spec.type_tag}_to_{target_tag}"
                + ("_register" if keeps_lanes and hardware_target else "")
            )
            emitted.append(
                ValueTestCasePlan(
                    kind="conversion_fuzz",
                    function_name=function_name,
                    case_name=f"{name}:fuzz",
                    call_name=name,
                    type_tag=spec.type_tag,
                    base_spelling=spec.base_type_spelling,
                    lanes=lanes,
                    invocation=ValueTestInvocation(
                        result_kind=spec.result_kind,
                        param_kinds=spec.param_kinds,
                        caller_unsafe=public_call_requires_unsafe(specs),
                    ),
                    target=ValueTestTarget(
                        type_tag=target_tag,
                        base_spelling=target_spelling,
                        lanes=target_lanes,
                    ),
                    differential=replace(
                        hardware.differential(harness, backend_id, masked=False),
                        fuzz_seed=fuzz_seed(function_name),
                        fuzz_iterations=iterations,
                        conversion=ValueTestConversionFuzz(
                            hardware_target=hardware_target,
                            reference_lanes=reference_lanes,
                            compared_lanes=min(lanes, target_lanes),
                            in_range_only=_out_of_range_is_unspecified(
                                contract, spec.type_tag, target_tag
                            ),
                        ),
                    ),
                )
            )
    return emitted


def _target_type(spec: LoweredSpecialization) -> tuple[str, str] | None:
    if spec.target is not None:
        return spec.target.base_tag, spec.target.base_spelling
    for param in spec.type_params:
        if (
            param.name == spec.result_vector_param
            and param.base_type_binding is not None
            and param.base_type_binding_spelling is not None
        ):
            return param.base_type_binding, param.base_type_binding_spelling
    return None


def _out_of_range_is_unspecified(
    contract: PrimitiveConversionContract, source_tag: str, target_tag: str
) -> bool:
    """A numeric mode defines every input; without one, only representable values count."""

    return (
        contract.numeric_mode is None
        and SCALAR_TYPE_INFOS[source_tag].floating
        and not SCALAR_TYPE_INFOS[target_tag].floating
    )


__all__ = ("conversion_fuzz_cases",)
