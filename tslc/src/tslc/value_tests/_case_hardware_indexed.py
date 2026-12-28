"""Indexed memory cases for hardware types, with a different address in every lane.

Authored cases are as long as the shortest vector. Repeating them in a longer one would give
several lanes the same address and hide an implementation that mixes those lanes up.
"""

from __future__ import annotations

from dataclasses import dataclass

from tslc.catalog.memory import (
    MemoryAccess,
    MemoryAddressing,
    MemoryIndexedLaneExtent,
    PrimitiveMemoryContract,
)
from tslc.catalog.model import Catalog, Primitive
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS, normalize_scalar_tag
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests._case_conversion import fixed_hardware_specs
from tslc.value_tests._case_memory import index_style
from tslc.value_tests.case_helpers import public_call_requires_unsafe, sanitize
from tslc.value_tests.lane_math import whole_lanes
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestCasePlan,
    ValueTestDifferential,
    ValueTestExpectation,
    ValueTestIndex,
    ValueTestInputs,
    ValueTestInvocation,
    ValueTestMemory,
    ValueTestTarget,
)

# Authored mask bits and the smallest index type both stop here.
_MAX_LANES = 64


@dataclass(frozen=True, slots=True)
class _Access:
    """Which element each index lane addresses, in units of the element size."""

    scale: int
    indices: tuple[int, ...]
    elements: tuple[int, ...]
    memory_length: int
    label: str = ""


@dataclass(frozen=True, slots=True)
class _Operands:
    vectors: tuple[tuple[str, ...], ...]
    expected: tuple[str, ...]


def hardware_indexed_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """One case per hardware type, index type, and byte scale.

    The expected lanes follow from the operands, so they do not depend on ``generic``."""

    contract = primitive.memory
    masked = "m" in specs[0].param_kinds
    if (
        contract is None
        or contract.addressing is not MemoryAddressing.INDEXED
        or harness.from_array is None
        or harness.to_array is None
        or (masked and harness.to_mask is None)
    ):
        return []
    spellings = catalog.type_spellings.get(backend_id, {})
    emitted: list[ValueTestCasePlan] = []
    for spec, extension in fixed_hardware_specs(specs, catalog):
        lanes = whole_lanes(extension.vector_bits, spec.type_tag)
        if lanes is None or lanes > _MAX_LANES:
            continue
        element_bytes = SCALAR_TYPE_INFOS[spec.type_tag].bit_width // 8
        for index_tag in _authored_index_types(primitive, spec):
            index_spelling = spellings.get(normalize_scalar_tag(index_tag))
            index_lanes = _index_lanes(contract, extension.vector_bits, lanes, index_tag)
            if index_spelling is None or index_lanes is None:
                continue
            active = tuple(not masked or lane % 3 != 1 for lane in range(index_lanes))
            for access in _accesses(contract, element_bytes, index_lanes):
                operands = _operands(
                    contract, access, active, lanes, spec.type_tag, masked=masked
                )
                loads = contract.access is MemoryAccess.READ
                case_name = (
                    f"{spec.type_tag}_index_{index_tag}_scale_{access.scale}{access.label}"
                )
                emitted.append(
                    ValueTestCasePlan(
                        kind="indexed_load" if loads else "indexed_store",
                        function_name=(
                            f"test_diff_{spec.extension_name}_{sanitize(name)}"
                            f"_{case_name}"
                        ),
                        case_name=f"{name}:{spec.extension_name}:{case_name}",
                        call_name=name,
                        type_tag=spec.type_tag,
                        base_spelling=spec.base_type_spelling,
                        lanes=lanes,
                        inputs=ValueTestInputs(
                            vectors=operands.vectors,
                            masks=(_mask_bits(active),) if masked else (),
                        ),
                        expectation=ValueTestExpectation(values=operands.expected),
                        invocation=ValueTestInvocation(
                            result_kind=spec.result_kind,
                            param_kinds=spec.param_kinds,
                            immediate=str(access.scale),
                            caller_unsafe=public_call_requires_unsafe(specs),
                        ),
                        target=ValueTestTarget(lanes=lanes) if loads else None,
                        index=ValueTestIndex(
                            type_tag=index_tag,
                            base_spelling=index_spelling,
                            lanes=index_lanes,
                            style=index_style(specs),
                        ),
                        memory=(
                            None
                            if loads
                            else ValueTestMemory(buffer_length=access.memory_length)
                        ),
                        differential=ValueTestDifferential(
                            hardware_extension=spec.extension_name,
                            from_array_name=harness.from_array,
                            to_array_name=harness.to_array,
                            to_mask_name=harness.to_mask,
                            mask_from_bits_template=(
                                extension.test_mask_from_bits.get(backend_id)
                                if masked
                                else None
                            ),
                        ),
                    )
                )
    return emitted


