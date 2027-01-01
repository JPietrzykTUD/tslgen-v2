"""Cases for native types whose result has another length, with a different value in every lane.

No vector of ``generic`` is the reference here, so the expected lanes follow from the operands."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from tslc.catalog.model import Catalog, Primitive, PrimitiveValueMode
from tslc.lower.lowerer import LoweredSpecialization
from tslc.lower.model import TargetVector
from tslc.value_tests._case_conversion import fixed_extension_bits
from tslc.value_tests._case_hardware_common import (
    MAX_LANES,
    hardware_invocation,
    hardware_targets,
    lane_tokens,
    mask_bits,
)
from tslc.value_tests.case_helpers import sanitize
from tslc.value_tests.lane_math import whole_lanes
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestCasePlan,
    ValueTestExpectation,
    ValueTestIndex,
    ValueTestInputs,
    ValueTestRepresentation,
    ValueTestTarget,
)


_RESIZE_CASE_KINDS = {
    ("v", "sImm"): "extension_extract",
    ("vt", "v", "sImm"): "extension_insert",
}


@dataclass(frozen=True, slots=True)
class _Resize:
    """A source and a target type of fixed length."""

    spec: LoweredSpecialization
    target: TargetVector
    lanes: int
    target_lanes: int

    @property
    def name(self) -> str:
        to = (
            self.target.extension_isa
            if self.target.extension_isa != self.spec.extension_name
            else self.target.base_tag
        )
        return f"{self.spec.type_tag}_to_{to}"


@dataclass(frozen=True, slots=True)
class _Operands:
    vectors: tuple[list[int], ...]
    expected: list[int]
    chunk: int | None = None


def hardware_resize_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """Extract, insert, concatenate, shorten, or extend registers of every type."""

    if not harness.round_trip_ready:
        return []
    emitted: list[ValueTestCasePlan] = []
    for resize in _resizes(specs, catalog, harness, backend_id):
        spec = resize.spec
        for operands in _resize_operands(resize, primitive):
            case_name = resize.name + (
                "" if operands.chunk is None else f"_chunk_{operands.chunk}"
            )
            emitted.append(
                ValueTestCasePlan(
                    kind=_RESIZE_CASE_KINDS.get(spec.param_kinds, "extension_result"),
                    function_name=(
                        f"test_diff_{spec.extension_name}_{sanitize(name)}_{case_name}"
                    ),
                    case_name=f"{name}:{spec.extension_name}:{case_name}",
                    call_name=name,
                    type_tag=spec.type_tag,
                    base_spelling=spec.base_type_spelling,
                    lanes=resize.lanes,
                    inputs=ValueTestInputs(
                        vectors=tuple(
                            lane_tokens(values, spec.type_tag) for values in operands.vectors
                        )
                    ),
                    expectation=ValueTestExpectation(
                        values=lane_tokens(operands.expected, spec.type_tag)
                    ),
                    invocation=hardware_invocation(spec, specs),
                    index=(
                        None
                        if operands.chunk is None
                        else ValueTestIndex(value=str(operands.chunk))
                    ),
                    target=ValueTestTarget(
                        type_tag=spec.type_tag,
                        base_spelling=spec.base_type_spelling,
                        lanes=resize.target_lanes,
                    ),
                    representation=ValueTestRepresentation(
                        source_extension=spec.extension_name,
                        target_extension=resize.target.extension_isa,
                        from_array_name=harness.from_array,
                        to_array_name=harness.to_array,
                    ),
                )
            )
    return emitted


def _resize_operands(resize: _Resize, primitive: Primitive) -> Iterator[_Operands]:
    lanes, target_lanes = resize.lanes, resize.target_lanes
    first = [lane + 1 for lane in range(lanes)]
    kinds = resize.spec.param_kinds
    if kinds == ("v", "v"):
        second = [lanes + value for value in first]
        yield _Operands((first, second), first + second)
    elif kinds == ("v",) and target_lanes <= lanes:
        yield _Operands((first,), first[:target_lanes])
    elif kinds == ("v",):
        undefined = primitive.value_mode is PrimitiveValueMode.UNDEFINED
        yield _Operands(
            (first,), first if undefined else first + [0] * (target_lanes - lanes)
        )
    elif kinds == ("v", "sImm"):
        for chunk in range(lanes // target_lanes):
            start = chunk * target_lanes
            yield _Operands((first,), first[start : start + target_lanes], chunk)
    elif kinds == ("vt", "v", "sImm"):
        original = [MAX_LANES // 2 + lane + 1 for lane in range(target_lanes)]
        for chunk in range(target_lanes // lanes):
            start = chunk * lanes
            yield _Operands(
                (original, first),
                original[:start] + first + original[start + lanes :],
                chunk,
            )


def hardware_target_imask_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """Take a shorter mask out of a longer one or put it there, at two positions."""

    del primitive
    emitted: list[ValueTestCasePlan] = []
    for resize in _resizes(specs, catalog, harness, backend_id):
        spec = resize.spec
        inserts = "imt" in spec.param_kinds
        lanes, target_lanes = resize.lanes, resize.target_lanes
        data = mask_bits(tuple(lane % 3 != 1 for lane in range(lanes)))
        original = mask_bits(tuple(lane % 3 == 1 for lane in range(target_lanes)))
        long, short = (target_lanes, lanes) if inserts else (lanes, target_lanes)
        for position in dict.fromkeys((1 % long, max(0, long - short))):
            copied = min(short, long - position)
            low_bits = (1 << copied) - 1
            expected = (
                (original & ~(low_bits << position)) | ((data & low_bits) << position)
                if inserts
                else (data >> position) & low_bits
            )
            case_name = f"{resize.name}_at_{position}"
            emitted.append(
                ValueTestCasePlan(
                    kind="target_imask",
                    function_name=(
                        f"test_diff_{spec.extension_name}_{sanitize(name)}_{case_name}"
                    ),
                    case_name=f"{name}:{spec.extension_name}:{case_name}",
                    call_name=name,
                    type_tag=spec.type_tag,
                    base_spelling=spec.base_type_spelling,
                    lanes=lanes,
                    inputs=ValueTestInputs(
                        masks=(str(original), str(data)) if inserts else (str(data),),
                        scalars=(str(position),),
                    ),
                    expectation=ValueTestExpectation(values=(str(expected),)),
                    invocation=hardware_invocation(spec, specs),
                    target=ValueTestTarget(
                        type_tag=resize.target.base_tag,
                        base_spelling=resize.target.base_spelling,
                        lanes=target_lanes,
                    ),
                    representation=ValueTestRepresentation(
                        source_extension=spec.extension_name,
                        target_extension=resize.target.extension_isa,
                    ),
                )
            )
    return emitted


def _resizes(
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
) -> Iterator[_Resize]:
    for hardware in hardware_targets(specs, catalog, harness, backend_id):
        spec = hardware.spec
        target = spec.target
        if hardware.runtime_length is not None or target is None:
            continue
        target_bits = fixed_extension_bits(catalog, target.extension_isa)
        lanes = hardware.lanes(spec.type_tag)
        target_lanes = (
            None if target_bits is None else whole_lanes(target_bits, target.base_tag)
        )
        if (
            lanes is not None
            and target_lanes is not None
            and max(lanes, target_lanes) <= MAX_LANES
        ):
            yield _Resize(spec, target, lanes, target_lanes)


__all__ = ("hardware_resize_cases", "hardware_target_imask_cases")
