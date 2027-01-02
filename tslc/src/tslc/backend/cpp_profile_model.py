"""Backend-decided C++ profile render model.

Everything decision-shaped about a generated C++ profile — header
partitioning, includes, SIMD registrations, compile guards, capability
grouping of definitions, and the smoke-test instantiation plan — is decided
here from ``EmittedProfile`` facts. ``tslc.render.cpp_project`` consumes the
resulting frozen values and only formats them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from tslc.backend.signature_types import CPP_SIGNATURE_TYPES
from tslc.backend.checked_api import applicable_checked_api_plan
from tslc.backend.cpp_algorithm_plan import (
    CppAlgorithmAdmissionPlan,
    plan_cpp_algorithm_admission,
)
from tslc.backend.cpp_build_policy import (
    CppCompilerOption,
    cpp_profile_compile_options,
    cpp_value_test_compile_options,
)
from tslc.backend.cpp_detection import (
    CppProfileDetectionPlan,
    cpp_profile_detection_candidates,
    cpp_profile_detection_plan,
)
from tslc.backend.cpp_compiler_capabilities import (
    cpp_compiler_capability_cmake_probes,
    cpp_compiler_capability_compile_definitions,
    cpp_compiler_capability_header_defaults,
    cpp_extension_compiler_ids,
    cpp_extension_header_group,
    cpp_extensions_compiler_capabilities,
    used_cpp_compiler_capability_ids,
)
from tslc.backend.cpp_profile import (
    _cpp_system_header_includes,
    _cpp_overlay_fixed_registrations,
    _cpp_includes,
    _cpp_inferred_simd_registrations,
    _cpp_native_registration,
    _cpp_registration,
    _cpp_sized_registration,
    cpp_native_registration_extensions,
    cpp_sized_registration_extensions,
    cpp_compiler_capability_condition,
    cpp_compiler_capability_diagnostic,
    cpp_extension_availability_condition,
    cpp_system_header_name,
)
from tslc.backend.cpp_processor import CPP_PROCESSOR_HEADER
from tslc.backend.emitted_profile import EmittedProfile, used_extensions
from tslc.backend.helper_requirements import BackendHelperPlan
from tslc.backend.processor_choice import processors_to_test, tailored_processors
from tslc.backend.target_capability import is_width_indexed_register_extension
from tslc.catalog.model import Extension
from tslc.catalog.processors import Processor
from tslc.catalog.scalar_types import (
    scalar_byte_width_or_default,
    scalar_type_info,
    signed_of,
)
from tslc.catalog.semantics import OperandRole
from tslc.lower.lowerer import (
    LoweredArithmeticPreconditionKind,
    LoweredSpecialization,
    LoweredTypeParam,
    varying_positions,
)
from tslc.names import identifier_slug
from tslc.support_policy import DEFAULT_SUPPORT_POLICY


@dataclass(frozen=True, slots=True)
class CppProfileCompileGuard:
    """A decided profile-wide compile guard: condition plus author diagnostic."""

    condition: str
    diagnostic: str

    def guard(self, content: str) -> str:
        """Wrap finalized header content in this guard's preprocessor check."""

        return (
            f"#if {self.condition}\n"
            f"{content}"
            "#else\n"
            f'#  error "{self.diagnostic}"\n'
            "#endif\n"
        )


class CppConsumerKind(StrEnum):
    """Downstream consumer shape supported by every emitted C++ profile."""

    HEADER_ONLY = "header_only"
    CHECKED_ARITHMETIC = "checked_arithmetic"


@dataclass(frozen=True, slots=True)
class CppSystemHeaderGroup:
    """One extension-owned proxy around third-party C++ headers."""

    header_name: str
    headers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CppDeclaredPrimitive:
    """One primitive whose selectors/declarations/wrappers a header declares."""

    name: str
    specializations: tuple[LoweredSpecialization, ...]


@dataclass(frozen=True, slots=True)
class CppDefinitionGroup:
    """Specialization definitions grouped under one availability condition."""

    primitive: str
    condition: str | None
    specializations: tuple[LoweredSpecialization, ...]


