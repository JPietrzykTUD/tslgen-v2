"""C++ generated-backend capability registration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tslc.backend.capability import (
    BackendCapability,
    BackendDocumentationFormatter,
    BackendPolicyInputs,
    DocumentationSiteInput,
    ExtensionHeaderGroupProjector,
    GeneratedDocumentationBuilder,
    GeneratedDocumentationSpec,
    GeneratedFormatSpec,
)
from tslc.backend.cpp_translation import CppBackendDialect
from tslc.backend.cpp_compiler_capabilities import CPP_COMPILER_CAPABILITIES
from tslc.backend.cpp import CppBackend
from tslc.backend.cpp_profile_model import cpp_project_render_model
from tslc.benchmark.planner import BenchmarkPlanner
from tslc.benchmark.render_cpp import cpp_benchmark_artifacts
from tslc.backend.helper_requirements import (
    BackendHelperPlan,
    CPP_HELPER_MANIFEST,
)
from tslc.backend.processor_choice import processor_tests
from tslc.backend.cpp_verification import cpp_verify_profile, cpp_verify_profiles
from tslc.backend.cpp_validation import validate_cpp_profiles
from tslc.catalog.model import Catalog
from tslc.output._verify_cpp import (
    create_cpp_verify_driver as _create_cpp_verify_driver,
)
from tslc.output._verify_cpp_config import cpp_toolchain_commands
from tslc.render.cpp_project import cpp_artifacts
from tslc.render.documentation_formatters import CPP_DOCUMENTATION_FORMATTER
from tslc.render.tests_project import cpp_test_artifacts
from tslc.value_tests.render_cpp import CPP_VALUE_TEST_SUPPORT

if TYPE_CHECKING:
    from tslc.backend.translation import BackendDialect
    from tslc.backend.emitted_profile import EmittedProfile
    from tslc.compiler_assets import RenderAssets
    from tslc.output.artifacts import Artifact
    from tslc.output.verify_drivers import VerifyBackendDriver
    from tslc.output.verify_model import VerifyProfile
    from tslc.value_tests.model import ValueTestBackendSupport, ValueTestProjectPlan
    from tslc.project_render import ProjectRenderConfig
    from tslc.benchmark.model import BenchmarkProjectPlan
    from tslc.lower.lowerer import LoweredSpecialization


def create_cpp_dialect(catalog: Catalog) -> BackendDialect:
    return CppBackendDialect(catalog)


def cpp_project_artifacts(
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
    media_type: str,
    helper_plan: BackendHelperPlan,
    value_tests: ValueTestProjectPlan | None = None,
) -> list[Artifact]:
    model = cpp_project_render_model(profiles, helper_plan)
    return cpp_artifacts(
        profiles,
        assets,
        media_type=media_type,
        model=model,
        value_tests=value_tests,
    )


def cpp_profile_verification(
    profiles: tuple[EmittedProfile, ...],
) -> tuple[VerifyProfile, ...]:
    return cpp_verify_profiles(profiles)


def cpp_value_test_support() -> ValueTestBackendSupport:
    return CPP_VALUE_TEST_SUPPORT


def cpp_value_test_artifacts(
    plan: ValueTestProjectPlan,
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
    media_type: str,
) -> list[Artifact]:
    return cpp_test_artifacts(
        plan,
        assets,
        media_type=media_type,
        processor_tests=processor_tests(profiles, "cpp"),
    )


def cpp_benchmark_plan(
    catalog: Catalog,
    profiles: tuple[EmittedProfile, ...],
    value_tests: ValueTestProjectPlan,
    policy_inputs: BackendPolicyInputs,
    extension_header_group: ExtensionHeaderGroupProjector,
) -> BenchmarkProjectPlan:
    del policy_inputs
    return BenchmarkPlanner(
        catalog,
        backend_id="cpp",
        extension_header_group=extension_header_group,
    ).plan(profiles, value_tests)


def cpp_benchmark_project_artifacts(
    plan: BenchmarkProjectPlan,
    profiles: tuple[EmittedProfile, ...],
    assets: RenderAssets,
    media_type: str,
) -> list[Artifact]:
    del profiles
    return cpp_benchmark_artifacts(plan, assets, media_type)


def cpp_backend_artifacts(
    profiles: tuple[EmittedProfile, ...],
    value_tests: ValueTestProjectPlan,
    benchmarks: BenchmarkProjectPlan,
    assets: RenderAssets,
    media_type: str,
    config: ProjectRenderConfig,
    policy_inputs: BackendPolicyInputs,
    helper_plan: BackendHelperPlan,
) -> list[Artifact]:
    """Render the complete C++ artifact set from one fact snapshot."""

    del config, policy_inputs
    return [
        *cpp_project_artifacts(
            profiles, assets, media_type, helper_plan, value_tests
        ),
        *cpp_value_test_artifacts(value_tests, profiles, assets, media_type),
        *cpp_benchmark_project_artifacts(
            benchmarks,
            profiles,
            assets,
            media_type,
        ),
    ]


def cpp_documentation_formatter() -> BackendDocumentationFormatter:
    return CPP_DOCUMENTATION_FORMATTER


def create_cpp_verify_driver() -> VerifyBackendDriver:
    return _create_cpp_verify_driver()


def cpp_primitive_preview(
    profile: EmittedProfile,
    primitive_name: str,
    specializations: tuple[LoweredSpecialization, ...],
    policy_inputs: BackendPolicyInputs,
) -> str:
    del profile, policy_inputs
    return CppBackend().render_primitive(primitive_name, specializations)


CPP_BACKEND = BackendCapability(
    backend_id="cpp",
    root_path="cpp",
    artifact_media_type="text/x-c++",
    preview_file_suffix="hpp",
    dialect_factory=create_cpp_dialect,
    artifact_renderer=cpp_backend_artifacts,
    verify_profiles=cpp_profile_verification,
    value_test_support_factory=cpp_value_test_support,
    verify_driver_factory=create_cpp_verify_driver,
    verify_machine_profile=cpp_verify_profile,
    toolchain_commands=cpp_toolchain_commands,
    documentation_formatter_factory=cpp_documentation_formatter,
    benchmark_plan_builder=cpp_benchmark_plan,
    helper_manifest=CPP_HELPER_MANIFEST,
    profile_validator=validate_cpp_profiles,
    primitive_preview_renderer=cpp_primitive_preview,
    generated_format=GeneratedFormatSpec(
        executable="clang-format",
        label="cpp",
        patterns=("cpp/**/*.hpp", "cpp/**/*.cpp"),
        args=("-i",),
    ),
    generated_documentation=GeneratedDocumentationSpec(
        builder=GeneratedDocumentationBuilder.DOXYGEN,
        project_path="cpp",
        output_path="cpp/docs/doxygen/xml",
        site_input=DocumentationSiteInput.DOXYGEN_XML,
    ),
    compiler_capabilities=CPP_COMPILER_CAPABILITIES,
)


__all__ = [
    "CPP_BACKEND",
    "cpp_profile_verification",
    "cpp_benchmark_plan",
    "cpp_documentation_formatter",
    "cpp_project_artifacts",
    "cpp_value_test_artifacts",
    "cpp_value_test_support",
    "create_cpp_dialect",
    "create_cpp_verify_driver",
]
