"""Repository CI workflow contracts."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


_PR_WORKFLOWS = (
    "coverage-ratchet.yml",
    "editor.yml",
    "generated-values.yml",
    "python.yml",
)
_IMAGE_WORKFLOWS = (
    "generated-package.yml",
    "generated-values.yml",
)


def test_pr_workflows_cover_merge_queue_and_use_shared_scope() -> None:
    for name in _PR_WORKFLOWS:
        workflow = _workflow(name)
        assert "  merge_group:\n" in workflow
        assert "uses: ./.github/workflows/ci-scope.yml" in workflow


def test_generated_workflows_reuse_content_addressed_images() -> None:
    for name in _IMAGE_WORKFLOWS:
        workflow = _workflow(name)
        assert "needs.scope.outputs.ci_image" in workflow
        assert 'reuse-existing: "true"' in workflow
        assert "-tslc-ci:${GITHUB_SHA}" not in workflow


def test_image_downloads_go_through_the_script_that_repeats_them() -> None:
    for path in sorted(Path(".github/workflows").glob("*.yml")):
        assert "docker pull" not in path.read_text(encoding="utf-8"), path


def test_image_download_is_repeated_until_it_works_or_gives_up(tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    docker = tmp_path / "docker"

    def pull(failures: int) -> subprocess.CompletedProcess[str]:
        calls.write_text("", encoding="utf-8")
        docker.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "$*" >> "{calls}"\n'
            f'(( $(wc -l < "{calls}") > {failures} ))\n',
            encoding="utf-8",
        )
        docker.chmod(0o755)
        return subprocess.run(
            ["bash", ".github/scripts/pull_ci_image.sh", "example/image:tag"],
            env={
                **os.environ,
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "TSLC_PULL_WAIT_SECONDS": "0",
            },
            capture_output=True,
            text=True,
            check=False,
        )

    assert pull(failures=0).returncode == 0
    assert calls.read_text(encoding="utf-8") == "pull example/image:tag\n"

    assert pull(failures=2).returncode == 0
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 3

    gave_up = pull(failures=9)
    assert gave_up.returncode == 1
    assert "failed 4 times" in gave_up.stderr
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 4


def test_logged_commands_show_only_their_progress_lines(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    completed = subprocess.run(
        [
            "bash",
            ".github/scripts/run_with_log.sh",
            str(log),
            "bash",
            "-c",
            "echo '[progress] cpp avx2 build'; echo details; echo problem >&2; exit 3",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 3
    assert "[progress] cpp avx2 build\n" in completed.stdout
    assert "details" not in completed.stdout
    written = log.read_text(encoding="utf-8")
    assert "[progress] cpp avx2 build\ndetails\nproblem\n" in written
    assert "Exit code: 3" in written


def test_generated_package_runs_reference_and_bundle_work_in_parallel() -> None:
    workflow = _workflow("generated-package.yml")
    reference_job = workflow.split(
        "\n  reference-generated-output:\n", 1
    )[1].split("\n  package-generated-output:\n", 1)[0]
    package_job = workflow.split("\n  package-generated-output:\n", 1)[1].split(
        "\n  docs:\n", 1
    )[0]
    docs_job = workflow.split("\n  docs:\n", 1)[1].split("\n  deploy:\n", 1)[0]

    assert "timeout-minutes: 90" in reference_job
    assert "generate_release_reference_project.sh" in reference_job
    assert "verify_generated_consumers.sh" in reference_job
    assert "build_release_bundles.py" not in reference_job
    assert "package-generated-output" not in reference_job
    assert "name: tsl-generated-reference-${{ github.sha }}" in reference_job
    assert "ci-logs-generated-reference" in reference_job

    assert "timeout-minutes: 90" in package_job
    assert "build_release_bundles.py" in package_job
    assert "verify_release_archive_consumers.sh" in package_job
    assert "generate_release_reference_project.sh" not in package_job
    assert "reference-generated-output" not in package_job
    assert "name: tsl-generated-${{ github.sha }}" in package_job
    assert "tsl-generated-reference-${{ github.sha }}" not in package_job

    assert "- reference-generated-output" in docs_job
    assert "- package-generated-output" not in docs_job
    assert "tsl-generated-reference-${{ github.sha }}" in docs_job


def test_coverage_ratchets_run_as_independent_matrix_shards() -> None:
    workflow = _workflow("coverage-ratchet.yml")
    ratchet_job = workflow.split("\n  coverage-ratchet:\n", 1)[1].split(
        "\n  required-coverage:\n", 1
    )[0]
    required_job = workflow.split("\n  required-coverage:\n", 1)[1]

    for shard in (
        "coverage",
        "target-support",
        "implementation-quality",
        "benchmark",
        "benchmark-rust",
    ):
        assert f"          - {shard}\n" in ratchet_job
    assert "fail-fast: false" in ratchet_job
    assert 'case "${TSLC_RATCHET}" in' in ratchet_job
    assert "bash dev.sh target-ratchet --require-complete" in ratchet_job
    assert "bash dev.sh benchmark-ratchet --backend rust" in ratchet_job
    assert "ci-logs-coverage-ratchet-${{ matrix.ratchet }}" in ratchet_job
    assert "coverage-ratchet" in required_job
    assert "needs['coverage-ratchet'].result" in required_job


def test_generated_values_subsume_the_profile_build_matrix() -> None:
    values = _workflow("generated-values.yml")
    value_test_job = values.split("\n  generated-value-tests:\n", 1)[1].split(
        "\n  generated-", 1
    )[0]

    assert "Generated build and values" in values
    assert "./dev.sh test" in value_test_job
    assert "./dev.sh build" not in value_test_job
    assert "Generated Clang overlay build and values" in values
    assert "Generated benchmarks (x86 policy and ARM smoke)" in values
    assert not Path(".github/workflows/generated-build.yml").exists()
    readme = Path("README.md").read_text(encoding="utf-8")
    assert "actions/workflows/generated-build.yml" not in readme
    assert "actions/workflows/docs.yml" not in readme


def test_a_job_runs_every_test_file_that_builds_generated_code() -> None:
    workflows = "".join(
        path.read_text(encoding="utf-8")
        for path in sorted(Path(".github/workflows").glob("*.yml"))
    )
    marked = {
        path.as_posix()
        for path in Path("tslc/tests").glob("test_*.py")
        if "mark.generated_build\n" in path.read_text(encoding="utf-8")
    }

    assert "tslc/tests/test_checked_api_generation.py" in marked
    assert not {path for path in marked if path not in workflows}


def test_build_tests_run_completely_and_without_skips() -> None:
    section = _workflow("generated-values.yml").split(
        "\n  generated-build-tests:\n", 1
    )[1].split("\n  required-generated:\n", 1)[0]

    assert "shard: [0, 1, 2, 3]" in section
    assert '--shard "${{ matrix.shard }}/4"' in section
    assert "--run-generated-builds" in section
    assert "--forbid-skips" in section
    assert "tslc/tests/test_build_verify.py \\\n" in section
    assert "tslc/tests/test_value_tests.py\n" in section


def test_pytest_options_split_a_run_and_turn_skips_into_failures(
    tmp_path: Path,
) -> None:
    source = tmp_path / "test_sample.py"
    source.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('number', range(5))\n"
        "def test_number(number):\n"
        "    if number == 4:\n"
        "        pytest.skip('no tool')\n",
        encoding="utf-8",
    )

    def run(*options: str) -> str:
        return subprocess.run(
            (
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                "conftest",
                *options,
                str(source),
            ),
            env={**os.environ, "PYTHONPATH": "tslc/src:tslc/tests"},
            capture_output=True,
            text=True,
            check=False,
        ).stdout

    assert "4 passed, 1 skipped" in run()
    assert "2 passed" in run("--shard", "1/2")
    assert "2 passed, 1 skipped" in run("--shard", "0/2")
    forbidden = run("--forbid-skips")
    assert "1 failed, 4 passed" in forbidden
    assert "no tool" in forbidden


def test_python_shard_paths_are_not_interpolated_as_shell_code() -> None:
    workflow = _workflow("python.yml")

    assert "matrix.python_test_shard.paths_json" in workflow
    assert "json.loads(os.environ" in workflow
    assert "python -m pytest -q ${{" not in workflow


def test_required_jobs_check_out_the_shared_result_checker() -> None:
    for name in _PR_WORKFLOWS:
        workflow = _workflow(name)
        required_job = workflow[workflow.index("\n  required-") :]
        checkout = required_job.index("uses: actions/checkout@v5")
        checker = required_job.index(
            "bash .github/scripts/require_ci_results.sh"
        )
        assert checkout < checker


def test_atomic_release_workflow_is_the_only_publication_owner() -> None:
    release = _workflow("release.yml")
    assert "gh release create" in release
    assert "gh release upload" in release
    assert "contents: write" in release
    assert "environment: release" in release
    for path in sorted(Path(".github/workflows").glob("*.yml")):
        if path.name == "release.yml":
            continue
        workflow = path.read_text(encoding="utf-8")
        assert "gh release create" not in workflow
        assert "gh release upload" not in workflow
        assert "contents: write" not in workflow


def test_required_result_checker_enforces_selected_jobs() -> None:
    script = ".github/scripts/require_ci_results.sh"
    subprocess.run(
        ("bash", script, "selected", "true", "success", "omitted", "false", "skipped"),
        check=True,
    )
    failed = subprocess.run(
        ("bash", script, "selected", "true", "skipped"),
        check=False,
        capture_output=True,
        text=True,
    )
    assert failed.returncode == 1
    assert "expected success, got skipped" in failed.stdout


def _workflow(name: str) -> str:
    return Path(".github/workflows", name).read_text(encoding="utf-8")
