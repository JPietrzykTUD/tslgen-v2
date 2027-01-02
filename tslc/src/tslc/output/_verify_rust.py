"""Rust build verifier driver."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from tslc.diagnostics import Diagnostic, Severity
from tslc.output._verify_common import command_failure_diagnostic, missing_executable
from tslc.output._verify_runners import runner_prefix
from tslc.output._verify_rust_config import (
    effective_rust_compiler,
    rust_environment,
    rust_flags_environment_key,
    rust_linker,
    rust_target,
    rust_target_args,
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

# The module of a generated test program that holds one part of its tests.
_TEST_PART = re.compile(r"::part_(\d+)::")
_RUST_WARNING_FLAGS = (
    "-Dwarnings",
    "-Dinvalid-value",
    "-Dprivate-interfaces",
    "-Dprivate-bounds",
)
_RUSTDOC_WARNING_FLAGS = (
    "-Dwarnings",
    "-Dmissing-docs",
    "-Drustdoc::broken-intra-doc-links",
    "-Drustdoc::bare-urls",
)
_CLIPPY_WARNING_FLAGS = (
    "-Awarnings",
    "-Dclippy::correctness",
    "-Dclippy::suspicious",
)


def create_rust_verify_driver() -> VerifyBackendDriver:
    return VerifyBackendDriver(
        backend_id="rust",
        required_tools=("cargo",),
        prepare_backend=_prepare_rust_backend,
        command_groups=_rust_command_groups,
        after_successful_command=_after_rust_command,
        prepare_command_environment=_prepare_rust_command_environment,
    )


def _prepare_rust_command_environment(
    command: BuildCommand, environment: dict[str, str]
) -> None:
    if not command.argv or Path(command.argv[0]).name != "cargo":
        return
    wrapper = _rustc_stdin_guard(command.cwd)
    previous_wrapper = environment.get("RUSTC_WRAPPER")
    if previous_wrapper and Path(previous_wrapper).resolve() != wrapper:
        environment["TSLC_RUSTC_WRAPPER_NEXT"] = previous_wrapper
    else:
        environment.pop("TSLC_RUSTC_WRAPPER_NEXT", None)
    environment["RUSTC_WRAPPER"] = str(wrapper)


def _rustc_stdin_guard(command_root: Path) -> Path:
    wrapper = command_root.resolve() / ".tslctmp" / "rust" / "rustc-stdin-guard.py"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    script = _rustc_stdin_guard_script()
    if not wrapper.exists() or wrapper.read_text(encoding="utf-8") != script:
        wrapper.write_text(script, encoding="utf-8")
        wrapper.chmod(0o755)
    return wrapper


def _rustc_stdin_guard_script() -> str:
    return "\n".join(
        (
            f"#!{sys.executable}",
            "from __future__ import annotations",
            "",
            "import os",
            "import subprocess",
            "import sys",
            "",
            "",
            "def main() -> int:",
            "    if len(sys.argv) < 2:",
            "        return 1",
            "    rustc_args = sys.argv[2:]",
            "    delegate = os.environ.get('TSLC_RUSTC_WRAPPER_NEXT')",
            "    if delegate:",
            "        argv = (delegate, *sys.argv[1:])",
            "    else:",
            "        argv = tuple(sys.argv[1:])",
            "    stdin_payload = (",
            "        b'fn main() {}\\n'",
            "        if _is_cargo_target_info_probe(rustc_args)",
            "        else None",
            "    )",
            "    completed = subprocess.run(",
            "        argv,",
            "        input=stdin_payload,",
            "        check=False,",
            "        pass_fds=_jobserver_fds(),",
            "    )",
            "    return completed.returncode",
            "",
            "",
            "def _is_cargo_target_info_probe(args: list[str]) -> bool:",
            "    return (",
            "        '-' in args",
            "        and '--crate-name' in args",
            "        and '___' in args",
            "        and '--print=file-names' in args",
            "        and '--print=cfg' in args",
            "    )",
            "",
            "",
            "def _jobserver_fds() -> tuple[int, ...]:",
            "    fds: set[int] = set()",
            "    for token in os.environ.get('CARGO_MAKEFLAGS', '').split():",
            "        if token.startswith('--jobserver-auth='):",
            "            _add_fds(fds, token.removeprefix('--jobserver-auth='))",
            "        elif token.startswith('--jobserver-fds='):",
            "            _add_fds(fds, token.removeprefix('--jobserver-fds='))",
            "    return tuple(sorted(fds))",
            "",
            "",
            "def _add_fds(fds: set[int], value: str) -> None:",
            "    for part in value.split(','):",
            "        try:",
            "            fd = int(part)",
            "            os.fstat(fd)",
            "        except (OSError, ValueError):",
            "            continue",
            "        fds.add(fd)",
            "",
            "",
            "if __name__ == '__main__':",
            "    raise SystemExit(main())",
            "",
        )
    )


def _prepare_rust_backend(
    root: Path,
    backend: VerifyBackend,
    config: BuildVerifierConfig,
    runner: BuildCommandRunner,
) -> BackendPreparation:
    results: list[BuildCommandResult] = []
    diagnostics: list[Diagnostic] = []
    skipped: list[str] = []
    compiler = effective_rust_compiler(config)
    missing_compiler = missing_executable(compiler)
    if missing_compiler is not None:
        skipped.append(f"rust: Rust compiler {missing_compiler} not found")
        return BackendPreparation(backend=None, skipped=tuple(skipped))
    preflight = _rust_preflight_command(root, backend, compiler)
    if isinstance(preflight, Diagnostic):
        diagnostics.append(preflight)
        return BackendPreparation(backend=None, diagnostics=tuple(diagnostics))
    result = runner(preflight)
    results.append(result)
    if result.returncode != 0:
        skipped.append(_rust_preflight_skip(result))
        return BackendPreparation(
            backend=None,
            commands=tuple(results),
            skipped=tuple(skipped),
        )
    if config.run_quality_checks:
        clippy = _rust_clippy_executable(config)
        if missing_executable(clippy) is not None:
            skipped.append(f"rust: optional Clippy component {clippy} not found")
    host_dependent_profiles = tuple(
        profile
        for profile in backend.profiles
        if profile.target_features and rust_target(profile, config) is None
    )
    host_target: str | None = None
    if host_dependent_profiles:
        host_query = BuildCommand(
            backend_id="rust",
            profile_name="_toolchain",
            step="host-target",
            argv=(compiler, "-vV"),
            cwd=root,
        )
        result = runner(host_query)
        results.append(result)
        if result.returncode != 0:
            skipped.extend(
                _rust_host_target_failure_skip(profile, result)
                for profile in host_dependent_profiles
            )
        else:
            host_target = _rust_host_target(result.stdout)
            if host_target is None:
                diagnostics.append(
                    Diagnostic(
                        severity="error",
                        code="TSL-BUILD-VERIFY-RUST-HOST-TARGET",
                        message=(
                            "Rust compiler verbose version output did not contain "
                            "a valid `host: <target>` line"
                        ),
                    )
                )
                skipped.extend(
                    _rust_host_target_malformed_skip(profile)
                    for profile in host_dependent_profiles
                )
    target_profiles: list[VerifyProfile] = []
    for profile in backend.profiles:
        if (
            config.run_value_tests
            and profile.runner is not None
            and len(profile.runner.executions) > 1
        ):
            skipped.append(
                f"rust: profile {profile.profile_name} declares "
                f"{len(profile.runner.executions)} runner variants, but Rust "
                "multi-variant value-test execution is not supported"
            )
            continue
        if profile in host_dependent_profiles:
            if host_target is None:
                continue
            profile = replace(profile, target=host_target)
        target = rust_target(profile, config)
        if target is None:
            target_profiles.append(profile)
            continue
        target_preflight = _rust_target_preflight_command(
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
            skipped.append(_rust_target_preflight_skip(result))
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


def _after_rust_command(
    result: BuildCommandResult,
    profiles_by_name: Mapping[str, VerifyProfile],
    config: BuildVerifierConfig,
    runner: BuildCommandRunner,
) -> CommandFollowUp:
    if result.command.step != "build-tests":
        return CommandFollowUp()
    profile = profiles_by_name[result.command.profile_name]
    followups, followup_diagnostics = _rust_emulated_test_commands(
        result,
        profile,
        config,
    )
    results: list[BuildCommandResult] = []
    diagnostics: list[Diagnostic] = list(followup_diagnostics)
    for listing in followups:
        listed = runner(listing)
        results.append(listed)
        # Run the other parts after a failure as well, so that one run shows all failed tests.
        ran = [runner(command) for command in _rust_test_part_commands(listed)]
        results.extend(ran)
        failed = [result for result in (listed, *ran) if result.returncode != 0]
        diagnostics.extend(command_failure_diagnostic(result) for result in failed)
        if failed:
            break
    return CommandFollowUp(
        commands=tuple(results),
        diagnostics=tuple(diagnostics),
    )


def _rust_command_groups(
    root: Path,
    backend: VerifyBackend,
    config: BuildVerifierConfig,
) -> tuple[tuple[BuildCommand, ...], ...]:
    project_root = root / backend.root_path
    manifest = project_root / "Cargo.toml"
    groups: list[tuple[BuildCommand, ...]] = []
    for profile in backend.profiles:
        target_dir = project_root / "target" / profile.file_stem
        cargo_profile_args = (
            "--manifest-path",
            str(manifest),
            "--no-default-features",
            *rust_target_args(profile, config),
            "--target-dir",
            str(target_dir),
        )
        if config.run_quality_checks:
            groups.append(
                (
                    BuildCommand(
                        backend_id="rust",
                        profile_name=profile.profile_name,
                        step="check-warnings",
                        argv=("cargo", "check", *cargo_profile_args, "--all-targets"),
                        cwd=root,
                        env=_rust_lint_environment(
                            profile,
                            config,
                            key="RUSTFLAGS",
                            flags=_RUST_WARNING_FLAGS,
                        ),
                    ),
                )
            )
            groups.append(
                (
                    BuildCommand(
                        backend_id="rust",
                        profile_name=profile.profile_name,
                        step="rustdoc",
                        argv=("cargo", "doc", *cargo_profile_args, "--no-deps"),
                        cwd=root,
                        env=_rust_lint_environment(
                            profile,
                            config,
                            key="RUSTDOCFLAGS",
                            flags=_RUSTDOC_WARNING_FLAGS,
                        ),
                    ),
                )
            )
            clippy = _rust_clippy_executable(config)
            if missing_executable(clippy) is None:
                groups.append(
                    (
                        BuildCommand(
                            backend_id="rust",
                            profile_name=profile.profile_name,
                            step="clippy",
                            argv=(
                                clippy,
                                "clippy",
                                *cargo_profile_args,
                                "--all-targets",
                                "--",
                                *_CLIPPY_WARNING_FLAGS,
                            ),
                            cwd=root,
                            env=rust_environment(profile, config),
                        ),
                    )
                )
        # Build verification still uses `cargo test` so generated test targets
        # compile. Cross-target builds cannot execute those binaries natively, so
        # they use --no-run unless value-test mode has a runner follow-up.
        severity: Severity = "error"
        step = "test"
        extra_args: tuple[str, ...] = ()
        if not config.run_value_tests and rust_target(profile, config) is not None:
            step = "build-tests"
            extra_args = ("--no-run",)
        if config.run_value_tests:
            # Value testing adds a verifier-owned cfg (so `cargo test`
            # compiles+runs the generated value tests); without it
            # `tests/values.rs` is cfg'd empty. A value-mode failure is reported as a warning
            # (report-then-promote), like the C++ ctest step.
            severity = "warning"
            if runner_prefix(profile, config):
                step = "build-tests"
                extra_args = ("--no-run", "--message-format=json")
        test_environment = (
            (
                *_rust_environment_with_cfg(profile, config, "tsl_value_tests"),
                # Thousands of tests need a third less memory without debug information. A
                # failed test shows its inputs and the line.
                BuildCommandEnvironment(key="CARGO_PROFILE_DEV_DEBUG", value="0"),
            )
            if config.run_value_tests
            else rust_environment(profile, config)
        )
        commands = [
            BuildCommand(
                backend_id="rust",
                profile_name=profile.profile_name,
                step=step,
                argv=(
                    "cargo",
                    "test",
                    "--manifest-path",
                    str(manifest),
                    "--no-default-features",
                    *rust_target_args(profile, config),
                    "--target-dir",
                    str(target_dir),
                    *extra_args,
                ),
                cwd=root,
                env=(*test_environment, *processor_environment),
                severity_on_failure=severity,
            )
            # Functions tailored to a processor are tested as if the build named it.
            for processor_environment in (
                (),
                *(
                    (BuildCommandEnvironment(key="TSL_PROCESSOR", value=processor),)
                    for processor in (
                        profile.processors if config.run_value_tests else ()
                    )
                ),
            )
        ]
        commands.extend(
            BuildCommand(
                backend_id="rust",
                profile_name=profile.profile_name,
                step="compile-failure",
                argv=(
                    "cargo",
                    "build",
                    "--manifest-path",
                    str(
                        project_root
                        / "verify"
                        / failure.target_name
                        / "Cargo.toml"
                    ),
                    *rust_target_args(profile, config),
                    "--target-dir",
                    str(target_dir),
                ),
                cwd=root,
                env=rust_environment(profile, config),
                expected_failure_marker=failure.marker,
            )
            for failure in profile.compile_failures
        )
        groups.append(tuple(commands))
    doctest_profile = _rust_doctest_profile(backend, config)
    if config.run_quality_checks and doctest_profile is not None:
        # rustdoc exposes the same profile-neutral documentation facade for every
        # emitted profile. Run its examples once through a natively executable
        # profile, while the per-profile `cargo doc` commands above still prove
        # that every selected target configuration builds the documentation.
        profile = doctest_profile
        target_dir = project_root / "target" / profile.file_stem
        cargo_profile_args = (
            "--manifest-path",
            str(manifest),
            "--no-default-features",
            *rust_target_args(profile, config),
            "--target-dir",
            str(target_dir),
        )
        groups.append(
            (
                BuildCommand(
                    backend_id="rust",
                    profile_name=profile.profile_name,
                    step="doctest",
                    argv=("cargo", "test", *cargo_profile_args, "--doc"),
                    cwd=root,
                    env=_rust_lint_environment(
                        profile,
                        config,
                        key="RUSTDOCFLAGS",
                        flags=_RUSTDOC_WARNING_FLAGS,
                    ),
                ),
            )
        )
    if config.run_quality_checks and backend.profiles:
        profile = backend.profiles[0]
        groups.append(
            (
                BuildCommand(
                    backend_id="rust",
                    profile_name=profile.profile_name,
                    step="package-list",
                    argv=(
                        "cargo",
                        "package",
                        "--manifest-path",
                        str(manifest),
                        "--allow-dirty",
                        "--no-verify",
                        "--list",
                    ),
                    cwd=root,
                    env=rust_environment(profile, config),
                ),
            )
        )
    return tuple(groups)


def _rust_doctest_profile(
    backend: VerifyBackend,
    config: BuildVerifierConfig,
) -> VerifyProfile | None:
    """Choose the least demanding profile that can execute on this host."""

    candidates = tuple(
        profile
        for profile in backend.profiles
        if (
            profile.native_without_runner
            or rust_target(profile, config) is None
            or (
                profile.family == "x86"
                and profile.runner is not None
                and profile.runner.kind == "sde"
                and config.runner_path("sde") is not None
            )
        )
    )
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda profile: (
            len(profile.target_features),
            profile.profile_name,
        ),
    )


def _rust_environment_with_cfg(
    profile: VerifyProfile,
    config: BuildVerifierConfig,
    cfg: str,
) -> tuple[BuildCommandEnvironment, ...]:
    environment = list(rust_environment(profile, config))
    cfg_flag = f"--cfg {cfg}"
    rustflags_key = rust_flags_environment_key(profile, config)
    for index, item in enumerate(environment):
        if item.key == rustflags_key:
            environment[index] = BuildCommandEnvironment(
                key=rustflags_key,
                value=f"{item.value} {cfg_flag}",
            )
            break
    else:
        environment.append(
            BuildCommandEnvironment(key=rustflags_key, value=cfg_flag)
        )
    return tuple(environment)


def _rust_clippy_executable(config: BuildVerifierConfig) -> str:
    return config.tool_path("rust-clippy") or "cargo-clippy"


def _rust_lint_environment(
    profile: VerifyProfile,
    config: BuildVerifierConfig,
    *,
    key: str,
    flags: tuple[str, ...],
) -> tuple[BuildCommandEnvironment, ...]:
    environment = list(rust_environment(profile, config))
    effective_key = (
        rust_flags_environment_key(profile, config)
        if key == "RUSTFLAGS"
        else key
    )
    suffix = " ".join(flags)
    for index, item in enumerate(environment):
        if item.key != effective_key:
            continue
        environment[index] = BuildCommandEnvironment(
            key=effective_key,
            value=f"{item.value} {suffix}",
        )
        break
    else:
        environment.append(
            BuildCommandEnvironment(key=effective_key, value=suffix)
        )
    return tuple(environment)


def _rust_test_part_commands(listed: BuildCommandResult) -> tuple[BuildCommand, ...]:
    """One run for each ``part_<number>`` module of a test program, and one for the rest."""

    if listed.returncode != 0:
        return ()
    names = [
        name
        for line in listed.stdout.splitlines()
        if (name := line.strip().removesuffix(": test")) != line.strip()
    ]
    parts = {int(match[1]) for name in names if (match := _TEST_PART.search(name))}
    arguments: list[tuple[str, ...]] = [(f"::part_{part}::",) for part in sorted(parts)]
    if not parts:
        arguments = [()]
    elif any(_TEST_PART.search(name) is None for name in names):
        arguments.append(("--skip", "::part_"))
    command = listed.command
    return tuple(
        replace(command, step="test", argv=(*command.argv[:-1], *extra))
        for extra in arguments
    )


def _rust_emulated_test_commands(
    result: BuildCommandResult,
    profile: VerifyProfile,
    config: BuildVerifierConfig,
) -> tuple[tuple[BuildCommand, ...], tuple[Diagnostic, ...]]:
    prefix = runner_prefix(profile, config)
    if not prefix:
        return (), ()

    executables = _rust_test_executables(result.stdout)
    if not executables:
        return (
            (),
            (
                Diagnostic(
                    severity=result.command.severity_on_failure,
                    code="TSL-BUILD-VERIFY-NO-RUST-TEST-BINARIES",
                    message=(
                        f"rust profile {profile.profile_name} value-test build produced "
                        "no runnable test binaries"
                    ),
                ),
            ),
        )

    return (
        tuple(
            BuildCommand(
                backend_id="rust",
                profile_name=profile.profile_name,
                step="list-tests",
                argv=(*prefix, executable, "--list"),
                cwd=result.command.cwd,
                severity_on_failure=result.command.severity_on_failure,
            )
            for executable in executables
        ),
        (),
    )


def _rust_test_executables(stdout: str) -> tuple[str, ...]:
    executables: list[str] = []
    seen: set[str] = set()
    for line in stdout.splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or data.get("reason") != "compiler-artifact":
            continue
        executable = data.get("executable")
        if not isinstance(executable, str) or not executable:
            continue
        if executable not in seen:
            seen.add(executable)
            executables.append(executable)
    return tuple(executables)


def _rust_preflight_command(
    root: Path,
    backend: VerifyBackend,
    compiler: str,
) -> BuildCommand | Diagnostic:
    project_root = root / backend.root_path
    preflight_dir = project_root / "target" / "_compiler_preflight"
    source_path = preflight_dir / "tslc_compiler_check.rs"
    binary_path = preflight_dir / "tslc_compiler_check"
    try:
        preflight_dir.mkdir(parents=True, exist_ok=True)
        source_path.write_text("fn main() {}\n", encoding="utf-8")
    except OSError as exc:
        return Diagnostic(
            severity="error",
            code="TSL-BUILD-VERIFY-PREFLIGHT-ERROR",
            message=f"could not write Rust compiler preflight source under {preflight_dir}: {exc}",
        )

    return BuildCommand(
        backend_id="rust",
        profile_name="_toolchain",
        step="preflight",
        argv=(
            compiler,
            "--edition=2021",
            str(source_path),
            "-o",
            str(binary_path),
        ),
        cwd=root,
    )


def _rust_target_preflight_command(
    root: Path,
    backend: VerifyBackend,
    profile: VerifyProfile,
    config: BuildVerifierConfig,
    compiler: str,
) -> BuildCommand | Diagnostic:
    target = rust_target(profile, config)
    if target is None:
        raise ValueError("rust target preflight requires a concrete target")

    project_root = root / backend.root_path
    preflight_dir = project_root / "target" / "_compiler_preflight" / profile.file_stem
    source_path = preflight_dir / "tslc_target_check.rs"
    binary_path = preflight_dir / "tslc_target_check"
    try:
        preflight_dir.mkdir(parents=True, exist_ok=True)
        source_path.write_text("fn main() {}\n", encoding="utf-8")
    except OSError as exc:
        return Diagnostic(
            severity="error",
            code="TSL-BUILD-VERIFY-PREFLIGHT-ERROR",
            message=(
                "could not write Rust target preflight source for profile "
                f"{profile.profile_name} under {preflight_dir}: {exc}"
            ),
        )

    return BuildCommand(
        backend_id="rust",
        profile_name=profile.profile_name,
        step="target-preflight",
        argv=(
            compiler,
            "--edition=2021",
            "--target",
            target,
            *_rust_linker_args(profile, config),
            str(source_path),
            "-o",
            str(binary_path),
        ),
        cwd=root,
        env=rust_environment(profile, config),
    )


def _rust_linker_args(
    profile: VerifyProfile,
    config: BuildVerifierConfig,
) -> tuple[str, ...]:
    linker = rust_linker(profile, config)
    return ("-C", f"linker={linker}") if linker is not None else ()


def _rust_preflight_skip(result: BuildCommandResult) -> str:
    command_text = " ".join(result.command.argv)
    detail = result.stderr.strip() or result.stdout.strip()
    suffix = f": {detail}" if detail else ""
    return (
        "rust: Rust compiler preflight failed with exit code "
        f"{result.returncode}: {command_text}{suffix}"
    )


def _rust_host_target(stdout: str) -> str | None:
    for line in stdout.splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() == "host":
            target = value.strip()
            if target and all(
                character.isalnum() or character in {"-", "_", "."}
                for character in target
            ):
                return target
    return None


def _rust_host_target_failure_skip(
    profile: VerifyProfile,
    result: BuildCommandResult,
) -> str:
    command_text = " ".join(result.command.argv)
    detail = result.stderr.strip() or result.stdout.strip()
    suffix = f": {detail}" if detail else ""
    return (
        f"rust: profile {profile.profile_name} requires host-target discovery; "
        "Rust host-target query failed with exit code "
        f"{result.returncode}: {command_text}{suffix}"
    )


def _rust_host_target_malformed_skip(profile: VerifyProfile) -> str:
    return (
        f"rust: profile {profile.profile_name} requires host-target discovery; "
        "Rust compiler verbose version output did not contain a valid "
        "`host: <target>` line"
    )


def _rust_target_preflight_skip(result: BuildCommandResult) -> str:
    command_text = " ".join(result.command.argv)
    detail = result.stderr.strip() or result.stdout.strip()
    suffix = f": {detail}" if detail else ""
    return (
        f"rust: profile {result.command.profile_name} target preflight failed "
        f"with exit code {result.returncode}: {command_text}{suffix}"
    )
