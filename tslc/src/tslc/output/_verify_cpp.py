"""C++ build verifier driver."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tslc.diagnostics import Diagnostic
from tslc.output._verify_common import missing_executable
from tslc.output._verify_cpp_config import (
    cmake_cross_emulator,
    cpp_environment,
    cpp_linker,
    cpp_target,
    cpp_compiler_accepts_explicit_target,
    effective_cpp_compiler,
)
from tslc.output._verify_runners import (
    configured_runner_kinds,
    runner_prefix,
)
from tslc.output.verify_drivers import (
    BackendPreparation,
    CommandFollowUp,
    VerifyBackendDriver,
)
from tslc.output.verify_model import (
    BuildCommand,
    BuildCommandEnvironment,
    BuildCommandResult,
    BuildCommandRunner,
    BuildVerifierConfig,
    VerifyBackend,
    VerifyProfile,
)

# Only a hanging program should reach this. Tests of Clang vectors take up to three
# minutes in an emulator.
_TEST_TIMEOUT_SECONDS = 600


def create_cpp_verify_driver() -> VerifyBackendDriver:
    return VerifyBackendDriver(
        backend_id="cpp",
        required_tools=("cmake",),
        prepare_backend=_prepare_cpp_backend,
        command_groups=_cpp_command_groups,
        after_successful_command=_after_noop_command,
    )


def _prepare_cpp_backend(
    root: Path,
    backend: VerifyBackend,
    config: BuildVerifierConfig,
    runner: BuildCommandRunner,
) -> BackendPreparation:
    results: list[BuildCommandResult] = []
    diagnostics: list[Diagnostic] = []
    skipped: list[str] = []
    native_preflight_by_compiler: dict[tuple[str, ...], bool] = {}
    target_profiles: list[VerifyProfile] = []
    for profile in backend.profiles:
        compiler = effective_cpp_compiler(config, backend, profile)
        missing_compiler = missing_executable(compiler[0])
        if missing_compiler is not None:
            skipped.append(
                f"cpp: profile {profile.profile_name} C++ compiler {missing_compiler} not found"
            )
            continue
        if cpp_target(profile, config) is None:
            native_preflight_ok = native_preflight_by_compiler.get(compiler)
            if native_preflight_ok is None:
                preflight = _cpp_preflight_command(root, backend, compiler)
                if isinstance(preflight, Diagnostic):
                    diagnostics.append(preflight)
                    native_preflight_ok = False
                else:
                    result = runner(preflight)
                    results.append(result)
                    native_preflight_ok = result.returncode == 0
                    if not native_preflight_ok:
                        skipped.append(_cpp_preflight_skip(result))
                native_preflight_by_compiler[compiler] = native_preflight_ok
            if native_preflight_ok:
                target_profiles.append(profile)
            continue
        target_preflight = _cpp_target_preflight_command(
            root,
            backend,
            profile,
            config,
            compiler,
        )
        if isinstance(target_preflight, Diagnostic):
            diagnostics.append(target_preflight)
            continue
        result = runner(target_preflight)
        results.append(result)
        if result.returncode != 0:
            skipped.append(_cpp_target_preflight_skip(result))
            continue
        target_profiles.append(profile)
    return BackendPreparation(
        backend=VerifyBackend(
            backend_id=backend.backend_id,
            root_path=backend.root_path,
            profiles=tuple(target_profiles),
        ),
        commands=tuple(results),
        diagnostics=tuple(diagnostics),
        skipped=tuple(skipped),
    )


def _after_noop_command(
    result: BuildCommandResult,
    profiles_by_name: Mapping[str, VerifyProfile],
    config: BuildVerifierConfig,
    runner: BuildCommandRunner,
) -> CommandFollowUp:
    del result, profiles_by_name, config, runner
    return CommandFollowUp()


def _cpp_command_groups(
    root: Path,
    backend: VerifyBackend,
    config: BuildVerifierConfig,
) -> tuple[tuple[BuildCommand, ...], ...]:
    project_root = root / backend.root_path
    groups: list[tuple[BuildCommand, ...]] = []
    for profile in backend.profiles:
        compiler = effective_cpp_compiler(config, backend, profile)
        env = cpp_environment(config, backend, profile)
        build_dir = project_root / "build" / profile.file_stem
        configure_args = _cpp_configure_args(
            project_root,
            build_dir,
            profile,
            config,
            compiler,
        )
        commands: list[BuildCommand] = []
        if config.run_value_tests and configured_runner_kinds(config):
            commands.append(
                BuildCommand(
                    backend_id="cpp",
                    profile_name=profile.profile_name,
                    step="clean",
                    argv=("cmake", "-E", "rm", "-rf", str(build_dir)),
                    cwd=root,
                    env=env,
                )
            )
        commands.extend(
            [
                BuildCommand(
                    backend_id="cpp",
                    profile_name=profile.profile_name,
                    step="configure",
                    argv=configure_args,
                    cwd=root,
                    env=env,
                ),
                # Build only the substrate-compile target by default; the heavy
                # value-test binary is built (and run) only when value testing is
                # requested, so the standard gate keeps its single-target cost.
                BuildCommand(
                    backend_id="cpp",
                    profile_name=profile.profile_name,
                    step="build",
                    argv=("cmake", "--build", str(build_dir), "--target", "tsl_smoke"),
                    cwd=root,
                    env=env,
                ),
            ]
        )
        if config.run_quality_checks:
            commands.append(
                BuildCommand(
                    backend_id="cpp",
                    profile_name=profile.profile_name,
                    step="check-warnings",
                    argv=(
                        "cmake",
                        "--build",
                        str(build_dir),
                        "--target",
                        "tsl_quality",
                    ),
                    cwd=root,
                    env=env,
                )
            )
        if config.run_value_tests:
            commands.append(
                BuildCommand(
                    backend_id="cpp",
                    profile_name=profile.profile_name,
                    step="build-values",
                    argv=("cmake", "--build", str(build_dir), "--target", "tsl_values"),
                    cwd=root,
                    env=env,
                    severity_on_failure="warning",
                )
            )
            commands.extend(
                _cpp_value_test_commands(root, build_dir, profile, config, env)
            )
        commands.extend(
            BuildCommand(
                backend_id="cpp",
                profile_name=profile.profile_name,
                step="compile-failure",
                argv=(
                    "cmake",
                    "--build",
                    str(build_dir),
                    "--target",
                    failure.target_name,
                ),
                cwd=root,
                env=env,
                expected_failure_marker=failure.marker,
            )
            for failure in profile.compile_failures
        )
        groups.append(tuple(commands))
    return tuple(groups)


def _cpp_value_test_commands(
    root: Path,
    build_dir: Path,
    profile: VerifyProfile,
    config: BuildVerifierConfig,
    env: tuple[BuildCommandEnvironment, ...],
) -> tuple[BuildCommand, ...]:
    runner = profile.runner
    if runner is not None and len(runner.executions) > 1:
        binary = build_dir / "tsl_values"
        return tuple(
            BuildCommand(
                backend_id="cpp",
                profile_name=profile.profile_name,
                step="test",
                argv=(*runner_prefix(profile, config, variant), str(binary)),
                cwd=root,
                env=env,
                severity_on_failure="warning",
                runner_kind=runner.kind,
                runner_variant=variant,
                timeout_seconds=_TEST_TIMEOUT_SECONDS,
            )
            for variant in runner.executions
        )
    return (
        BuildCommand(
            backend_id="cpp",
            profile_name=profile.profile_name,
            step="test",
            argv=(
                "ctest",
                "--test-dir",
                str(build_dir),
                "--output-on-failure",
                "--timeout",
                str(_TEST_TIMEOUT_SECONDS),
            ),
            cwd=root,
            env=env,
            severity_on_failure="warning",
            runner_kind=(None if runner is None else runner.kind),
            runner_variant=(runner.executions[0] if runner is not None else None),
        ),
    )


def _cpp_configure_args(
    project_root: Path,
    build_dir: Path,
    profile: VerifyProfile,
    config: BuildVerifierConfig,
    compiler: tuple[str, ...],
) -> tuple[str, ...]:
    args = [
        "cmake",
        "-S",
        str(project_root),
        "-B",
        str(build_dir),
        f"-DTSL_PROFILE={profile.profile_name}",
    ]
    if config.run_quality_checks:
        args.append("-DTSL_STRICT_WARNINGS=ON")
    target = cpp_target(profile, config)
    if target is not None:
        args.extend(_cpp_cross_target_cmake_args(profile, target, compiler))
    linker = cpp_linker(config)
    if linker is not None:
        args.append(f"-DCMAKE_LINKER={linker}")
    cross_emulator = cmake_cross_emulator(profile, config)
    if cross_emulator:
        args.append(f"-DCMAKE_CROSSCOMPILING_EMULATOR={';'.join(cross_emulator)}")
    test_launcher = _cmake_test_launcher(profile, config)
    if test_launcher:
        args.append(f"-DTSL_TEST_LAUNCHER={';'.join(test_launcher)}")
    return tuple(args)


def _cpp_cross_target_cmake_args(
    profile: VerifyProfile,
    target: str,
    compiler: tuple[str, ...],
) -> tuple[str, ...]:
    system_name = profile.cmake_system_name
    system_processor = profile.cmake_system_processor
    if system_name is None:
        system_name = "WASI" if target.startswith("wasm32-") else "Linux"
    if system_processor is None:
        system_processor = "wasm32" if target.startswith("wasm32-") else "aarch64"
    args = [
        f"-DCMAKE_SYSTEM_NAME={system_name}",
        f"-DCMAKE_SYSTEM_PROCESSOR={system_processor}",
        "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
    ]
    if (
        profile.pass_target_to_compiler
        and cpp_compiler_accepts_explicit_target(compiler)
    ):
        args.append(f"-DCMAKE_CXX_COMPILER_TARGET={target}")
    return tuple(args)


def _cmake_test_launcher(
    profile: VerifyProfile,
    config: BuildVerifierConfig,
) -> tuple[str, ...]:
    if profile.runner is None or profile.runner.kind not in {"sde", "wasmtime"}:
        return ()
    return runner_prefix(profile, config)


def _cpp_preflight_command(
    root: Path,
    backend: VerifyBackend,
    compiler: tuple[str, ...],
) -> BuildCommand | Diagnostic:
    project_root = root / backend.root_path
    preflight_dir = project_root / "build" / "_compiler_preflight"
    source_path = preflight_dir / "tslc_compiler_check.cpp"
    object_path = preflight_dir / "tslc_compiler_check.o"
    try:
        preflight_dir.mkdir(parents=True, exist_ok=True)
        source_path.write_text("int main() { return 0; }\n", encoding="utf-8")
    except OSError as exc:
        return Diagnostic(
            severity="error",
            code="TSL-BUILD-VERIFY-PREFLIGHT-ERROR",
            message=f"could not write C++ compiler preflight source under {preflight_dir}: {exc}",
        )

    return BuildCommand(
        backend_id="cpp",
        profile_name="_toolchain",
        step="preflight",
        argv=(
            *compiler,
            "-x",
            "c++",
            "-std=c++17",
            "-c",
            str(source_path),
            "-o",
            str(object_path),
        ),
        cwd=root,
    )


def _cpp_target_preflight_command(
    root: Path,
    backend: VerifyBackend,
    profile: VerifyProfile,
    config: BuildVerifierConfig,
    compiler: tuple[str, ...],
) -> BuildCommand | Diagnostic:
    target = cpp_target(profile, config)
    assert target is not None

    project_root = root / backend.root_path
    preflight_dir = project_root / "build" / "_compiler_preflight" / profile.file_stem
    source_path = preflight_dir / "tslc_target_check.cpp"
    object_path = preflight_dir / "tslc_target_check.o"
    try:
        preflight_dir.mkdir(parents=True, exist_ok=True)
        source_path.write_text(
            "\n".join(
                (
                    "#include <array>",
                    *(f"#include <{header}>" for header in profile.preflight_headers),
                    "int main() { std::array<int, 1> value{}; return value[0]; }",
                    "",
                )
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        return Diagnostic(
            severity="error",
            code="TSL-BUILD-VERIFY-PREFLIGHT-ERROR",
            message=(
                "could not write C++ target preflight source for profile "
                f"{profile.profile_name} under {preflight_dir}: {exc}"
            ),
        )

    argv = [
        *compiler,
    ]
    if (
        profile.pass_target_to_compiler
        and cpp_compiler_accepts_explicit_target(compiler)
    ):
        argv.append(f"--target={target}")
    argv.extend(
        [
            "-x",
            "c++",
            "-std=c++17",
            *profile.flags,
            "-c",
            str(source_path),
            "-o",
            str(object_path),
        ]
    )

    return BuildCommand(
        backend_id="cpp",
        profile_name=profile.profile_name,
        step="target-preflight",
        argv=tuple(argv),
        cwd=root,
        env=cpp_environment(config, backend, profile),
    )


def _cpp_preflight_skip(result: BuildCommandResult) -> str:
    command_text = " ".join(result.command.argv)
    detail = result.stderr.strip() or result.stdout.strip()
    suffix = f": {detail}" if detail else ""
    return (
        "cpp: C++ compiler preflight failed with exit code "
        f"{result.returncode}: {command_text}{suffix}"
    )


def _cpp_target_preflight_skip(result: BuildCommandResult) -> str:
    command_text = " ".join(result.command.argv)
    detail = result.stderr.strip() or result.stdout.strip()
    suffix = f": {detail}" if detail else ""
    return (
        f"cpp: profile {result.command.profile_name} target preflight failed "
        f"with exit code {result.returncode}: {command_text}{suffix}"
    )
