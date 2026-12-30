"""Lowering session state threaded through region and query handlers.

Lowering has three kinds of state with different ownership:

* :class:`LoweringEnv` contains immutable facts selected before rendering one body.
* :class:`LoweringScope` contains lexical aliases introduced while walking that body.
* :class:`LoweringEffects` contains diagnostics and body-level side effects.

Handlers still receive one :class:`LoweringSession`, but field access makes the
dependency explicit: selected facts live under ``env``, alias mutation under
``scope``, and diagnostics/unsafe/unsupported state under ``effects``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from types import TracebackType
from typing import TYPE_CHECKING, TypeVar

from tslc.backend.translation import BackendDialect
from tslc.catalog.model import Catalog, Extension, ImplementationSafety, Primitive
from tslc.diagnostics import Diagnostic, SourceSpan, diagnostic_at
from tslc.lower.implementation_facts import (
    ImplementationState,
    ImplementationStateFacts,
)
from tslc.lane_count import LaneCount
from tslc.target_text import RenderText, as_render_text
from tslc.support_policy import DEFAULT_SUPPORT_POLICY, SupportPolicy

if TYPE_CHECKING:
    from tslc.lower.dependencies import CallDependencyOrigin
    from tslc.select.selector import SelectedImplementation

_K = TypeVar("_K")
_V = TypeVar("_V")


class VectorSpellingPolicy(str, Enum):
    """How a typed vector value is projected by the active backend."""

    CONCRETE = "concrete"
    FIXED_FACADE = "fixed_facade"


@dataclass(frozen=True, slots=True)
class VectorValue:
    """A SIMD vector type as a query value: an element base tag + the extension ISA it lives in
    + its concrete lane count (None for the LANES-sized generic vector). Returned by
    ``vector::as_base``/``vector::as_extension``/``vector::as`` and consumed by ``base::generic`` /
    ``generic::length`` / ``register::generic``. Stored in
    :attr:`LoweringScope.vector_aliases` so a query argument that names a ``let<type>`` alias
    (``generic::length(OutVec)``) resolves to the structured vector, not its rendered spelling
    string. (Defined here, not in ``queries``, so ``context`` stays import-cycle-free —
    ``queries`` imports ``context``.)"""

    base_tag: str
    extension_isa: str
    lanes: int | None
    uses_sized_vector: bool = False
    lane_parameter: LaneCount | None = None
    spelling_policy: VectorSpellingPolicy = VectorSpellingPolicy.CONCRETE


@dataclass(frozen=True, slots=True)
class SimdTypeParameterValue:
    """A free ``generic_params`` entry with ``kind simd_type``.

    Unlike :class:`VectorValue`, this does not name a concrete source vector
    with known base tag and extension. It names a caller-bound SIMD type, so
    queries can only project associated facts such as its base type, register
    type, or lane count.
    """

    name: str


@dataclass(frozen=True, slots=True)
class LaneListParameter:
    """A named ``lanes<s>`` parameter selected for one specialization.

    ``lane_count`` is concrete when the selected vector length is known; sized
    generic vectors keep a symbolic ``lane_expression`` instead.
    """

    name: str
    element_kind: str
    lane_count: int | None
    lane_expression: str


@dataclass(frozen=True, slots=True)
class LoweringEnv:
    catalog: Catalog
    backend: BackendDialect
    extension: Extension
    type_tag: str
    support: SupportPolicy = DEFAULT_SUPPORT_POLICY
    fixed_fallback_extension: Extension | None = None
    fixed_native_fallback_extension: Extension | None = None
    # the name of the primitive currently being lowered, so a `@self[...]` call can recurse
    # into it for a different vector (e.g. generic delegating per-lane to scalar).
    current_primitive: str = ""
    current_primitive_contract: Primitive | None = None
    current_parameters: tuple[str, ...] = ()
    # Human-readable provenance for call edges recorded while this body is
    # lowered. Variants replace this with their authored variant name.
    dependency_origin: str = "implementation"
    # the selected primitive's attribute values (concrete after wildcard expansion),
    # e.g. {"aligned": "false"} — read by the `primitive::attribute` query.
    attributes: Mapping[str, str] = field(default_factory=dict)
    # callee name -> its boolean-wildcard axis keys (e.g. {"store": ("aligned",)}), so a
    # `call<primitive=…>` can pass the axis value the callee's wrapper requires.
    primitive_axes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # callee name -> count of overload-dispatch generic params (one per varying argument
    # position), so a Rust call site can spell the inferred `_` turbofish args.
    primitive_arg_generics: Mapping[str, int] = field(default_factory=dict)
    # emitted callee name -> whether the generated public Rust wrapper is caller-unsafe. An
    # `_imm` or masked form can differ from its runtime sibling. Calls to such primitives need
    # a local unsafe block unless the whole body already renders inside one.
    primitive_caller_unsafe: Mapping[str, bool] = field(default_factory=dict)
    # callee name -> parameter positions rendered as read-only references by the Rust backend.
    # The positions are derived from typed signature kinds such as `s[]` and `lanes<s>`.
    primitive_borrowed_arg_positions: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    # names with >1 emitted form (unmasked + value-masking mask policies), so a
    # `call<…attrs[mask=…]>` to them is mangled to `<name>_mask`/`<name>_maskz` (matching the
    # render rename). Single-form callees (`select`) are absent → keep their bare names.
    policy_split_names: frozenset[str] = frozenset()
    # names whose callable family mixes a leading-mask overload with another arity.
    # The leading-mask form is emitted as `<name>_mask` for cross-backend parity.
    explicit_mask_split_names: frozenset[str] = frozenset()
    # names whose callable family mixes runtime and compile-time immediate forms. Only these
    # names gain an `_imm` suffix when a caller forwards its own `sImm` as a const/template arg.
    immediate_split_names: frozenset[str] = frozenset()
    # the `sImm` immediate operand's name (e.g. "shift"), its per-backend forwarding strategy,
    # and its resolved legal value range `(lo, hi, inclusive)`. When the strategy is
    # `literal_match` (Rust), `intrin<..., build[immediate(N)=...]>` forwards the immediate
    # through a literal match over that range (`match shift { 0 => …::<0>(data), … }`), which
    # re-types each literal to the intrinsic's const param (bridging avx2 `i32` vs avx512 `u32`);
    # otherwise the immediate is a positional const arg.
    immediate_name: str | None = None
    immediate_dispatch: str | None = None
    immediate_range: tuple[int, int, bool] | None = None
    # names of the primitive's `generic_params` (e.g. ("PreserveSign",)), so the `if<compile>`
    # render knows which condition leaves are symbolic template params (rendered raw) vs
    # generation-time queries (folded to a literal).
    generic_param_names: tuple[str, ...] = ()
    # Free SIMD type parameters from `generic_params` entries with `kind simd_type`.
    # These are queryable by authored name, e.g. `generic::length(IndexVec)`.
    simd_type_param_names: frozenset[str] = frozenset()
    # Opt-in selected associated-base bindings for SIMD type parameters. A
    # bound parameter still renders as a public generic type parameter, but
    # generation-time queries may treat ``base::generic(Name)`` as this
    # concrete scalar tag.
    simd_type_param_base_bindings: Mapping[str, str] = field(default_factory=dict)
    # Named first-class lane-list parameters (`lanes<s>`), keyed by source/emitted parameter name.
    lane_list_params: Mapping[str, LaneListParameter] = field(default_factory=dict)
    # When this specialization is monomorphized at a concrete sized lane count (an
    # `unroll_variants` body, one per `size_bits` entry), the integer count; None for the
    # ordinary `LANES`-parametric sized vector. Drives `lane_symbol`.
    concrete_lanes: int | None = None

    def lane_symbol(self) -> str:
        """The lane-count token for the sized vector: the concrete integer when this
        specialization is monomorphized over a fixed size, else the symbolic ``LANES``.
        Single source for every site that spells the sized lane count."""

        if self.concrete_lanes is not None:
            return str(self.concrete_lanes)
        return self.support.size_parameter_name(self.extension)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attributes", _frozen_mapping(self.attributes))
        object.__setattr__(
            self, "primitive_axes", _frozen_mapping(self.primitive_axes)
        )
        object.__setattr__(
            self,
            "primitive_arg_generics",
            _frozen_mapping(self.primitive_arg_generics),
        )
        object.__setattr__(
            self,
            "primitive_caller_unsafe",
            _frozen_mapping(self.primitive_caller_unsafe),
        )
        object.__setattr__(
            self,
            "primitive_borrowed_arg_positions",
            _frozen_mapping(self.primitive_borrowed_arg_positions),
        )
        object.__setattr__(
            self,
            "simd_type_param_names",
            frozenset(self.simd_type_param_names),
        )
        object.__setattr__(
            self,
            "simd_type_param_base_bindings",
            _frozen_mapping(self.simd_type_param_base_bindings),
        )
        object.__setattr__(
            self, "lane_list_params", _frozen_mapping(self.lane_list_params)
        )


@dataclass(slots=True)
class LoweringScope:
    # `let<type>(Name, …)` aliases: Name -> its resolved backend type spelling. TSIL-owned type
    # arguments resolve Name directly; `type(Name)` inserts it into otherwise raw target text.
    # Raw target text is never searched or rewritten. A Rust local `type Alias = Self::…;` item
    # is illegal (E0401), so contextual inlining is the backend-neutral representation.
    type_aliases: dict[str, RenderText] = field(default_factory=dict)
    # Representation-change target type aliases such as `ToType`. They resolve before ordinary
    # `let<type>` symbols, matching the pre-split lookup order.
    target_type_symbols: dict[str, str] = field(default_factory=dict)
    # Type symbols that resolve to source type tags, not backend spellings. These come from
    # `let<type>` aliases.
    type_symbols: dict[str, str] = field(default_factory=dict)
    # Representation-change extension target aliases resolve to target extension/ISA text.
    extension_symbols: dict[str, str] = field(default_factory=dict)
    # `let<type>(Name, …)` aliases whose value is a SIMD vector (e.g. `OutVec` from
    # `vector::as_base(ToBase)`): Name -> its :class:`VectorValue`. A query arg that
    # names one of these resolves to the structured vector, so `generic::length(OutVec)` /
    # `base::generic(OutVec)` work. (`type_aliases` still holds the rendered spelling for both
    # contextually typed arguments and explicit raw-text boundaries such as `type(OutVec)`.)
    vector_aliases: dict[str, VectorValue] = field(default_factory=dict)
    # `loop<generation>` integer bindings. They are intentionally lexical and body-local.
    generation_ints: dict[str, int] = field(default_factory=dict)

    def bind_type_alias(
        self,
        name: str,
        rendered_spelling: str | RenderText,
        *,
        type_tag: str | None = None,
        vector: VectorValue | None = None,
    ) -> None:
        self.type_aliases[name] = as_render_text(rendered_spelling)
        if type_tag is not None:
            self.type_symbols[name] = type_tag
        if vector is not None:
            self.vector_aliases[name] = vector

    def bind_type_symbol(self, name: str, type_tag: str) -> None:
        self.type_symbols[name] = type_tag

    def bind_target_type_symbol(self, name: str, type_tag: str) -> None:
        self.target_type_symbols[name] = type_tag

    def resolve_target_type_symbol(self, name: str) -> str | None:
        return self.target_type_symbols.get(name)

    def bind_extension_symbol(self, name: str, extension_isa: str) -> None:
        self.extension_symbols[name] = extension_isa

    def resolve_type_symbol(self, name: str) -> str | None:
        return self.type_symbols.get(name)

    def resolve_extension_symbol(self, name: str) -> str | None:
        return self.extension_symbols.get(name)

    def resolve_vector_alias(self, name: str) -> VectorValue | None:
        return self.vector_aliases.get(name)

    def resolve_type_alias(self, name: str) -> RenderText | None:
        return self.type_aliases.get(name)

    def bind_generation_int(self, name: str, value: int) -> None:
        self.generation_ints[name] = value

    def resolve_generation_int(self, name: str) -> int | None:
        return self.generation_ints.get(name)

    def unbind_generation_int(self, name: str) -> None:
        self.generation_ints.pop(name, None)

    @contextmanager
    def lexical_scope(self) -> Iterator[None]:
        """Keep aliases introduced by one emitted target-language block local to it.

        Generation-time branches that are spliced into their parent deliberately do not use
        this scope: their aliases become part of the surviving body. Runtime branches and
        unresolved ``if<compile>`` arms do use it, matching the braces emitted around them and
        preventing a same-named alias in one arm from changing the other arm.
        """

        type_aliases = dict(self.type_aliases)
        target_type_symbols = dict(self.target_type_symbols)
        type_symbols = dict(self.type_symbols)
        extension_symbols = dict(self.extension_symbols)
        vector_aliases = dict(self.vector_aliases)
        generation_ints = dict(self.generation_ints)
        try:
            yield
        finally:
            self.type_aliases.clear()
            self.type_aliases.update(type_aliases)
            self.target_type_symbols.clear()
            self.target_type_symbols.update(target_type_symbols)
            self.type_symbols.clear()
            self.type_symbols.update(type_symbols)
            self.extension_symbols.clear()
            self.extension_symbols.update(extension_symbols)
            self.vector_aliases.clear()
            self.vector_aliases.update(vector_aliases)
            self.generation_ints.clear()
            self.generation_ints.update(generation_ints)


@dataclass(slots=True)
class LoweringEffects:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    safety: ImplementationSafety = field(default_factory=ImplementationSafety)
    unsupported: bool = False  # a not-yet-supported construct -> skip this specialization
    implementation_state_facts: ImplementationStateFacts = field(
        default_factory=ImplementationStateFacts
    )
    call_dependency_origins: list["CallDependencyOrigin"] = field(
        default_factory=list
    )
    _implementation_state_suppression_depth: int = 0

    def error(
        self, code: str, message: str, *, source: SourceSpan | None = None
    ) -> None:
        self.diagnostics.append(
            diagnostic_at(severity="error", code=code, message=message, source=source)
        )

    def skip(
        self, code: str, message: str, *, source: SourceSpan | None = None
    ) -> None:
        """Mark the body as not-yet-lowerable. It is skipped, not failed."""

        self.unsupported = True
        self.diagnostics.append(
            diagnostic_at(severity="info", code=code, message=message, source=source)
        )

    def mark_internal_unsafe(self, reason: str) -> None:
        self.safety = self.safety.merge(
            ImplementationSafety(internal_unsafe=True, reasons=frozenset({reason}))
        )

    def merge_safety(self, safety: ImplementationSafety) -> None:
        self.safety = self.safety.merge(safety)

    def mark_caller_unsafe(self, reason: str) -> None:
        self.safety = self.safety.merge(
            ImplementationSafety(
                internal_unsafe=True,
                caller_unsafe=True,
                reasons=frozenset({reason}),
            )
        )

    def mark_unsafe(self) -> None:
        self.mark_internal_unsafe("unsafe_operation")

    def mark_direct(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_direct()

    def mark_intrinsic(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_intrinsic()

    def mark_direct_operation(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_direct_operation()

    def mark_call(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_call()

    def record_call_dependency(self, origin: "CallDependencyOrigin") -> None:
        self.call_dependency_origins.append(origin)

    def mark_composition(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_composition()

    def mark_fallback(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_fallback()

    def mark_unknown(self) -> None:
        if self._implementation_state_suppression_depth == 0:
            self.implementation_state_facts.mark_unknown()

    def implementation_state(
        self, selected: "SelectedImplementation"
    ) -> ImplementationState:
        return self.implementation_state_facts.implementation_state(selected)

    def suppress_implementation_state(self) -> "_ImplementationStateSuppression":
        return _ImplementationStateSuppression(self)

    @property
    def requires_unsafe(self) -> bool:
        return self.safety.internal_unsafe

    @property
    def has_errors(self) -> bool:
        return any(diagnostic.severity == "error" for diagnostic in self.diagnostics)


class _ImplementationStateSuppression:
    def __init__(self, effects: LoweringEffects) -> None:
        self._effects = effects

    def __enter__(self) -> None:
        self._effects._implementation_state_suppression_depth += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._effects._implementation_state_suppression_depth -= 1


@dataclass(slots=True)
class LoweringSession:
    env: LoweringEnv
    scope: LoweringScope = field(default_factory=LoweringScope)
    effects: LoweringEffects = field(default_factory=LoweringEffects)


def _frozen_mapping(value: Mapping[_K, _V]) -> Mapping[_K, _V]:
    if isinstance(value, MappingProxyType):
        return value
    return MappingProxyType(dict(value))