@dataclass(frozen=True, slots=True)
class CppSmokeInstantiation:
    """One decided smoke-test address-take.

    ``template_arguments`` is empty exactly for free functions (``allocate``/
    ``deallocate``), which are address-taken without a template argument list.
    ``lane_count`` (and ``target_lane_count`` for sized representation-change
    targets) records the concrete lane decision behind the argument spellings.
    """

    symbol: str
    template_arguments: tuple[str, ...]
    condition: str | None
    lane_count: int | None
    target_lane_count: int | None


@dataclass(frozen=True, slots=True)
class CppProfilePublicSupport:
    """Non-stable public support declarations emitted in one profile header."""

    extension_names: tuple[str, ...]
    sized_reg_param_extensions: tuple[str, ...]
    has_dataparallel_mappings: bool
    dataparallel_policy_name: str | None = None
    dataparallel_mask_namespace: str | None = None

    def __post_init__(self) -> None:
        if not set(self.sized_reg_param_extensions) <= set(self.extension_names):
            raise ValueError("sized reg_param registrations require extension tags")
        if (self.dataparallel_policy_name is None) != (
            self.dataparallel_mask_namespace is None
        ):
            raise ValueError("overlay policy and mask namespace must be planned together")


@dataclass(frozen=True, slots=True)
class CppProfileHeader:
    """Decided content of one generated profile header and its smoke test."""

    header_group: str | None
    compiler_ids: tuple[str, ...]
    enable_macro: str | None
    includes: str | None
    registrations: str
    declarations: tuple[CppDeclaredPrimitive, ...]
    definition_groups: tuple[CppDefinitionGroup, ...]
    guard: CppProfileCompileGuard | None
    smoke: tuple[CppSmokeInstantiation, ...]
    public_support: CppProfilePublicSupport


@dataclass(frozen=True, slots=True)
class CppProfileRenderModel:
    """One profile's decided C++ headers: the base header, then overlay groups."""

    profile_name: str
    profile_namespace: str
    profile_family: str
    headers: tuple[CppProfileHeader, ...]
    compile_options: tuple[CppCompilerOption, ...]
    # Processors that additional test programs name.
    tested_processors: tuple[str, ...] = ()
    # Processors that change a choice when a build names them.
    tailored_processors: tuple[str, ...] = ()

    @property
    def base_header(self) -> CppProfileHeader:
        return self.headers[0]

    @property
    def overlay_headers(self) -> tuple[CppProfileHeader, ...]:
        return self.headers[1:]

    @property
    def has_lane_bits(self) -> bool:
        """Whether the profile has the primitive that `tsl::lane_bits` calls."""

        return any(
            declared.name == "store_lane_bits"
            for declared in self.base_header.declarations
        )


@dataclass(frozen=True, slots=True)
class CppProjectRenderModel:
    """All decided C++ project facts the profile/dispatch renderers format."""

    profiles: tuple[CppProfileRenderModel, ...]
    primitive_tag_declarations: str
    compiler_capability_defaults: str
    dispatch_header_groups: tuple[str, ...]
    compiler_capability_probes: str
    compiler_capability_definitions: tuple[str, ...]
    value_test_compile_options: tuple[CppCompilerOption, ...]
    algorithm: CppAlgorithmAdmissionPlan
    profile_detection: CppProfileDetectionPlan
    consumer_kind: CppConsumerKind
    system_header_groups: tuple[CppSystemHeaderGroup, ...]
    processors: tuple[Processor, ...] = ()


