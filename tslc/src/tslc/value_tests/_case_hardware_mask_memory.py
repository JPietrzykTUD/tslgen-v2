"""Mask load and store cases for hardware types.

Packed memory holds one bit per lane, lowest lane first. Unpacked memory holds one word per
lane: a load takes any nonzero word as active, and a store writes all bits of the word."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from tslc.catalog.model import Catalog, Extension, Primitive
from tslc.catalog.param_types import resolve_param_type_scalar_tag
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS, normalize_scalar_tag
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests._case_conversion import axis_name_suffix, fixed_hardware_specs
from tslc.value_tests._case_hardware_common import (
    MAX_LANES,
    hardware_differential,
    hardware_invocation,
    is_aligned,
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
    ValueTestTarget,
)
from tslc.value_tests.param_layouts import param_layout_rule

# Enough for every integral mask type, whose unused bits must be zero.
_PACKED_MASK_BYTES = 8


@dataclass(frozen=True, slots=True)
class _MaskMemory:
    """One mask and the words that hold it, for one specialization."""

    spec: LoweredSpecialization
    extension: Extension
    lanes: int
    active: tuple[bool, ...]
    case_name: str
    target: ValueTestTarget
    packed: bool
    offset: int
    word_bits: int

    def tokens(self, active_words: list[int]) -> tuple[str, ...]:
        """The buffer content, given the unpacked word of each lane while it is active."""

        words = (
            list(mask_bits(self.active).to_bytes(_PACKED_MASK_BYTES, "little"))
            if self.packed
            else [
                word if used else 0
                for word, used in zip(active_words, self.active, strict=True)
            ]
        )
        return tuple(str(word) for word in [0] * self.offset + words)


def hardware_mask_load_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """Load two opposite masks per hardware type and attribute value."""

    if harness.from_array is None or harness.to_integral is None:
        return []
    emitted: list[ValueTestCasePlan] = []
    for memory in _mask_memories(specs, catalog, backend_id, primitive):
        # The words set one bit at a time, so a test of only some bits shows.
        buffer = memory.tokens([1 << lane % memory.word_bits for lane in range(memory.lanes)])
        emitted.append(
            _case(
                "mask_pointer_load",
                name,
                memory,
                specs,
                harness,
                backend_id,
                inputs=ValueTestInputs(vectors=(buffer,)),
                expected=(str(mask_bits(memory.active)),),
                buffer_length=len(buffer),
            )
        )
    return emitted


def hardware_mask_store_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """Store two opposite masks per hardware type and attribute value."""

    if harness.from_array is None or harness.to_array is None or harness.to_mask is None:
        return []
    emitted: list[ValueTestCasePlan] = []
    for memory in _mask_memories(specs, catalog, backend_id, primitive):
        stored = memory.tokens([(1 << memory.word_bits) - 1] * memory.lanes)
        # The memory behind the mask must stay unchanged.
        stored += ("0",) * (len(stored) - memory.offset)
        emitted.append(
            _case(
                "mask_store",
                name,
                memory,
                specs,
                harness,
                backend_id,
                inputs=ValueTestInputs(masks=(str(mask_bits(memory.active)),)),
                expected=stored,
                buffer_length=len(stored),
            )
        )
    return emitted


def _mask_memories(
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    backend_id: str,
    primitive: Primitive,
) -> Iterator[_MaskMemory]:
    spellings = catalog.type_spellings.get(backend_id, {})
    for spec, extension in fixed_hardware_specs(specs, catalog):
        lanes = whole_lanes(extension.vector_bits, spec.type_tag)
        attrs = dict(spec.axis)
        rule = param_layout_rule(primitive, "ptr", attrs)
        if lanes is None or lanes > MAX_LANES or rule is None:
            continue
        packed = attrs.get("packed") == "true"
        word_tag = (
            "ui8"
            if packed
            else resolve_param_type_scalar_tag(rule.type_expr, spec.type_tag).type_tag
        )
        word_spelling = spellings.get(normalize_scalar_tag(word_tag)) if word_tag else None
        if word_tag is None or word_spelling is None:
            continue
        # One element behind an aligned address, which is not aligned for a wider integral mask.
        unaligned_offset = (
            SCALAR_TYPE_INFOS[spec.type_tag].bit_width // 8 if packed else 1
        )
        for label, active in opposite_lane_masks(lanes):
            yield _MaskMemory(
                spec=spec,
                extension=extension,
                lanes=lanes,
                active=active,
                case_name=f"{spec.type_tag}{axis_name_suffix(spec.axis)}{label}",
                target=ValueTestTarget(type_tag=word_tag, base_spelling=word_spelling),
                packed=packed,
                offset=0 if is_aligned(spec) else unaligned_offset,
                word_bits=SCALAR_TYPE_INFOS[word_tag].bit_width,
            )


def _case(
    kind: str,
    name: str,
    memory: _MaskMemory,
    specs: tuple[LoweredSpecialization, ...],
    harness: HarnessPrimitiveNames,
    backend_id: str,
    *,
    inputs: ValueTestInputs,
    expected: tuple[str, ...],
    buffer_length: int,
) -> ValueTestCasePlan:
    spec = memory.spec
    return ValueTestCasePlan(
        kind=kind,
        function_name=(
            f"test_diff_{spec.extension_name}_{sanitize(name)}_{memory.case_name}"
        ),
        case_name=f"{name}:{spec.extension_name}:{memory.case_name}",
        call_name=name,
        type_tag=spec.type_tag,
        base_spelling=spec.base_type_spelling,
        lanes=memory.lanes,
        inputs=inputs,
        expectation=ValueTestExpectation(values=expected),
        invocation=hardware_invocation(spec, specs),
        target=memory.target,
        memory=ValueTestMemory(
            buffer_offset=memory.offset,
            buffer_length=buffer_length,
            storage="packed" if memory.packed else "unpacked",
        ),
        differential=hardware_differential(
            memory.extension, harness, backend_id, masked="m" in spec.param_kinds
        ),
    )


__all__ = ("hardware_mask_load_cases", "hardware_mask_store_cases")
