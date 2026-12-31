"""Render generated C++ project artifacts from backend-decided profile models."""

from __future__ import annotations

import json

from tslc.backend.algorithm_surface import (
    ALGORITHM_CALLABLE_FORMS,
    AlgorithmSemanticFamily,
)
from tslc.backend.cpp import CppBackend
from tslc.backend.cpp_algorithm import (
    cpp_algorithm_helper_holes,
    cpp_unavailable_algorithm_helper_declaration,
)
from tslc.backend.cpp_algorithm_contracts import cpp_algorithm_contract_holes
from tslc.backend.cpp_algorithm_public_declarations import (
    cpp_algorithm_declaration_holes,
)
from tslc.backend.cpp_profile_model import (
    CppConsumerKind,
    CppProfileHeader,
    CppProjectRenderModel,
    CppSmokeInstantiation,
)
from tslc.backend.cpp_processor import (
    CPP_PROCESSOR_HEADER,
    cpp_processor_condition,
    cpp_processor_detection,
    cpp_processor_name,
)
from tslc.backend.cpp_public_api import cpp_public_api_manifest
from tslc.backend.cpp_static_public_declarations import (
    CPP_LANE_BITS_HEADER,
    CPP_VECTOR_LENGTH_HEADER,
    cpp_static_declaration_holes,
)
from tslc.backend.emitted_profile import EmittedProfile
from tslc.compiler_assets import RenderAssets
from tslc.lower.lowerer import LoweredSpecialization
from tslc.output.artifacts import Artifact
from tslc.render._common import text
from tslc.render.cpp_build import _cpp_cmakelists
from tslc.value_tests.model import ValueTestProjectPlan

_CPP_BASE_STATIC_HEADERS = (
    "tsl_core_detail_types.hpp",
    "tsl_core_detail_memory.hpp",
    "tsl_core_detail_scalar.hpp",
    "tsl_core_detail_mask.hpp",
    "tsl_core_detail_io.hpp",
    "tsl_core.hpp",
    "tsl_dataparallel.hpp",
    "tsl_algorithm_tags.hpp",
    "tsl_algorithm_detail_core.hpp",
    "tsl_algorithm_detail_mask.hpp",
)


