"""Typed, immutable domain model promoted from the parse tree.

This is intentionally a *rich vocabulary* (the charter encourages that): every
type here represents a real TSL concept the rest of the compiler reasons about.
What it is not is plumbing — there are no result/handoff wrappers here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Literal, TypeVar

from tslc.catalog.arithmetic import ArithmeticContract
from tslc.catalog.conversion import PrimitiveConversionContract
from tslc.catalog.floating import PrimitiveFloatingRules
from tslc.catalog.memory import PrimitiveMemoryContract
from tslc.catalog.overloads import (
    OverloadRegistry,
    PrimitiveOverload,
    ResolvedPrimitiveOverload,
)
from tslc.catalog.preconditions import PrimitivePrecondition
from tslc.catalog.register_shapes import RegisterMultiplicity
from tslc.catalog.scalar_types import KNOWN_SCALAR_TYPE_TAGS, scalar_bit_width
from tslc.catalog.semantics import (
    PrimitiveProviderRequirement,
    PrimitiveSemanticContract,
)
from tslc.catalog.shift import PrimitiveShiftContract
from tslc.catalog.signature_kinds import DEFAULT_SIGNATURE_KINDS, PointerMutability
from tslc.catalog.signatures import parse_signature
from tslc.catalog.processors import Processor
from tslc.catalog.target_families import (
    ExtensionFamilyCapability,
    TargetFamilyCatalog,
)
from tslc.diagnostics import (
    Diagnostic,
    RelatedLocation,
    SourceSpan,
    diagnostic_at,
)

_K = TypeVar("_K")
_V = TypeVar("_V")
_InnerK = TypeVar("_InnerK")
_InnerV = TypeVar("_InnerV")

# Boolean attributes whose `*` value is a generation axis: a `[aligned=*]` primitive
# expands into concrete `true`/`false` variants, each an independent generation, and the
# emitted API gains a bool axis parameter so both variants coexist as distinct callables.
BOOLEAN_WILDCARD_ATTRIBUTES = frozenset({"aligned"})

# The dimensions a `return_type` can select on a representation-change primitive. Base and
# extension are concrete selector axes. Vector names a caller-supplied `simd_type` generic and
# therefore carries both dimensions without introducing another implementation selector level.
RESULT_DIM_BASE = "base"
RESULT_DIM_EXTENSION = "extension"
RESULT_DIM_VECTOR = "vector"
RESULT_DIMENSIONS = frozenset(
    {RESULT_DIM_BASE, RESULT_DIM_EXTENSION, RESULT_DIM_VECTOR}
)

# Closed catalog vocabularies. Schema validators derive their allowed-value sets
# from these aliases (`typing.get_args`), so the model owns each vocabulary once.
GenericParamKind = Literal["bool", "int", "simd_type"]
TestArgKind = Literal["vector", "mask", "scalar"]
TestCaseRole = Literal[
    "value",
    "compile",
    "runtime_failure",
    "compile_failure",
]


class PrimitiveCastMode(StrEnum):
    """Source-declared representation relation for conversion primitives."""

    CONVERT = "convert"
    REINTERPRET = "reinterpret"


class PrimitiveMaskMode(StrEnum):
    """Source-declared behavior for inactive lanes of a masked primitive."""

    PASS_THROUGH = "pass_through"
    ZERO = "zero"


class PrimitiveValueMode(StrEnum):
    """Source-declared result initialization/definedness semantics."""

    ALL = "all"
    UNDEFINED = "undef"
    ZERO = "zero"


class PrimitivePortability(StrEnum):
    """Whether a primitive promises a portable implementation surface."""

    PORTABLE = "portable"
    TARGET_SPECIFIC = "target_specific"


class TestComparison(StrEnum):
    """How authored expected lane values are compared to generated results."""

    VALUE = "value"
    BITWISE = "bitwise"


class TestFailureReason(StrEnum):
    """Closed language-neutral reasons authored failure cases may expect."""

    INTEGER_ZERO_DIVISOR = "integer_zero_divisor"
    CONVERSION_CHUNK_INDEX_OUT_OF_RANGE = "conversion_chunk_index_out_of_range"


IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER = (
    "TSL_CONVERSION_CHUNK_INDEX_OUT_OF_RANGE"
)


class ImmediateRangeUpperKind(StrEnum):
    """Closed source expressions accepted as an immediate range's upper bound."""

    LITERAL = "literal"
    SOURCE_BASE_BIT_WIDTH = "source_base_bit_width"
    CONVERSION_CHUNK_COUNT = "conversion_chunk_count"


@dataclass(frozen=True, slots=True)
class ImmediateRangeUpper:
    """Typed upper bound retained after parsing a ``value_range`` declaration."""

    kind: ImmediateRangeUpperKind
    literal: int | None = None

    def __post_init__(self) -> None:
        if (self.kind is ImmediateRangeUpperKind.LITERAL) != (self.literal is not None):
            raise ValueError("only a literal immediate upper bound carries a value")

    @property
    def source_text(self) -> str:
        if self.kind is ImmediateRangeUpperKind.LITERAL:
            assert self.literal is not None
            return str(self.literal)
        if self.kind is ImmediateRangeUpperKind.SOURCE_BASE_BIT_WIDTH:
            return "base_bit_width(data)"
        return "conversion_chunk_count(data, ToBase)"


@dataclass(frozen=True, slots=True)
class ImmediateValueRange:
    """A source-declared legal interval for one compile-time immediate."""

    lower: int
    upper: ImmediateRangeUpper
    inclusive: bool = False


MaskPolicyKind = Literal[
    "bool",
    "boolean_lane_vector",
    "comparison_lane_vector",
    "exact_lane_bitmask",
    "lane_bitmask",
    "native_predicate",
    "native_predicate_by_type",
    "native_predicate_by_lanes",
]
# No generated integer has more bits, and an integral mask needs one for each lane.
MAX_INTEGRAL_MASK_LANES = 64
ImaskPolicyKind = Literal[
    "lane_bitmask", "none", "same_as_mask_type", "unsigned_scalar"
]
# The relation of a `width(self::base) <op> width(base::in)` generic-param constraint.
BaseWidthRelation = Literal[">=", ">", "=="]
# How an extension's `vector_bits` declares register width: "fixed" is promoted from a
# numeric width, "sized"/"scalable" are declared spellings, "" means no declared width.
VectorBitsKind = Literal["fixed", "sized", "scalable", ""]