def cpp_project_render_model(
    profiles: tuple[EmittedProfile, ...],
    helper_plan: BackendHelperPlan,
) -> CppProjectRenderModel:
    """Decide every C++ profile-content fact from emitted backend profiles."""

    capability_ids = used_cpp_compiler_capability_ids(profiles)
    tested_processors = processors_to_test(profiles, "cpp")
    tag_names = sorted(
        {
            primitive
            for emitted_profile in profiles
            for primitive in emitted_profile.specializations("cpp")
        }
    )
    return CppProjectRenderModel(
        profiles=tuple(
            replace(
                _cpp_profile_model(profile),
                tested_processors=tested_processors[profile.profile.name],
                tailored_processors=tailored_processors(
                    profile.specializations("cpp")
                ),
            )
            for profile in profiles
        ),
        primitive_tag_declarations="\n".join(
            f"struct {name} {{}};" for name in tag_names
        ),
        compiler_capability_defaults=(
            cpp_compiler_capability_header_defaults(capability_ids)
        ),
        compiler_capability_probes=cpp_compiler_capability_cmake_probes(
            capability_ids
        ),
        compiler_capability_definitions=(
            cpp_compiler_capability_compile_definitions(capability_ids)
        ),
        dispatch_header_groups=tuple(
            sorted(
                {
                    group
                    for profile in profiles
                    for extension in profile.extensions.values()
                    if (group := cpp_extension_header_group(extension)) is not None
                }
            )
        ),
        value_test_compile_options=cpp_value_test_compile_options(),
        algorithm=plan_cpp_algorithm_admission(profiles, helper_plan),
        profile_detection=cpp_profile_detection_plan(
            tuple(profile.profile for profile in profiles),
            candidates=cpp_profile_detection_candidates(profiles),
        ),
        consumer_kind=_cpp_consumer_kind(profiles),
        system_header_groups=_cpp_system_header_groups(profiles),
        processors=profiles[0].processors if profiles else (),
    )


def _cpp_consumer_kind(
    profiles: tuple[EmittedProfile, ...],
) -> CppConsumerKind:
    """Choose the strongest consumer supported by every generated profile.

    The project consumer is compiled once for whichever generated profile CMake
    selects. It may therefore exercise a primitive family only when every
    profile carries the needed floating-point specializations and the checked
    store facade can be generated from the finalized lowered facts.
    """

    for profile in profiles:
        by_primitive = profile.specializations("cpp")
        required = tuple(
            by_primitive.get(name, ()) for name in ("add", "load", "store")
        )
        if any(not specializations for specializations in required):
            return CppConsumerKind.HEADER_ONLY
        if any(
            not any(spec.type_tag == "f32" for spec in specializations)
            for specializations in required
        ):
            return CppConsumerKind.HEADER_ONLY
        if applicable_checked_api_plan(required[-1]) is None:
            return CppConsumerKind.HEADER_ONLY
    return CppConsumerKind.CHECKED_ARITHMETIC


def _cpp_system_header_groups(
    profiles: tuple[EmittedProfile, ...],
) -> tuple[CppSystemHeaderGroup, ...]:
    """Collect deterministic extension-specific external-header proxies."""

    groups: dict[str, CppSystemHeaderGroup] = {}
    for profile in profiles:
        for extension_name in profile.used_extensions("cpp"):
            extension = profile.extensions.get(extension_name)
            if extension is None:
                continue
            headers = extension.system_headers_for_backend("cpp")
            if headers:
                groups[extension_name] = CppSystemHeaderGroup(
                    header_name=cpp_system_header_name(extension_name),
                    headers=tuple(sorted(set(headers))),
                )
    return tuple(groups[name] for name in sorted(groups))


def _cpp_profile_model(emitted_profile: EmittedProfile) -> CppProfileRenderModel:
    all_specializations = emitted_profile.specializations("cpp")
    base = _cpp_specializations_for_group(
        all_specializations,
        emitted_profile.extensions,
        None,
    )
    headers = [_cpp_base_header(emitted_profile, all_specializations, base)]
    header_groups = sorted(
        {
            group
            for extension in emitted_profile.extensions.values()
            if (group := cpp_extension_header_group(extension)) is not None
        }
    )
    for header_group in header_groups:
        grouped = _cpp_specializations_for_group(
            all_specializations,
            emitted_profile.extensions,
            header_group,
        )
        if not grouped:
            continue
        headers.append(_cpp_overlay_header(emitted_profile, base, grouped, header_group))
    return CppProfileRenderModel(
        profile_name=emitted_profile.profile.name,
        profile_namespace=identifier_slug(emitted_profile.profile.name),
        profile_family=emitted_profile.profile.family,
        headers=tuple(headers),
        compile_options=cpp_profile_compile_options(
            emitted_profile.profile, emitted_profile.profile_family
        ),
    )