def cpp_artifacts(
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
    *,
    media_type: str,
    model: CppProjectRenderModel,
    value_tests: ValueTestProjectPlan | None = None,
) -> list[Artifact]:
    backend = CppBackend()
    artifacts = [
        text(
            f"cpp/include/{header}",
            _cpp_static_header(header, assets, model),
            media_type=media_type,
        )
        for header in _cpp_static_headers(model)
    ] + [
        text(
            f"cpp/include/{group.header_name}",
            assets.fill(
                "cpp_system_headers.hpp.tmpl",
                includes="\n".join(
                    f"#include <{header}>" for header in group.headers
                ),
            ),
            media_type=media_type,
        )
        for group in model.system_header_groups
    ] + [
        text(
            f"cpp/include/{CPP_PROCESSOR_HEADER}",
            assets.fill(
                CPP_PROCESSOR_HEADER,
                any_named=cpp_processor_condition(
                    tuple(processor.name for processor in model.processors)
                ),
                detection=cpp_processor_detection(model.processors),
                name=cpp_processor_name(model.processors),
            ),
            media_type=media_type,
        )
        for _ in model.processors[:1]
    ] + [
        text(
            "cpp/include/tsl_primitives.hpp",
            assets.fill(
                "cpp_primitive_tags.hpp.tmpl",
                compiler_capability_defaults=model.compiler_capability_defaults,
                declarations=(
                    f"\n{model.primitive_tag_declarations}"
                    if model.primitive_tag_declarations
                    else ""
                ),
            ),
            media_type=media_type,
        ),
        # Ship the formatter config at the C++ project root so `clang-format` (ascending from
        # include/ and tests/) finds it and the generated project is self-contained.
        text("cpp/.clang-format", assets.text(".clang-format"), media_type=media_type),
        text(
            "cpp/public-api.json",
            cpp_public_api_manifest(profiles, model=model).serialize(),
            media_type="application/json",
        ),
        text(
            "cpp/tests/consumer.cpp",
            assets.text(
                "cpp_consumer.cpp.tmpl"
                if model.consumer_kind is CppConsumerKind.CHECKED_ARITHMETIC
                else "cpp_consumer_header_only.cpp.tmpl"
            ),
            media_type=media_type,
        ),
    ]
    for profile_model in model.profiles:
        base = profile_model.base_header
        profile_slug = profile_model.profile_namespace
        profile_metadata = assets.fill(
            "cpp_profile_metadata.hpp.tmpl",
            profile_namespace=profile_slug,
            profile_name=json.dumps(profile_slug),
            profile_family=json.dumps(profile_model.profile_family),
            processor_name="TSL_PROCESSOR_NAME" if model.processors else '""',
        ).rstrip()
        artifacts.append(
            text(
                f"cpp/include/tsl_{profile_slug}.hpp",
                _cpp_profile_header(
                    backend,
                    base,
                    assets,
                    includes=base.includes or "",
                    profile_metadata=profile_metadata,
                    trailing_includes=(
                        f'\n#include "{CPP_LANE_BITS_HEADER}"\n'
                        if profile_model.has_lane_bits
                        else ""
                    ),
                ),
                media_type=media_type,
            )
        )
        for header in profile_model.overlay_headers:
            header_name = f"tsl_{profile_slug}_{header.header_group}.hpp"
            artifacts.append(
                text(
                    f"cpp/include/{header_name}",
                    _cpp_profile_header(
                        backend,
                        header,
                        assets,
                        includes=(
                            f'#include "tsl_{profile_slug}.hpp"\n'
                            f"{header.includes or ''}"
                        ),
                        profile_metadata="",
                    ),
                    media_type=media_type,
                )
            )
            artifacts.append(
                text(
                    f"cpp/tests/smoke_{profile_slug}_{header.header_group}.cpp",
                    _cpp_smoke(header.smoke, assets, include_header=header_name),
                    media_type=media_type,
                )
            )
        artifacts.append(
            text(
                f"cpp/tests/smoke_{profile_slug}.cpp",
                _cpp_smoke(base.smoke, assets, include_header="tsl.hpp"),
                media_type=media_type,
            )
        )

    artifacts.append(
        text(
            "cpp/include/tsl.hpp",
            _cpp_dispatch(model, assets),
            media_type=media_type,
        )
    )
    artifacts.append(
        text(
            "cpp/docs/input/tsl_api_docs.hpp",
            _cpp_documentation_facade(profiles, assets),
            media_type=media_type,
        )
    )
    artifacts.append(
        text(
            "cpp/CMakeLists.txt",
            _cpp_cmakelists(
                model,
                assets,
                value_tests=value_tests,
            ),
            media_type=media_type,
        )
    )
    return artifacts


def _cpp_static_headers(model: CppProjectRenderModel) -> tuple[str, ...]:
    family_detail_headers = tuple(
        header.detail_header
        for header in model.algorithm.family_headers
        if header.detail_header is not None
    )
    return (
        *_CPP_BASE_STATIC_HEADERS,
        *family_detail_headers,
        *(header.public_header for header in model.algorithm.family_headers),
        "tsl_algorithm.hpp",
        "tsl_algorithm_checked.hpp",
        CPP_LANE_BITS_HEADER,
        CPP_VECTOR_LENGTH_HEADER,
        "tsl_x86_traits.hpp",
    )