@dataclass(frozen=True, slots=True)
class CompilerCapabilityRequirement:
    """Compiler capabilities required from one generated backend."""

    backend_id: str
    capabilities: frozenset[str]


@dataclass(frozen=True, slots=True)
class RequirementClause:
    """One `requires` clause, optionally scoped to an extension/type-group.

    A simple ``requires [avx, avx2]`` is one clause with ``extension=None`` and
    ``type_group=None`` (applies to every extension and type). A nested ``requires:``
    map may key by extension name (``avx2 [avx, avx2]`` -> ``extension="avx2"``), by
    type-group (avx512's ``idqword [avx512f]`` -> ``type_group="idqword"``), or both
    (two-level ``avx512: idqword [...]`` -> ``extension="avx512", type_group="idqword"``).
    A clause applies to a body only when its extension scope matches the body's own
    extension (or is unscoped). ``flags`` are target-machine features.
    ``compiler`` is a backend-scoped compiler-capability requirement; it is
    intentionally independent of target features so selection never treats
    compiler support as hardware support.
    """

    flags: frozenset[str] = frozenset()
    compiler: tuple[CompilerCapabilityRequirement, ...] = ()
    type_group: str | None = None
    extension: str | None = None


@dataclass(frozen=True, slots=True)
class ImplementationSafety:
    """Safety contract for one implementation body.

    ``internal_unsafe`` means the generated Rust body needs an unsafe operation
    boundary. ``caller_unsafe`` means calling the generated API requires the
    caller to uphold an unsafe contract. ``reasons`` are stable source-authored
    and compiler-propagated labels for diagnostics, review, and future docs.
    Neither pointer-shaped signature syntax nor an internal unsafe mechanism is
    by itself a public caller obligation.
    """

    internal_unsafe: bool = False
    caller_unsafe: bool = False
    reasons: frozenset[str] = frozenset()

    def merge(self, other: "ImplementationSafety") -> "ImplementationSafety":
        return ImplementationSafety(
            internal_unsafe=self.internal_unsafe or other.internal_unsafe,
            caller_unsafe=self.caller_unsafe or other.caller_unsafe,
            reasons=self.reasons | other.reasons,
        )


@dataclass(frozen=True, slots=True)
class ImplementationVariant:
    """One alternative body for the same implementation leaf.

    Variants inherit the leaf's requirements and public caller-safety. The
    ``safety`` field contributes only internal facts/reasons that are unioned
    with the default implementation and any effects discovered while lowering.

    ``tailored_for`` names the processors on which this body is the choice, and
    ``reason`` says why. Without them only a measured policy picks a variant.
    """

    name: str
    body_text: str
    safety: ImplementationSafety = field(default_factory=ImplementationSafety)
    tailored_for: tuple[str, ...] = ()
    reason: str = ""
    source_order: int = 0
    source: SourceSpan | None = None
    body_source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class TargetConstraint:
    """Relations accepted by a target-axis ``where`` implementation body."""

    family: str | None = None
    width: str | None = None

    def matches(self, source: "Extension", target: "Extension") -> bool:
        if self.family is not None:
            if self.family != "same_as" or source.family != target.family:
                return False
        if self.width is None:
            return True
        if source.vector_bits_kind != "fixed" or target.vector_bits_kind != "fixed":
            return False
        if self.width == "smaller_than":
            return 0 < target.vector_bits < source.vector_bits
        if self.width == "larger_than":
            return target.vector_bits > source.vector_bits > 0
        if self.width == "twice_as_wide":
            return target.vector_bits == 2 * source.vector_bits > 0
        return False