def _cpp_base_header(
    emitted_profile: EmittedProfile,
    all_specializations: Mapping[str, tuple[LoweredSpecialization, ...]],
    base: Mapping[str, tuple[LoweredSpecialization, ...]],
) -> CppProfileHeader:
    emitted_exts = used_extensions(base)
    x86_exts = [
        ext
        for ext in emitted_exts
        if is_width_indexed_register_extension(emitted_profile.extensions.get(ext))
    ]
    sized_exts = cpp_sized_registration_extensions(
        emitted_exts, emitted_profile.extensions
    )
    native_exts = cpp_native_registration_extensions(
        base, emitted_profile.extensions
    )
    registrations = "".join(
        _cpp_registration(ext, emitted_profile.extensions.get(ext))
        for ext in x86_exts
    )
    registrations += _cpp_sized_registration(sized_exts, emitted_profile.extensions)
    registrations += _cpp_native_registration(base, emitted_profile.extensions)
    inferred_registrations = _cpp_inferred_simd_registrations(
        base, emitted_profile.extensions
    )
    registrations += inferred_registrations
    return CppProfileHeader(
        header_group=None,
        compiler_ids=(),
        enable_macro=None,
        includes=(
            (f'#include "{CPP_PROCESSOR_HEADER}"\n' if emitted_profile.processors else "")
            + _cpp_includes(emitted_exts, emitted_profile.extensions)
        ),
        registrations=registrations,
        # The base header declares selectors/wrappers over EVERY specialization
        # of a base-declared primitive so overlay definitions bind to them.
        declarations=tuple(
            CppDeclaredPrimitive(name, all_specializations[name])
            for name in sorted(base)
        ),
        definition_groups=_cpp_definition_groups(base, emitted_profile.extensions),
        guard=_cpp_profile_compile_guard(
            emitted_exts,
            emitted_profile.extensions,
            header_group=None,
        ),
        smoke=_cpp_smoke_instantiations(emitted_profile, base),
        public_support=CppProfilePublicSupport(
            extension_names=tuple(sorted({*x86_exts, *sized_exts, *native_exts})),
            sized_reg_param_extensions=sized_exts,
            has_dataparallel_mappings=bool(inferred_registrations),
        ),
    )


def _cpp_overlay_header(
    emitted_profile: EmittedProfile,
    base: Mapping[str, tuple[LoweredSpecialization, ...]],
    grouped: Mapping[str, tuple[LoweredSpecialization, ...]],
    header_group: str,
) -> CppProfileHeader:
    native_exts = cpp_native_registration_extensions(
        grouped, emitted_profile.extensions
    )
    registrations = _cpp_native_registration(grouped, emitted_profile.extensions)
    overlay_registrations = _cpp_overlay_fixed_registrations(
        grouped,
        emitted_profile.extensions,
        header_group,
    )
    registrations += overlay_registrations
    system_header_includes = _cpp_system_header_includes(
        used_extensions(grouped),
        emitted_profile.extensions,
    )
    return CppProfileHeader(
        header_group=header_group,
        compiler_ids=tuple(
            sorted(
                {
                    compiler_id
                    for extension_name in used_extensions(grouped)
                    for compiler_id in cpp_extension_compiler_ids(
                        emitted_profile.extensions.get(extension_name)
                    )
                }
            )
        ),
        enable_macro=f"TSL_ENABLE_{header_group.upper()}",
        includes=(
            "\n".join(system_header_includes) + "\n"
            if system_header_includes
            else None
        ),
        registrations=registrations,
        declarations=tuple(
            CppDeclaredPrimitive(name, grouped[name])
            for name in sorted(grouped)
            if name not in base
        ),
        definition_groups=_cpp_definition_groups(
            grouped, emitted_profile.extensions
        ),
        guard=_cpp_profile_compile_guard(
            used_extensions(grouped),
            emitted_profile.extensions,
            header_group=header_group,
        ),
        smoke=_cpp_smoke_instantiations(emitted_profile, grouped),
        public_support=CppProfilePublicSupport(
            extension_names=native_exts,
            sized_reg_param_extensions=(),
            has_dataparallel_mappings=bool(overlay_registrations),
            dataparallel_policy_name=(
                f"{header_group}_fixed" if overlay_registrations else None
            ),
            dataparallel_mask_namespace=(
                f"{header_group}_mask" if overlay_registrations else None
            ),
        ),
    )