def _cpp_static_header(
    header: str,
    assets: RenderAssets,
    model: CppProjectRenderModel,
) -> str:
    if header == "tsl_algorithm_checked.hpp":
        return assets.fill(header, **cpp_algorithm_contract_holes())
    if header == "tsl_algorithm.hpp":
        public_headers = tuple(
            family_header.public_header
            for family_header in model.algorithm.family_headers
        )
        return assets.fill(
            header,
            algorithm_family_includes="\n".join(
                f'#include "{family_header}"'
                for family_header in public_headers
            ),
        )
    for family_header in model.algorithm.family_headers:
        if header == family_header.public_header:
            return assets.fill(
                header,
                **cpp_algorithm_declaration_holes(
                    _cpp_algorithm_form_names((family_header.semantic_family,)),
                    include_aliases=(
                        family_header.semantic_family
                        is AlgorithmSemanticFamily.UTILITY
                    ),
                ),
            )
    holes = cpp_static_declaration_holes(header)
    if header.startswith("tsl_algorithm_detail_"):
        holes = {
            **holes,
            **cpp_algorithm_helper_holes(model.algorithm.helper_bindings),
        }
    return assets.fill(header, **holes) if holes else assets.text(header)


def _cpp_algorithm_form_names(
    semantic_families: tuple[AlgorithmSemanticFamily, ...],
) -> frozenset[str]:
    return frozenset(
        form.name
        for form in ALGORITHM_CALLABLE_FORMS
        if form.family.semantic_family in semantic_families
    )


def _cpp_profile_header(
    backend: CppBackend,
    header: CppProfileHeader,
    assets: RenderAssets,
    *,
    includes: str,
    profile_metadata: str,
    trailing_includes: str = "",
) -> str:
    selectors = "\n\n".join(
        rendered
        for declared in header.declarations
        if (
            rendered := backend.render_variant_selectors(
                declared.name, declared.specializations
            )
        )
    )
    # All implementation templates precede all wrappers and specialization
    # bodies. Selectors precede the optional build-local policy include.
    implementation_declarations = "\n\n".join(
        backend.render_implementation_declarations(
            declared.name, declared.specializations
        )
        for declared in header.declarations
    )
    ordinary_wrappers = "\n\n".join(
        rendered
        for declared in header.declarations
        if (
            rendered := backend.render_ordinary_wrappers(
                declared.name, declared.specializations
            )
        )
    )
    checked_wrappers = "\n\n".join(
        rendered
        for declared in header.declarations
        if (
            rendered := backend.render_checked_wrappers(
                declared.name, declared.specializations
            )
        )
    )
    definitions = _cpp_conditioned_definitions(backend, header)
    bodies = "\n\n".join(
        part
        for part in (
            implementation_declarations,
            ordinary_wrappers,
            checked_wrappers,
            definitions,
        )
        if part
    )
    content = assets.fill(
        "cpp_profile_header.hpp.tmpl",
        includes=includes,
        profile_metadata=profile_metadata,
        registrations=header.registrations,
        selectors=selectors,
        bodies=bodies,
        trailing_includes=trailing_includes,
    )
    if header.guard is not None:
        content = header.guard.guard(content)
    return content


def _cpp_conditioned_definitions(backend: CppBackend, header: CppProfileHeader) -> str:
    rendered: list[str] = []
    for group in header.definition_groups:
        definitions = backend.render_definitions(
            group.primitive,
            group.specializations,
        )
        if group.condition is not None:
            definitions = f"#if {group.condition}\n{definitions}\n#endif"
        rendered.append(definitions)
    return "\n\n".join(rendered)