@dataclass(frozen=True, slots=True)
class Implementation:
    """One source-authored body for a (extension, type-group) selector path."""

    selector_path: tuple[str, ...]
    extension: str
    type_group: str
    body_text: str
    requirements: tuple[RequirementClause, ...] = ()
    source_order: int = 0  # tiebreak: earlier source wins
    # For a representation-change primitive (`return_type: base|extension: Target`), the
    # selector nests a `ToBase:`/`ToExtension:` level branching on the *target*: this is the
    # branch below it (the target type-group `?i?` / a target extension name `sse`). The
    # source type-group stays in `type_group`. None for ordinary single-axis primitives.
    to_target_group: str | None = None
    target_constraint: TargetConstraint | None = None
    # Per-impl override of the extension's ``unroll_variants`` default. None inherits the
    # extension's value; True/False forces it for this body. Only meaningful on a sized
    # extension: when effective-true, a size-changing body is monomorphized over the
    # extension's ``size_bits`` (one concrete-lane specialization per size) instead of a single
    # ``LANES`` template — so stable Rust can spell the width-changed output type.
    unroll_variants: bool | None = None
    # A compiler-vector body may remain the portable semantic fallback while
    # asking lowering to prefer the selector-proven exact-width native leaf.
    # The preference is source-authored; whether such a leaf exists is a typed
    # per-profile selection fact.
    prefer_fixed_native: bool = False
    safety: ImplementationSafety = field(default_factory=ImplementationSafety)
    variants: tuple[ImplementationVariant, ...] = ()
    source: SourceSpan | None = None
    selector_source: SourceSpan | None = None
    body_source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class PrimitiveBenchmarkOperandDomain:
    """A semantic timing-input restriction for one declared primitive operand."""

    parameter: str
    domain: Literal["nonzero", "shift_count"]
    source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class PrimitiveBenchmarkSpec:
    """Source-authored workload facts that cannot be inferred from a signature."""

    latency_chain: str | None = None
    operand_domains: tuple[PrimitiveBenchmarkOperandDomain, ...] = ()
    source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class Primitive:
    name: str
    signature: str
    parameters: tuple[str, ...]
    attribute_keys: tuple[str, ...]  # e.g. () for unmasked, ("mask",) for masked
    implementations: tuple[Implementation, ...]
    # attribute key -> value (e.g. {"aligned": "false"}). A `*`-valued boolean wildcard
    # (aligned) is expanded by the builder into concrete-value copies, so here the
    # value is always concrete. `attribute_keys` is kept for the masked-variant filter.
    attributes: Mapping[str, str] = field(default_factory=dict)
    # Semantic meanings promoted once from the source attribute spelling.
    cast_mode: PrimitiveCastMode | None = field(init=False, default=None)
    mask_mode: PrimitiveMaskMode | None = field(init=False, default=None)
    value_mode: PrimitiveValueMode | None = field(init=False, default=None)

    # Pointer parameter layout rules from a `param_types:` block. Conditional
    # rules are source-owned facts about what an abstract pointer parameter
    # points to under a concrete attribute value; consumers such as value-test
    # planning resolve them when they need storage layout. An unconditional
    # `default` rule is a public ABI override for that parameter.
    param_type_rules: tuple["ParamTypeRule", ...] = ()
    # Per-parameter metadata for `sImm` compile-time immediates, from the `params:` block
    # (keyed by the signature parameter name). Empty when absent — the lowerer then defaults
    # the immediate to ``ui32`` with no forwarding strategy (a positional const arg). See
    # `ImmediateParam`.
    immediate_params: tuple["ImmediateParam", ...] = ()
    # Free template parameters from a `generic_params` block, e.g. `PreserveSign {kind bool,
    # default true}` on `shift_right`. Emitted as C++ non-type template params / Rust const
    # generics — unlike a wildcard axis they are NOT baked into variants (the caller picks),
    # so the body may reference them symbolically (`if<compile>(!PreserveSign)`).
    generic_params: tuple["GenericParam", ...] = ()
    # A representation-change primitive declares `return_type: <dim>: <Target>`. Base and
    # extension replace one source-vector dimension through a concrete second selector axis.
    # Vector refers to a caller-supplied `kind simd_type` generic and owns the complete result
    # vector. None for ordinary primitives.
    result_target: tuple[str, str] | None = None
    # Value-correctness cases authored in the `tests:` block. Consumed by the test-generation
    # render stage (golden anchor against the generic software reference); empty when none.
    tests: tuple["TestCase", ...] = ()
    # Optional benchmark workload facts. Timing protocol, generated values, and candidate
    # selection are compiler-owned; source data only names semantic wiring that is ambiguous
    # from the signature, such as the operand carrying a latency dependency.
    benchmark: PrimitiveBenchmarkSpec = field(default_factory=PrimitiveBenchmarkSpec)
    # Human-authored documentation metadata. These fields are carried as raw text for future
    # documentation rendering; they are not lowered, evaluated, or used as compiler semantics.
    brief_description: str | None = None
    detailed_description: str | None = None
    semantics: str | None = None
    # Portable primitives are expected to remain implementable for every
    # otherwise-valid selector slot. Target-specific primitives deliberately
    # expose only the implementation/feature combinations authored below.
    portability: PrimitivePortability = PrimitivePortability.PORTABLE
    # Explicit language-neutral arithmetic operations, operand roles, and
    # guarantees. Selection and backend code must not infer these facts from
    # primitive names, signature positions, prose, or implementation text.
    arithmetic: ArithmeticContract | None = None
    # Explicit language-neutral operation identity and operand bindings. Memory
    # and conversion add only their domain-specific facts; no target spelling
    # or facade policy is source data.
    operation: PrimitiveSemanticContract | None = None
    preconditions: tuple[PrimitivePrecondition, ...] = ()
    memory: PrimitiveMemoryContract | None = None
    conversion: PrimitiveConversionContract | None = None
    shift: PrimitiveShiftContract | None = None
    # Which floating-point results this declaration promises and which it leaves
    # open. Value tests and generated documentation follow these answers.
    floating_rules: PrimitiveFloatingRules | None = None
    # Source-authored semantic-overload identity. Cross-declaration validation resolves
    # the family primary value; lowering carries only that resolved declaration fact.
    overload: PrimitiveOverload | None = None
    # Corpus-declared cross-lane fact: True iff an output lane reads more than its own input
    # lane (a reduction, shuffle, compress, conflict, iota, gather …). It gates every *scalable*
    # (runtime-length, e.g. SVE) value-test kind that tiles an authored fixed-length pattern
    # across the runtime lane count (`expected[i] = authored[i % N]`) — an identity that holds
    # only for lane-local ops. The common case (elementwise: add, comparisons, mask logic) is
    # tiling-safe and leaves this at the default False; only the rare cross-lane op must declare
    # `cross_lane true`, and an op that does is never tiled into a wrong scalable test.
    cross_lane: bool = False
    source: SourceSpan | None = None
    header_source: SourceSpan | None = None
    signature_source: SourceSpan | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "attributes", _freeze_mapping(self.attributes))
        declared_cast = self.attributes.get("cast")
        declared_mask = self.attributes.get("mask")
        declared_value = self.attributes.get("value")
        object.__setattr__(
            self,
            "cast_mode",
            None if declared_cast is None else PrimitiveCastMode(declared_cast),
        )
        object.__setattr__(
            self,
            "mask_mode",
            None if declared_mask is None else PrimitiveMaskMode(declared_mask),
        )
        object.__setattr__(
            self,
            "value_mode",
            None if declared_value is None else PrimitiveValueMode(declared_value),
        )

    def immediate_param(self, name: str) -> "ImmediateParam | None":
        """The `params:` metadata for the `sImm` parameter `name`, or None."""

        for param in self.immediate_params:
            if param.name == name:
                return param
        return None


@dataclass(frozen=True, slots=True)
class ImmediateParam:
    """Per-parameter metadata for an `sImm` compile-time immediate (a `params:` entry).

    - ``type_tag``: the immediate's public type (C++ non-type template param / Rust const
      generic), e.g. ``ui32``/``si32``.
    - ``value_range``: the typed finite dispatch domain used by a backend strategy such as
      Rust ``literal_match``. Values outside it may still have defined primitive semantics.
    - ``valid_range``: an optional static well-formedness interval. Values outside it must
      be rejected at compile time rather than clamped, wrapped, or checked at runtime.
    - ``dispatch``: backend-id -> forwarding strategy pairs (e.g. ``(("rust", "literal_match"),)``).
      A backend with no entry passes the immediate as a positional const arg.
    """

    name: str
    type_tag: str = "ui32"
    value_range: ImmediateValueRange | None = None
    valid_range: ImmediateValueRange | None = None
    dispatch: tuple[tuple[str, str], ...] = ()
    source: SourceSpan | None = None

    def dispatch_for(self, backend_id: str) -> str | None:
        for backend, strategy in self.dispatch:
            if backend == backend_id:
                return strategy
        return None