def _authored_index_types(
    primitive: Primitive, spec: LoweredSpecialization
) -> tuple[str, ...]:
    """The index types that authored cases use with this specialization."""

    bound = {
        param.base_type_binding
        for param in spec.type_params
        if param.base_type_binding is not None
    }
    authored = dict.fromkeys(
        case.index_type or case.type_tag
        for case in primitive.tests
        if case.type_tag == spec.type_tag and case.scale is not None
    )
    return tuple(tag for tag in authored if not bound or tag in bound)


def _index_lanes(
    contract: PrimitiveMemoryContract, vector_bits: int, lanes: int, index_tag: str
) -> int | None:
    if contract.indexed_lane_extent is MemoryIndexedLaneExtent.INDEX_VECTOR:
        return whole_lanes(vector_bits, index_tag)
    return lanes


def _accesses(
    contract: PrimitiveMemoryContract, element_bytes: int, lanes: int
) -> tuple[_Access, ...]:
    # x86 has one instruction form per scale 1, 2, 4, and 8, for lanes of at least 32 bits.
    # The last scale has no such form.
    scales = (1, 2, 4, 8, 3 * element_bytes) if element_bytes >= 4 else (element_bytes,)
    permuted = tuple((5 * lane + 3) % lanes for lane in range(lanes))
    accesses = [_access(scale, permuted, element_bytes) for scale in scales]
    if contract.access is MemoryAccess.WRITE:
        # The highest of several lanes with the same address must win.
        repeated = tuple(lane // 2 for lane in range(lanes))
        accesses.append(_access(element_bytes, repeated, element_bytes, label="_repeated"))
    return tuple(accesses)


def _access(
    scale: int, slots: tuple[int, ...], element_bytes: int, *, label: str = ""
) -> _Access:
    """Keep every address aligned: a slot spans whole elements and a whole index step."""

    index_step = max(1, element_bytes // scale)
    element_step = index_step * scale // element_bytes
    return _Access(
        scale=scale,
        indices=tuple(slot * index_step for slot in slots),
        elements=tuple(slot * element_step for slot in slots),
        memory_length=len(slots) * element_step,
        label=label,
    )


def _operands(
    contract: PrimitiveMemoryContract,
    access: _Access,
    active: tuple[bool, ...],
    lanes: int,
    type_tag: str,
    *,
    masked: bool,
) -> _Operands:
    def tokens(values: list[int]) -> tuple[str, ...]:
        suffix = ".0" if SCALAR_TYPE_INFOS[type_tag].floating else ""
        return tuple(f"{value}{suffix}" for value in values)

    indices = tuple(str(index) for index in access.indices)
    if contract.access is MemoryAccess.WRITE:
        values = [lane + 1 for lane in range(lanes)]
        stored = [0] * access.memory_length
        for element, value, used in zip(access.elements, values, active, strict=True):
            if used:
                stored[element] = value
        return _Operands((tokens(values), indices), tokens(stored))
    memory = [element + 1 for element in range(access.memory_length)]
    # Only a masked load has a source. Other loads clear the lanes that have no index.
    source = [lane + _MAX_LANES for lane in range(lanes)] if masked else [0] * lanes
    loaded = [
        memory[element] if used else source[lane]
        for lane, (element, used) in enumerate(zip(access.elements, active, strict=True))
    ]
    return _Operands(
        (tokens(memory), indices, *((tokens(source),) if masked else ())),
        tokens(loaded + source[len(loaded) :]),
    )


def _mask_bits(active: tuple[bool, ...]) -> str:
    return str(sum(1 << lane for lane, used in enumerate(active) if used))


__all__ = ("hardware_indexed_cases",)