def _cpp_dispatch(model: CppProjectRenderModel, assets: RenderAssets) -> str:
    profile_cases: list[str] = []
    for index, profile_model in enumerate(model.profiles):
        profile_slug = profile_model.profile_namespace
        profile_cases.append(
            assets.fill(
                "cpp_dispatch_case.hpp.tmpl",
                directive="#if" if index == 0 else "#elif",
                profile_macro=profile_slug.upper(),
                header=f"tsl_{profile_slug}.hpp",
            ).rstrip()
        )
    overlay_cases: list[str] = []
    for group in model.dispatch_header_groups:
        group_profile_cases: list[str] = []
        for index, profile_model in enumerate(model.profiles):
            profile_slug = profile_model.profile_namespace
            group_profile_cases.append(
                assets.fill(
                    "cpp_dispatch_case.hpp.tmpl",
                    directive="#if" if index == 0 else "#elif",
                    profile_macro=profile_slug.upper(),
                    header=f"tsl_{profile_slug}_{group}.hpp",
                ).rstrip()
            )
        overlay_cases.append(
            assets.fill(
                "cpp_dispatch_overlay.hpp.tmpl",
                group_macro=group.upper(),
                profile_cases="\n".join(group_profile_cases),
            ).rstrip()
        )
    rendered_overlay_cases = "\n".join(overlay_cases)
    return assets.fill(
        "cpp_dispatch.hpp.tmpl",
        profile_cases="\n".join(profile_cases),
        overlay_cases=(f"\n{rendered_overlay_cases}" if overlay_cases else ""),
        algorithm_include=(
            "\n"
            + _cpp_unavailable_algorithm_helpers(model)
            + assets.text("cpp_dispatch_algorithm_include.hpp").rstrip()
            if model.algorithm.supported
            else ""
        ),
    )


def _cpp_unavailable_algorithm_helpers(model: CppProjectRenderModel) -> str:
    """Keep admitted templates parsable when an unrelated helper is absent."""

    blocks: list[str] = []
    for group in model.algorithm.unavailable_helpers:
        declarations = "\n".join(
            cpp_unavailable_algorithm_helper_declaration(binding)
            for binding in group.bindings
        )
        blocks.append(
            f"#if defined({group.profile_macro})\n"
            "namespace tsl {\n"
            f"{declarations}\n"
            "}  // namespace tsl\n"
            "#endif\n"
        )
    return "".join(blocks)


def _cpp_documentation_facade(
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
) -> str:
    backend = CppBackend()
    api_declarations: list[str] = []
    by_primitive: dict[str, list[LoweredSpecialization]] = {}
    for emitted_profile in profiles:
        for name, specializations in emitted_profile.specializations("cpp").items():
            by_primitive.setdefault(name, []).extend(specializations)
    for name in sorted(by_primitive):
        api_declarations.append(
            backend.render_documentation_api_declaration(
                name, tuple(by_primitive[name])
            )
        )
    declarations = "\n\n".join(api_declarations)
    return assets.fill(
        "cpp_documentation.hpp.tmpl",
        api_declarations=f"\n\n{declarations}" if declarations else "",
    )


def _cpp_smoke(
    smoke: tuple[CppSmokeInstantiation, ...],
    assets: RenderAssets,
    *,
    include_header: str,
) -> str:
    declarations: list[str] = []
    references: list[str] = []
    for index, instantiation in enumerate(smoke):
        if instantiation.template_arguments:
            arguments = ", ".join(instantiation.template_arguments)
            address = f"&{instantiation.symbol}<{arguments}>"
        else:
            address = f"&{instantiation.symbol}"
        # GCC 15 drops riscv_rvv_vector_bits from an auto-deduced function type.
        use_line = f"decltype({address}) _tsl_use_{index} = {address};"
        reference = f"  (void)_tsl_use_{index};"
        if instantiation.condition is not None:
            use_line = f"#if {instantiation.condition}\n{use_line}\n#endif"
            reference = f"#if {instantiation.condition}\n{reference}\n#endif"
        declarations.append(use_line)
        references.append(reference)
    rendered_declarations = "\n".join(declarations)
    rendered_references = "\n".join(references)
    return assets.fill(
        "cpp_smoke.cpp.tmpl",
        include_header=include_header,
        declarations=(f"\n{rendered_declarations}" if declarations else ""),
        references=(f"\n{rendered_references}" if references else ""),
    )