def _cpp_profile_compile_guard(
    emitted_exts: tuple[str, ...],
    extensions: Mapping[str, Extension],
    *,
    header_group: str | None,
) -> CppProfileCompileGuard | None:
    guards = tuple(
        capability
        for capability in cpp_extensions_compiler_capabilities(
            emitted_exts, extensions
        )
        if capability.header_group == header_group
    )
    if not guards:
        return None
    return CppProfileCompileGuard(
        condition=cpp_compiler_capability_condition(guards),
        diagnostic="; ".join(
            cpp_compiler_capability_diagnostic(guard) for guard in guards
        ),
    )


def _cpp_definition_groups(
    by_primitive: Mapping[str, tuple[LoweredSpecialization, ...]],
    extensions: Mapping[str, Extension],
) -> tuple[CppDefinitionGroup, ...]:
    """Group primitive definitions under target-extension conditions."""

    groups: list[CppDefinitionGroup] = []
    for name in sorted(by_primitive):
        by_condition: dict[str | None, list[LoweredSpecialization]] = {}
        for specialization in by_primitive[name]:
            condition = _cpp_specialization_availability_condition(
                specialization,
                extensions,
            )
            by_condition.setdefault(condition, []).append(specialization)
        groups.extend(
            CppDefinitionGroup(name, condition, tuple(by_condition[condition]))
            for condition in sorted(by_condition, key=lambda value: value or "")
        )
    return tuple(groups)


def _cpp_specialization_availability_condition(
    specialization: LoweredSpecialization,
    extensions: Mapping[str, Extension],
) -> str | None:
    names = [specialization.extension_name]
    if specialization.target is not None:
        names.append(specialization.target.extension_isa)
    conditions = sorted(
        {
            condition
            for name in names
            for condition in (
                cpp_extension_availability_condition(extensions.get(name)),
            )
            if condition is not None
        }
    )
    return " && ".join(conditions) if conditions else None


