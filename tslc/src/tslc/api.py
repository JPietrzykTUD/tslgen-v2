"""Small public API facade."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from tslc.backend.registry import registered_backend_ids
from tslc.catalog.scalar_types import DEFAULT_SCALAR_TYPE_TAGS
from tslc.output.artifacts import ArtifactSet
from tslc.output.verify import (
    BuildVerificationReport,
    BuildVerifierConfig,
    VerifyProject,
    run_subprocess_build_command,
    verify_generated_project,
)
from tslc.output.verify_model import (
    BackendToolchain,
    BuildCommand,
    BuildCommandResult,
)
from tslc.output.writer import (
    ArtifactManifestRefreshReport,
    ArtifactWriteMode,
    ArtifactWriteReport,
    ArtifactWriter,
)
from tslc.pipeline import (
    BackendCompilerCapabilitySet,
    BackendProfileScope,
    GenerationMode,
    GenerationRequest,
    GenerationResult,
    generate,
)
from tslc.sources import expand_source_paths
from tslc.project_render import (
    DEFAULT_PROJECT_RENDER_CONFIG,
    ProjectRenderConfig,
)

__all__ = (
    "generate_project",
    "refresh_artifact_manifest",
    "verify_project",
    "write_artifacts",
)

_ARITH_TYPE_TAGS = DEFAULT_SCALAR_TYPE_TAGS


def generate_project(
    source_paths: Iterable[Path | str],
    *,
    machine_profiles_path: Path | str,
    primitives: Iterable[str] | None = None,
    profiles: Iterable[str] | None = None,
    backend_profiles: Mapping[str, Iterable[str]] | None = None,
    compiler_capabilities: Mapping[str, Iterable[str]] | None = None,
    type_tags: Iterable[str] = _ARITH_TYPE_TAGS,
    extensions: Iterable[str] | None = None,
    backends: Iterable[str] | None = None,
    generation_mode: GenerationMode = "partial",
    test_harness: bool = False,
    value_test_warnings: bool = False,
    value_test_fuzz: bool = False,
    render_artifacts: bool = True,
    collect_target_support: bool = False,
    render_config: ProjectRenderConfig = DEFAULT_PROJECT_RENDER_CONFIG,
) -> GenerationResult:
    """Run the full compiler pipeline and return in-memory artifacts.

    ``source_paths`` entries may be ``.tsl`` files or directories; directories
    are expanded to every ``.tsl`` file beneath them (the catalog needs the
    extension/type/language definitions alongside the primitive files).
    ``profiles`` names machine feature-profiles from ``machine_profiles_path``.
    ``profiles=None`` means every loaded machine profile.
    ``backend_profiles`` optionally restricts individual requested backends within
    that global profile set; omitted backends retain every requested profile.
    ``compiler_capabilities`` fixes specialization selection to an explicit
    backend-owned capability set for focused or pinned-toolchain workflows.
    When omitted, ordinary generation retains compiler-gated optimizations over
    unconditional fallbacks so the generated package can probe the downstream
    compiler.
    ``primitives=None`` means every primitive in the loaded catalog.
    """

    request = GenerationRequest(
        source_paths=expand_source_paths(source_paths),
        machine_profiles_path=Path(machine_profiles_path),
        primitives=tuple(primitives) if primitives is not None else None,
        profiles=tuple(profiles) if profiles is not None else None,
        type_tags=tuple(type_tags),
        extensions=tuple(extensions) if extensions is not None else None,
        backends=(
            tuple(backends) if backends is not None else registered_backend_ids()
        ),
        backend_profile_scopes=tuple(
            BackendProfileScope(
                backend_id=backend_id,
                profiles=tuple(sorted(set(profile_names))),
            )
            for backend_id, profile_names in sorted(
                (backend_profiles or {}).items()
            )
        ),
        backend_compiler_capabilities=tuple(
            BackendCompilerCapabilitySet(
                backend_id=backend_id,
                capabilities=frozenset(capabilities),
            )
            for backend_id, capabilities in sorted(
                (compiler_capabilities or {}).items()
            )
        ),
        mode=generation_mode,
        test_harness=test_harness,
        value_test_warnings=value_test_warnings,
        value_test_fuzz=value_test_fuzz,
        render_artifacts=render_artifacts,
        collect_target_support=collect_target_support,
        render_config=render_config,
    )
    return generate(request)


def _expand_sources(source_paths: Iterable[Path | str]) -> tuple[Path, ...]:
    """Compatibility wrapper for older internal callers."""

    return expand_source_paths(source_paths)


def write_artifacts(
    artifacts: ArtifactSet,
    output_root: Path | str,
    mode: ArtifactWriteMode = "manifest-clean",
) -> ArtifactWriteReport:
    """Write one in-memory artifact set beneath ``output_root``.

    ``manifest-clean`` removes only stale files recorded by the previous TSLc
    manifest. It never adopts or removes unrelated files in the output tree.
    """

    return ArtifactWriter().write(artifacts, output_root, mode)


def refresh_artifact_manifest(
    output_root: Path | str,
) -> ArtifactManifestRefreshReport:
    """Reconcile the generator manifest after formatting written artifacts."""

    return ArtifactWriter().refresh_manifest(output_root)


def verify_project(
    output_root: Path | str,
    verify: VerifyProject,
    *,
    toolchains: Mapping[str, BackendToolchain] | None = None,
    runner_paths: Mapping[str, str] | None = None,
    tool_paths: Mapping[str, str] | None = None,
    run_value_tests: bool = False,
    run_quality_checks: bool = False,
    on_command: Callable[[BuildCommand], None] | None = None,
) -> BuildVerificationReport:
    """Build and optionally test an already-written generated project.

    ``verify`` is normally ``GenerationResult.rendered.verify`` from the same
    generation request. Missing optional toolchains or runners are reported in
    the returned verification report rather than hidden by this facade.
    ``on_command`` is called with each build or test command before it starts.
    """

    def run(command: BuildCommand) -> BuildCommandResult:
        if on_command is not None:
            on_command(command)
        return run_subprocess_build_command(command)

    return verify_generated_project(
        Path(output_root),
        verify,
        run,
        config=BuildVerifierConfig.create(
            toolchains=toolchains,
            runner_paths=runner_paths,
            tool_paths=tool_paths,
            run_value_tests=run_value_tests,
            run_quality_checks=run_quality_checks,
        ),
    )