@dataclass(frozen=True, slots=True)
class GenericParam:
    """A `generic_params` entry: a free template/const parameter."""

    name: str
    kind: GenericParamKind
    default: str  # e.g. "true"
    # For `kind simd_type`, optional source-level constraints on the parameter's
    # associated base type. Entries are scalar type tags or catalog type-group
    # names, e.g. ("?i32", "?i64").
    base_type_constraints: tuple[str, ...] = ()
    # For `kind simd_type`, emit one internal implementation per constrained
    # associated base case while keeping the public type parameter generic.
    specialize_base: bool = False
    # For specialized `kind simd_type`, source-level relations between the
    # candidate associated base and the primitive's selected input base.
    base_width_constraints: tuple["GenericParamBaseWidthConstraint", ...] = ()
    source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class GenericParamBaseWidthConstraint:
    """`width(self::base) <op> width(base::in)` for a SIMD type generic param."""

    relation: BaseWidthRelation
    source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class ParamTypeExpression:
    """One target-neutral pointer wrapper around a TSIL type expression."""

    pointer_kind: PointerMutability
    pointee_expr: str

    def __post_init__(self) -> None:
        if not self.pointee_expr.strip():
            raise ValueError("param_types pointee expressions must not be empty")

    @property
    def source_text(self) -> str:
        wrapper = "cptr" if self.pointer_kind == "const" else "ptr"
        return f"{wrapper}({self.pointee_expr})"


@dataclass(frozen=True, slots=True)
class ParamTypeRule:
    """One `param_types:` rule for a primitive parameter."""

    parameter_name: str
    attribute_name: str | None
    attribute_value: str | None
    type_expr: ParamTypeExpression
    source: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class TestArg:
    """One input argument of a :class:`TestCase`.

    A ``"vector"`` arg is a per-lane list of numeric literal *tokens* (kept verbatim so float
    specials like ``INFINITY`` / ``-0.0`` and exact-width integers survive to emit time). A
    ``"mask"`` arg is a single integer bitmask token (bit ``j`` = lane ``j`` active). A
    ``"scalar"`` arg is a single non-mask scalar token such as an immediate, size, or base value.
    """

    kind: TestArgKind
    values: tuple[str, ...] = ()  # vector: per-lane literal tokens
    mask_bits: str | None = None  # mask: the bitmask literal token
    scalar: str | None = None  # scalar: the literal token


@dataclass(frozen=True, slots=True)
class TestCase:
    """One value-correctness case authored in a primitive's `tests:` block.

    ``name`` and ``lanes`` are promoted facts: source tests author semantic ``tags`` and
    optionally ``id``/``lane_count``; catalog promotion derives the stable case name and the lane
    count. ``expected`` holds per-lane literal tokens (a store case's ``expected`` instead models
    the destination buffer and may exceed ``lanes``); ``expected_rule`` (e.g. ``"popcnt"`` or
    ``"status_pointer"``) names a computed oracle in place of literal expected. ``role`` is
    normally ``"value"``; ``"compile"`` means the case intentionally checks that the callable
    instantiates without asserting a deterministic runtime value.

    Optional axes pin a case to one specialization or carry operand metadata: ``extension`` (a
    specific subject extension), ``to_type``/``to_extension`` (representation-change targets),
    ``index`` (compile-time lane index), ``index_type`` (the scalar type tag of a ``vidx``
    test vector when it differs from the result vector base), ``scale``/``alignment`` and
    ``offset``/``src_offset``/``dst_offset`` (gather/scatter and load/store buffer placement),
    ``attrs`` (the ``aligned`` axis). Runtime and compile failure
    roles carry a typed ``failure`` reason instead of an expected value. ``comparison`` defaults
    to NaN-aware value comparison; ``bitwise`` requests exact lane representations, including
    floating-point NaN sign and payload bits.
    """

    name: str
    type_tag: str
    tags: tuple[str, ...]
    inputs: tuple[TestArg, ...]
    expected: tuple[str, ...]
    comparison: TestComparison = TestComparison.VALUE
    role: TestCaseRole = "value"
    failure: TestFailureReason | None = None
    lanes: int | None = None
    id: str | None = None
    extension: str | None = None
    expected_rule: str | None = None
    to_type: str | None = None
    to_extension: str | None = None
    index: int | None = None
    index_type: str | None = None
    offset: int | None = None
    src_offset: int | None = None
    dst_offset: int | None = None
    scale: int | None = None
    alignment: int | None = None
    attrs: Mapping[str, str] = field(default_factory=dict)
    source: SourceSpan | None = None
    failure_source: SourceSpan | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "attrs", _freeze_mapping(self.attrs))


