"""Language-neutral primitive preconditions and their closed descriptors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from tslc.catalog.arithmetic import (
    ArithmeticNumericDomain,
    ArithmeticOperandBinding,
    ArithmeticOperandRole,
    ArithmeticOperation,
    matches_numeric_domain,
)
from tslc.catalog.conversion import LaneCountRelation
from tslc.catalog.scalar_types import scalar_type_info
from tslc.catalog.memory import (
    MemoryAccess,
    MemoryAddressing,
)
from tslc.catalog.semantics import (
    COMPARE_EQUAL_REQUIREMENT,
    COMPARE_LESS_REQUIREMENT,
    MASK_ALL_FALSE_REQUIREMENT,
    MASK_AND_REQUIREMENT,
    MASK_POPULATION_COUNT_REQUIREMENT,
    MASK_SET_LANE_REQUIREMENT,
    RUNTIME_LANE_EXTRACT_REQUIREMENT,
    VECTOR_SPLAT_REQUIREMENT,
    VECTOR_TO_ARRAY_REQUIREMENT,
    VECTOR_ZERO_REQUIREMENT,
    OperandBinding,
    OperandRole,
    PrimitiveOperation,
    PrimitiveProviderRequirement,
)
from tslc.diagnostics import SourceSpan


class PreconditionKind(StrEnum):
    """Source spellings for catastrophic public-call preconditions."""

    LANE_INDEX_IN_RANGE = "lane_index_in_range"
    ACTIVE_DIVISOR_NONZERO = "active_divisor_nonzero"
    SHIFT_COUNT_IN_RANGE = "shift_count_in_range"
    CONTIGUOUS_MEMORY_EXTENT = "contiguous_memory_extent"
    SELECTED_MEMORY_ALIGNMENT = "selected_memory_alignment"
    INDEXED_MEMORY_ADDRESS_VALID = "indexed_memory_address_valid"
    COMPACTED_MEMORY_EXTENT = "compacted_memory_extent"
    EQUAL_LANE_COUNT = "equal_lane_count"


class PreconditionHazard(StrEnum):
    """Severity class used by backend API policy."""

    CATASTROPHIC = "catastrophic"


class PreconditionErrorKind(StrEnum):
    """Language-neutral checked-API failure categories."""

    INDEX_OUT_OF_BOUNDS = "index_out_of_bounds"
    ZERO_DIVISOR = "zero_divisor"
    INSUFFICIENT_EXTENT = "insufficient_extent"
    INSUFFICIENT_INPUT = "insufficient_input"
    INSUFFICIENT_OUTPUT = "insufficient_output"
    MISALIGNED = "misaligned"
    OVERLAPPING_RANGES = "overlapping_ranges"
    ADDRESS_OVERFLOW = "address_overflow"
    LANE_COUNT_MISMATCH = "lane_count_mismatch"
    SHIFT_COUNT_OUT_OF_RANGE = "shift_count_out_of_range"


@dataclass(frozen=True, slots=True)
class PreconditionDescriptor:
    """Compiler-owned meaning of one closed precondition spelling."""

    kind: PreconditionKind
    description: str
    hazard: PreconditionHazard
    error: PreconditionErrorKind
    unchecked_consequence: str
    additional_errors: tuple[PreconditionErrorKind, ...] = ()
    required_roles: frozenset[OperandRole] = frozenset()
    compatible_operations: frozenset[PrimitiveOperation] = frozenset()
    required_arithmetic_roles: frozenset[ArithmeticOperandRole] = frozenset()
    compatible_arithmetic_operations: frozenset[ArithmeticOperation] = frozenset()
    numeric_domain: ArithmeticNumericDomain | None = None
    checkable_arithmetic_binding_kinds: frozenset[str] = frozenset()
    checkable_operand_binding_kinds: frozenset[str] = frozenset()
    check_primitives: tuple[PrimitiveProviderRequirement, ...] = ()
    # Replaces ``check_primitives`` on vectors whose lane count is only known at run time.
    scalable_check_primitives: tuple[PrimitiveProviderRequirement, ...] = ()
    masked_check_primitives: tuple[PrimitiveProviderRequirement, ...] = ()
    compatible_memory_accesses: frozenset[MemoryAccess] = frozenset()
    compatible_memory_addressings: frozenset[MemoryAddressing] = frozenset()
    compatible_conversion_lane_counts: frozenset[LaneCountRelation] = frozenset()

    @property
    def binds_memory_operand(self) -> bool:
        """Whether compatibility requires a resolved memory operand binding."""

        return bool(
            self.compatible_memory_accesses
            or self.compatible_memory_addressings
        )

    def __post_init__(self) -> None:
        if bool(self.compatible_memory_accesses) != bool(
            self.compatible_memory_addressings
        ):
            raise ValueError(
                "memory preconditions require both access and addressing domains"
            )

    @property
    def errors(self) -> tuple[PreconditionErrorKind, ...]:
        return (self.error, *self.additional_errors)


@dataclass(frozen=True, slots=True)
class PrimitivePrecondition:
    """One declaration-local precondition with resolved operand bindings."""

    kind: PreconditionKind
    operand_bindings: tuple[OperandBinding | ArithmeticOperandBinding, ...]
    source: SourceSpan | None = None

    @property
    def description(self) -> str:
        return PRECONDITION_DESCRIPTORS[self.kind].description

    @property
    def unchecked_consequence(self) -> str:
        return PRECONDITION_DESCRIPTORS[self.kind].unchecked_consequence

    def binding(self, role: OperandRole) -> OperandBinding | None:
        return next(
            (
                binding
                for binding in self.operand_bindings
                if isinstance(binding, OperandBinding) and binding.role is role
            ),
            None,
        )

    def arithmetic_binding(
        self, role: ArithmeticOperandRole
    ) -> ArithmeticOperandBinding | None:
        return next(
            (
                binding
                for binding in self.operand_bindings
                if isinstance(binding, ArithmeticOperandBinding)
                and binding.role is role
            ),
            None,
        )


def precondition_supports_checked_api(
    precondition: PrimitivePrecondition,
) -> bool:
    """Whether the current typed operands can be inspected by a checked facade."""

    if precondition.kind is not PreconditionKind.INDEXED_MEMORY_ADDRESS_VALID:
        return True
    index = precondition.binding(OperandRole.INDEX)
    # A vector index is a value with a known lane extent. A raw index pointer
    # has no extent, so dereferencing it during validation could itself violate
    # the caller contract that the checked facade is meant to protect.
    return index is not None and index.parameter_kind == "vidx"


PRECONDITION_DESCRIPTORS: Mapping[
    PreconditionKind, PreconditionDescriptor
] = MappingProxyType(
    {
        PreconditionKind.LANE_INDEX_IN_RANGE: PreconditionDescriptor(
            kind=PreconditionKind.LANE_INDEX_IN_RANGE,
            description="The runtime lane index is smaller than the logical lane count.",
            required_roles=frozenset({OperandRole.PRIMARY, OperandRole.INDEX}),
            compatible_operations=frozenset(
                {
                    PrimitiveOperation.EXTRACT_LANE,
                    PrimitiveOperation.INSERT_LANE,
                    PrimitiveOperation.MASK_SET_LANE,
                }
            ),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.INDEX_OUT_OF_BOUNDS,
            unchecked_consequence=(
                "Violating this precondition may cause undefined behavior or a "
                "process-terminating memory access."
            ),
        ),
        PreconditionKind.ACTIVE_DIVISOR_NONZERO: PreconditionDescriptor(
            kind=PreconditionKind.ACTIVE_DIVISOR_NONZERO,
            description=(
                "Every participating integer divisor lane is nonzero; inactive "
                "masked lanes and floating-point lanes are excluded."
            ),
            required_arithmetic_roles=frozenset(
                {ArithmeticOperandRole.DIVISOR}
            ),
            compatible_arithmetic_operations=frozenset(
                {ArithmeticOperation.DIVISION, ArithmeticOperation.REMAINDER}
            ),
            numeric_domain=ArithmeticNumericDomain.INTEGER,
            checkable_arithmetic_binding_kinds=frozenset({"v"}),
            check_primitives=(
                VECTOR_ZERO_REQUIREMENT,
                COMPARE_EQUAL_REQUIREMENT,
                MASK_POPULATION_COUNT_REQUIREMENT,
            ),
            masked_check_primitives=(MASK_AND_REQUIREMENT,),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.ZERO_DIVISOR,
            unchecked_consequence=(
                "Violating this precondition may cause undefined behavior, a "
                "hardware trap, or process termination."
            ),
        ),
        PreconditionKind.SHIFT_COUNT_IN_RANGE: PreconditionDescriptor(
            kind=PreconditionKind.SHIFT_COUNT_IN_RANGE,
            description=(
                "Every runtime shift count is nonnegative and smaller than the lane "
                "width in bits."
            ),
            required_roles=frozenset({OperandRole.COUNT}),
            compatible_operations=frozenset(
                {PrimitiveOperation.SHIFT_LEFT, PrimitiveOperation.SHIFT_RIGHT}
            ),
            checkable_operand_binding_kinds=frozenset({"s", "v"}),
            check_primitives=(VECTOR_TO_ARRAY_REQUIREMENT,),
            scalable_check_primitives=(
                VECTOR_SPLAT_REQUIREMENT,
                VECTOR_ZERO_REQUIREMENT,
                COMPARE_LESS_REQUIREMENT,
                MASK_POPULATION_COUNT_REQUIREMENT,
            ),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.SHIFT_COUNT_OUT_OF_RANGE,
            unchecked_consequence=(
                "Violating this precondition may cause undefined behavior, process "
                "termination, or a result that differs between targets."
            ),
        ),
        PreconditionKind.CONTIGUOUS_MEMORY_EXTENT: PreconditionDescriptor(
            kind=PreconditionKind.CONTIGUOUS_MEMORY_EXTENT,
            description=(
                "The contiguous memory operand represents at least the operation's "
                "complete scalar or vector payload extent."
            ),
            compatible_operations=frozenset(
                {
                    PrimitiveOperation.LOAD,
                    PrimitiveOperation.LOAD_SCALAR,
                    PrimitiveOperation.RANDOM_STEP,
                    PrimitiveOperation.STORE,
                }
            ),
            compatible_memory_accesses=frozenset(
                {MemoryAccess.READ, MemoryAccess.WRITE}
            ),
            compatible_memory_addressings=frozenset(
                {MemoryAddressing.CONTIGUOUS}
            ),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.INSUFFICIENT_EXTENT,
            unchecked_consequence=(
                "Violating this precondition may read or write outside the live "
                "memory object, causing undefined behavior or a process-level fault."
            ),
        ),
        PreconditionKind.SELECTED_MEMORY_ALIGNMENT: PreconditionDescriptor(
            kind=PreconditionKind.SELECTED_MEMORY_ALIGNMENT,
            description=(
                "When aligned access is selected and the operation accesses at "
                "least one element, the memory operand satisfies the payload's "
                "required alignment."
            ),
            compatible_operations=frozenset(
                {PrimitiveOperation.LOAD, PrimitiveOperation.STORE}
            ),
            compatible_memory_accesses=frozenset(
                {MemoryAccess.READ, MemoryAccess.WRITE}
            ),
            compatible_memory_addressings=frozenset(
                {
                    MemoryAddressing.CONTIGUOUS,
                    MemoryAddressing.COMPACTED,
                }
            ),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.MISALIGNED,
            unchecked_consequence=(
                "Violating this precondition may cause undefined behavior, a "
                "hardware fault, or a process-level trap."
            ),
        ),
        PreconditionKind.INDEXED_MEMORY_ADDRESS_VALID: PreconditionDescriptor(
            kind=PreconditionKind.INDEXED_MEMORY_ADDRESS_VALID,
            description=(
                "The index source supplies the lane extent required by the indexed memory "
                "contract, and every active accessed index with its compile-time "
                "byte scale forms an aligned element address wholly inside the "
                "represented base range without overflowing address arithmetic."
            ),
            required_roles=frozenset({OperandRole.INDEX, OperandRole.SCALE}),
            compatible_operations=frozenset(
                {PrimitiveOperation.LOAD, PrimitiveOperation.STORE}
            ),
            compatible_memory_accesses=frozenset(
                {MemoryAccess.READ, MemoryAccess.WRITE}
            ),
            compatible_memory_addressings=frozenset({MemoryAddressing.INDEXED}),
            check_primitives=(RUNTIME_LANE_EXTRACT_REQUIREMENT,),
            masked_check_primitives=(
                MASK_ALL_FALSE_REQUIREMENT,
                MASK_SET_LANE_REQUIREMENT,
                MASK_AND_REQUIREMENT,
                MASK_POPULATION_COUNT_REQUIREMENT,
            ),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.INDEX_OUT_OF_BOUNDS,
            additional_errors=(
                PreconditionErrorKind.ADDRESS_OVERFLOW,
                PreconditionErrorKind.MISALIGNED,
            ),
            unchecked_consequence=(
                "Violating this precondition may form or access an invalid pointer, "
                "causing undefined behavior or a process-level fault."
            ),
        ),
        PreconditionKind.COMPACTED_MEMORY_EXTENT: PreconditionDescriptor(
            kind=PreconditionKind.COMPACTED_MEMORY_EXTENT,
            description=(
                "The compacted memory operand represents at least one element for "
                "every active mask lane."
            ),
            required_roles=frozenset({OperandRole.CONTROL_MASK}),
            compatible_operations=frozenset(
                {PrimitiveOperation.LOAD, PrimitiveOperation.STORE}
            ),
            compatible_memory_accesses=frozenset(
                {MemoryAccess.READ, MemoryAccess.WRITE}
            ),
            compatible_memory_addressings=frozenset({MemoryAddressing.COMPACTED}),
            check_primitives=(MASK_POPULATION_COUNT_REQUIREMENT,),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.INSUFFICIENT_EXTENT,
            unchecked_consequence=(
                "Violating this precondition may read or write outside the live "
                "memory object, causing undefined behavior or a process-level fault."
            ),
        ),
        PreconditionKind.EQUAL_LANE_COUNT: PreconditionDescriptor(
            kind=PreconditionKind.EQUAL_LANE_COUNT,
            description=(
                "The source and target SIMD types have equal logical lane counts."
            ),
            required_roles=frozenset({OperandRole.PRIMARY}),
            compatible_operations=frozenset({PrimitiveOperation.CONVERT}),
            compatible_conversion_lane_counts=frozenset(
                {LaneCountRelation.PRESERVE_LANE_COUNT}
            ),
            hazard=PreconditionHazard.CATASTROPHIC,
            error=PreconditionErrorKind.LANE_COUNT_MISMATCH,
            unchecked_consequence=(
                "Violating this precondition may access a result lane outside the "
                "target vector, causing undefined behavior or a process-level fault."
            ),
        ),
    }
)


def precondition_values() -> tuple[str, ...]:
    return tuple(sorted(item.value for item in PreconditionKind))


def precondition_applies_to_type(
    precondition: PrimitivePrecondition,
    type_tag: str,
) -> bool:
    """Resolve a conditional precondition against one concrete lane type."""

    domain = PRECONDITION_DESCRIPTORS[precondition.kind].numeric_domain
    if domain is None:
        return True
    info = scalar_type_info(type_tag)
    return info is not None and matches_numeric_domain(info, domain)


__all__ = (
    "PRECONDITION_DESCRIPTORS",
    "PreconditionDescriptor",
    "PreconditionErrorKind",
    "PreconditionHazard",
    "PreconditionKind",
    "PrimitivePrecondition",
    "precondition_applies_to_type",
    "precondition_supports_checked_api",
    "precondition_values",
)
