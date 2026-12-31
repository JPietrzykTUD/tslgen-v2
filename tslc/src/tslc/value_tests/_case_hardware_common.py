"""Shared facts of the fixed-input cases that fill each hardware type."""

from __future__ import annotations

from tslc.catalog.model import Extension
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests.case_helpers import public_call_requires_unsafe
from tslc.value_tests.lane_math import MASK_LITERAL_LANES
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestDifferential,
    ValueTestInvocation,
)

# Authored mask bits and the smallest integer type both stop here.
MAX_LANES = MASK_LITERAL_LANES


def lane_tokens(values: list[int], type_tag: str) -> tuple[str, ...]:
    suffix = ".0" if SCALAR_TYPE_INFOS[type_tag].floating else ""
    return tuple(f"{value}{suffix}" for value in values)


def mask_bits(active: tuple[bool, ...]) -> int:
    return sum(1 << lane for lane, used in enumerate(active) if used)


def hardware_differential(
    extension: Extension,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    *,
    masked: bool,
) -> ValueTestDifferential:
    """The helpers that move operands and results between memory and native types."""

    assert harness.from_array is not None
    return ValueTestDifferential(
        hardware_extension=extension.name,
        from_array_name=harness.from_array,
        to_array_name=harness.to_array,
        to_integral_name=harness.to_integral,
        to_mask_name=harness.to_mask,
        mask_from_bits_template=(
            extension.test_mask_from_bits.get(backend_id) if masked else None
        ),
    )


def opposite_lane_masks(lanes: int) -> tuple[tuple[str, tuple[bool, ...]], ...]:
    """Two labelled masks, so every lane is active once and inactive once."""

    active = tuple(lane % 3 != 1 for lane in range(lanes))
    return (("", active), ("_inverted", tuple(not used for used in active)))


def is_aligned(spec: LoweredSpecialization) -> bool:
    return dict(spec.axis).get("aligned") == "true"


def hardware_invocation(
    spec: LoweredSpecialization, specs: tuple[LoweredSpecialization, ...]
) -> ValueTestInvocation:
    return ValueTestInvocation(
        result_kind=spec.result_kind,
        param_kinds=spec.param_kinds,
        axis_args=tuple(value for _name, value in spec.axis),
        caller_unsafe=public_call_requires_unsafe(specs),
    )


__all__ = (
    "MAX_LANES",
    "hardware_differential",
    "hardware_invocation",
    "is_aligned",
    "lane_tokens",
    "mask_bits",
    "opposite_lane_masks",
)