@dataclass(frozen=True, slots=True)
class MaskPolicy:
    """How an extension represents a comparison/mask result.

    - ``"bool"`` (scalar): the mask is a ``bool``.
    - ``"lane_bitmask"`` (sse/avx2): the mask *is* the vector register (all-ones /
      all-zeros per lane), so ``mask_type = register_type``.
    - ``"comparison_lane_vector"`` (compiler vectors): the mask is the exact
      lane vector produced by comparing two data registers. It has the data
      vector's lane count and lane width with all-ones / all-zeros truth values.
    - ``"boolean_lane_vector"`` (Clang compiler vectors): the mask is a dense
      ``bool ext_vector_type`` with one boolean element per data lane.
    - ``"exact_lane_bitmask"`` (sized generic-like vectors): the mask is an
      integer-like bitset with exactly one bit per lane; backend spellings may
      name a lane-parameterized type such as ``ac_int<LANES, false>``.
    - ``"native_predicate"`` (scalable SVE): the mask is one backend-native predicate
      spelling declared directly by backend id.
    - ``"native_predicate_by_type"`` (scalable RVV): the mask is one backend-native
      predicate spelling per scalar type.
    - ``"native_predicate_by_lanes"`` (avx512 and the ``_vl`` variants): the mask is a
      native predicate keyed by lane count; spellings are backend-keyed so a new backend
      extends source data without changing this model.
    """

    kind: MaskPolicyKind = "lane_bitmask"
    backend_spelling: Mapping[str, str] = field(default_factory=dict)
    backend_spelling_by_type: Mapping[str, Mapping[str, str]] = field(
        default_factory=dict
    )
    backend_spelling_by_lanes: Mapping[str, Mapping[int, str]] = field(default_factory=dict)
    source: SourceSpan | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "backend_spelling",
            _freeze_mapping(self.backend_spelling),
        )
        object.__setattr__(
            self,
            "backend_spelling_by_type",
            _freeze_nested_mapping(self.backend_spelling_by_type),
        )
        object.__setattr__(
            self,
            "backend_spelling_by_lanes",
            _freeze_nested_mapping(self.backend_spelling_by_lanes),
        )

    def spelling(self, backend_id: str) -> str | None:
        return self.backend_spelling.get(backend_id)

    def spelling_for_type(self, backend_id: str, type_tag: str) -> str | None:
        return self.backend_spelling_by_type.get(backend_id, {}).get(type_tag)

    def spelling_for_lanes(self, backend_id: str, lanes: int) -> str | None:
        return self.backend_spelling_by_lanes.get(backend_id, {}).get(lanes)

    def lowers_as_lane_bitmask(self) -> bool:
        return self.kind in {"exact_lane_bitmask", "lane_bitmask"}


@dataclass(frozen=True, slots=True)
class ImaskPolicy:
    """How a *generated* (x86-registered) extension represents the integral mask of
    ``to_integral`` — the mask packed into an integer bitmask (one bit per lane).

    - ``"same_as_mask_type"`` (avx512 / ``_vl``): the integral mask *is* the native
      ``__mmaskN`` predicate, so ``imask_type`` mirrors ``mask_type``.
    - ``"lane_bitmask"`` (sse / avx2, fixed SVE and RVV lengths): the smallest unsigned
      integer with at least one bit per lane (``movemask`` returns an ``int``, not the
      register).
    - ``"none"`` (runtime-sized SVE and RVV): no integer is sure to hold all lanes, so the
      primitives with an integral mask do not exist there.

    Scalar/generic carry their ``imask_type`` in the static substrate (like ``mask_type``),
    so their declared policy (``unsigned_scalar`` / ``lane_bitmask``) is not consumed here.
    """

    kind: ImaskPolicyKind = "lane_bitmask"


@dataclass(frozen=True, slots=True)
class BackendExtensionMetadata:
    """Backend-specific semantic requirements and target projection facts.

    Compiler families, header grouping, concrete macros, and probes are resolved
    from these capability IDs by the registered backend. They deliberately do
    not enter the backend-neutral catalog model.
    """

    compiler_capabilities: tuple[str, ...] = ()
    # None inherits/defaults to true. Compiler-vector overlays set this false so
    # dataparallel::native/fixed<N> continue to resolve to the hardware substrate.
    dataparallel_inference: bool | None = None
    type_name: str | None = None
    arch_module: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "compiler_capabilities",
            tuple(sorted(set(self.compiler_capabilities))),
        )

    @property
    def participates_in_dataparallel_inference(self) -> bool:
        return self.dataparallel_inference is not False


@dataclass(frozen=True, slots=True)
class ExtensionMetadata:
    """Shared and backend-specific extension facts consumed by the compiler."""

    native_sort_order: int | None = None
    documentation_width: str | None = None
    backend: Mapping[str, BackendExtensionMetadata] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "backend", _freeze_mapping(self.backend))


@dataclass(frozen=True, slots=True)
class ExtensionActivation:
    """Profile capabilities that make an extension variant a selection candidate."""

    target_features: frozenset[str] = frozenset()
    compile_modes: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "target_features", frozenset(self.target_features))
        object.__setattr__(self, "compile_modes", frozenset(self.compile_modes))

    def is_satisfied_by(
        self,
        target_features: frozenset[str],
        compile_modes: frozenset[str] = frozenset(),
    ) -> bool:
        return (
            self.target_features <= target_features
            and self.compile_modes <= compile_modes
        )


class IntrinsicNameOrder(StrEnum):
    """Order of the semantic base and optional type suffix in an intrinsic."""

    BASE_SUFFIX = "base_suffix"
    SUFFIX_BASE = "suffix_base"


@dataclass(frozen=True, slots=True)
class IntrinsicComposition:
    """Source-owned intrinsic fragments and language-neutral composition rules."""

    prefix_by_backend: Mapping[str, str] = field(default_factory=dict)
    suffix_by_type: Mapping[str, str] = field(default_factory=dict)
    mask_suffix_by_type: Mapping[str, str] = field(default_factory=dict)
    single_register_suffix_by_type: Mapping[str, str] = field(default_factory=dict)
    order: IntrinsicNameOrder = IntrinsicNameOrder.BASE_SUFFIX
    require_explicit_suffix: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "prefix_by_backend",
            _freeze_mapping(self.prefix_by_backend),
        )
        object.__setattr__(
            self,
            "suffix_by_type",
            _freeze_mapping(self.suffix_by_type),
        )
        object.__setattr__(
            self,
            "mask_suffix_by_type",
            _freeze_mapping(self.mask_suffix_by_type),
        )
        object.__setattr__(
            self,
            "single_register_suffix_by_type",
            _freeze_mapping(self.single_register_suffix_by_type),
        )


