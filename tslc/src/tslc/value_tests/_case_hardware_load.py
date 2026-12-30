"""Contiguous and compacted load cases for hardware types, with a different value in every lane."""

from __future__ import annotations

from tslc.catalog.memory import MemoryAccess, MemoryAddressing
from tslc.catalog.model import Catalog, Primitive
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests._case_conversion import axis_name_suffix, fixed_hardware_specs
from tslc.value_tests._case_hardware_common import (
    MAX_LANES,
    hardware_differential,
    hardware_invocation,
    is_aligned,
    lane_tokens,
    mask_bits,
    opposite_lane_masks,
)
from tslc.value_tests.case_helpers import sanitize
from tslc.value_tests.lane_math import whole_lanes
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestCasePlan,
    ValueTestExpectation,
    ValueTestInputs,
    ValueTestMemory,
)


def hardware_load_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """Vector loads per hardware type and attribute value.

    A masked load runs with two opposite masks, so every lane is active once and inactive once.
    The expected lanes follow from the operands, so they do not depend on ``generic``."""

    contract = primitive.memory
    kinds = specs[0].param_kinds
    masked = "m" in kinds
    if (
        contract is None
        or contract.access is not MemoryAccess.READ
        or contract.addressing is MemoryAddressing.INDEXED
        or harness.from_array is None
        or harness.to_array is None
        or (masked and harness.to_mask is None)
    ):
        return []
    compacted = contract.addressing is MemoryAddressing.COMPACTED
    emitted: list[ValueTestCasePlan] = []
    for spec, extension in fixed_hardware_specs(specs, catalog):
        lanes = whole_lanes(extension.vector_bits, spec.type_tag)
        if lanes is None or lanes > MAX_LANES:
            continue
        memory = [lane + 1 for lane in range(lanes)]
        # Without a source operand, inactive lanes are zero.
        source = [lane + MAX_LANES if "v" in kinds else 0 for lane in range(lanes)]
        vectors = [lane_tokens(memory, spec.type_tag)]
        if "v" in kinds:
            vectors.append(lane_tokens(source, spec.type_tag))
        for label, active in opposite_lane_masks(lanes) if masked else (("", (True,) * lanes),):
            loaded = [
                memory[sum(active[:lane]) if compacted else lane] if used else source[lane]
                for lane, used in enumerate(active)
            ]
            case_name = f"{spec.type_tag}{axis_name_suffix(spec.axis)}{label}"
            emitted.append(
                ValueTestCasePlan(
                    kind="masked_pointer_load" if masked else "load",
                    function_name=(
                        f"test_diff_{spec.extension_name}_{sanitize(name)}_{case_name}"
                    ),
                    case_name=f"{name}:{spec.extension_name}:{case_name}",
                    call_name=name,
                    type_tag=spec.type_tag,
                    base_spelling=spec.base_type_spelling,
                    lanes=lanes,
                    inputs=ValueTestInputs(
                        vectors=tuple(vectors),
                        masks=(str(mask_bits(active)),) if masked else (),
                    ),
                    expectation=ValueTestExpectation(
                        values=lane_tokens(loaded, spec.type_tag)
                    ),
                    invocation=hardware_invocation(spec, specs),
                    memory=ValueTestMemory(buffer_offset=0 if is_aligned(spec) else 1),
                    differential=hardware_differential(
                        extension, harness, backend_id, masked=masked
                    ),
                )
            )
    return emitted


__all__ = ("hardware_load_cases",)
