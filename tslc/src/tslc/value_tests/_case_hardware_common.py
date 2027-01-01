"""Shared facts of the cases that run on native types instead of ``generic``."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from tslc.catalog.model import Catalog, Extension
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests.case_helpers import public_call_requires_unsafe
from tslc.value_tests.lane_math import MASK_LITERAL_LANES, whole_lanes
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestDifferential,
    ValueTestInvocation,
    ValueTestRuntimeLength,
)

# Authored mask bits and the smallest integer type both stop here.
MAX_LANES = MASK_LITERAL_LANES

# The register lengths at which a type with a runtime length is compared with ``generic``, whose
# length the compiler must know. Masks of ``generic`` have 64 lanes, so 512 bits is the longest.
RUNTIME_VECTOR_BITS = (128, 256, 512)


@dataclass(frozen=True, slots=True)
class HardwareTarget:
    """One native type at one register length. ``generic`` is the reference at that length."""

    spec: LoweredSpecialization
    extension: Extension
    vector_bits: int
    runtime_length: ValueTestRuntimeLength | None = None

    @property
    def name(self) -> str:
        """Names the type and, if only the machine knows it, the length."""

        if self.runtime_length is None:
            return self.spec.extension_name
        return f"{self.spec.extension_name}_{self.vector_bits}"

    def lanes(self, type_tag: str) -> int | None:
        return whole_lanes(self.vector_bits, type_tag)

    def differential(
        self,
        harness: HarnessPrimitiveNames,
        backend_id: str,
        *,
        masked: bool,
    ) -> ValueTestDifferential:
        """The helpers that move operands and results between memory and native types."""

        assert harness.from_array is not None
        return ValueTestDifferential(
            hardware_extension=self.spec.extension_name,
            from_array_name=harness.from_array,
            to_array_name=harness.to_array,
            to_integral_name=harness.to_integral,
            to_mask_name=harness.to_mask,
            mask_from_bits_template=(
                self.extension.test_mask_from_bits.get(backend_id) if masked else None
            ),
            runtime_length=self.runtime_length,
        )


def hardware_targets(
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
) -> Iterator[HardwareTarget]:
    """The native types that a hardware test can run, each length of them on its own."""

    for spec in specs:
        extension = catalog.extensions.get(spec.extension_name)
        if extension is None or not extension.default_test_target or spec.uses_sized_vector:
            continue
        if extension.vector_bits > 0:
            yield HardwareTarget(spec, extension, extension.vector_bits)
            continue
        runtime_length = _runtime_length(spec, extension, harness, backend_id)
        if runtime_length is not None:
            for vector_bits in RUNTIME_VECTOR_BITS:
                yield HardwareTarget(spec, extension, vector_bits, runtime_length)


def _runtime_length(
    spec: LoweredSpecialization,
    extension: Extension,
    harness: HarnessPrimitiveNames,
    backend_id: str,
) -> ValueTestRuntimeLength | None:
    lanes = extension.test_runtime_lanes.get(backend_id)
    mask_check = extension.test_mask_check.get(backend_id)
    if (
        extension.vector_bits_kind != "scalable"
        or lanes is None
        or mask_check is None
        or backend_id not in extension.test_mask_from_bits
        or harness.load is None
        or harness.store is None
        # These types have no integral mask.
        or "im" in (spec.result_kind, *spec.param_kinds)
    ):
        return None
    return ValueTestRuntimeLength(lanes, mask_check, harness.load, harness.store)


def lane_tokens(values: list[int], type_tag: str) -> tuple[str, ...]:
    suffix = ".0" if SCALAR_TYPE_INFOS[type_tag].floating else ""
    return tuple(f"{value}{suffix}" for value in values)


def mask_bits(active: tuple[bool, ...]) -> int:
    return sum(1 << lane for lane, used in enumerate(active) if used)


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
    "RUNTIME_VECTOR_BITS",
    "HardwareTarget",
    "hardware_invocation",
    "hardware_targets",
    "is_aligned",
    "lane_tokens",
    "mask_bits",
    "opposite_lane_masks",
)