@dataclass(frozen=True, slots=True)
class Extension:
    """Target extension metadata needed for backend translation.

    Identity is the TSL block name (`avx2` and `avx2_vl` are distinct extensions
    even though they share an ISA spelling). Native register types and backend
    headers are source-owned extension facts; generated core code consumes them
    when it registers a concrete `simd<>` substrate for that extension.
    """

    name: str  # internal identity = TSL block name (e.g. "avx2_vl"); drives selection
    isa_name: str  # emitted tag = `extension_name` (e.g. "avx2"); `_vl` is internal only
    family: str  # source-named extension-family routing key
    intrinsic_composition: IntrinsicComposition = field(
        default_factory=IntrinsicComposition
    )
    family_capability: ExtensionFamilyCapability = field(
        default_factory=lambda: ExtensionFamilyCapability("")
    )
    vector_register_types: Mapping[str, Mapping[str, str]] = field(
        default_factory=dict
    )  # type tag/group -> backend_id -> register type
    # Physical register multiplicity -> type tag/group -> backend -> spelling.
    # Entries are intentionally sparse: they describe only concrete scalable
    # conversion representations a target can actually expose.
    register_multiplicity_types: Mapping[
        RegisterMultiplicity, Mapping[str, Mapping[str, str]]
    ] = field(default_factory=dict)
    backend_headers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    backend_system_headers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # backend_id -> whether this extension is emittable for that backend. Missing entries are
    # unsupported; inherited extensions receive parent entries during catalog promotion.
    backend_supported: Mapping[str, bool] = field(default_factory=dict)
    inherits: str | None = None  # extension this one borrows impls/metadata from
    active_when: ExtensionActivation = field(default_factory=ExtensionActivation)
    supersedes: frozenset[str] = frozenset()
    vector_bits: int = 0  # register width (sse=128, avx2=256, avx512=512); 0 for scalar
    vector_bits_kind: VectorBitsKind = "fixed"
    # The widest register the architecture allows; 0 unless the width is scalable.
    max_vector_bits: int = 0
    size_parameter_name: str | None = None
    vector_register_type_policy: str = ""
    mask_policy: MaskPolicy = field(default_factory=MaskPolicy)  # how masks are represented
    imask_policy: ImaskPolicy = field(default_factory=ImaskPolicy)  # how integral masks are represented
    metadata: ExtensionMetadata = field(default_factory=ExtensionMetadata)
    # Test-generation config (corpus-declared). ``default_test_target`` gates whether this
    # extension is exercised as a subject-under-test; ``test_filter_exclude_templates`` drops
    # named primitive templates (e.g. "scatter").
    default_test_target: bool = False
    test_filter_exclude_templates: frozenset[str] = frozenset()
    runtime_lane_count: Mapping[str, str] = field(default_factory=dict)
    test_runtime_lanes: Mapping[str, str] = field(default_factory=dict)
    test_mask_from_bits: Mapping[str, str] = field(default_factory=dict)
    test_mask_check: Mapping[str, str] = field(default_factory=dict)
    test_support_headers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # For a sized extension (the generic vector): the concrete total-bit widths it is
    # instantiated/unrolled at, e.g. ``(128, 256, 512)``. Empty means unconstrained. Lets a
    # size-changing primitive (e.g. ``convert_up``) be monomorphized over a finite set instead of
    # a ``LANES`` template — sidestepping const-generic-expression types that stable Rust forbids.
    size_bits: tuple[int, ...] = ()
    # Default for whether a sized extension's impls are unrolled over ``size_bits`` (monomorphized)
    # rather than emitted once as a ``LANES`` template. Off by default; a single impl opts in.
    unroll_variants: bool = False
    source: SourceSpan | None = None

    @property
    def compose_prefix(self) -> Mapping[str, str]:
        """Read-only projection of the typed intrinsic composition."""

        return self.intrinsic_composition.prefix_by_backend

    @property
    def compose_suffix_by_type(self) -> Mapping[str, str]:
        """Read-only projection of the typed intrinsic composition."""

        return self.intrinsic_composition.suffix_by_type

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "vector_register_types",
            _freeze_nested_mapping(self.vector_register_types),
        )
        object.__setattr__(
            self,
            "register_multiplicity_types",
            _freeze_three_level_mapping(self.register_multiplicity_types),
        )
        object.__setattr__(
            self,
            "backend_headers",
            MappingProxyType(
                {
                    backend: tuple(headers)
                    for backend, headers in self.backend_headers.items()
                }
            ),
        )
        object.__setattr__(
            self,
            "backend_system_headers",
            MappingProxyType(
                {
                    backend: tuple(headers)
                    for backend, headers in self.backend_system_headers.items()
                }
            ),
        )
        object.__setattr__(
            self, "backend_supported", MappingProxyType(dict(self.backend_supported))
        )
        object.__setattr__(self, "supersedes", frozenset(self.supersedes))
        object.__setattr__(
            self,
            "runtime_lane_count",
            MappingProxyType(dict(self.runtime_lane_count)),
        )
        object.__setattr__(
            self,
            "test_runtime_lanes",
            MappingProxyType(dict(self.test_runtime_lanes)),
        )
        object.__setattr__(
            self,
            "test_mask_from_bits",
            MappingProxyType(dict(self.test_mask_from_bits)),
        )
        object.__setattr__(
            self,
            "test_mask_check",
            MappingProxyType(dict(self.test_mask_check)),
        )
        object.__setattr__(
            self,
            "test_support_headers",
            MappingProxyType(
                {
                    backend: tuple(headers)
                    for backend, headers in self.test_support_headers.items()
                }
            ),
        )

    def supports_backend(self, backend_id: str) -> bool:
        """Whether this extension is emittable for ``backend_id``.

        Support must come from an explicit source fact, inherited source fact, or typed future
        capability promotion. Unknown backends are coverage gaps, not implicit support."""

        return self.backend_supported.get(backend_id, False)

    @property
    def is_unconditional_implementation_fallback(self) -> bool:
        """Whether this extension is usable without profile activation facts."""

        return (
            self.family_capability.implementation_fallback
            and not self.active_when.target_features
            and not self.active_when.compile_modes
        )

    def direct_vector_register_type(
        self, backend_id: str, type_tag_or_group: str
    ) -> str | None:
        """The declared register spelling for an exact type tag/group key."""

        return self.vector_register_types.get(type_tag_or_group, {}).get(backend_id)

    def direct_register_multiplicity_type(
        self,
        backend_id: str,
        type_tag_or_group: str,
        multiplicity: RegisterMultiplicity,
    ) -> str | None:
        if multiplicity.is_single:
            return self.direct_vector_register_type(backend_id, type_tag_or_group)
        by_type = self.register_multiplicity_types.get(multiplicity, {})
        return by_type.get(type_tag_or_group, {}).get(backend_id)

    def headers_for_backend(self, backend_id: str) -> tuple[str, ...]:
        return self.backend_headers.get(backend_id, ())

    def system_headers_for_backend(self, backend_id: str) -> tuple[str, ...]:
        """Third-party headers whose diagnostics must not weaken product checks."""

        return self.backend_system_headers.get(backend_id, ())

    def required_headers_for_backend(self, backend_id: str) -> tuple[str, ...]:
        """All compiler preflight dependencies, independent of warning policy."""

        return tuple(
            dict.fromkeys(
                (
                    *self.headers_for_backend(backend_id),
                    *self.system_headers_for_backend(backend_id),
                )
            )
        )