def _cpp_smoke_instantiations(
    emitted_profile: EmittedProfile,
    by_primitive: Mapping[str, tuple[LoweredSpecialization, ...]],
) -> tuple[CppSmokeInstantiation, ...]:
    """Address-take every emitted wrapper instantiation so the profile's bodies
    are fully compiled (with the profile's ISA flags), not merely parsed."""

    instantiations: list[CppSmokeInstantiation] = []
    available_specializations = frozenset(
        (
            specialization.source_primitive_name,
            specialization.extension_name,
            specialization.type_tag,
        )
        for specializations in by_primitive.values()
        for specialization in specializations
    )
    for name in sorted(by_primitive):
        specs = by_primitive[name]
        first = specs[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            first.result_kind,
            first.param_kinds,
        ):
            # A free function (`allocate`/`deallocate`) is not a template — address-take it
            # directly (once), so its body is compiled under the profile's flags.
            instantiations.append(
                CppSmokeInstantiation(
                    symbol=f"tsl::{name}",
                    template_arguments=(),
                    condition=None,
                    lane_count=None,
                    target_lane_count=None,
                )
            )
            continue
        varying = varying_positions(specs)
        for spec in specs:
            if spec.uses_sized_vector:
                # A MONOMORPHIZED sized slot (numeric `lane_parameter`) only has that one concrete
                # instantiation — exercise it there. A `LANES`-parametric slot is exercised at 16
                # lanes: the sized substrate requires every vector's total width be a multiple of
                # 128 bits, and 16 * 8 (the narrowest lane type) = 128 — so 16 keeps BOTH the source
                # AND a width-changing lane-preserving target (e.g. a `cast` i16->i8) a whole number
                # of 128-bit registers, where a per-type `128 / typebits` would not.
                smoke_lanes = (
                    int(spec.lane_parameter)
                    if spec.lane_parameter and spec.lane_parameter.isdigit()
                    else 16
                )
                vec = _cpp_sized_vector_type(
                    spec.base_type_spelling,
                    spec.extension_name,
                    smoke_lanes,
                )
            else:
                smoke_lanes = 8
                vec = f"tsl::simd<{spec.base_type_spelling}, tsl::{spec.extension_name}>"
            # A sized-vector representation-change target is instantiated at a concrete lane count
            # matching the source's. A lane-PRESERVING target (cast/reinterpret, load_convert_up)
            # keeps the same count; a WINDOWING convert's count scales by the byte ratio — computed
            # from the source/target type widths (e.g. i8->i16 at 8 lanes -> 4), matching the impl
            # that deduces LANES from the source. Computed from typed widths, not a string rewrite.
            target_lanes: int | None = None
            if spec.target is None:
                target_spelling = None
            elif spec.target.uses_sized_vector:
                target_lanes = (
                    DEFAULT_SUPPORT_POLICY.windowed_lane_count(
                        spec.type_tag, spec.target.base_tag, smoke_lanes
                    )
                    if spec.target.windowed
                    else smoke_lanes
                )
                target_spelling = _cpp_sized_vector_type(
                    spec.target.base_spelling,
                    spec.target.extension_isa,
                    target_lanes,
                )
            else:
                target_spelling = spec.target.vector_spelling
            leading_arguments = (
                [vec]
                + ([target_spelling] if target_spelling else [])
                + [
                    _cpp_type_param_smoke_vector(
                        emitted_profile,
                        spec,
                        param,
                        smoke_lanes,
                        available_specializations,
                    )
                    for param in spec.type_params
                ]
                + [value for _, value in spec.axis]
            )
            trailing_arguments = [default for _, _, default in spec.generic_params] + [
                _cpp_concrete_arg_type(vec, spec.param_kinds[i]) for i in varying
            ]
            for immediate_arguments in _cpp_smoke_immediate_arguments(spec):
                instantiations.append(
                    CppSmokeInstantiation(
                        symbol=f"tsl::{name}",
                        template_arguments=(
                            *leading_arguments,
                            *immediate_arguments,
                            *trailing_arguments,
                        ),
                        condition=_cpp_specialization_availability_condition(
                            spec,
                            emitted_profile.extensions,
                        ),
                        lane_count=smoke_lanes,
                        target_lane_count=target_lanes,
                    )
                )
    return tuple(instantiations)


def _cpp_smoke_immediate_arguments(
    spec: LoweredSpecialization,
) -> tuple[tuple[str, ...], ...]:
    """Immediate arguments that together compile each compile-time branch."""

    if spec.immediate is None:
        return ((),)
    if any(
        precondition.kind
        is LoweredArithmeticPreconditionKind.INTEGER_IMMEDIATE_NONZERO
        for precondition in spec.arithmetic_preconditions
    ):
        return (("1",),)
    operation = spec.primitive_semantics.operation
    if operation is not None and operation.binding(OperandRole.SCALE) is not None:
        # Zero takes the portable branch, the element size the native one.
        return (("0",), (str(scalar_byte_width_or_default(spec.type_tag)),))
    return (("0",),)


