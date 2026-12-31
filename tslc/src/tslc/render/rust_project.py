"""Render generated Rust project artifacts."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from tslc.backend.emitted_profile import (
    EmittedProfile,
    used_extensions,
)
from tslc.backend.rust import RustBackend
from tslc.backend.rust_algorithm import (
    rust_algorithm_family_module,
    rust_algorithm_module_declaration,
    rust_algorithm_root_module,
    rust_algorithm_support_module,
)
from tslc.backend.rust_algorithm_facade import (
    rust_algorithm_facade_child_modules,
    rust_algorithm_facade_root_module,
)
from tslc.backend.rust_algorithm_plan import (
    RustAlgorithmPlan,
    RustAlgorithmProfilePlan,
)
from tslc.backend.rust_api_model import RustFacadePlan
from tslc.backend.rust_benchmark_context import (
    RUST_BENCHMARK_CODEGEN_CONTRACT,
    RUST_BENCHMARK_POLICY_SCHEMA_VERSION,
    RUST_POLICY_CONSUMPTION_SCHEMA_VERSION,
)
from tslc.backend.rust_dispatch import RustDispatchPlan
from tslc.backend.rust_documentation import rust_checked_api_examples
from tslc.backend.rust_names import rust_primitive_tag_name
from tslc.backend.rust_package import (
    DEFAULT_RUST_PACKAGE_CONFIG,
    RustPackageConfig,
)
from tslc.backend.rust_policy_selection import (
    RustPolicySelectionPlan,
)
from tslc.backend.rust_processor import rust_processor_name, rust_processor_table
from tslc.backend.rust_public_api import (
    rust_fallback_profile_reexport_declaration,
    rust_public_api_manifest,
    rust_root_declaration_holes,
    rust_selected_profile_reexport_declaration,
)
from tslc.backend.rust_static_selection import (
    RustStaticProfileSelection,
    RustStaticSelectionPlan,
)
from tslc.backend.rust_static_public_declarations import (
    rust_static_declaration_holes,
)
from tslc.backend.rust_vectors import rust_registrations, rust_vector_registrations
from tslc.backend.target_capability import rust_arch_module
from tslc.benchmark.planner import BENCHMARK_PROTOCOL_VERSION
from tslc.catalog.model import Extension
from tslc.catalog.target_families import ProfileFamilyCapability
from tslc.compiler_assets import RenderAssets
from tslc.lower.lowerer import LoweredSpecialization
from tslc.output.artifacts import Artifact
from tslc.render._common import slug, text
from tslc.render.rust_benchmark_layout import (
    RustBenchmarkLayoutPlan,
)
from tslc.render.rust_facade import rust_facade_sources
from tslc.render.rust_dispatch import (
    rust_dispatch_external_test,
    rust_dispatch_module,
    rust_runtime_profile_cfg,
)
from tslc.render.rust_policy_consumption import (
    RustPolicyConsumptionRenderPlan,
    RustPolicyConsumptionRenderProfile,
)
from tslc.render.rust_static_selection import (
    rust_cfg_all,
    rust_static_fallback_cfg,
    rust_static_profile_cfg,
)


def _rust_artifacts(
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
    *,
    media_type: str,
    selection_plan: RustPolicySelectionPlan,
    static_selection_plan: RustStaticSelectionPlan,
    algorithm_plan: RustAlgorithmPlan,
    facade_plan: RustFacadePlan,
    dispatch_plan: RustDispatchPlan,
    consumption_plan: RustPolicyConsumptionRenderPlan,
    benchmark_layout_plan: RustBenchmarkLayoutPlan,
    package_config: RustPackageConfig = DEFAULT_RUST_PACKAGE_CONFIG,
) -> list[Artifact]:
    """Render compiler-owned plans that were finalized for this artifact pass."""

    emitted_names = {profile.profile.name for profile in profiles}
    if {profile.profile_name for profile in algorithm_plan.profiles} != emitted_names:
        raise ValueError("Rust algorithm plan does not match the project profiles")
    if any(
        entry.profile.profile_name not in emitted_names
        for entry in consumption_plan.profiles
    ):
        raise ValueError("Rust policy consumption plan is foreign to the project")
    policy_profiles = consumption_plan.profiles
    if tuple(
        profile.profile_name for profile in benchmark_layout_plan.profiles
    ) != tuple(profile.profile.name for profile in profiles):
        raise ValueError("Rust benchmark layout plan does not match the project")
    facade_sources = rust_facade_sources(facade_plan, assets)
    artifacts = [
        text(
            "rust/build.rs",
            assets.fill(
                "rust_build.rs",
                default_debug_assertions=str(
                    RUST_BENCHMARK_CODEGEN_CONTRACT.debug_assertions
                ).lower(),
                default_overflow_checks=str(
                    RUST_BENCHMARK_CODEGEN_CONTRACT.overflow_checks
                ).lower(),
                default_lto=str(RUST_BENCHMARK_CODEGEN_CONTRACT.lto).lower(),
                default_codegen_units=str(
                    RUST_BENCHMARK_CODEGEN_CONTRACT.codegen_units
                ),
                default_incremental=str(
                    RUST_BENCHMARK_CODEGEN_CONTRACT.incremental
                ).lower(),
                benchmark_codegen_contract=RUST_BENCHMARK_CODEGEN_CONTRACT.identity,
                policy_modules=_rust_build_policy_modules(policy_profiles),
                policy_profiles=_rust_build_policy_profiles(policy_profiles),
                processors=rust_processor_table(
                    profiles[0].processors if profiles else ()
                ),
            ),
            media_type=media_type,
        ),
        text(
            "rust/src/tsl_core.rs",
            _rust_core(assets),
            media_type=media_type,
        ),
        text(
            "rust/src/tsl_core/memory.rs",
            assets.text("tsl_core_memory.rs"),
            media_type=media_type,
        ),
        text(
            "rust/src/tsl_core/scalar.rs",
            _rust_core_scalar(profiles, assets),
            media_type=media_type,
        ),
        text(
            "rust/src/tsl_core/mask.rs",
            assets.text("tsl_core_mask.rs"),
            media_type=media_type,
        ),
        text(
            "rust/src/tsl_core/io.rs",
            assets.text("tsl_core_io.rs"),
            media_type=media_type,
        ),
        text(
            "rust/src/tsl_algorithm.rs",
            rust_algorithm_facade_root_module(assets),
            media_type=media_type,
        ),
        *(
            text(
                f"rust/src/tsl_algorithm/{module.module_name}.rs",
                module.content,
                media_type=media_type,
            )
            for module in rust_algorithm_facade_child_modules(assets)
        ),
        text(
            "rust/src/tsl_facade.rs",
            facade_sources.module,
            media_type=media_type,
        ),
        *(
            text(
                f"rust/src/tsl_facade/{module.name}.rs",
                module.source,
                media_type=media_type,
            )
            for module in facade_sources.selection_modules
        ),
        text(
            "rust/src/tsl_rust_cpu_identity.rs",
            assets.text("tsl_rust_cpu_identity.rs"),
            media_type=media_type,
        ),
        text(
            "rust/tsl_rust_policy_json.rs",
            assets.text("tsl_rust_policy_json.rs"),
            media_type=media_type,
        ),
        text(
            "rust/tsl_rust_variant_policy.rs",
            assets.text("tsl_rust_variant_policy.rs"),
            media_type=media_type,
        ),
        text(
            "rust/tsl_rust_variant_policy_protocol.rs",
            assets.fill(
                "tsl_rust_variant_policy_protocol.rs",
                descriptor_schema_version=str(
                    RUST_POLICY_CONSUMPTION_SCHEMA_VERSION
                ),
                policy_schema_version=str(RUST_BENCHMARK_POLICY_SCHEMA_VERSION),
                benchmark_protocol_version=str(BENCHMARK_PROTOCOL_VERSION),
            ),
            media_type=media_type,
        ),
        text(
            "rust/tsl_rust_variant_policy_validation.rs",
            assets.text("tsl_rust_variant_policy_validation.rs"),
            media_type=media_type,
        ),
        # Ship the formatter config at the crate root so `rustfmt`/`cargo fmt` finds it and the
        # generated crate is self-contained.
        text("rust/rustfmt.toml", assets.text("rustfmt.toml"), media_type=media_type),
        text(
            "rust/public-api.json",
            rust_public_api_manifest(
                profiles,
                static_selection_plan,
                algorithm_plan,
                facade_plan,
                dispatch_plan,
            ).serialize(),
            media_type="application/json",
        ),
    ]
    dispatch = rust_dispatch_module(dispatch_plan, assets)
    if dispatch:
        artifacts.append(
            text(
                "rust/src/tsl_dispatch.rs",
                dispatch,
                media_type=media_type,
            )
        )
        artifacts.append(
            text(
                "rust/tests/runtime_dispatch.rs",
                rust_dispatch_external_test(dispatch_plan, assets),
                media_type=media_type,
            )
        )
    for emitted_profile in profiles:
        algorithm_profile = algorithm_plan.profile(emitted_profile.profile.name)
        if algorithm_profile is None:
            raise ValueError("Rust project rendering requires algorithm profiles")
        benchmark_layout = benchmark_layout_plan.profile(emitted_profile.profile.name)
        if benchmark_layout is None:
            raise ValueError("Rust project rendering requires benchmark layout profiles")
        policy_selection = selection_plan.profile(emitted_profile.profile.name)
        if policy_selection is None:
            raise ValueError(
                "Rust project rendering requires complete policy-selection profiles"
            )
        consumption = consumption_plan.profile(emitted_profile.profile.name)
        capability = emitted_profile.profile_family or ProfileFamilyCapability(
            emitted_profile.profile.family
        )
        backend = RustBackend(
            feature_spellings=emitted_profile.profile.feature_spellings("rust"),
            emit_target_features=capability.backend("rust").feature_flags,
            policy_selection=policy_selection,
            deferred_policy_mapping_file=(
                consumption.names.materialized_mapping_file
                if consumption is not None
                else None
            ),
        )
        by_primitive = emitted_profile.specializations("rust")
        registrations = rust_registrations(by_primitive, emitted_profile.extensions)
        internal = "\n\n".join(
            rendered
            for name in sorted(by_primitive)
            if (rendered := backend.render_primitive_internal(name, by_primitive[name]))
        )
        public = "\n\n".join(
            backend.render_primitive_public(name, by_primitive[name])
            for name in sorted(by_primitive)
        )
        bodies = "\n\n".join(
            part
            for part in (
                backend.render_primitive_module(internal),
                public,
                backend.render_implementation_state_queries(by_primitive),
            )
            if part
        )
        # Arch modules are imported for intrinsic constants left verbatim in bodies.
        # Intrinsics themselves stay fully qualified by lowering.
        arch_use = _rust_arch_use(
            used_extensions(by_primitive), emitted_profile.extensions
        )
        static_selection = static_selection_plan.profile(
            emitted_profile.profile.name
        )
        static_module_cfg = (
            rust_static_profile_cfg(static_selection)
            if static_selection is not None
            else "any()"
        )
        runtime_module_cfg = rust_runtime_profile_cfg(
            dispatch_plan,
            emitted_profile.profile.name,
        )
        module_cfg = (
            static_module_cfg
            if runtime_module_cfg is None
            else f"any({static_module_cfg}, {runtime_module_cfg})"
        )
        content = assets.fill(
            "rust_profile_module.rs.tmpl",
            module_cfg_attr=f"#![cfg({module_cfg})]",
            arch_use=arch_use,
            profile_metadata=assets.fill(
                "rust_profile_metadata.rs.tmpl",
                profile_name=json.dumps(slug(emitted_profile.profile.name)),
                profile_family=json.dumps(emitted_profile.profile.family),
                processor_name=rust_processor_name(emitted_profile.processors),
            ).rstrip(),
            registrations=registrations,
            bodies=bodies,
            algorithm=(
                rust_algorithm_module_declaration(algorithm_profile)
                if algorithm_profile.supported
                else ""
            ),
        )
        artifacts.append(
            text(
                f"rust/src/tsl_{slug(emitted_profile.profile.name)}.rs",
                content,
                media_type=media_type,
            )
        )
        if algorithm_profile.supported:
            artifacts.extend(
                _rust_profile_algorithm_artifacts(
                    f"rust/src/tsl_{slug(emitted_profile.profile.name)}",
                    algorithm_profile,
                    assets,
                    media_type=media_type,
                )
            )
        artifacts.append(
            text(
                f"rust/benches/{benchmark_layout.benchmark_target}.rs",
                assets.fill(
                    "rust_benchmark_main.rs.tmpl",
                    profile_slug=benchmark_layout.profile_slug,
                ),
                media_type=media_type,
            )
        )

    fallback_by_primitive = (
        static_selection_plan.fallback_module.specializations_by_primitive()
    )
    fallback_extensions = static_selection_plan.fallback_module.extensions_by_name()
    fallback_backend = RustBackend(emit_target_features=False)
    fallback_internal = "\n\n".join(
        rendered
        for name in sorted(fallback_by_primitive)
        if (
            rendered := fallback_backend.render_primitive_internal(
                name, fallback_by_primitive[name]
            )
        )
    )
    fallback_public = "\n\n".join(
        fallback_backend.render_primitive_public(
            name, fallback_by_primitive[name]
        )
        for name in sorted(fallback_by_primitive)
    )
    fallback_bodies = "\n\n".join(
        part
        for part in (
            fallback_backend.render_primitive_module(fallback_internal),
            fallback_public,
            fallback_backend.render_implementation_state_queries(
                fallback_by_primitive
            ),
        )
        if part
    )
    fallback_content = assets.fill(
        "rust_profile_module.rs.tmpl",
        module_cfg_attr="",
        arch_use=_rust_arch_use(
            used_extensions(fallback_by_primitive), fallback_extensions
        ),
        profile_metadata=assets.fill(
            "rust_profile_metadata.rs.tmpl",
            profile_name=json.dumps(
                static_selection_plan.fallback_module.metadata_profile_name
            ),
            profile_family=json.dumps(
                static_selection_plan.fallback_module.metadata_profile_family
            ),
            processor_name=rust_processor_name(
                profiles[0].processors if profiles else ()
            ),
        ).rstrip(),
        registrations=rust_registrations(
            fallback_by_primitive, fallback_extensions
        ),
        bodies=fallback_bodies,
        algorithm=(
            rust_algorithm_module_declaration(algorithm_plan.fallback)
            if algorithm_plan.fallback.supported
            else ""
        ),
    )
    artifacts.append(
        text(
            "rust/src/tsl_target_fallback.rs",
            fallback_content,
            media_type=media_type,
        )
    )
    if algorithm_plan.fallback.supported:
        artifacts.extend(
            _rust_profile_algorithm_artifacts(
                "rust/src/tsl_target_fallback",
                algorithm_plan.fallback,
                assets,
                media_type=media_type,
            )
        )

    artifacts.append(
        text(
            "rust/src/lib.rs",
            _rust_lib(
                profiles,
                static_selection_plan,
                facade_plan,
                dispatch_plan,
                assets,
            ),
            media_type=media_type,
        )
    )
    artifacts.append(
        text(
            "rust/src/tsl_documentation.rs",
            _rust_documentation_module(profiles, assets),
            media_type=media_type,
        )
    )
    artifacts.append(
        text(
            "rust/Cargo.toml",
            _rust_cargo(
                benchmark_layout_plan,
                assets,
                package_config,
            ),
            media_type=media_type,
        )
    )
    artifacts.append(
        text(
            f"rust/{package_config.readme}",
            assets.fill(
                "rust_readme.md.tmpl",
                package_name=package_config.name,
                documentation_url=package_config.documentation,
                repository_url=package_config.repository,
            ),
            media_type="text/markdown",
        )
    )
    artifacts.append(
        text(
            "rust/tests/smoke.rs",
            assets.text("rust_smoke.rs"),
            media_type=media_type,
        )
    )
    return artifacts


def _rust_profile_algorithm_artifacts(
    profile_path: str,
    plan: RustAlgorithmProfilePlan,
    assets: RenderAssets,
    *,
    media_type: str,
) -> tuple[Artifact, ...]:
    """Render one profile and fallback through the same private module layout."""

    return (
        text(
            f"{profile_path}/algo.rs",
            rust_algorithm_root_module(plan),
            media_type=media_type,
        ),
        text(
            f"{profile_path}/algo/support.rs",
            rust_algorithm_support_module(plan),
            media_type=media_type,
        ),
        *(
            text(
                f"{profile_path}/algo/{family.module_name}.rs",
                rust_algorithm_family_module(family, assets),
                media_type=media_type,
            )
            for family in plan.family_modules
        ),
    )


def _rust_core(assets: RenderAssets) -> str:
    return f'{assets.fill("tsl_core.rs", **rust_static_declaration_holes()).rstrip()}\n'


def _rust_core_scalar(
    profiles: Sequence[EmittedProfile], assets: RenderAssets
) -> str:
    scalar = assets.text("tsl_core_scalar.rs").rstrip()
    register_impls = _rust_valid_bit_pattern_impls(profiles)
    return (
        f"{scalar}\n\n{register_impls}\n"
        if register_impls
        else f"{scalar}\n"
    )


def _rust_valid_bit_pattern_impls(profiles: Sequence[EmittedProfile]) -> str:
    """Render destination-validity proofs from typed vector registrations."""

    registers: set[tuple[str, str]] = set()
    for emitted_profile in profiles:
        by_primitive = emitted_profile.specializations("rust")
        for registration in rust_vector_registrations(
            by_primitive, emitted_profile.extensions
        ):
            extension = emitted_profile.extensions.get(registration.extension_name)
            arch = rust_arch_module(extension)
            if arch is not None:
                registers.add((arch, registration.register_spelling))
    lines: list[str] = []
    for arch, spelling in sorted(registers):
        lines.extend(
            (
                f'#[cfg(target_arch = "{arch}")]',
                "// SAFETY: Rust SIMD registers accept every bit pattern; the typed",
                "// registration plan supplies only concrete register types.",
                f"unsafe impl ValidBitPattern for {spelling} {{}}",
            )
        )
    return "\n".join(lines)


def _rust_arch_use(
    emitted_exts: Sequence[str],
    extensions: Mapping[str, Extension],
) -> str:
    modules = {
        module
        for ext in emitted_exts
        if (extension := extensions.get(ext)) is not None
        if (module := rust_arch_module(extension)) is not None
    }
    if not modules:
        return ""
    lines = [
        "#[allow(unused_imports)]",
        *(f"use core::arch::{module}::*;" for module in sorted(modules)),
    ]
    return "\n".join(lines) + "\n"


def _rust_lib(
    profiles: tuple[EmittedProfile, ...],
    static_selection_plan: RustStaticSelectionPlan,
    facade_plan: RustFacadePlan,
    dispatch_plan: RustDispatchPlan,
    assets: RenderAssets,
) -> str:
    # `non_upper_case_globals` is allowed so an `sImm` immediate can keep its corpus name
    # as a lowercase const-generic, matching the body that uses it.
    primitive_tags = _rust_primitive_tags(profiles, assets)
    profile_slugs = tuple(
        slug(selection.profile_name)
        for selection in static_selection_plan.profiles
    )
    profile_modules = "\n\n".join(
        _rust_lib_profile_module(
            profile_slug,
            selection,
            dispatch_plan,
            assets,
        )
        for profile_slug, selection in zip(
            profile_slugs, static_selection_plan.profiles, strict=True
        )
    )
    fallback_cfg = rust_static_fallback_cfg(static_selection_plan)
    fallback_module = assets.fill(
        "rust_lib_profile.rs.tmpl",
        profile_slug="target_fallback",
        module_cfg_attr="",
        selected_profile_cfg=rust_cfg_all("not(doc)", fallback_cfg),
        profile_export=(
            rust_fallback_profile_reexport_declaration(
                static_selection_plan
            ).render_head()
            + ";"
        ),
        runtime_private_module="",
    ).rstrip()
    profile_modules = "\n\n".join(
        part for part in (profile_modules, fallback_module) if part
    )
    selections_by_name = {
        selection.profile_name: selection
        for selection in static_selection_plan.profiles
    }
    benchmark_modules = "\n\n".join(
        assets.fill(
            "rust_lib_benchmark_profile.rs.tmpl",
            profile_slug=slug(profile.profile.name),
            selected_profile_cfg=rust_cfg_all(
                "tsl_variant_benchmarks",
                (
                    rust_static_profile_cfg(selection)
                    if (
                        selection := selections_by_name.get(profile.profile.name)
                    )
                    is not None
                    else fallback_cfg
                ),
            ),
        ).rstrip()
        for profile in profiles
    )
    return assets.fill(
        "rust_lib.rs.tmpl",
        **rust_root_declaration_holes(facade_plan),
        checked_api_examples=rust_checked_api_examples(profiles),
        primitive_tags=(f"{primitive_tags}\n\n" if primitive_tags else ""),
        profile_modules=profile_modules,
        benchmark_modules=benchmark_modules,
        runtime_dispatch_module=(
            '#[cfg(feature = "runtime-dispatch")]\n'
            "#[doc(hidden)]\n"
            "mod tsl_dispatch;\n"
            '#[cfg(feature = "runtime-dispatch")]\n'
            "#[doc(inline)]\n"
            "pub use tsl_dispatch::{algorithms, ops, Dispatcher};"
            if dispatch_plan.slots
            else ""
        ),
    )


def _rust_lib_profile_module(
    profile_slug: str,
    selection: RustStaticProfileSelection,
    dispatch_plan: RustDispatchPlan,
    assets: RenderAssets,
) -> str:
    selected_cfg = rust_static_profile_cfg(selection)
    runtime_cfg = rust_runtime_profile_cfg(dispatch_plan, selection.profile_name)
    runtime_private_module = (
        ""
        if runtime_cfg is None
        else (
            f"#[cfg(all({runtime_cfg}, not({selected_cfg})))]\n"
            "#[doc(hidden)]\n"
            f"mod tsl_{profile_slug};"
        )
    )
    return assets.fill(
        "rust_lib_profile.rs.tmpl",
        profile_slug=profile_slug,
        module_cfg_attr=f"#[cfg({selected_cfg})]",
        selected_profile_cfg=rust_cfg_all("not(doc)", selected_cfg),
        profile_export=(
            rust_selected_profile_reexport_declaration(selection).render_head()
            + ";"
        ),
        runtime_private_module=runtime_private_module,
    ).rstrip()


def _rust_documentation_module(
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
) -> str:
    """Render one architecture-neutral rustdoc facade from all emitted profiles."""

    by_primitive: dict[str, list[LoweredSpecialization]] = {}
    for emitted_profile in profiles:
        for primitive_name, specializations in sorted(
            emitted_profile.specializations("rust").items()
        ):
            by_primitive.setdefault(primitive_name, []).extend(specializations)
    backend = RustBackend(emit_target_features=False)
    bodies = "\n\n".join(
        backend.render_documentation_api(
            primitive_name,
            tuple(by_primitive[primitive_name]),
        )
        for primitive_name in sorted(by_primitive)
    )
    return assets.fill(
        "rust_documentation.rs.tmpl",
        bodies=f"\n\n{bodies}" if bodies else "",
    )


def _rust_primitive_tags(
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
) -> str:
    names = sorted(
        {
            primitive
            for emitted_profile in profiles
            for primitive in emitted_profile.specializations("rust")
        }
    )
    if not names:
        return ""
    declarations = "\n".join(
        f"    pub struct {rust_primitive_tag_name(name)};" for name in names
    )
    return assets.fill(
        "rust_primitive_tags.rs.tmpl",
        declarations=f"\n{declarations}",
    ).rstrip()


def _rust_build_policy_profiles(
    profiles: tuple[RustPolicyConsumptionRenderProfile, ...],
) -> str:
    if not profiles:
        return "&[]"
    entries = [
        (
            "tsl_rust_variant_policy::GeneratedProfile {",
            f"    name: {json.dumps(entry.profile.profile_name)},",
            f"    family: {json.dumps(entry.profile.profile_family)},",
            "    target_arch: "
            f"{json.dumps(entry.static_selection.requirement.target_arch)},",
            "    target_features: &["
            + ", ".join(
                json.dumps(feature)
                for feature in entry.static_selection.requirement.target_features
            )
            + "],",
            "    higher_priority_requirements: &["
            + ", ".join(
                "tsl_rust_variant_policy::GeneratedTargetRequirement { "
                f"target_arch: {json.dumps(requirement.target_arch)}, "
                "target_features: &["
                + ", ".join(
                    json.dumps(feature)
                    for feature in requirement.target_features
                )
                + "] }"
                for requirement in entry.static_selection.higher_priority_requirements
            )
            + "],",
            "    descriptor_relative_path: "
            f'"{entry.names.descriptor_path}",',
            "    descriptor: "
            f'include_str!("{entry.names.descriptor_path}"),',
            "    mappings: "
            f"tsl_rust_policy_data_{entry.names.profile_slug}::MAPPINGS,",
            "    materialized_mapping_file: "
            f'"{entry.names.materialized_mapping_file}",',
            "    required_rustflags: &["
            + ", ".join(
                json.dumps(flag)
                for flag in RUST_BENCHMARK_CODEGEN_CONTRACT.policy_rustflags_for(
                    entry.profile.required_features
                )
            )
            + "],",
            "    required_incremental_environment: "
            + json.dumps(
                RUST_BENCHMARK_CODEGEN_CONTRACT.policy_incremental_environment
            )
            + ",",
            "}",
        )
        for entry in profiles
    ]
    if len(entries) == 1:
        return "&[" + "\n".join(entries[0]) + "]"
    return "&[\n" + "\n".join(
        "\n".join(f"    {line}" for line in entry[:-1]) + "\n    },"
        for entry in entries
    ) + "\n]"


def _rust_build_policy_modules(
    profiles: tuple[RustPolicyConsumptionRenderProfile, ...],
) -> str:
    return "\n".join(
        "\n".join(
            (
                f'#[path = "{entry.names.mapping_source_path}"]',
                f"mod tsl_rust_policy_data_{entry.names.profile_slug};",
            )
        )
        for entry in profiles
    )


def _rust_cargo(
    benchmark_layout_plan: RustBenchmarkLayoutPlan,
    assets: RenderAssets,
    package_config: RustPackageConfig,
) -> str:
    features = ["default = []", "std = []", 'runtime-dispatch = ["std"]']
    bench_targets = "\n\n".join(
        assets.fill(
            "rust_benchmark_target.toml.tmpl",
            profile_slug=profile.profile_slug,
            benchmark_target=profile.benchmark_target,
        ).rstrip()
        for profile in benchmark_layout_plan.profiles
    )
    return assets.fill(
        "rust_cargo.toml.tmpl",
        package_name=json.dumps(package_config.name),
        package_version=json.dumps(package_config.version),
        package_description=json.dumps(package_config.description),
        package_edition=json.dumps(package_config.edition),
        rust_version=json.dumps(package_config.rust_version),
        package_license=json.dumps(package_config.license),
        repository_url=json.dumps(package_config.repository),
        documentation_url=json.dumps(package_config.documentation),
        readme_path=json.dumps(package_config.readme),
        package_readme=json.dumps(package_config.readme),
        features="\n".join(features),
        bench_targets=(
            "\n\n"
            + "\n\n".join(
                part for part in (bench_targets,) if part
            )
            if bench_targets
            else ""
        ),
        benchmark_profile=RUST_BENCHMARK_CODEGEN_CONTRACT.render_cargo_profile(),
    )