@dataclass(frozen=True, slots=True)
class Catalog:
    primitives: tuple[Primitive, ...]
    type_groups: Mapping[str, tuple[str, ...]]
    extensions: Mapping[str, Extension]
    # backend_id -> normalized scalar tag (s32/u32/f32) -> spelling
    type_spellings: Mapping[str, Mapping[str, str]]
    # backend_id -> translation-template key (e.g. "complete", "loop_backend") -> template
    translations: Mapping[str, Mapping[str, str]]
    overload_registry: OverloadRegistry = field(default_factory=OverloadRegistry)
    target_families: TargetFamilyCatalog = field(default_factory=TargetFamilyCatalog)
    # "vendor::processor" -> processor that a build can name
    processors: Mapping[str, Processor] = field(default_factory=dict)
    _overload_primary_values: Mapping[tuple[str, str], str] = field(
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "type_groups", _freeze_mapping(self.type_groups))
        object.__setattr__(self, "processors", _freeze_mapping(self.processors))
        object.__setattr__(
            self,
            "extensions",
            _freeze_mapping(
                {
                    name: replace(
                        extension,
                        family_capability=self.target_families.extension_family(
                            extension.family
                        ),
                    )
                    for name, extension in self.extensions.items()
                }
            ),
        )
        object.__setattr__(
            self,
            "type_spellings",
            _freeze_nested_mapping(self.type_spellings),
        )
        object.__setattr__(
            self,
            "translations",
            _freeze_nested_mapping(self.translations),
        )
        primary_markers: dict[tuple[str, str], dict[object, str]] = {}
        for primitive in self.primitives:
            overload = primitive.overload
            if overload is None or not overload.declares_primary:
                continue
            marker = overload.source if overload.source is not None else id(overload)
            primary_markers.setdefault((primitive.name, overload.axis), {}).setdefault(
                marker,
                overload.value,
            )
        object.__setattr__(
            self,
            "_overload_primary_values",
            MappingProxyType(
                {
                    family: next(iter(markers.values()))
                    for family, markers in sorted(primary_markers.items())
                    if len(markers) == 1
                }
            ),
        )

    def primitive(self, name: str, *, unmasked: bool = True) -> Primitive | None:
        for primitive in self.primitives:
            if primitive.name != name:
                continue
            # `unmasked` excludes only the masked *variants* (`[mask=…]`); other
            # attributes (e.g. `[value=zero]` on set_zero) are ordinary primitives.
            if unmasked and "mask" in primitive.attribute_keys:
                continue
            return primitive
        return None

    def resolve_primitive_provider(
        self,
        requirement: PrimitiveProviderRequirement,
        *,
        source: SourceSpan | None = None,
    ) -> Primitive | Diagnostic:
        """Resolve exactly one source primitive by semantic operation and shape."""

        matches = tuple(
            primitive
            for primitive in self.primitives
            if _matches_provider_requirement(primitive, requirement)
        )
        if len(matches) == 1:
            return matches[0]

        requirement_text = _provider_requirement_text(requirement)
        if not matches:
            return diagnostic_at(
                severity="error",
                code="TSL-CATALOG-MISSING-PRIMITIVE-PROVIDER",
                message=f"no source primitive provides {requirement_text}",
                source=source,
                help=(
                    "Declare exactly one primitive with this operation, signature "
                    "shape, operand-role order, and required attributes."
                ),
            )

        candidates = tuple(sorted(matches, key=_provider_candidate_key))
        labels = ", ".join(_provider_candidate_label(item) for item in candidates)
        return diagnostic_at(
            severity="error",
            code="TSL-CATALOG-AMBIGUOUS-PRIMITIVE-PROVIDER",
            message=f"multiple source primitives provide {requirement_text}: {labels}",
            source=source,
            related=_provider_related_locations(candidates),
            help=(
                "Make the semantic provider shape unique; tslc does not choose a "
                "provider by primitive name or source order."
            ),
        )

    def resolve_primitive_overload(
        self,
        primitive: Primitive,
    ) -> ResolvedPrimitiveOverload | None:
        overload = primitive.overload
        if overload is None:
            return None
        primary_value = self._overload_primary_values.get(
            (primitive.name, overload.axis)
        )
        if primary_value is None:
            return None
        return ResolvedPrimitiveOverload(
            axis=overload.axis,
            value=overload.value,
            is_primary_value=overload.value == primary_value,
        )

    def primitives_named(self, name: str, *, unmasked: bool = True) -> tuple[Primitive, ...]:
        """Every primitive of this name — there can be more than one when a boolean
        wildcard attribute (`[aligned=*]`) expanded into concrete-value variants."""

        return tuple(
            p
            for p in self.primitives
            if p.name == name and not (unmasked and "mask" in p.attribute_keys)
        )

    def extension_chain(self, name: str) -> tuple[str, ...]:
        """An extension followed by its `inherits` ancestors (e.g. avx2_vl, avx2)."""

        chain: list[str] = []
        current: str | None = name
        seen: set[str] = set()
        while current is not None and current not in seen and current in self.extensions:
            seen.add(current)
            chain.append(current)
            current = self.extensions[current].inherits
        return tuple(chain)

    def type_group_members(self, type_group: str) -> tuple[str, ...]:
        """Members of a selector's type-group.

        Handles named groups (``?i?``), bracketed type lists (``[si32, ui32]``),
        and bare concrete tags (``f64`` -> itself). Bracket elements are expanded
        *recursively*, so a wildcard list like ``[?i16, ?i32, ?i64]`` unfolds to its
        concrete members (``si16, ui16, …``) rather than the literal ``?iN`` tokens —
        otherwise it would match no concrete type and lose selection to ``arith``.
        """

        named = self.type_groups.get(type_group)
        if named is not None:
            return named
        text = type_group.strip()
        if text.startswith("[") and text.endswith("]"):
            members: list[str] = []
            for part in text[1:-1].split(","):
                part = part.strip()
                if part:
                    members.extend(self.type_group_members(part))
            return tuple(members)
        return (type_group,)

    def type_group_contains(self, type_group: str, type_tag: str) -> bool:
        return type_tag in self.type_group_members(type_group)

    def type_group_specificity(self, type_group: str) -> int:
        """Fewer members = more specific (used as the primary selection key)."""

        return len(self.type_group_members(type_group))

    def extension_offers_type(self, extension: Extension, type_tag: str) -> bool:
        """A register-declaring extension offers exactly the scalar element types it
        has registers for; other tags (free-function placeholders) are not register-bound."""

        if not extension.vector_register_types or type_tag not in KNOWN_SCALAR_TYPE_TAGS:
            return True
        return any(
            self.type_group_contains(group, type_tag)
            for group in extension.vector_register_types
        )

    def extension_offers_integral_mask(
        self, primitive: Primitive, extension: Extension, type_tag: str
    ) -> bool:
        """Whether the extension has the integral mask that the signature needs, if any."""

        shape = parse_signature(primitive.signature)
        if shape is None or DEFAULT_SIGNATURE_KINDS.integral_mask_kinds.isdisjoint(
            (shape.result_kind, *shape.param_kinds)
        ):
            return True
        if extension.imask_policy.kind == "none":
            return False
        type_bits = scalar_bit_width(type_tag)
        return type_bits is None or (
            extension.vector_bits // type_bits <= MAX_INTEGRAL_MASK_LANES
        )