def _cpp_specializations_for_group(
    by_primitive: Mapping[str, tuple[LoweredSpecialization, ...]],
    extensions: Mapping[str, Extension],
    header_group: str | None,
) -> dict[str, tuple[LoweredSpecialization, ...]]:
    grouped: dict[str, tuple[LoweredSpecialization, ...]] = {}
    for primitive, specializations in by_primitive.items():
        selected = tuple(
            specialization
            for specialization in specializations
            if cpp_extension_header_group(extensions.get(specialization.extension_name))
            == header_group
        )
        if selected:
            grouped[primitive] = selected
    return grouped


def _cpp_type_param_smoke_vector(
    emitted_profile: EmittedProfile,
    spec: LoweredSpecialization,
    param: LoweredTypeParam,
    smoke_lanes: int,
    available_specializations: frozenset[tuple[str, str, str]],
) -> str:
    base = param.base_type_binding_spelling or spec.base_type_spelling
    base_tag = param.base_type_binding or spec.type_tag
    scalar = scalar_type_info(base_tag)
    if "vidx" in spec.param_kinds and scalar is not None and scalar.floating:
        # Native indexed intrinsics accept only integer index registers.
        base = f"int{scalar.bit_width}_t"
        base_tag = signed_of(base_tag)
    extensions_by_isa = {
        extension.isa_name: extension
        for extension in sorted(
            emitted_profile.extensions.values(),
            key=lambda extension: extension.name,
        )
    }
    source_extension = extensions_by_isa.get(spec.extension_name)
    candidates = sorted(
        extensions_by_isa.values(),
        key=lambda extension: (
            extension.isa_name != spec.extension_name,
            not (
                extension.is_unconditional_implementation_fallback
                and DEFAULT_SUPPORT_POLICY.uses_sized_vector(extension)
            ),
            not extension.is_unconditional_implementation_fallback,
            extension.isa_name,
        ),
    )
    extension = next(
        (
            candidate
            for candidate in candidates
            if all(
                (bound, candidate.isa_name, base_tag)
                in available_specializations
                for bound in param.bounds
            )
        ),
        source_extension,
    )
    if extension is None:
        return f"tsl::simd<{base}, tsl::{spec.extension_name}>"
    if DEFAULT_SUPPORT_POLICY.uses_sized_vector(extension):
        lanes = (
            DEFAULT_SUPPORT_POLICY.lane_count(source_extension, spec.type_tag)
            if source_extension is not None
            else None
        )
        return _cpp_sized_vector_type(
            base,
            extension.isa_name,
            max(16, smoke_lanes if lanes is None else lanes),
        )
    return f"tsl::simd<{base}, tsl::{extension.isa_name}>"


def _cpp_concrete_arg_type(vec: str, kind: str) -> str:
    """The concrete dispatch-argument type for an overloaded wrapper instantiation."""

    if kind == "v":
        return f"{vec}::register_type"
    if kind == "m":
        return f"{vec}::mask_type"
    if kind in DEFAULT_SUPPORT_POLICY.byte_pointer_kinds:
        return CPP_SIGNATURE_TYPES.parameter_type(kind)
    if DEFAULT_SUPPORT_POLICY.is_const_pointer_kind(kind):
        return f"{vec}::base_type const *"
    if DEFAULT_SUPPORT_POLICY.is_mutable_pointer_kind(kind):
        return f"{vec}::base_type *"
    if kind in {"s[]", DEFAULT_SUPPORT_POLICY.lane_list_kind}:
        return f"::tsl::array_param<{vec}>::type"
    return f"{vec}::base_type"


def _cpp_sized_vector_type(base_spelling: str, extension_name: str, lanes: int) -> str:
    return f"tsl::simd<{base_spelling}, tsl::{extension_name}<{lanes}>>"


__all__ = (
    "CppDeclaredPrimitive",
    "CppDefinitionGroup",
    "CppProfileCompileGuard",
    "CppProfileHeader",
    "CppProfileRenderModel",
    "CppProjectRenderModel",
    "CppSmokeInstantiation",
    "cpp_project_render_model",
)
