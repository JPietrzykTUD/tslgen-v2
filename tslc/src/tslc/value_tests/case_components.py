"""Typed components and case-kind requirements for generated value tests."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Literal

from tslc.catalog.arithmetic import ARITHMETIC_INTEGER_IMMEDIATE_ZERO_MARKER
from tslc.catalog.model import (
    IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER,
    TestComparison,
    TestFailureReason,
)
from tslc.catalog.preconditions import (
    PRECONDITION_DESCRIPTORS,
    PreconditionErrorKind,
    PreconditionKind,
)

ExpectedArity = Literal["optional", "non_empty", "one", "lanes", "target_lanes"]
InputArity = Literal["optional", "non_empty", "one"]
ScalableExpectedLayout = Literal["tiled", "indexed_lane", "indexed_partial"]
MemoryStorage = Literal["lane_bits", "lane_words"]
IndexStyle = Literal["register", "pointer"]
ValueTestFailurePhase = Literal["runtime", "compile"]


class ValueTestFact(Enum):
    """Typed facts a case renderer may require from a plan."""

    RESULT_KIND = auto()
    SCALAR_INPUT = auto()
    IMMEDIATE = auto()
    TARGET_LAYOUT = auto()
    TARGET_LANES = auto()
    INDEX_VALUE = auto()
    INDEX_STYLE = auto()
    INDEX_LANES = auto()
    MEMORY_LENGTH = auto()
    MEMORY_STORAGE = auto()
    TEXT_EXPECTED = auto()
    REPRESENTATION = auto()
    REPRESENTATION_LAYOUT = auto()
    SCALABLE_RUNTIME = auto()
    SCALABLE_VALUE_HARNESS = auto()
    SCALABLE_MASK_CHECK = auto()
    SCALABLE_MASK_INPUTS = auto()
    SCALABLE_LOAD = auto()
    DIFFERENTIAL = auto()
    FAILURE = auto()
    CHECKED_PRECONDITION = auto()


class ValueTestInvalidPreconditionValue(Enum):
    """Boundary values synthesized without target-language literal spellings."""

    LANE_COUNT = auto()
    SIZE_MAX = auto()
    ACTIVE_DIVISOR_ZERO = auto()
    SHIFT_COUNT_OUT_OF_RANGE = auto()
    LANE_COUNT_MISMATCH = auto()
    INDEXED_ADDRESS_OUT_OF_RANGE = auto()
    INDEXED_ADDRESS_MISALIGNED = auto()


@dataclass(frozen=True, slots=True)
class ValueTestCaseRequirements:
    """Typed renderer requirements for one value-test case kind."""

    expected: ExpectedArity = "optional"
    vector_inputs: InputArity = "optional"
    mask_inputs: InputArity = "optional"
    scalar_inputs: InputArity = "optional"
    required_facts: frozenset[ValueTestFact] = frozenset()
    vector_inputs_match_lanes: bool = False
    fuzz_case: bool = False
    requires_runtime_failure_observation: bool = False


@dataclass(frozen=True, slots=True)
class ValueTestCaseCapability:
    """Registered value-test case kind and the plan invariants it requires."""

    kind: str
    requirements: ValueTestCaseRequirements

    def __post_init__(self) -> None:
        if not self.kind:
            raise ValueError("value-test case capability requires non-empty kind")


@dataclass(frozen=True, slots=True)
class ValueTestInputs:
    """Authored operands for one generated case."""

    vectors: tuple[tuple[str, ...], ...] = ()
    masks: tuple[str, ...] = ()
    scalar: str | None = None
    scalars: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ValueTestExpectation:
    """Authored expected values or text output."""

    values: tuple[str, ...] = ()
    text: str | None = None
    comparison: TestComparison = TestComparison.VALUE
    # A scalar result may be either zero where zero is expected.
    either_zero: bool = False
    scalable_layout: ScalableExpectedLayout = "tiled"

    def __post_init__(self) -> None:
        if self.scalable_layout not in {"tiled", "indexed_lane", "indexed_partial"}:
            raise ValueError(
                "value-test scalable expected layout must be 'tiled', "
                "'indexed_lane', or 'indexed_partial'"
            )


@dataclass(frozen=True, slots=True)
class ValueTestFailure:
    """Backend-neutral failure expected from one generated case."""

    reason: TestFailureReason
    phase: ValueTestFailurePhase = "runtime"

    def __post_init__(self) -> None:
        if self.phase not in {"runtime", "compile"}:
            raise ValueError(f"unsupported value-test failure phase {self.phase!r}")

    @property
    def marker(self) -> str:
        """Stable backend payload used to distinguish the intended failure."""

        if self.reason is TestFailureReason.INTEGER_ZERO_DIVISOR:
            return (
                ARITHMETIC_INTEGER_IMMEDIATE_ZERO_MARKER
                if self.phase == "compile"
                else "TSL_ARITH_INTEGER_ZERO_DIVISOR"
            )
        if self.reason is TestFailureReason.CONVERSION_CHUNK_INDEX_OUT_OF_RANGE:
            return IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER
        raise AssertionError(f"unhandled value-test failure reason {self.reason!r}")


@dataclass(frozen=True, slots=True)
class ValueTestCheckedPrecondition:
    """One invalid checked call and its expected typed error."""

    kind: PreconditionKind
    error: PreconditionErrorKind
    parameter_index: int
    invalid_value: ValueTestInvalidPreconditionValue
    invalid_lane_index: int | None = None

    def __post_init__(self) -> None:
        if self.parameter_index < 0:
            raise ValueError("checked precondition parameter index must be non-negative")
        if self.error not in PRECONDITION_DESCRIPTORS[self.kind].errors:
            raise ValueError("checked precondition error must match its descriptor")
        if self.invalid_lane_index is not None and self.invalid_lane_index < 0:
            raise ValueError("checked precondition invalid lane must be non-negative")
        if (
            self.kind is PreconditionKind.INDEXED_MEMORY_ADDRESS_VALID
        ) != (self.invalid_lane_index is not None):
            raise ValueError(
                "only indexed-memory checked preconditions carry an invalid lane"
            )


@dataclass(frozen=True, slots=True)
class ValueTestInvocation:
    """Facts needed to spell the primitive invocation."""

    result_kind: str | None = None
    param_kinds: tuple[str, ...] = ()
    axis_args: tuple[str, ...] = ()
    immediate: str | None = None
    generic_defaults: tuple[str, ...] = ()
    inferred_type_args: int = 0
    caller_unsafe: bool = False


@dataclass(frozen=True, slots=True)
class ValueTestTarget:
    """Optional result/storage type and lane layout."""

    type_tag: str | None = None
    base_spelling: str | None = None
    lanes: int | None = None

    def __post_init__(self) -> None:
        if (self.type_tag is None) != (self.base_spelling is None):
            raise ValueError(
                "value-test target type tag and spelling must be provided together"
            )
        if self.lanes is not None and self.lanes <= 0:
            raise ValueError("value-test target requires positive lanes")

    @property
    def has_layout(self) -> bool:
        return self.type_tag is not None and self.base_spelling is not None


@dataclass(frozen=True, slots=True)
class ValueTestIndex:
    """Immediate index and optional index-vector layout and call style."""

    value: str | None = None
    type_tag: str | None = None
    base_spelling: str | None = None
    lanes: int | None = None
    # How indexed-memory calls pass the index operand: loaded into an index
    # register or forwarded as a raw pointer. Decided once at planning.
    style: IndexStyle | None = None

    def __post_init__(self) -> None:
        if (self.type_tag is None) != (self.base_spelling is None):
            raise ValueError(
                "value-test index type tag and spelling must be provided together"
            )
        if self.lanes is not None and self.lanes <= 0:
            raise ValueError("value-test index requires positive lanes")
        if self.style is not None and self.style not in ("register", "pointer"):
            raise ValueError(
                "value-test index style must be 'register' or 'pointer'"
            )


@dataclass(frozen=True, slots=True)
class ValueTestMemory:
    """Buffer layout for memory-oriented cases."""

    buffer_offset: int = 0
    buffer_length: int | None = None
    source_offset: int = 0
    alignment: int | None = None
    # How memory holds a mask: bytes with one bit per lane, or one word per lane.
    # Decided once at planning; the primitive's real result kind stays on the
    # invocation. The case's target names the word type.
    storage: MemoryStorage | None = None

    def __post_init__(self) -> None:
        if self.buffer_offset < 0 or self.source_offset < 0:
            raise ValueError("value-test memory offsets must be non-negative")
        if self.buffer_length is not None and self.buffer_length <= 0:
            raise ValueError("value-test memory buffer length must be positive")
        if self.alignment is not None and self.alignment <= 0:
            raise ValueError("value-test memory alignment must be positive")
        if self.storage is not None and self.storage not in ("lane_bits", "lane_words"):
            raise ValueError(
                "value-test memory storage must be 'lane_bits' or 'lane_words'"
            )


@dataclass(frozen=True, slots=True)
class ValueTestRepresentation:
    """Fixed-width extension representation and round-trip helpers."""

    source_extension: str
    target_extension: str | None = None
    from_array_name: str | None = None
    to_array_name: str | None = None

    def __post_init__(self) -> None:
        if not self.source_extension:
            raise ValueError("value-test representation requires source extension")

    @property
    def round_trip_ready(self) -> bool:
        return (
            self.target_extension is not None
            and self.from_array_name is not None
            and self.to_array_name is not None
        )

    @property
    def has_layout(self) -> bool:
        return self.target_extension is not None


@dataclass(frozen=True, slots=True)
class ValueTestScalable:
    """Backend-neutral scalable-extension facts.

    Carries the extension's raw per-backend test templates, integer mask-bit values,
    and harness primitive names. Backend renderers substitute the template
    placeholders and own all final spelling (SIMD type, literal suffixes, quoting).
    """

    source_extension: str
    runtime_lanes_template: str
    mask_from_bits_template: str | None = None
    mask_check_template: str | None = None
    mask_bits: tuple[int, ...] = ()
    expected_mask_bits: int | None = None
    load_name: str | None = None
    store_name: str | None = None

    def __post_init__(self) -> None:
        if not self.source_extension or not self.runtime_lanes_template:
            raise ValueError(
                "scalable value-test plan requires extension and runtime-lanes template"
            )
        if bool(self.mask_bits) != (self.mask_from_bits_template is not None):
            raise ValueError(
                "scalable value-test mask bits and mask-from-bits template "
                "must be provided together"
            )
        if any(bits < 0 for bits in self.mask_bits):
            raise ValueError("scalable value-test mask bits must be non-negative")
        if (self.expected_mask_bits is None) != (self.mask_check_template is None):
            raise ValueError(
                "scalable value-test expected mask bits and mask-check template "
                "must be provided together"
            )
        if self.expected_mask_bits is not None and self.expected_mask_bits < 0:
            raise ValueError(
                "scalable value-test expected mask bits must be non-negative"
            )

    @property
    def value_harness_ready(self) -> bool:
        return self.load_name is not None and self.store_name is not None


@dataclass(frozen=True, slots=True)
class ValueTestConversionFuzz:
    """Which lanes of a fuzzed conversion the generic reference can check."""

    hardware_target: bool
    reference_lanes: int
    reference_target_lanes: int
    compared_lanes: int
    in_range_only: bool


@dataclass(frozen=True, slots=True)
class ValueTestRuntimeLength:
    """A register whose length only the machine knows. The case runs where the lengths agree.

    Such a register has no array type and no integral mask, so lanes travel through memory and
    a mask is compared lane by lane."""

    lanes_template: str
    mask_check_template: str
    load_name: str
    store_name: str

    def __post_init__(self) -> None:
        if not all(
            (self.lanes_template, self.mask_check_template, self.load_name, self.store_name)
        ):
            raise ValueError("value-test runtime length requires templates and load/store names")


@dataclass(frozen=True, slots=True)
class ValueTestDifferential:
    """Hardware-vs-generic comparison harness, optionally with runtime fuzzing."""

    hardware_extension: str
    from_array_name: str
    to_array_name: str | None = None
    to_integral_name: str | None = None
    to_mask_name: str | None = None
    mask_from_bits_template: str | None = None
    nonzero_argument_index: int | None = None
    lane_bit_count_argument_index: int | None = None
    # A lane position that must exist. Other positions may also lie behind the last lane.
    lane_index_argument_index: int | None = None
    # The contract lets an integral mask result set bits above the lane count.
    lane_bits_only: bool = False
    # Draw whole numbers whose sum is exact in every order of the additions.
    exact_sum_inputs: bool = False
    conversion: ValueTestConversionFuzz | None = None
    runtime_length: ValueTestRuntimeLength | None = None
    fuzz_seed: int | None = None
    fuzz_iterations: int = 0

    def __post_init__(self) -> None:
        if not self.hardware_extension or not self.from_array_name:
            raise ValueError(
                "differential value-test plan requires extension and from-array helper"
            )
        if self.fuzz_iterations < 0:
            raise ValueError(
                "differential value-test fuzz iterations must be non-negative"
            )
        if self.nonzero_argument_index is not None and self.nonzero_argument_index < 0:
            raise ValueError(
                "differential nonzero argument index must be non-negative"
            )
        if (
            self.lane_bit_count_argument_index is not None
            and self.lane_bit_count_argument_index < 0
        ):
            raise ValueError(
                "differential lane bit-count argument index must be non-negative"
            )
        if (
            self.lane_index_argument_index is not None
            and self.lane_index_argument_index < 0
        ):
            raise ValueError(
                "differential lane-index argument index must be non-negative"
            )