def _matches_provider_requirement(
    primitive: Primitive,
    requirement: PrimitiveProviderRequirement,
) -> bool:
    operation = primitive.operation
    if operation is None or operation.kind is not requirement.operation:
        return False
    shape = parse_signature(primitive.signature)
    if shape is None or (
        shape.result_kind,
        shape.param_kinds,
    ) != (
        requirement.result_kind,
        requirement.parameter_kinds,
    ):
        return False
    bindings = tuple(
        sorted(operation.operand_bindings, key=lambda binding: binding.parameter_index)
    )
    if tuple(range(len(bindings))) != tuple(
        binding.parameter_index for binding in bindings
    ):
        return False
    if tuple(binding.role for binding in bindings) != requirement.operand_roles:
        return False
    if tuple(binding.parameter_kind for binding in bindings) != requirement.parameter_kinds:
        return False
    if requirement.memory_access is not None and (
        primitive.memory is None
        or primitive.memory.access is not requirement.memory_access
        or primitive.memory.addressing is not requirement.memory_addressing
        or primitive.memory.payload_extent is not requirement.memory_payload_extent
        or primitive.memory.indexed_lane_extent
        is not requirement.memory_indexed_lane_extent
    ):
        return False
    return all(
        primitive.attributes.get(key) == value
        for key, value in requirement.required_attributes
    )


def _provider_requirement_text(requirement: PrimitiveProviderRequirement) -> str:
    roles = ", ".join(role.value for role in requirement.operand_roles)
    attributes = "".join(
        f" [{key}={value}]" for key, value in requirement.required_attributes
    )
    if requirement.memory_access is None:
        memory = ""
    else:
        assert requirement.memory_addressing is not None
        assert requirement.memory_payload_extent is not None
        memory = (
            f", memory {requirement.memory_access.value}/"
            f"{requirement.memory_addressing.value}/"
            f"{requirement.memory_payload_extent.value}"
            + (
                ""
                if requirement.memory_indexed_lane_extent is None
                else f"/{requirement.memory_indexed_lane_extent.value}"
            )
        )
    return (
        f"operation {requirement.operation.value!r} with signature shape "
        f"{requirement.signature_shape!r}, operand roles [{roles}]"
        f"{attributes}{memory}"
    )


def _provider_candidate_label(primitive: Primitive) -> str:
    attributes = "".join(
        f"[{key}={value}]" for key, value in sorted(primitive.attributes.items())
    )
    return f"{primitive.name}<{primitive.signature}>{attributes}"


def _provider_candidate_key(
    primitive: Primitive,
) -> tuple[str, str, tuple[tuple[str, str], ...], str, int, int]:
    source = primitive.header_source or primitive.source
    return (
        primitive.name,
        primitive.signature,
        tuple(sorted(primitive.attributes.items())),
        "" if source is None else source.path.as_posix(),
        0 if source is None else source.line,
        0 if source is None else source.column,
    )


def _provider_related_locations(
    candidates: tuple[Primitive, ...],
) -> tuple[RelatedLocation, ...]:
    related: list[RelatedLocation] = []
    for candidate in candidates:
        source = candidate.header_source or candidate.source
        if source is not None:
            related.append(
                RelatedLocation(
                    message=(
                        f"provider candidate {_provider_candidate_label(candidate)}"
                    ),
                    span=source,
                )
            )
    return tuple(related)


def _freeze_mapping(mapping: Mapping[_K, _V]) -> Mapping[_K, _V]:
    return MappingProxyType(dict(mapping))


def _freeze_nested_mapping(
    mapping: Mapping[_K, Mapping[_InnerK, _InnerV]],
) -> Mapping[_K, Mapping[_InnerK, _InnerV]]:
    return MappingProxyType(
        {key: _freeze_mapping(value) for key, value in mapping.items()}
    )


def _freeze_three_level_mapping(
    mapping: Mapping[_K, Mapping[_InnerK, Mapping[str, str]]],
) -> Mapping[_K, Mapping[_InnerK, Mapping[str, str]]]:
    return MappingProxyType(
        {
            key: MappingProxyType(
                {
                    inner_key: MappingProxyType(dict(inner_value))
                    for inner_key, inner_value in value.items()
                }
            )
            for key, value in mapping.items()
        }
    )
