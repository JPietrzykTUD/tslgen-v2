"""The generated per-profile projects actually compile (C++ and Rust).

Skips a backend whose toolchain is unavailable; fails on any build error.
"""

from __future__ import annotations

from copy import copy
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tarfile
import textwrap
from types import MappingProxyType

import pytest

from algorithm_conformance import (
    ALGORITHM_CONFORMANCE_CASES,
    SHARED_ALGORITHM_BEHAVIOR_CASE,
    conformance_issues,
)
from algorithm_conformance_cpp import (
    cpp_algorithm_compile_identities,
    render_cpp_algorithm_behavior,
    render_cpp_algorithm_compile_witness,
)
from algorithm_conformance_rust import (
    render_rust_algorithm_behavior,
    render_rust_algorithm_compile_witness,
    rust_algorithm_compile_identities,
)
from tslc.api import generate_project, verify_project, write_artifacts
from tslc.backend.algorithm_surface import ALGORITHM_CALLABLE_FORMS
from tslc.backend.cpp_profile_model import cpp_project_render_model
from tslc.backend.helper_requirements import BackendHelperPlan
from tslc.compiler_assets import load_default_render_assets
from tslc.diagnostics import has_errors
from tslc.maintenance.build_verified import BUILD_VERIFIED_PRIMITIVE_SETS
from tslc.output.artifacts import ArtifactSet
from tslc.output.verify_model import (
    BackendToolchain,
    VerifyBackend,
    VerifyCompileFailure,
    VerifyProfile,
    VerifyProject,
)
from tslc.render.cpp_project import cpp_artifacts

pytestmark = pytest.mark.generated_build


def _build_verified(test_name: str) -> list[str]:
    """The typed evidence entry this test compiles; keys mirror test names.

    ``coverage_inventory`` reports the same constant as build-verified, so a
    test may only consume the entry named after itself.
    """

    return list(BUILD_VERIFIED_PRIMITIVE_SETS[test_name])


def _cmake_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("ZIG_LOCAL_CACHE_DIR", str(tmp_path / "zig-local-cache"))
    env.setdefault("ZIG_GLOBAL_CACHE_DIR", str(tmp_path / "zig-global-cache"))
    _prefer_host_compiler_for_native_cmake(env)
    return env


def _prefer_host_compiler_for_native_cmake(env: dict[str, str]) -> None:
    if _compiler_basename(env.get("CXX", "")) == "zig":
        env["CXX"] = "c++"
    if _compiler_basename(env.get("CC", "")) == "zig":
        env["CC"] = "cc"


def _compiler_basename(command: str) -> str:
    parts = shlex.split(command)
    if not parts:
        return ""
    return Path(parts[0]).name


def _native_clangxx() -> str | None:
    candidates = (
        shutil.which("clang++-22"),
        "/usr/bin/clang++",
        shutil.which("clang++"),
    )
    for candidate in candidates:
        if candidate is None or not Path(candidate).is_file():
            continue
        target = subprocess.run(
            (candidate, "-dumpmachine"),
            check=False,
            capture_output=True,
            text=True,
        )
        if target.returncode == 0 and "linux" in target.stdout and "wasm" not in target.stdout:
            return candidate
    return None


def test_generated_profiles_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_generated_profiles_build"),
        # Include an exotic-flag profile so feature-flag-spelling regressions
        # are caught by the build, not just inspection.
        profiles=["scalar", "sse2", "avx", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(tmp_path, result.rendered.verify, run_quality_checks=True)
    assert report.diagnostics == (), report.diagnostics
    # Each selected Rust profile also passes strict compiler, rustdoc, and
    # selected Clippy gates before its generated tests compile.
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_cpp_incomplete_compaction_keeps_admitted_algorithms_compilable(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
    cpp_helper_plan: BackendHelperPlan,
) -> None:
    compiler = shutil.which("c++")
    if compiler is None:
        pytest.skip("a native C++ compiler is required")
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        profiles=["scalar"],
        backends=["cpp"],
        render_artifacts=False,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    profile = copy(result.emitted_profiles[0])
    specializations = {
        name: specs
        for name, specs in profile.specializations("cpp").items()
        if name != "compress_store"
    }
    object.__setattr__(
        profile,
        "specializations_by_backend",
        MappingProxyType({"cpp": MappingProxyType(specializations)}),
    )
    artifacts = ArtifactSet.create(
        tuple(
            cpp_artifacts(
                (profile,),
                load_default_render_assets(),
                media_type="text/x-c++",
                model=cpp_project_render_model((profile,), cpp_helper_plan),
            )
        )
    )
    generated = tmp_path / "generated"
    write_report = write_artifacts(artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    public_api = (generated / "cpp" / "public-api.json").read_text(
        encoding="utf-8"
    )
    assert '"name": "transform_unary"' in public_api
    assert '"name": "predicate_unary"' in public_api
    assert '"name": "select_unary"' not in public_api

    source = tmp_path / "partial_algorithm.cpp"
    source.write_text(
        textwrap.dedent(
            """
            #include <tsl.hpp>

            struct identity {
              template <class Vec>
              typename Vec::register_type operator()(
                  typename ::tsl::reg_param<Vec>::type value) const {
                return value;
              }
            };

            struct never {
              template <class Vec>
              typename Vec::mask_type operator()(
                  typename ::tsl::reg_param<Vec>::type) const {
                return {};
              }
            };

            int main() {
              int input[]{1, 2};
              int output[]{0, 0};
              ::tsl::algo::fixed_integral_mask_type<1, int> masks[2]{};
              ::tsl::algo::transform_unary<
                  ::tsl::dataparallel::fixed<1>,
                  ::tsl::algo::alignment::unaligned>(
                      identity{}, input, output, 2);
              (void)::tsl::algo::predicate_unary<
                  ::tsl::dataparallel::fixed<1>,
                  ::tsl::algo::alignment::unaligned>(
                      never{}, input, masks, 2);
              return output[0] == 1 ? 0 : 1;
            }
            """
        ),
        encoding="utf-8",
    )
    executable = tmp_path / "partial_algorithm"
    compiled = subprocess.run(
        (
            compiler,
            "-std=c++17",
            "-DTSL_PROFILE_SCALAR",
            f"-I{generated / 'cpp' / 'include'}",
            str(source),
            "-o",
            str(executable),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run(
        (str(executable),), check=False, capture_output=True, text=True
    )
    assert executed.returncode == 0, executed.stderr


_FUZZ_LANES = (
    ("si8", "std::int8_t", "i8"),
    ("ui16", "std::uint16_t", "u16"),
    ("si32", "std::int32_t", "i32"),
    ("ui64", "std::uint64_t", "u64"),
    ("f32", "float", "f32"),
    ("f64", "double", "f64"),
)


def test_fuzz_inputs_are_the_same_in_both_languages(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    cxx, rustc = shutil.which("c++"), shutil.which("rustc")
    if cxx is None or rustc is None:
        pytest.skip("a native C++ compiler and rustc are required")
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["add"],
        profiles=["scalar"],
        type_tags=["si32"],
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    generated = tmp_path / "generated"
    write_artifacts(result.artifacts, generated)
    cpp_draws = "".join(
        f"""
    for (int i = 0; i < 2000; ++i) {{
        show(tsl::test::fuzz_next<{cpp}>(rng));
        {f"show(tsl::test::fuzz_exact_summand<{cpp}>(rng));" if tag.startswith("f") else ""}
        std::printf("%d", tsl::test::in_integer_range<std::int32_t>(tsl::test::fuzz_next<{cpp}>(rng)));
        std::printf("%d", tsl::test::in_integer_range<std::uint64_t>(tsl::test::fuzz_next<{cpp}>(rng)));
    }}"""
        for tag, cpp, _ in _FUZZ_LANES
    )
    rust_draws = "".join(
        f"""
    for _ in 0..2000 {{
        show({rust}::fuzz_next(&mut rng).to_ne_bytes());
        {f"show({rust}::fuzz_exact_summand(&mut rng).to_ne_bytes());" if tag.startswith("f") else ""}
        print!("{{}}", in_integer_range::<i32>({rust}::fuzz_next(&mut rng)) as u8);
        print!("{{}}", in_integer_range::<u64>({rust}::fuzz_next(&mut rng)) as u8);
    }}"""
        for tag, _, rust in _FUZZ_LANES
    )
    cpp_source = tmp_path / "draws.cpp"
    cpp_source.write_text(
        textwrap.dedent(
            """\
            #include "tsl_test_core.hpp"
            template <class T> void show(T value) {
                unsigned char bytes[sizeof(T)];
                std::memcpy(bytes, &value, sizeof(T));
                for (unsigned char byte : bytes) std::printf("%02x", byte);
                std::printf(" ");
            }
            int main() {
                std::uint64_t rng = 12345;
            """
        ).replace("#include", "#include <cstring>\n#include", 1)
        + cpp_draws
        + "\n}\n",
        encoding="utf-8",
    )
    rust_source = tmp_path / "draws.rs"
    helpers = generated / "rust" / "src" / "tsl_test_core.rs"
    rust_source.write_text(
        f"""#[path = {json.dumps(str(helpers))}]
#[allow(dead_code)]
mod helpers;
use helpers::*;
fn show<const N: usize>(bytes: [u8; N]) {{
    for byte in bytes {{ print!("{{:02x}}", byte); }}
    print!(" ");
}}
fn main() {{
    let mut rng: u64 = 12345;
{rust_draws}
}}
""",
        encoding="utf-8",
    )
    outputs = []
    for command in (
        (
            cxx,
            "-std=c++17",
            "-DTSL_PROFILE_SCALAR",
            f"-I{generated / 'cpp' / 'include'}",
            str(cpp_source),
            "-o",
            str(tmp_path / "draws_cpp"),
        ),
        (rustc, "--edition=2021", str(rust_source), "-o", str(tmp_path / "draws_rust")),
    ):
        compiled = subprocess.run(command, check=False, capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr
        executed = subprocess.run((command[-1],), check=True, capture_output=True, text=True)
        outputs.append(executed.stdout)
    cpp_output, rust_output = outputs
    assert len(cpp_output) > 100_000
    assert cpp_output == rust_output


def test_cpp_core_headers_are_self_contained(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    compilers = tuple(
        dict.fromkeys(
            compiler
            for compiler in (shutil.which("c++"), _native_clangxx())
            if compiler is not None
        )
    )
    if not compilers:
        pytest.skip("a native C++ compiler is required")
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["add"],
        profiles=["scalar"],
        backends=["cpp"],
        type_tags=["si32"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    headers = (
        "tsl_core_detail_types.hpp",
        "tsl_core_detail_memory.hpp",
        "tsl_core_detail_scalar.hpp",
        "tsl_core_detail_mask.hpp",
        "tsl_core_detail_io.hpp",
        "tsl_core.hpp",
    )
    for compiler in compilers:
        compiler_name = Path(compiler).name.replace("+", "x")
        for header in headers:
            source = tmp_path / f"{compiler_name}_{header}.cpp"
            source.write_text(f"#include <{header}>\n", encoding="utf-8")
            compiled = subprocess.run(
                (
                    compiler,
                    "-std=c++17",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-pedantic",
                    "-fsyntax-only",
                    f"-I{generated / 'cpp' / 'include'}",
                    str(source),
                ),
                check=False,
                capture_output=True,
                text=True,
            )
            assert compiled.returncode == 0, (
                f"{compiler} could not compile {header}:\n{compiled.stderr}"
            )


def test_clang_vector_overlay_builds_and_runs_through_opt_in_target(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    clangxx = _native_clangxx()
    sde = Path("/opt/intel-sde/sde64")
    if shutil.which("cmake") is None or clangxx is None or not sde.exists():
        pytest.skip("native clang++, cmake, and Intel SDE are required")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_clang_vector_overlay_builds_and_runs_through_opt_in_target"),
        profiles=["sse2", "skylake", "icelake_rockerlake"],
        type_tags=("si32", "ui8", "ui32", "f32", "f64"),
        backends=["cpp"],
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    clang_cases = {
        (
            profile.profile_name,
            case.call_name,
            case.type_tag,
            case.differential.hardware_extension,
        )
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if case.call_name in {"compress", "expand"}
        and case.differential is not None
        and case.differential.hardware_extension
        in {
            "clang_v128",
            "clang_v256",
            "clang_v512",
            "clang_v128_bool",
            "clang_v256_bool",
            "clang_v512_bool",
        }
    }
    assert {
        (profile, primitive, type_tag, extension)
        for profile, type_tag, extension in (
            ("skylake", "ui8", "clang_v128"),
            ("skylake", "ui8", "clang_v128_bool"),
            ("skylake", "ui32", "clang_v256"),
            ("skylake", "ui32", "clang_v256_bool"),
            ("skylake", "ui32", "clang_v512"),
            ("skylake", "ui32", "clang_v512_bool"),
            ("skylake", "f32", "clang_v128"),
            ("skylake", "f32", "clang_v128_bool"),
            ("icelake_rockerlake", "ui8", "clang_v128"),
            ("icelake_rockerlake", "ui8", "clang_v128_bool"),
            ("icelake_rockerlake", "ui32", "clang_v512"),
            ("icelake_rockerlake", "ui32", "clang_v512_bool"),
        )
        for primitive in ("compress", "expand")
    } <= clang_cases

    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    consumer = tmp_path / "clang-vector-consumer"
    consumer.mkdir()
    (consumer / "CMakeLists.txt").write_text(
        textwrap.dedent(
            f"""
            cmake_minimum_required(VERSION 3.20)
            project(tsl_clang_vector_consumer LANGUAGES CXX)

            include(FetchContent)
            set(TSL_PROFILE sse2 CACHE STRING "TSL profile" FORCE)
            set(TSL_BUILD_TESTS OFF CACHE BOOL "TSL tests" FORCE)
            FetchContent_Declare(tsl SOURCE_DIR "{(generated / 'cpp').as_posix()}")
            FetchContent_MakeAvailable(tsl)

            add_executable(clang_vector_probe main.cpp)
            target_link_libraries(clang_vector_probe PRIVATE tsl::sse2_clang)
            target_compile_options(
              clang_vector_probe PRIVATE -Werror=expansion-to-defined)
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (consumer / "main.cpp").write_text(
        textwrap.dedent(
            """
            #include <cmath>
            #include <cstdint>
            #include <tsl.hpp>

            int main() {
              using Vec = tsl::dataparallel::simd_for_t<
                  tsl::dataparallel::clang_fixed<4>, std::int32_t>;
              using FloatVec = tsl::dataparallel::simd_for_t<
                  tsl::dataparallel::clang_fixed<4>, float>;
              using WideVec = tsl::dataparallel::simd_for_t<
                  tsl::dataparallel::clang_fixed<64>, std::uint8_t>;
              using SmallVec = tsl::dataparallel::simd_for_t<
                  tsl::dataparallel::clang_fixed<2>, double>;
#if __has_feature(ext_vector_type_boolean)
              using BoolVec = tsl::dataparallel::simd_for_t<
                  tsl::dataparallel::clang_fixed<
                      4, tsl::dataparallel::clang_mask::boolean_vector>,
                  std::int32_t>;
              using BoolSmallVec = tsl::dataparallel::simd_for_t<
                  tsl::dataparallel::clang_fixed<
                      2, tsl::dataparallel::clang_mask::boolean_vector>,
                  double>;
#endif
              Vec::register_type left = {1, 2, 3, 4};
              Vec::register_type right = {4, 3, 2, 1};
              auto sum = tsl::add<Vec>(left, right);
              Vec::register_type abs_input = {-1, INT32_MIN, 3, -4};
              auto magnitude = tsl::abs<Vec>(abs_input);
              Vec::register_type compared_right = {1, 0, 3, 0};
              auto equal = tsl::equal<Vec>(left, compared_right);
              auto odd = tsl::to_mask<Vec>(static_cast<Vec::imask_type>(0b1010));
              auto blended = tsl::select<Vec>(odd, compared_right, left);
              auto all = tsl::mask_true<Vec>();
              auto none = tsl::mask_false<Vec>();
              auto both = tsl::mask_binary_and<Vec>(equal, odd);
              auto either = tsl::mask_binary_or<Vec>(equal, odd);
              auto different = tsl::mask_binary_xor<Vec>(equal, odd);
              auto inverted = tsl::mask_binary_not<Vec>(equal);
              FloatVec::register_type float_left = {1.0f, 2.0f, 3.0f, 4.0f};
              FloatVec::register_type float_right = {1.0f, 0.0f, 3.0f, 0.0f};
              auto float_equal = tsl::equal<FloatVec>(float_left, float_right);
              FloatVec::register_type float_abs_input = {-0.0f, -1.5f, 2.0f, -3.25f};
              auto float_magnitude = tsl::abs<FloatVec>(float_abs_input);
              constexpr std::uint64_t wide_bits = 0x8000000000000001ull;
              auto wide = tsl::to_mask<WideVec>(wide_bits);
              auto small = tsl::to_mask<SmallVec>(
                  static_cast<SmallVec::imask_type>(0xff));
#if __has_feature(ext_vector_type_boolean)
              BoolVec::register_type bool_left = {1, 2, 3, 4};
              BoolVec::register_type bool_right = {1, 0, 3, 0};
              BoolVec::register_type bool_abs_input = {-1, INT32_MIN, 3, -4};
              auto bool_magnitude = tsl::abs<BoolVec>(bool_abs_input);
              auto bool_equal = tsl::equal<BoolVec>(bool_left, bool_right);
              auto bool_odd = tsl::to_mask<BoolVec>(
                  static_cast<BoolVec::imask_type>(0b1010));
              auto bool_both = tsl::mask_binary_and<BoolVec>(bool_equal, bool_odd);
              auto bool_either = tsl::mask_binary_or<BoolVec>(bool_equal, bool_odd);
              auto bool_different = tsl::mask_binary_xor<BoolVec>(bool_equal, bool_odd);
              auto bool_inverted = tsl::mask_binary_not<BoolVec>(bool_equal);
              auto bool_blended = tsl::select<BoolVec>(bool_odd, bool_right, bool_left);
              auto bool_small = tsl::to_mask<BoolSmallVec>(
                  static_cast<BoolSmallVec::imask_type>(0xff));
#endif
              return sum[0] == 5 && sum[3] == 5 &&
                             magnitude[0] == 1 && magnitude[1] == INT32_MIN &&
                             magnitude[2] == 3 && magnitude[3] == 4 &&
                             tsl::hadd<Vec>(sum) == 20 &&
                             tsl::to_integral<Vec>(equal) == 0b0101 &&
                             tsl::to_integral<Vec>(odd) == 0b1010 &&
                             tsl::to_integral<Vec>(all) == 0b1111 &&
                             tsl::to_integral<Vec>(none) == 0 &&
                             tsl::to_integral<Vec>(both) == 0 &&
                             tsl::to_integral<Vec>(either) == 0b1111 &&
                             tsl::to_integral<Vec>(different) == 0b1111 &&
                             tsl::to_integral<Vec>(inverted) == 0b1010 &&
                             tsl::mask_population_count<Vec>(odd) == 2 &&
                             tsl::to_integral<FloatVec>(float_equal) == 0b0101 &&
                             !std::signbit(float_magnitude[0]) &&
                             float_magnitude[1] == 1.5f &&
                             float_magnitude[2] == 2.0f &&
                             float_magnitude[3] == 3.25f &&
                             tsl::to_integral<WideVec>(wide) == wide_bits &&
                             tsl::to_integral<SmallVec>(small) == 0b11 &&
                             tsl::mask_population_count<SmallVec>(small) == 2 &&
#if __has_feature(ext_vector_type_boolean)
                             tsl::to_integral<BoolSmallVec>(bool_small) == 0b11 &&
                             tsl::mask_population_count<BoolSmallVec>(bool_small) == 2 &&
                             bool_magnitude[0] == 1 &&
                             bool_magnitude[1] == INT32_MIN &&
                             bool_magnitude[2] == 3 && bool_magnitude[3] == 4 &&
                             tsl::to_integral<BoolVec>(bool_equal) == 0b0101 &&
                             tsl::to_integral<BoolVec>(bool_odd) == 0b1010 &&
                             tsl::to_integral<BoolVec>(bool_both) == 0 &&
                             tsl::to_integral<BoolVec>(bool_either) == 0b1111 &&
                             tsl::to_integral<BoolVec>(bool_different) == 0b1111 &&
                             tsl::to_integral<BoolVec>(bool_inverted) == 0b1010 &&
                             bool_blended[0] == 1 && bool_blended[1] == 0 &&
                             bool_blended[2] == 3 && bool_blended[3] == 0 &&
#endif
                             blended[0] == 1 && blended[1] == 0 &&
                             blended[2] == 3 && blended[3] == 0
                         ? 0
                         : 1;
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )

    build = tmp_path / "clang-vector-build"
    configured = subprocess.run(
        (
            "cmake",
            "-S",
            str(consumer),
            "-B",
            str(build),
            f"-DCMAKE_CXX_COMPILER={clangxx}",
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert configured.returncode == 0, configured.stderr + configured.stdout
    built = subprocess.run(
        ("cmake", "--build", str(build), "--target", "clang_vector_probe"),
        check=False,
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr + built.stdout
    executed = subprocess.run(
        (str(build / "clang_vector_probe"),),
        check=False,
        capture_output=True,
        text=True,
    )
    assert executed.returncode == 0, executed.stderr + executed.stdout

    report = verify_project(
        generated,
        result.rendered.verify,
        toolchains={
            "cpp": BackendToolchain.create(compiler=str(clangxx)),
        },
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    assert report.skipped == (), report.skipped
    assert report.diagnostics == (), report.diagnostics
    test_commands = tuple(
        command
        for command in report.commands
        if command.command.backend_id == "cpp"
        and command.command.step == "test"
    )
    assert {command.command.profile_name for command in test_commands} == {
        "sse2",
        "skylake",
        "icelake_rockerlake",
    }
    assert all("values_clang" in command.stdout for command in test_commands)


def test_rust_target_feature_body_builds_with_typed_vector_owner(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    source = tmp_path / "typed_owner_probe.tsl"
    source.write_text(
        "prim<s:=(m,s)> typed_owner_probe(mask, position):\n"
        "  impls:\n"
        "    avx2:\n"
        "      ?i?:\n"
        "        requires [avx, avx2]\n"
        "        implementation:\n"
        '          tsil "complete(cast<static>(type(base::in), '
        'mask<test>(mask, cast<static>(type(scalar::size), position))));"\n',
        encoding="utf-8",
    )
    result = generate_project(
        [data_root, source],
        machine_profiles_path=machine_profiles_path,
        primitives=["typed_owner_probe"],
        profiles=["avx2"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    profile = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "rust/src/tsl_avx2.rs"
    )
    assert "<Simd<i32, Avx2> as SimdVector>::mask_lane_test" in profile

    output_root = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, output_root)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(output_root, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_cpp_fetch_content_consumer_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    if shutil.which("cmake") is None:
        pytest.skip("cmake not available")
    if shutil.which("c++") is None:
        pytest.skip("C++ compiler not available")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_cpp_fetch_content_consumer_builds"),
        profiles=["scalar"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    write_report = write_artifacts(result.artifacts, tmp_path / "generated")
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / "CMakeLists.txt").write_text(
        textwrap.dedent(
            f"""
            cmake_minimum_required(VERSION 3.20)
            project(tsl_consumer LANGUAGES CXX)

            include(FetchContent)
            set(TSL_PROFILE scalar CACHE STRING "TSL profile" FORCE)
            FetchContent_Declare(tsl SOURCE_DIR "{(tmp_path / "generated" / "cpp").as_posix()}")
            FetchContent_MakeAvailable(tsl)

            add_executable(consumer main.cpp)
            target_link_libraries(consumer PRIVATE tsl::tsl)
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (consumer / "main.cpp").write_text(
        textwrap.dedent(
            """
            #include <cstdint>
            #include <tsl.hpp>

            int main() {
              using Vec = tsl::simd<std::int32_t, tsl::scalar>;
              static_assert(
                  tsl::implementation_state_v<tsl::primitive::add, Vec> ==
                  tsl::implementation_state::fallback);
              return tsl::add<Vec>(1, 2) == 3 ? 0 : 1;
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    build = tmp_path / "consumer-build"
    env = _cmake_env(tmp_path)
    configure = subprocess.run(
        ("cmake", "-S", str(consumer), "-B", str(build)),
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert configure.returncode == 0, configure.stderr + configure.stdout
    built = subprocess.run(
        ("cmake", "--build", str(build), "--target", "consumer"),
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert built.returncode == 0, built.stderr + built.stdout


def test_rust_path_dependency_consumer_builds(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    if shutil.which("cargo") is None:
        pytest.skip("cargo not available")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_rust_path_dependency_consumer_builds"),
        profiles=["scalar", "sse2", "avx2"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    consumer = tmp_path / "rust-consumer"
    (consumer / "src").mkdir(parents=True)
    (consumer / "Cargo.toml").write_text(
        textwrap.dedent(
            f"""
            [package]
            name = "tsl-rust-consumer"
            version = "0.0.0"
            edition = "2021"

            [dependencies]
            tsl = {{ path = "{(generated / 'rust').as_posix()}", default-features = false }}
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (consumer / "src" / "main.rs").write_text(
        textwrap.dedent(
            """
            use tsl::primitive::Add;
            use tsl::{Mask, PreconditionError, Simd};
            use tsl::tsl_core::{
                ImplementationState, ImplementationStateOf, Scalar,
                Simd as LowerSimd,
            };

            fn main() {
                assert_eq!(
                    <tsl::profile::Profile as ImplementationStateOf<
                        Add,
                        LowerSimd<i32, Scalar>,
                    >>::VALUE,
                    ImplementationState::Fallback,
                );
                let sum = tsl::profile::add::<LowerSimd<i32, Scalar>>(1, 2);
                assert_eq!(sum, 3);

                let source = [1_i32, 2, 3, 4, 99];
                let mut value = Simd::<i32, 4>::from_slice(&source);
                assert_eq!(Simd::<i32, 4>::LANES, 4);
                assert_eq!(value.to_array(), [1, 2, 3, 4]);
                assert_eq!(value.lane(0), 1);
                assert_eq!(value.lane(3), 4);
                value.set_lane(1, 7);
                assert_eq!(format!("{value:?}"), "[1, 7, 3, 4]");

                let mut destination = [88_i32; 6];
                value.copy_to_slice(&mut destination);
                assert_eq!(destination, [1, 7, 3, 4, 88, 88]);

                let mut pointer_destination = [0_i32; 4];
                let pointer_value =
                    unsafe { Simd::<i32, 4>::from_ptr(source.as_ptr()) };
                unsafe {
                    pointer_value.copy_to_ptr(pointer_destination.as_mut_ptr());
                }
                assert_eq!(pointer_destination, [1, 2, 3, 4]);

                let bytes = [
                    0_u8, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
                    16, 17,
                ];
                let unaligned = Simd::<u8, 16>::from_slice(&bytes[1..]);
                assert_eq!(
                    unaligned.to_array(),
                    [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16],
                );

                let mut mask = Mask::<i32, 4>::from_bitmask(0b1_0101);
                assert_eq!(Mask::<i32, 4>::LANES, 4);
                assert_eq!(mask.to_bitmask(), 0b0101);
                assert_eq!(mask.to_array(), [true, false, true, false]);
                assert!(mask.test(0));
                assert_eq!(mask.count_ones(), 2);
                assert!(mask.any());
                assert!(!mask.all());
                mask.set(3, true);
                assert_eq!(mask.to_bitmask(), 0b1101);
                assert_eq!(mask.cast::<f32>().to_bitmask(), 0b1101);
                assert_eq!((mask & !Mask::splat(false)).to_bitmask(), 0b1101);

                let left = Simd::<i32, 4>::from_array([1, -2, i32::MAX, i32::MIN]);
                let right = Simd::<i32, 4>::from_array([2, 3, 1, -1]);
                assert_eq!(left.add(right).to_array(), [3, 1, i32::MIN, i32::MAX]);
                assert_eq!(
                    left.add_masked(
                        Mask::from_array([true, false, true, false]),
                        right,
                    )
                    .to_array(),
                    [3, -2, i32::MIN, i32::MIN],
                );
                assert_eq!(
                    left.add_masked_zero(
                        Mask::from_array([true, false, true, false]),
                        right,
                    )
                    .to_array(),
                    [3, 0, i32::MIN, 0],
                );
                assert_eq!((left + right).to_array(), [3, 1, i32::MIN, i32::MAX]);
                assert_eq!((&left + right).to_array(), [3, 1, i32::MIN, i32::MAX]);
                assert_eq!((left + &right).to_array(), [3, 1, i32::MIN, i32::MAX]);
                assert_eq!((&left + &right).to_array(), [3, 1, i32::MIN, i32::MAX]);
                assert_eq!((left - right).to_array(), [-1, -5, i32::MAX - 1, i32::MIN + 1]);
                assert_eq!((left * right).to_array(), [2, -6, i32::MAX, i32::MIN]);
                assert_eq!((-left).to_array(), [-1, 2, i32::MIN + 1, i32::MIN]);
                assert_eq!((-&left).to_array(), [-1, 2, i32::MIN + 1, i32::MIN]);

                let mut assigned = left;
                assigned += &right;
                assigned -= right;
                assigned *= Simd::splat(2);
                assert_eq!(assigned.to_array(), [2, -4, -2, 0]);

            let dividend = Simd::<i32, 4>::from_array([7, -7, i32::MIN, 9]);
            let divisor = Simd::<i32, 4>::from_array([3, 3, -1, 2]);
            assert_eq!(
                unsafe { dividend.div(divisor) }.to_array(),
                [2, -2, i32::MIN, 4],
            );
            assert_eq!(
                unsafe { dividend.r#mod(divisor) }.to_array(),
                [1, -1, 0, 1],
            );
            let zero_divisor = Simd::from_array([1, 0, 1, 1]);
            assert!(matches!(
                dividend.div_checked(zero_divisor),
                Err(PreconditionError::ZeroDivisor),
            ));
            assert!(matches!(
                dividend.mod_checked(zero_divisor),
                Err(PreconditionError::ZeroDivisor),
            ));

                assert_eq!((left & right).to_array(), [0, 2, 1, i32::MIN]);
                assert_eq!((left | right).to_array(), [3, -1, i32::MAX, -1]);
                assert_eq!((left ^ right).to_array(), [3, -3, i32::MAX - 1, i32::MAX]);
                assert_eq!((!left).to_array(), [-2, 1, i32::MIN, i32::MAX]);

                assert_eq!(left.simd_eq(left).to_array(), [true; 4]);
                assert_eq!(left.simd_ne(right).to_array(), [true; 4]);
                assert_eq!(left.simd_lt(right).to_array(), [true, true, false, true]);
                assert_eq!(left.simd_le(right).to_array(), [true, true, false, true]);
                assert_eq!(left.simd_gt(right).to_array(), [false, false, true, false]);
                assert_eq!(left.simd_ge(right).to_array(), [false, false, true, false]);
                assert_eq!(left, left);
                assert_ne!(left, right);
                assert_eq!(
                    Mask::<i32, 4>::from_array([true, false, false, true])
                        .select(left, right)
                        .to_array(),
                    [1, 3, 1, i32::MIN],
                );

                assert_eq!(
                    Simd::<i32, 4>::from_array([-2, 0, 3, i32::MAX])
                        .cast::<f32>()
                        .to_array(),
                    [-2.0, 0.0, 3.0, 2_147_483_648.0],
                );
                assert_eq!(
                    Simd::<i32, 4>::from_array([-2, 0, 3, i32::MAX])
                        .convert_lanes::<f32>()
                        .to_array(),
                    [-2.0, 0.0, 3.0, 2_147_483_648.0],
                );
                assert_eq!(
                    Simd::<f32, 4>::from_array([
                        f32::NEG_INFINITY,
                        -1.9,
                        f32::INFINITY,
                        f32::NAN,
                    ])
                    .cast::<i32>()
                    .to_array(),
                    [i32::MIN, -1, i32::MAX, 0],
                );
                let floating_bits = Simd::<u32, 4>::from_array([
                    0x8000_0000,
                    0x7fc0_1234,
                    0x3f80_0000,
                    0,
                ]);
                let floating = Simd::<f32, 4>::from_bits(floating_bits);
                assert_eq!(floating.to_bits(), floating_bits);
                assert_eq!(
                    (-floating).to_bits().to_array(),
                    [0, 0xffc0_1234, 0xbf80_0000, 0x8000_0000],
                );
                let floating_dividend =
                    Simd::<f32, 4>::from_array([0.0, -0.0, 1.0, f32::NAN]);
                let floating_divisor =
                    Simd::<f32, 4>::from_array([1.0, 1.0, 0.0, 1.0]);
            let floating_quotient = floating_dividend.div(floating_divisor);
                assert_eq!(floating_quotient.to_bits().to_array()[..2], [0, 0x8000_0000]);
                assert!(floating_quotient.to_array()[2].is_infinite());
                assert!(floating_quotient.to_array()[3].is_nan());
                assert_ne!(floating_dividend, floating_dividend);

                assert_eq!((Simd::<i32, 4>::splat(1) << 33_u64).to_array(), [2; 4]);
                assert_eq!((Simd::<i32, 4>::splat(1) << -1_i8).to_array(), [i32::MIN; 4]);
                assert_eq!((Simd::<i32, 4>::splat(-8) >> 34_u16).to_array(), [-2; 4]);
                assert_eq!(
                    (Simd::<i32, 4>::splat(1)
                        << Simd::<i32, 4>::from_array([0, 1, 31, -1]))
                    .to_array(),
                    [1, 2, i32::MIN, i32::MIN],
                );
                let mut shifted = Simd::<i32, 4>::splat(1);
                shifted <<= &33_u32;
                shifted >>= 1_i16;
                assert_eq!(shifted.to_array(), [1; 4]);

                assert_eq!(tsl::set1::<i32, 4>(7).to_array(), [7; 4]);
                // SAFETY: every count is less than 32.
                let (by_three, each) = unsafe {
                    (
                        Simd::<i32, 4>::splat(1).shift_left(3_i32),
                        Simd::<i32, 4>::splat(1)
                            .shift_left_each(Simd::from_array([0, 1, 31, 2])),
                    )
                };
                assert_eq!(by_three.to_array(), [8; 4]);
                assert_eq!(each.to_array(), [1, 2, i32::MIN, 4]);
                assert_eq!(
                    Simd::<i32, 4>::splat(1)
                        .shift_left_wrapping_each(Simd::from_array([0, 1, 31, 33]))
                        .to_array(),
                    [1, 2, i32::MIN, 2],
                );
                assert_eq!(
                    Simd::<i32, 4>::splat(1).shift_left_imm::<2>().to_array(),
                    [4; 4],
                );
                assert_eq!(
                    Simd::<i32, 4>::splat(1)
                        .shift_left_imm_masked::<2>(
                            Mask::from_array([true, false, true, false]),
                        )
                        .to_array(),
                    [4, 1, 4, 1],
                );

                let mut comprehensive_memory = [0_i32; 4];
                let memory_mask =
                    Mask::from_array([true, false, true, false]);
                unsafe {
                    left.store_masked::<false>(
                        memory_mask,
                        comprehensive_memory.as_mut_ptr(),
                    );
                }
                assert_eq!(
                    comprehensive_memory,
                    [1, 0, i32::MAX, 0],
                );
                let masked_load = unsafe {
                    tsl::load_masked_zero::<i32, 4, false>(
                        memory_mask,
                        comprehensive_memory.as_ptr(),
                    )
                };
                assert_eq!(
                    masked_load.to_array(),
                    [1, 0, i32::MAX, 0],
                );
                unsafe {
                    tsl::store::<i32, 4, false>(
                        comprehensive_memory.as_mut_ptr().add(2),
                        123,
                    );
                }
                assert_eq!(comprehensive_memory[2], 123);

                assert!(std::panic::catch_unwind(|| {
                    let _ = Simd::<i32, 4>::from_slice(&source[..3]);
                })
                .is_err());
                assert!(std::panic::catch_unwind(|| value.lane(4)).is_err());
                assert!(std::panic::catch_unwind(|| mask.test(4)).is_err());
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (consumer / "src" / "lib.rs").write_text(
        textwrap.dedent(
            """
            #![no_std]

            use tsl::{
                Mask, NativeMask, NativeSimd, Simd, SimdElement, SupportedSimd,
            };

            fn assert_owned<V: Copy + Clone + Send + Sync + Unpin + 'static>() {}

            pub fn move_vector<T, const N: usize>(value: Simd<T, N>) -> Simd<T, N>
            where
                T: SupportedSimd<N>,
            {
                assert_owned::<Simd<T, N>>();
                value
            }

            pub fn move_mask<T, const N: usize>(value: Mask<T, N>) -> Mask<T, N>
            where
                T: SupportedSimd<N>,
            {
                assert_owned::<Mask<T, N>>();
                value
            }

            pub fn move_native<T: SimdElement>(
                vector: NativeSimd<T>,
                mask: NativeMask<T>,
            ) -> (NativeSimd<T>, NativeMask<T>) {
                assert_owned::<NativeSimd<T>>();
                assert_owned::<NativeMask<T>>();
                (vector, mask)
            }

            pub fn round_trip<T, const N: usize>(
                values: [T; N],
                mask: [bool; N],
            ) -> ([T; N], [bool; N])
            where
                T: SupportedSimd<N>,
            {
                (
                    Simd::<T, N>::from_array(values).to_array(),
                    Mask::<T, N>::from_array(mask).to_array(),
                )
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    checked = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(consumer / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "rust-consumer-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )

    assert checked.returncode == 0, checked.stderr + checked.stdout

    executed = subprocess.run(
        (
            "cargo",
            "run",
            "--quiet",
            "--manifest-path",
            str(consumer / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "rust-consumer-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert executed.returncode == 0, executed.stderr + executed.stdout

    generated_manifest = generated / "rust" / "Cargo.toml"
    packaged = subprocess.run(
        (
            "cargo",
            "package",
            "--manifest-path",
            str(generated_manifest),
            "--allow-dirty",
            "--no-verify",
            "--list",
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert packaged.returncode == 0, packaged.stderr + packaged.stdout
    packaged_paths = set(packaged.stdout.splitlines())
    assert {"Cargo.toml", "README.md", "src/lib.rs", "src/tsl_facade.rs"} <= packaged_paths
    assert {
        "src/tsl_algorithm.rs",
        "src/tsl_algorithm/representation.rs",
        "src/tsl_algorithm/masks.rs",
        "src/tsl_algorithm/kernel_traits.rs",
        "src/tsl_algorithm/validation.rs",
        "src/tsl_algorithm/utility.rs",
        "src/tsl_algorithm/iteration.rs",
        "src/tsl_algorithm/predicate.rs",
        "src/tsl_algorithm/count.rs",
        "src/tsl_algorithm/select.rs",
        "src/tsl_algorithm/transform.rs",
        "src/tsl_algorithm/consume.rs",
        "src/tsl_algorithm/aggregate.rs",
        "src/tsl_scalar/algo.rs",
        "src/tsl_scalar/algo/support.rs",
        "src/tsl_scalar/algo/transform.rs",
        "src/tsl_target_fallback/algo.rs",
        "src/tsl_target_fallback/algo/support.rs",
        "src/tsl_target_fallback/algo/transform.rs",
    } <= packaged_paths
    assert not any(path.startswith("tslc/") for path in packaged_paths)
    generated_doc_junk = generated / "rust/docs/target/doc/tsl/index.html"
    generated_doc_junk.parent.mkdir(parents=True)
    generated_doc_junk.write_text("generated docs must not enter the package\n")
    repackaged = subprocess.run(
        (
            "cargo",
            "package",
            "--manifest-path",
            str(generated_manifest),
            "--allow-dirty",
            "--no-verify",
            "--list",
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert repackaged.returncode == 0, repackaged.stderr + repackaged.stdout
    assert set(repackaged.stdout.splitlines()) == packaged_paths
    manifest_text = generated_manifest.read_text(encoding="utf-8")
    assert "[build-dependencies]" not in manifest_text
    assert 'rust-version = "1.89"' in manifest_text

    package = subprocess.run(
        (
            "cargo",
            "package",
            "--manifest-path",
            str(generated_manifest),
            "--allow-dirty",
            "--no-verify",
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert package.returncode == 0, package.stderr + package.stdout
    package_archives = tuple(
        (generated / "rust" / "target" / "package").glob("tsl-*.crate")
    )
    assert len(package_archives) == 1
    package_root = tmp_path / "packaged-source"
    with tarfile.open(package_archives[0], "r:gz") as archive:
        archive.extractall(package_root, filter="data")
    packaged_crates = tuple(package_root.glob("tsl-*"))
    assert len(packaged_crates) == 1

    packaged_consumer = tmp_path / "packaged-consumer"
    (packaged_consumer / "src").mkdir(parents=True)
    (packaged_consumer / "Cargo.toml").write_text(
        textwrap.dedent(
            f"""
            [package]
            name = "tsl-packaged-consumer"
            version = "0.0.0"
            edition = "2021"

            [dependencies]
            tsl = {{ path = "{packaged_crates[0].as_posix()}", default-features = false, features = ["runtime-dispatch"] }}
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (packaged_consumer / "src" / "main.rs").write_text(
        textwrap.dedent(
            """
            use tsl::{ops, Dispatcher, Simd};

            fn main() {
                let vector = Simd::<i32, 4>::splat(2) + Simd::splat(3);
                assert_eq!(vector.to_array(), [5; 4]);

                let left = [1_i32, 2, 3, 4];
                let right = [4_i32, 3, 2, 1];
                let mut output = [0_i32; 4];
                Dispatcher::new()
                    .transform_binary_checked(
                        ops::Add,
                        &left,
                        &right,
                        &mut output,
                    )
                    .unwrap();
                assert_eq!(output, [5; 4]);
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    packaged_run = subprocess.run(
        (
            "cargo",
            "run",
            "--quiet",
            "--offline",
            "--manifest-path",
            str(packaged_consumer / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "packaged-consumer-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert packaged_run.returncode == 0, packaged_run.stderr + packaged_run.stdout

    documented = subprocess.run(
        (
            "cargo",
            "doc",
            "--manifest-path",
            str(generated_manifest),
            "--no-default-features",
            "--features",
            "runtime-dispatch",
            "--no-deps",
            "--target-dir",
            str(tmp_path / "rust-doc-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "RUSTDOCFLAGS": "-D warnings -D missing_docs"},
    )
    assert documented.returncode == 0, documented.stderr + documented.stdout
    root_docs = (
        tmp_path / "rust-doc-target" / "doc" / "tsl" / "index.html"
    ).read_text(encoding="utf-8")
    assert "avx2" not in root_docs.lower()
    assert "sse2" not in root_docs.lower()
    simd_docs = (
        tmp_path / "rust-doc-target" / "doc" / "tsl" / "struct.Simd.html"
    ).read_text(encoding="utf-8")
    assert 'id="method.add"' in simd_docs
    assert 'id="method.from_ptr"' in simd_docs
    assert ">Safety</h5>" in simd_docs
    dispatcher_docs = (
        tmp_path / "rust-doc-target" / "doc" / "tsl" / "struct.Dispatcher.html"
    ).read_text(encoding="utf-8")
    assert 'id="method.transform_binary"' in dispatcher_docs

    def compile_failure(source: str) -> str:
        (consumer / "src" / "main.rs").write_text(
            textwrap.dedent(source).lstrip(),
            encoding="utf-8",
        )
        completed = subprocess.run(
            (
                "cargo",
                "check",
                "--manifest-path",
                str(consumer / "Cargo.toml"),
                "--target-dir",
                str(tmp_path / "rust-consumer-target"),
            ),
            check=False,
            capture_output=True,
            text=True,
        )
        output = completed.stderr + completed.stdout
        assert completed.returncode != 0, output
        return output

    (consumer / "src" / "main.rs").write_text(
        textwrap.dedent(
            """
            use tsl::Simd;

            fn unsupported(_: Simd<i32, 3>) {}

            fn main() {}
            """
        ).lstrip(),
        encoding="utf-8",
    )
    unsupported_shape = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(consumer / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "rust-consumer-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    unsupported_output = unsupported_shape.stderr + unsupported_shape.stdout
    assert unsupported_shape.returncode != 0
    assert "SupportedSimd<3>" in unsupported_output

    (consumer / "src" / "main.rs").write_text(
        textwrap.dedent(
            """
            use tsl::tsl_algorithm::{dataparallel, VectorFor};
            use tsl::tsl_core::{Scalar, Simd, SimdVector, StaticSimdVector};

            struct ExternalRepresentation;
            struct ExternalElement;

            impl tsl::SimdElement for ExternalElement {
                type NativeSimd = ();
                type NativeMask = ();
            }

            impl SimdVector for ExternalRepresentation {
                type BaseType = u8;
                type Extension = ();
                type RegisterType = u8;
                type MaskType = bool;
                type ImaskType = u8;
                type Array = [u8; 1];
                type WithBaseType<ToBase> = ExternalRepresentation;
                type WithExtension<ToExtension> = ExternalRepresentation;
                const ALIGN: usize = 1;

                fn lane_count() -> usize { 1 }
            }

            impl StaticSimdVector for ExternalRepresentation {
                const ELEMENT_COUNT: usize = 1;
            }

            struct ExternalPolicy;

            impl VectorFor<tsl::profile::Profile, u8> for ExternalPolicy {
                type Vec = Simd<u8, Scalar>;
            }

            fn main() {
                let _ = dataparallel::native();
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    forged = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(consumer / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "rust-consumer-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    forged_output = forged.stderr + forged.stdout
    assert forged.returncode != 0
    assert "representation_sealed::SimdVector" in forged_output
    assert "representation_sealed::StaticSimdVector" in forged_output
    assert "representation_sealed::VectorPolicy" in forged_output
    assert "SealedElement" in forged_output

    (consumer / "src" / "main.rs").write_text(
        textwrap.dedent(
            """
            fn main() {
                let _: bool = tsl::tsl_core::bit_cast::<u8, bool>(0);
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    arbitrary_bit_cast = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(consumer / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "rust-consumer-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    arbitrary_output = arbitrary_bit_cast.stderr + arbitrary_bit_cast.stdout
    assert arbitrary_bit_cast.returncode != 0
    assert "function `bit_cast` is private" in arbitrary_output

    mismatched_mask = compile_failure(
        """
        use tsl::{Mask, Simd};

        fn main() {
            let mask = Mask::<i32, 4>::splat(true);
            let values = Simd::<i32, 8>::splat(1);
            let _ = mask.select(values, values);
        }
        """
    )
    assert "expected `4`, found `8`" in mismatched_mask
    assert "Simd<_, 4>`" in mismatched_mask
    assert "Simd<_, 8>`" in mismatched_mask

    invalid_bits = compile_failure(
        """
        use tsl::Simd;

        fn main() {
            let bits = Simd::<u64, 4>::splat(0);
            let _ = Simd::<f32, 4>::from_bits(bits);
        }
        """
    )
    assert "Simd<u32, 4>" in invalid_bits
    assert "Simd<u64, 4>" in invalid_bits

    unsafe_without_block = compile_failure(
        """
        use tsl::Simd;

        fn main() {
            let _ = Simd::<i32, 4>::from_ptr(core::ptr::null());
        }
        """
    )
    assert "requires unsafe" in unsafe_without_block

    hardware_only_method = compile_failure(
        """
        use tsl::Simd;

        fn main() {
            let value = Simd::<i32, 4>::splat(1);
            let _ = value.concat(value);
        }
        """
    )
    assert "no method named `concat`" in hardware_only_method


def test_rust_scalar_only_release_matrix(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    if any(
        shutil.which(tool) is None
        for tool in ("cargo", "rustc", "cargo-clippy")
    ):
        pytest.skip("cargo, rustc, and cargo-clippy are required")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_rust_scalar_only_release_matrix"),
        profiles=["scalar"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    manifest = generated / "rust" / "Cargo.toml"
    target_dir = tmp_path / "rust-release-target"
    commands = (
        (
            "check-no-default",
            (
                "cargo",
                "check",
                "--quiet",
                "--manifest-path",
                str(manifest),
                "--no-default-features",
                "--target-dir",
                str(target_dir),
            ),
            None,
        ),
        (
            "check-std",
            (
                "cargo",
                "check",
                "--quiet",
                "--manifest-path",
                str(manifest),
                "--no-default-features",
                "--features",
                "std",
                "--target-dir",
                str(target_dir),
            ),
            None,
        ),
        (
            "runtime-dispatch",
            (
                "cargo",
                "test",
                "--quiet",
                "--manifest-path",
                str(manifest),
                "--no-default-features",
                "--features",
                "runtime-dispatch",
                "--lib",
                "--test",
                "runtime_dispatch",
                "--target-dir",
                str(target_dir),
            ),
            None,
        ),
        (
            "clippy",
            (
                "cargo",
                "clippy",
                "--quiet",
                "--manifest-path",
                str(manifest),
                "--no-default-features",
                "--target-dir",
                str(target_dir),
                "--",
                "-D",
                "warnings",
            ),
            None,
        ),
        (
            "rustdoc",
            (
                "cargo",
                "doc",
                "--quiet",
                "--manifest-path",
                str(manifest),
                "--no-default-features",
                "--no-deps",
                "--target-dir",
                str(target_dir),
            ),
            {**os.environ, "RUSTDOCFLAGS": "-D warnings"},
        ),
    )
    for name, command, env in commands:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        assert completed.returncode == 0, (
            f"{name} failed:\n{completed.stderr}{completed.stdout}"
        )


def test_algorithm_conformance_compile_witnesses(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    compiler = shutil.which("c++")
    cargo = shutil.which("cargo")
    if compiler is None or cargo is None:
        pytest.skip("C++ and Rust toolchains are required")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_algorithm_conformance_compile_witnesses"),
        profiles=["scalar"],
        type_tags=["si32"],
        backends=["cpp", "rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    cpp_source, cpp_witnessed = render_cpp_algorithm_compile_witness()
    rust_source, rust_witnessed = render_rust_algorithm_compile_witness()
    assert conformance_issues(
        ALGORITHM_CONFORMANCE_CASES,
        ALGORITHM_CALLABLE_FORMS,
        cpp_expected=cpp_algorithm_compile_identities(),
        cpp_witnessed=cpp_witnessed,
        rust_expected=rust_algorithm_compile_identities(),
        rust_witnessed=rust_witnessed,
    ) == ()

    cpp_path = tmp_path / "algorithm_conformance.cpp"
    cpp_path.write_text(cpp_source, encoding="utf-8")
    cpp_executable = tmp_path / "algorithm_conformance"
    compiled = subprocess.run(
        (
            compiler,
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DTSL_PROFILE_SCALAR",
            f"-I{generated / 'cpp' / 'include'}",
            str(cpp_path),
            "-o",
            str(cpp_executable),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert compiled.returncode == 0, compiled.stderr + compiled.stdout
    executed = subprocess.run(
        (str(cpp_executable),),
        check=False,
        capture_output=True,
        text=True,
    )
    assert executed.returncode == 0, executed.stderr + executed.stdout

    behavior_case = SHARED_ALGORITHM_BEHAVIOR_CASE
    cpp_behavior_path = tmp_path / "algorithm_behavior.cpp"
    cpp_behavior_path.write_text(
        render_cpp_algorithm_behavior(behavior_case),
        encoding="utf-8",
    )
    cpp_behavior_executable = tmp_path / "algorithm_behavior"
    behavior_compiled = subprocess.run(
        (
            compiler,
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DTSL_PROFILE_SCALAR",
            f"-I{generated / 'cpp' / 'include'}",
            str(cpp_behavior_path),
            "-o",
            str(cpp_behavior_executable),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert behavior_compiled.returncode == 0, (
        behavior_compiled.stderr + behavior_compiled.stdout
    )
    cpp_behavior = subprocess.run(
        (str(cpp_behavior_executable),),
        check=False,
        capture_output=True,
        text=True,
    )
    assert cpp_behavior.returncode == 0, cpp_behavior.stderr

    rust_tests = generated / "rust" / "tests"
    rust_tests.mkdir(exist_ok=True)
    (rust_tests / "algorithm_conformance.rs").write_text(
        rust_source,
        encoding="utf-8",
    )
    tested = subprocess.run(
        (
            cargo,
            "test",
            "--quiet",
            "--manifest-path",
            str(generated / "rust" / "Cargo.toml"),
            "--no-default-features",
            "--test",
            "algorithm_conformance",
            "--target-dir",
            str(tmp_path / "rust-conformance-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert tested.returncode == 0, tested.stderr + tested.stdout

    rust_behavior_crate = tmp_path / "rust-algorithm-behavior"
    (rust_behavior_crate / "src").mkdir(parents=True)
    (rust_behavior_crate / "Cargo.toml").write_text(
        textwrap.dedent(
            f"""
            [package]
            name = "tsl-algorithm-behavior"
            version = "0.0.0"
            edition = "2021"

            [dependencies]
            tsl = {{ path = "{(generated / 'rust').as_posix()}", default-features = false }}
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (rust_behavior_crate / "src" / "main.rs").write_text(
        render_rust_algorithm_behavior(behavior_case),
        encoding="utf-8",
    )
    rust_behavior = subprocess.run(
        (
            cargo,
            "run",
            "--quiet",
            "--manifest-path",
            str(rust_behavior_crate / "Cargo.toml"),
            "--target-dir",
            str(tmp_path / "rust-conformance-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert rust_behavior.returncode == 0, rust_behavior.stderr + rust_behavior.stdout
    expected = behavior_case.expected_report
    assert cpp_behavior.stdout == expected
    assert rust_behavior.stdout == expected


def test_rust_core_scalar_cast_matrix(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    if shutil.which("cargo") is None:
        pytest.skip("cargo is required")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_rust_core_scalar_cast_matrix"),
        profiles=["scalar", "avx2"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    scalar_tests = generated / "rust" / "tests" / "core_scalar_casts.rs"
    scalar_tests.write_text(
        textwrap.dedent(
            r"""
            use tsl::tsl_core::detail::helpers::{
                saturating_cast_value, scalar_as_cast_value,
            };

            macro_rules! assert_float_eq {
                ($actual:expr, $expected:expr) => {{
                    let actual = $actual;
                    let expected = $expected;
                    if expected.is_nan() {
                        assert!(actual.is_nan());
                    } else {
                        assert_eq!(actual.to_bits(), expected.to_bits());
                    }
                }};
            }

            macro_rules! check_scalar_as_source {
                ($source:ty, $value:expr) => {{
                    let value: $source = $value;
                    assert_eq!(scalar_as_cast_value::<$source, i8>(value), value as i8);
                    assert_eq!(scalar_as_cast_value::<$source, u8>(value), value as u8);
                    assert_eq!(scalar_as_cast_value::<$source, i16>(value), value as i16);
                    assert_eq!(scalar_as_cast_value::<$source, u16>(value), value as u16);
                    assert_eq!(scalar_as_cast_value::<$source, i32>(value), value as i32);
                    assert_eq!(scalar_as_cast_value::<$source, u32>(value), value as u32);
                    assert_eq!(scalar_as_cast_value::<$source, i64>(value), value as i64);
                    assert_eq!(scalar_as_cast_value::<$source, u64>(value), value as u64);
                    assert_float_eq!(
                        scalar_as_cast_value::<$source, f32>(value),
                        value as f32
                    );
                    assert_float_eq!(
                        scalar_as_cast_value::<$source, f64>(value),
                        value as f64
                    );
                }};
            }

            macro_rules! check_saturating_signed_source {
                ($source:ty, $value:expr) => {{
                    let value: $source = $value;
                    let wide = value as i128;
                    assert_eq!(
                        saturating_cast_value::<$source, i8>(value),
                        wide.clamp(i8::MIN as i128, i8::MAX as i128) as i8
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u8>(value),
                        wide.clamp(0, u8::MAX as i128) as u8
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, i16>(value),
                        wide.clamp(i16::MIN as i128, i16::MAX as i128) as i16
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u16>(value),
                        wide.clamp(0, u16::MAX as i128) as u16
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, i32>(value),
                        wide.clamp(i32::MIN as i128, i32::MAX as i128) as i32
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u32>(value),
                        wide.clamp(0, u32::MAX as i128) as u32
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, i64>(value),
                        wide.clamp(i64::MIN as i128, i64::MAX as i128) as i64
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u64>(value),
                        wide.clamp(0, u64::MAX as i128) as u64
                    );
                    assert_float_eq!(
                        saturating_cast_value::<$source, f32>(value),
                        value as f32
                    );
                    assert_float_eq!(
                        saturating_cast_value::<$source, f64>(value),
                        value as f64
                    );
                }};
            }

            macro_rules! check_saturating_unsigned_source {
                ($source:ty, $value:expr) => {{
                    let value: $source = $value;
                    let wide = value as u128;
                    assert_eq!(
                        saturating_cast_value::<$source, i8>(value),
                        wide.min(i8::MAX as u128) as i8
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u8>(value),
                        wide.min(u8::MAX as u128) as u8
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, i16>(value),
                        wide.min(i16::MAX as u128) as i16
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u16>(value),
                        wide.min(u16::MAX as u128) as u16
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, i32>(value),
                        wide.min(i32::MAX as u128) as i32
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u32>(value),
                        wide.min(u32::MAX as u128) as u32
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, i64>(value),
                        wide.min(i64::MAX as u128) as i64
                    );
                    assert_eq!(
                        saturating_cast_value::<$source, u64>(value),
                        wide.min(u64::MAX as u128) as u64
                    );
                    assert_float_eq!(
                        saturating_cast_value::<$source, f32>(value),
                        value as f32
                    );
                    assert_float_eq!(
                        saturating_cast_value::<$source, f64>(value),
                        value as f64
                    );
                }};
            }

            macro_rules! check_saturating_float_source {
                ($source:ty, $value:expr) => {{
                    let value: $source = $value;
                    let wide = value as f64;
                    assert_eq!(saturating_cast_value::<$source, i8>(value), value as i8);
                    assert_eq!(saturating_cast_value::<$source, u8>(value), value as u8);
                    assert_eq!(saturating_cast_value::<$source, i16>(value), value as i16);
                    assert_eq!(saturating_cast_value::<$source, u16>(value), value as u16);
                    assert_eq!(saturating_cast_value::<$source, i32>(value), value as i32);
                    assert_eq!(saturating_cast_value::<$source, u32>(value), value as u32);
                    assert_eq!(saturating_cast_value::<$source, i64>(value), value as i64);
                    assert_eq!(saturating_cast_value::<$source, u64>(value), value as u64);
                    let expected_f32 = if wide.is_nan() {
                        f32::NAN
                    } else if wide > f32::MAX as f64 {
                        f32::MAX
                    } else if wide < -(f32::MAX as f64) {
                        -f32::MAX
                    } else {
                        wide as f32
                    };
                    assert_float_eq!(
                        saturating_cast_value::<$source, f32>(value),
                        expected_f32
                    );
                    assert_float_eq!(
                        saturating_cast_value::<$source, f64>(value),
                        wide
                    );
                }};
            }

            #[test]
            fn every_ordinary_scalar_pair_matches_rust_as() {
                check_scalar_as_source!(i8, i8::MIN);
                check_scalar_as_source!(i8, i8::MAX);
                check_scalar_as_source!(u8, u8::MIN);
                check_scalar_as_source!(u8, u8::MAX);
                check_scalar_as_source!(i16, i16::MIN);
                check_scalar_as_source!(i16, i16::MAX);
                check_scalar_as_source!(u16, u16::MIN);
                check_scalar_as_source!(u16, u16::MAX);
                check_scalar_as_source!(i32, i32::MIN);
                check_scalar_as_source!(i32, i32::MAX);
                check_scalar_as_source!(u32, u32::MIN);
                check_scalar_as_source!(u32, u32::MAX);
                check_scalar_as_source!(i64, i64::MIN);
                check_scalar_as_source!(i64, i64::MAX);
                check_scalar_as_source!(u64, u64::MIN);
                check_scalar_as_source!(u64, u64::MAX);
                for value in [f32::NEG_INFINITY, -0.0, 0.0, f32::MAX, f32::INFINITY, f32::NAN] {
                    check_scalar_as_source!(f32, value);
                }
                for value in [f64::NEG_INFINITY, -0.0, 0.0, f64::MAX, f64::INFINITY, f64::NAN] {
                    check_scalar_as_source!(f64, value);
                }
            }

            #[test]
            fn every_saturating_scalar_pair_clamps_at_the_declared_bounds() {
                check_saturating_signed_source!(i8, i8::MIN);
                check_saturating_signed_source!(i8, i8::MAX);
                check_saturating_signed_source!(i16, i16::MIN);
                check_saturating_signed_source!(i16, i16::MAX);
                check_saturating_signed_source!(i32, i32::MIN);
                check_saturating_signed_source!(i32, i32::MAX);
                check_saturating_signed_source!(i64, i64::MIN);
                check_saturating_signed_source!(i64, i64::MAX);
                check_saturating_unsigned_source!(u8, u8::MIN);
                check_saturating_unsigned_source!(u8, u8::MAX);
                check_saturating_unsigned_source!(u16, u16::MIN);
                check_saturating_unsigned_source!(u16, u16::MAX);
                check_saturating_unsigned_source!(u32, u32::MIN);
                check_saturating_unsigned_source!(u32, u32::MAX);
                check_saturating_unsigned_source!(u64, u64::MIN);
                check_saturating_unsigned_source!(u64, u64::MAX);
                for value in [f32::NEG_INFINITY, -0.0, 0.0, f32::MAX, f32::INFINITY, f32::NAN] {
                    check_saturating_float_source!(f32, value);
                }
                for value in [
                    f64::NEG_INFINITY,
                    -(f32::MAX as f64) * 2.0,
                    -0.0,
                    0.0,
                    (f32::MAX as f64) * 2.0,
                    f64::INFINITY,
                    f64::NAN,
                ] {
                    check_saturating_float_source!(f64, value);
                }
            }

            #[derive(Clone, Copy)]
            struct Unsupported;

            #[test]
            fn unsupported_scalar_types_fail_closed() {
                assert!(std::panic::catch_unwind(|| {
                    scalar_as_cast_value::<Unsupported, i8>(Unsupported)
                })
                .is_err());
                assert!(std::panic::catch_unwind(|| {
                    scalar_as_cast_value::<i8, Unsupported>(1)
                })
                .is_err());
                assert!(std::panic::catch_unwind(|| {
                    saturating_cast_value::<Unsupported, i8>(Unsupported)
                })
                .is_err());
                assert!(std::panic::catch_unwind(|| {
                    saturating_cast_value::<i8, Unsupported>(1)
                })
                .is_err());
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    tested = subprocess.run(
        (
            "cargo",
            "test",
            "--quiet",
            "--manifest-path",
            str(generated / "rust" / "Cargo.toml"),
            "--no-default-features",
            "--test",
            "core_scalar_casts",
            "--target-dir",
            str(tmp_path / "rust-cast-target"),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert tested.returncode == 0, tested.stderr + tested.stdout


def test_rust_neon_compile_target_builds(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    if shutil.which("cargo") is None or shutil.which("rustc") is None:
        pytest.skip("cargo and rustc are required")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_rust_neon_compile_target_builds"),
        profiles=["neon"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(
        generated,
        result.rendered.verify,
        run_quality_checks=True,
    )
    assert report.diagnostics == (), report.diagnostics
    target_commands = tuple(
        command
        for command in report.commands
        if "aarch64-unknown-linux-musl" in command.command.argv
    )
    if target_commands:
        assert all("--target" in command.command.argv for command in target_commands)
    else:
        assert any(
            "neon" in skip
            and any(reason in skip for reason in ("target", "linker", "compiler"))
            for skip in report.skipped
        ), report.skipped


def test_rust_compile_target_selects_static_mapping(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    if shutil.which("cargo") is None:
        pytest.skip("cargo not available")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_rust_compile_target_selects_static_mapping"),
        profiles=["avx2"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    generated = tmp_path / "generated"
    write_report = write_artifacts(result.artifacts, generated)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    manifest = generated / "rust" / "Cargo.toml"
    target_dir = tmp_path / "rust-profile-guard-target"
    fallback = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(manifest),
            "--no-default-features",
            "--target-dir",
            str(target_dir),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert fallback.returncode == 0, fallback.stderr + fallback.stdout

    rust_backend = next(
        backend
        for backend in result.rendered.verify.backends
        if backend.backend_id == "rust"
    )
    profile = rust_backend.profiles[0]
    bins = generated / "rust" / "src" / "bin"
    bins.mkdir(exist_ok=True)
    (bins / "avx2_mapping.rs").write_text(
        "use tsl::profile::Avx2;\n"
        "use tsl::tsl_core::Simd;\n"
        "type Vector = Simd<i32, Avx2>;\n"
        "fn main() { let _: Option<Vector> = None; }\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    assert "+rdrand" in profile.target_features
    env["RUSTFLAGS"] = "-C target-feature=+avx2"
    partial = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(manifest),
            "--no-default-features",
            "--bin",
            "avx2_mapping",
            "--target-dir",
            str(target_dir),
        ),
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert partial.returncode != 0
    assert "no `Avx2` in `tsl_target_fallback`" in (
        partial.stderr + partial.stdout
    )

    env["RUSTFLAGS"] = f"-C target-feature={','.join(profile.target_features)}"
    admitted = subprocess.run(
        (
            "cargo",
            "check",
            "--manifest-path",
            str(manifest),
            "--no-default-features",
            "--bin",
            "avx2_mapping",
            "--target-dir",
            str(target_dir),
        ),
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout


def test_rust_warning_gates_reject_compiler_and_clippy_defects(
    tmp_path: Path,
) -> None:
    if any(shutil.which(tool) is None for tool in ("cargo", "rustc", "cargo-clippy")):
        pytest.skip("cargo, rustc, and cargo-clippy are required")

    crate = tmp_path / "rust"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        textwrap.dedent(
            """
            [package]
            name = "tsl-rust-warning-gate"
            version = "0.0.0"
            edition = "2021"

            [features]
            default = []
            scalar = []
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (crate / "src" / "lib.rs").write_text(
        textwrap.dedent(
            """
            struct Hidden;

            pub fn exposes_hidden() -> Hidden {
                Hidden
            }

            pub fn invalid_bool() -> bool {
                unsafe { core::mem::MaybeUninit::<bool>::uninit().assume_init() }
            }

            /// Returns a value documented by a deliberately [`MissingItem`].
            pub fn broken_rustdoc_link() -> u8 {
                0
            }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    project = VerifyProject(
        backends=(
            VerifyBackend(
                backend_id="rust",
                root_path="rust",
                profiles=(VerifyProfile(profile_name="scalar", file_stem="scalar"),),
            ),
        )
    )

    report = verify_project(tmp_path, project, run_quality_checks=True)

    failed_steps = {
        result.command.step for result in report.commands if result.returncode != 0
    }
    assert {"check-warnings", "rustdoc", "clippy"} <= failed_steps
    details = "\n".join(diagnostic.message for diagnostic in report.diagnostics)
    assert "-D private-interfaces" in details
    assert "-D invalid-value" in details
    assert "clippy::uninit-assumed-init" in details
    assert "unresolved link to `MissingItem`" in details


def test_rust_unsealed_representation_consumer_is_reported(
    tmp_path: Path,
) -> None:
    if any(shutil.which(tool) is None for tool in ("cargo", "rustc")):
        pytest.skip("cargo and rustc are required")

    crate = tmp_path / "rust"
    (crate / "src").mkdir(parents=True)
    (crate / "examples").mkdir()
    (crate / "Cargo.toml").write_text(
        textwrap.dedent(
            """
            [package]
            name = "tsl-representation-gate"
            version = "0.0.0"
            edition = "2021"

            [features]
            default = []
            scalar = []
            tsl_compile_failures = []

            [[example]]
            name = "unsealed_consumer"
            path = "examples/unsealed_consumer.rs"
            required-features = ["scalar", "tsl_compile_failures"]
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (crate / "src" / "lib.rs").write_text(
        "pub trait Representation { type Register; }\n",
        encoding="utf-8",
    )
    (crate / "examples" / "unsealed_consumer.rs").write_text(
        textwrap.dedent(
            """
            struct ExternalRepresentation;

            impl tsl_representation_gate::Representation for ExternalRepresentation {
                type Register = u64;
            }

            fn main() {}
            """
        ).lstrip(),
        encoding="utf-8",
    )
    verify_manifest = crate / "verify" / "unsealed_consumer"
    verify_manifest.mkdir(parents=True)
    (verify_manifest / "Cargo.toml").write_text(
        textwrap.dedent(
            """
            [package]
            name = "unsealed-consumer"
            version = "0.0.0"
            edition = "2021"
            publish = false

            [dependencies]
            tsl-representation-gate = { path = "../.." }

            [[bin]]
            name = "unsealed_consumer"
            path = "../../examples/unsealed_consumer.rs"
            """
        ).lstrip(),
        encoding="utf-8",
    )
    marker = "TSL_RUST_REPRESENTATION_TRAIT_SEALED"
    project = VerifyProject(
        backends=(
            VerifyBackend(
                backend_id="rust",
                root_path="rust",
                profiles=(
                    VerifyProfile(
                        profile_name="scalar",
                        file_stem="scalar",
                        compile_failures=(
                            VerifyCompileFailure("unsealed_consumer", marker),
                        ),
                    ),
                ),
            ),
        )
    )

    report = verify_project(tmp_path, project)

    assert [diagnostic.code for diagnostic in report.diagnostics] == [
        "TSL-BUILD-VERIFY-EXPECTED-COMPILE-FAILURE"
    ]
    assert "expected compilation to fail" in report.diagnostics[0].message
    assert marker in report.diagnostics[0].message


def test_cpp_auto_profile_configures(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    if shutil.which("cmake") is None:
        pytest.skip("cmake not available")
    if shutil.which("c++") is None:
        pytest.skip("C++ compiler not available")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_cpp_auto_profile_configures"),
        profiles=["scalar", "avx2", "sapphire_emerald_granite_rapids"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    write_report = write_artifacts(result.artifacts, tmp_path / "generated")
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    build = tmp_path / "auto-build"
    configured = subprocess.run(
        (
            "cmake",
            "-S",
            str(tmp_path / "generated" / "cpp"),
            "-B",
            str(build),
            "-DTSL_BUILD_TESTS=OFF",
        ),
        check=False,
        capture_output=True,
        text=True,
        env=_cmake_env(tmp_path),
    )
    output = configured.stderr + configured.stdout
    assert configured.returncode == 0, output
    assert "TSL auto-detected profile =" in output


def _qemu_processor(architecture: str, vector_bits: int) -> str:
    if architecture == "riscv64":
        return f"max,v=true,vext_spec=v1.0,elen=64,vlen={vector_bits}"
    lengths = ",".join(
        f"sve{bits}={'on' if bits <= vector_bits else 'off'}"
        for bits in (128, 256, 512, 768)
    )
    return f"max,sve=on,{lengths}"


def test_cpp_build_reports_the_processor_that_it_took(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    if shutil.which("cmake") is None:
        pytest.skip("cmake is required")
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["compress_store"],
        profiles=["avx2"],
        type_tags=["si32"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    write_report = write_artifacts(result.artifacts, tmp_path / "generated")
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    def configured(name: str, *options: str) -> str:
        process = subprocess.run(
            (
                "cmake",
                "-S",
                str(tmp_path / "generated" / "cpp"),
                "-B",
                str(tmp_path / name),
                "-DTSL_PROFILE=avx2",
                *options,
            ),
            check=False,
            capture_output=True,
            text=True,
        )
        assert process.returncode == 0, process.stderr
        return process.stdout

    assert "TSL processor = none named" in configured("unnamed")
    assert "TSL processor = amd::zen3\n" in configured(
        "named", "-DTSL_PROCESSOR=amd::zen3"
    )
    assert "TSL processor = amd::zen2\n" in configured(
        "option", "-DCMAKE_CXX_FLAGS=-march=znver2"
    )


@pytest.mark.parametrize(
    ("profile_name", "flags", "matching_bits"),
    (
        ("sve", ("-march=armv8.2-a+sve", "-msve-vector-bits=scalable"), None),
        ("sve256", ("-march=armv8.2-a+sve", "-msve-vector-bits=256"), 256),
        ("rvv", ("-march=rv64imafdcv", "-mrvv-vector-bits=scalable"), None),
        ("rvv256m1", ("-march=rv64imafdcv_zvl256b", "-mrvv-vector-bits=zvl"), 256),
        # The register of this profile has 128 bits, and the processor needs 256.
        ("rvv128mf2", ("-march=rv64imafdcv_zvl256b", "-mrvv-vector-bits=zvl"), 256),
    ),
)
def test_vector_length_check_compares_the_build_with_the_processor(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
    profile_name: str,
    flags: tuple[str, ...],
    matching_bits: int | None,
) -> None:
    arm = profile_name.startswith("sve")
    architecture = "aarch64" if arm else "riscv64"
    compiler = shutil.which(f"{architecture}-linux-gnu-g++")
    qemu = shutil.which(f"qemu-{architecture}")
    if compiler is None or qemu is None:
        pytest.skip(f"the {architecture} GNU cross compiler and QEMU are required")

    def run(source: str, name: str, *options: str) -> dict[str, int]:
        path = tmp_path / f"{name}.cpp"
        path.write_text(source, encoding="utf-8")
        built = subprocess.run(
            (compiler, "-std=c++17", *options, *flags, str(path), "-o", str(tmp_path / name)),
            check=False,
            capture_output=True,
            text=True,
        )
        assert built.returncode == 0, built.stderr
        processors = {
            str(bits): _qemu_processor(architecture, bits) for bits in (128, 256, 512)
        }
        processors["no vectors"] = "cortex-a76" if arm else "max,v=false"
        return {
            label: subprocess.run(
                (
                    qemu,
                    "-L",
                    f"/usr/{architecture}-linux-gnu",
                    "-cpu",
                    processor,
                    str(tmp_path / name),
                ),
                check=False,
            ).returncode
            for label, processor in processors.items()
        }

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["add"],
        profiles=[profile_name],
        type_tags=["si32"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    write_report = write_artifacts(result.artifacts, tmp_path / "generated")
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    returned = run(
        "#include <tsl.hpp>\nint main() { return tsl::vector_length_matches() ? 0 : 1; }\n",
        "library",
        "-Wall",
        "-Wextra",
        "-Werror",
        f"-DTSL_PROFILE_{profile_name.upper()}",
        "-I",
        str(tmp_path / "generated" / "cpp" / "include"),
    )
    assert returned == {
        label: 0 if matching_bits is None or label == str(matching_bits) else 1
        for label in ("128", "256", "512", "no vectors")
    }

    if arm:
        cmake = (tmp_path / "generated" / "cpp" / "CMakeLists.txt").read_text(
            encoding="utf-8"
        )
        probe = cmake.split(f"]=] TSL_CPU_HAS_{profile_name.upper()})", 1)[0].rsplit(
            "check_cxx_source_runs([=[", 1
        )[1]
        assert run(probe, "cmake-probe") == {
            label: 0
            if label != "no vectors" and matching_bits in (None, int(label))
            else 1
            for label in ("128", "256", "512", "no vectors")
        }


def test_scalar_mask_comparison_family_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # m-result comparisons + unequal_zero (call<primitive> + closure) on scalar:
    # bool masks, complete call closure -> builds end-to-end in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_scalar_mask_comparison_family_builds"),
        profiles=["scalar"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics


def test_simd_comparison_family_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The signed+unsigned+float comparison family as real SIMD in BOTH backends, across
    # both mask representations: lane-bitmask (sse2/avx2 — mask is the register) and
    # native-predicate (skylake — avx512/_vl `__mmaskN`, selected via `post=mask`).
    # Unsigned bodies resolve via if<generation> (avx2) or the `epu*` suffix (avx512);
    # the binary-op closure selects via extension-scoped/bracketed requires; declarations
    # precede all bodies; the emitted set is prune-clean.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_simd_comparison_family_builds"),
        profiles=["sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_select_native_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `select` is the first mask-CONSUMING primitive (mask is a parameter). Its native
    # body `intrin<mask_blend, build>(mask, false_values, true_values)`
    # -> `_mm512_mask_blend_*`
    # build-verifies on skylake (native __mmaskN across sse/avx2/avx512) in C++ and
    # Rust. Scalar/generic select (runtime if + raw return / loops) skip cleanly.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_select_native_builds"),
        profiles=["skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_neg_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_neg_builds"),
        profiles=["avx2"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_wrapping_shifts_build(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_wrapping_shifts_build"),
        profiles=["avx2"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_runtime_lane_mutation_builds(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_runtime_lane_mutation_builds"),
        profiles=["avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_to_from_array_roundtrip_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The vector<->array layer: `to_array` (result kind `s[]`, a `var<typed>` over the
    # `array_type` substrate + a defaulted-axis `store` call) and `from_array` (`s[]`
    # parameter, a `load attrs[aligned=false]` call / scalar `data[0]`). Exercises the new
    # generic constructs (`type`/`value` regions, `var<typed>` +
    # uninit array, calls into the axis'd/overloaded `store`/`load`) end-to-end in C++ and
    # Rust across scalar + SIMD; the closure pulls in `load`/`store`. Including `avx`
    # guards the AVX-only 256-bit integer store/load fallback used by byte/word arrays.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_to_from_array_roundtrip_builds"),
        profiles=["scalar", "avx", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_select_composition_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Mask consumers + cross-extension delegation. `select`/`mov` choose on a mask (native
    # blendv/mask_blend, or the generic mask<test> loop); `min`/`max` use select(less_than(...)),
    # so this is the first build of x86 min/max. `mul`'s si64 fallback delegates through the
    # generic vector via vector::as_extension(generic) -> simd<i64, generic<4>> (the lane count
    # is generation-time known), round-tripping to_array -> @self -> from_array.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_select_composition_builds"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    blob = "\n".join(a.content for a in result.artifacts.artifacts)
    assert "tsl::generic<4>" in blob, "mul si64 cross-extension delegation not emitted"
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_generic_masks_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The generic vector's emulated mask: comparisons build a bitset mask via `let<type>(MaskT,
    # vector::mask)` + `var<typed>` + `mask<none>`/`mask<set>` (the `mask<*>` ops lowered per
    # the lane-bitmask representation), and the mask/bitwise primitives (pulled by le/ge)
    # combine them with `mask<test>`/`mask<set_to>`. Builds in both backends; the native
    # comparison bodies are unaffected.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_generic_masks_build"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    blob = "\n".join(a.content for a in result.artifacts.artifacts)
    assert "equal_impl<tsl::simd<int32_t, tsl::generic<LANES>>>" in blob, "generic mask not emitted"
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_generic_extension_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The `generic` portable vector emitted standalone: `simd<T, generic<LANES>>` with the lane
    # count a template param (C++) / const generic (Rust), its register an array, and its bodies
    # delegating per-lane to scalar (`result[i] = @self[vector::as_extension(scalar)](...)`).
    # `add`/`sub` build in both backends; the C++ smoke instantiates `generic<8>`, the Rust
    # impl is type-checked generically over `LANES`. The closure pulls scalar `add`/`sub`.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_generic_extension_builds"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    # The generic vector is actually emitted (not merely skipped-clean).
    blob = "\n".join(a.content for a in result.artifacts.artifacts)
    assert "tsl::generic<LANES>" in blob and "Generic<LANES>" in blob, "generic not emitted"

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_elementwise_bitwise_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The core elementwise arithmetic + bitwise families. `add` was already build-verified;
    # this is the first compile of `sub`/`mul`/`div`/`binary_{and,andnot,or,xor}` in either
    # backend (they lowered but had never been built). Their integer/float intrinsic paths
    # plus the byte/word scalar-loop fallback (`helper<arith_mul>`) compile on scalar + SIMD;
    # cluster-gated variants (float bitwise via reinterpret, si64 mul via delegation) stay
    # skipped and are simply absent from the emitted set.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_elementwise_bitwise_builds"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_reductions_build(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # Horizontal reductions: `hadd` (loop fallback via to_array + loop<backend> +
    # `helper<arith_add>`) and `hmax`/`hmin` (intrinsic reduce_*/extracti128 bodies plus the
    # generic var<infer> + runtime-`if` loop for byte/word). Exercises native loop and
    # runtime-conditional translation end-to-end in C++ and Rust across scalar + SIMD; the
    # closure pulls in `to_array`/`load`/`store`.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_reductions_build"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_load_store_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `load`/`store` (the ptr/void kinds) across scalar + SIMD. `[aligned=*]` expands to
    # BOTH aligned/unaligned variants (a bool axis template/const-generic param); the
    # integer SIMD bodies use a register-pointer reinterpret cast (C++ reinterpret_cast /
    # Rust `as *mut`) and `assume_aligned` for the aligned branch. Builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_load_store_builds"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_convert_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # The width-changing conversion family (`return_type: base: ToBase`): `convert_up`/
    # `convert_down` (`v:=(v,sImm)`) select+widen/narrow a chunk; `load_convert_up` (`v:=cptr+`)
    # widens straight from memory. Their native bodies compose intrinsics from SPACE-separated
    # `intrin<..., build[...]>` modifiers + `infix`/`infix_sep`
    # (`<cvt, build[infix=epi8, infix_sep="", suffix=epi16]>`
    # -> `_mm256_cvtepi8_epi16`), dispatch the chunk via `switch<compile>(index)` (the `index`
    # const typed `si32` to match the i32 intrinsic const), and build the out/intermediate vectors
    # from `vector::as_base(ToBase)` / `as(ext, ToBase)`. Builds in C++ and
    # Rust; cluster-gated / not-yet-composable variants skip.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_convert_builds"),
        profiles=["scalar", "sse2", "avx", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_convert_lanes_builds(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_convert_lanes_builds"),
        profiles=["scalar", "avx2"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"

def test_convert_lanes_cpp_sse_smoke_builds(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["convert_lanes"],
        profiles=["sse"],
        backends=("cpp",),
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(tmp_path, result.rendered.verify)

    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_cast_reinterpret_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The representation-change `base`-dim primitives: `reinterpret` (same-width bit-reinterpret)
    # and `cast` (value conversion, possibly different lane count within the same register). Both
    # carry a `ToBase` second type axis; the selector resolves the `"=="` identity marker to the
    # source and drops the unenumerable `"*"` catch-all (else they'd leak as bogus target bases).
    # The same-width / bitcast / sse4.1-gated native bodies build; the space-separated-modifier
    # conversion bodies (`intrin<cvt, build[infix=…, suffix=…]>`) skip cleanly until Stage 2.
    # Builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_cast_reinterpret_builds"),
        profiles=["scalar", "sse2", "avx", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_sequence_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `sequence` is nullary (`v:=()`, an iota generator) — its native bodies are
    # `intrin<set, build>(N-1, …, 0)` literal lists per width. Builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_sequence_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_extract_value_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `extract_value` (`s:=v[idx]`) extracts a lane. The `[idx]` is a decorative index annotation
    # the signature parser drops (it is NOT the array kind `s[]`); the real index is the `Index
    # {kind int}` generic_param, emitted as a compile-time const generic. The body reads
    # `to_array(a)[Index]`. Builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_extract_value_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_max_min_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `max`/`min` (`v:=(v,v)`) delegate to `select(less_than(a,b), …)`. `select` is a single-form
    # masked primitive (`[mask=pass_through]`) emitted *bare*, so the prune must match a bare
    # `select` caller against the lone `pass_through` spec (single-form names normalize their policy
    # to None; only split `_mask`/`_maskz` names stay policy-aware). The scalar `select` body uses
    # the `complete` form (not a raw `return`). Builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_max_min_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_gather_scatter_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `gather`/`scatter` (the `vidx` index-vector kind + the free `IndicesType` SIMD type param +
    # an `N`/`scale` immediate). Two body shapes coexist: the portable fallback (a `to_array`
    # over `IndicesType` -> index loop with `idx_offset`/`ptr_add`, on scalar + types with no
    # native gather) and the native `switch<compile>(scale) { 1 => intrin… _ => fallback }` —
    # lowered to a C++ cascading `if constexpr` / Rust compile-time `match`, with the scale
    # forwarded via `immediate(N)=` (a C++ positional const arg / Rust turbofish const). The Rust
    # index register is pinned per-ISA so the native intrinsic's concrete `__m256i` type-checks.
    # Builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_gather_scatter_builds"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_to_integral_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `to_integral` (result kind `im` = the integral-mask type) packs a mask into an
    # integer: the scalar `if`-return (imask = u64), the avx2/sse `movemask` bodies incl.
    # the avx2 `?i16` two-half pack (imask = a lane-sized uint via `lane_bitmask_int`),
    # and the avx512/_vl `complete(mask)` identity (imask = the native `__mmaskN`).
    # The `cast<static>(vector::imask, …)` resolves via the new `vector::imask` query.
    # Generic/neon/sve to_integral still skip (their bit-loop uses `type::size_bytes` /
    # `detail::helpers::mask_test`, unimplemented), so they don't appear in the build.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_to_integral_builds"),
        profiles=["scalar", "sse2", "avx", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_to_mask_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `to_mask` is the inverse of `to_integral`: its parameter is the integral-mask scalar
    # (signature `m:=im`, the same `im` kind), spelled `Vec::imask_type` / `Self::ImaskType`.
    # The scalar `(mask & 1) != 0` body and the avx2 bodies that build a lane mask from the
    # integer build-verify in both backends; the heavier portable bodies skip cleanly.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_to_mask_builds"),
        profiles=["scalar", "avx2"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_to_vector_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `to_vector` (mask -> vector) closes the mask triad. Exercises the reinterpret /
    # type-conversion cluster: the generic emulated body (`var<init_register>` + `if<compile>`
    # splicing the f32/f64 NaN branch + `mask<test>` loop + `base::unsigned_of` /
    # `type(scalar::*)` / `cast<bitcast>` via `tsl_core::bit_cast`), the avx512
    # `maskz_set1`+`bit_cast` float paths, and the avx2/sse `complete(mask)` identity.
    # Both backends; avx2_vl/sse_vl native conversion (mov+mask::lane) skips cleanly.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_to_vector_builds"),
        profiles=["scalar", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_masked_value_ops_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Masked-variant generation (value-masking category): a dual name now emits its masked
    # variants alongside the unmasked one, split to `<name>_mask` (pass_through/merge) /
    # `<name>_maskz` (zero) — distinct names (Rust can't overload; the two policies share a
    # signature so C++ can't either). SIMD bodies delegate to the unmasked op + `select`/`mov`
    # (which stay bare, masked-only; `mov` itself emits both `mov_mask`/`mov_maskz`); scalar uses
    # if/set_zero. Pruning is policy-aware, so float masked specs whose `mov_maskz` float delegate
    # is absent prune cleanly. Representative spread (`binary_and`, `add`, `inv`, `shift_left`,
    # `mul_imm`), both policies, both backends, scalar + sse2 + avx2 + skylake. (The generic
    # `<LANES>` masked loop and mask-producing comparisons / memory masked variants are deferred.)
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_masked_value_ops_build"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_masked_comparisons_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Masked category B: mask-producing comparisons emit a `[mask=zero]` variant `m:=(m,v,v)`
    # (takes a mask, returns a mask), split to `<name>_maskz`. avx512(_vl) uses the native
    # masked compare (`intrin<…, build[post=mask]>` -> `_mm512_cmpeq_*_mask`); avx2/sse/scalar
    # fall back to `mask_binary_and(mask, <unmasked compare>)`; the generic `<LANES>` masked loop
    # is gated off. Both backends, scalar + sse2 + avx2 + skylake + icelake_rockerlake.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_masked_comparisons_build"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_masked_load_store_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Masked category C (memory): `load` emits `load_maskz` (zero) + `load_mask` (pass_through);
    # `store` emits `store_mask` — each carrying the `aligned` const-generic (mask × aligned
    # compose orthogonally). avx512(_vl) uses native masked load/store (`maskz_loadu`/`mask_loadu`/
    # `mask_storeu`); avx2 uses VMASKMOV for 32/64-bit lanes, while sse falls back to
    # `load`+`mov`/`select`(+`store`) — the fallback forwards the caller's `aligned` via
    # `attrs[aligned=value(primitive::attribute(aligned))]`, which the call lowerer now resolves.
    # `void` store result types in both backends. scalar +
    # sse2 + avx2 + skylake. (gather/scatter masked are deferred on the `vidx` kind.)
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_masked_load_store_build"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_mul_imm_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `mul_imm` exercises the `sImm` compile-time immediate kind: the immediate `factor`
    # becomes a C++ non-type template parameter (`template <class Vec, uint32_t factor>`) and
    # a Rust const generic (`Mul_immImpl<const factor: u32>`), omitted from the runtime args
    # and used as a value in the body. Builds in both backends on scalar + generic + x86
    # (the C++ smoke instantiates the wrapper at `factor = 3`).
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_mul_imm_builds"),
        profiles=["scalar", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_shift_left_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `shift_left` is the first MIXED overload set with an `sImm` member: in Rust the
    # immediate form splits out to `shift_left_imm` (const generic) while `(v,s)`/`(v,v)`
    # stay the `shift_left` arg-trait; C++ keeps `shift_left_imm`. The immediate's `params:`
    # block (`type ui32`, `value_range 0..base_bit_width(data)`, `dispatch rust: literal_match`)
    # drives the Rust forwarding: a literal match `match shift { 0 => _mm256_slli_epi32::<0>(data),
    # … }` whose arms re-type per intrinsic; C++ stays positional `_mm256_slli_epi32(data, shift)`.
    # Both backends, scalar + sse + avx2 (the generic/x86 fallback multi-arg call, shift_right's
    # `if<compile>`, float, and masked are deferred and skip cleanly).
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_shift_left_builds"),
        profiles=["scalar", "sse2", "avx", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_shift_right_scalar_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Scalar `shift_right` is the `if<compile>` *second half* + `generic_params(PreserveSign)`.
    # Its `?i?` body splices on `if<generation>(is_signed)` (gen-known) and, on the signed arm,
    # emits a real compile-time branch over the *symbolic* `PreserveSign` template param —
    # C++ `if constexpr (!PreserveSign) { <unsigned-cast logical> } else { <arithmetic> }`,
    # Rust `if !PreserveSign { … } else { … }`. `PreserveSign` is a free `bool` template /
    # `const` generic (default `true` in C++; spelled at call sites otherwise). Unsigned scalars
    # splice the plain `else` (no `if constexpr`). The x86/generic/float forms are deferred and
    # skip cleanly. Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_shift_right_scalar_builds"),
        profiles=["scalar"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_shift_right_imask_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `shift_right_imask` (`im:=(im,usize)`) closes the mask subsystem: a logical right shift of
    # the integral mask. Its `if<compile>(is_signed(vector::imask) && !PreserveSign)` predicate
    # short-circuits — the imask is unsigned by construction, so `is_signed` folds `false`, the
    # `&&` collapses to `false`, and the generation splice takes the plain logical-shift `else`
    # arm (no `if constexpr` survives). Exercises the `&&` short-circuit fold + the
    # `type::is_signed` query + parenthesised-predicate handling. All profiles, both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_shift_right_imask_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_shift_right_delegation_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The comma-separated `call` bracket: the `(v,s)`/`(v,v)` runtime `shift_right` forms with no
    # native intrinsic (e.g. avx2/sse `si64`, runtime vector shifts) delegate
    # `@self[GenericVec, PreserveSign]` -> generic -> `@self[as_extension(scalar), PreserveSign]`
    # -> scalar, forwarding the `PreserveSign` generic_param through the multi-entry `[...]` list
    # (entry 0 = target vector, entries 1.. = forwarded template args). The SIGNED x86 bodies build
    # via the `reinterpret` second type-axis (`srai` + the `!PreserveSign`
    # `reinterpret`->`srli`->`reinterpret` arm). The `(v,sImm)` IMMEDIATE-forwarding delegation also
    # builds: `@self[…, shift, PreserveSign]` targets the `_imm` split (`shift_right_imm`) with the
    # immediate forwarded as a const arg, chaining avx2/sse `si64` -> generic -> scalar. Scalar +
    # sse2 + avx2 (avx512 is covered by `test_shift_right_avx512_immediate_builds`; the float chain
    # is deferred and skips cleanly). Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_shift_right_delegation_builds"),
        profiles=["scalar", "sse2", "avx2"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_shift_right_avx512_immediate_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # avx512's `_mm512_srli_epi32` etc. take their shift count as a `const u32`, while avx2's
    # take `i32` — a single shared trait const can't satisfy both, and stable Rust can't cast a
    # generic const in a turbofish. The `params:` `dispatch rust: literal_match` bridges it: the
    # immediate forwards through a literal match (`match shift { 0 => _mm512_srli_epi32::<0>(data),
    # … }`) whose literal arms re-type to whichever const each intrinsic wants (folds to one arm).
    # `value_range 0..base_bit_width(data)` sets the per-type arm count (16/32/64). This is the
    # case the wall blocked; skylake + icelake_rockerlake, both backends. (The si8/u8 avx512
    # `intrin::suffix(si?)` gap and the generic-vector reinterpret fallback skip cleanly.)
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_shift_right_avx512_immediate_builds"),
        profiles=["skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_set1_avx512_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `set1`'s avx512 `?i?` body previously hardcoded `intrin::suffix(si?)` — a type-group
    # wildcard, not a concrete type — so suffix resolution failed (16 skips on avx512) and any
    # primitive broadcasting a scalar via `call set1` pruned. Now it resolves the suffix from
    # the selected type like avx2/sse (`signed_of(base::in)` + a `cast<static>` to the signed
    # type; avx512 uses `_mm512_set1_epi64` directly). skylake, both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_set1_avx512_builds"),
        profiles=["skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_shift_float_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Float shifts shift the *bit pattern*: reinterpret the float to a same-width int, shift,
    # reinterpret back. This needs same-width cross-domain `reinterpret` (`f32↔ui32`/`f64↔ui64`),
    # which the selector now enumerates (`_same_width`, was integer-only), plus `signed_of`
    # being float-aware (`f32→si32`) so the sign-preserving (`PreserveSign`) branch reinterprets
    # to the signed int rather than back to the float. `reinterpret`/`set1`/`from_array`/
    # `to_array` are pulled in as callees. scalar + sse2 + avx2 + skylake, both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_shift_float_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_reinterpret_integer_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `reinterpret` is the `base`-dimension of the target-vector second axis: `return_type: base:
    # ToBase` makes the result the source vector with its base type replaced. Delivered for
    # same-register-width targets (including lane regrouping on fixed-width extensions) — the
    # corpus `?i?: ToBase: ?i?` `bit_cast` branch. The backend emits a SECOND type param (C++ `reinterpret_impl<simd<i32,
    # avx2>, simd<u32,avx2>>` / Rust `ReinterpretImpl<ToVec>`); `register::generic(ToType)` resolves
    # the target register. Scalar + sse2 + avx2. Scalar and the generic (LANES-sized) vector keep
    # same-scalar-width targets because rebasing them would otherwise change total storage. Both
    # backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_reinterpret_integer_builds"),
        profiles=["scalar", "sse2", "avx2"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_extract_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `extract` is the `extension`-dimension of the same axis: `return_type: extension:
    # ToExtension` makes the result the source vector under a smaller extension (avx2->sse,
    # avx512->sse/avx2), via the single-intrinsic branches (`_mm256_extracti128_si256`,
    # `_mm512_extracti32x4_epi32`, the `f32`/`f64` variants) + an `sImm` lane-block index. Proves
    # the second axis on the *extension* dimension. The generic `where:`-clause body (`family
    # same_as`/`width smaller_than`) is deferred and skips cleanly. sse2 + avx2 + skylake, both
    # backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_extract_builds"),
        profiles=["sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_insert_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `insert` is `extract`'s inverse on the `extension` axis: it writes the source vector into
    # a *larger* target (`return_type: extension: ToExtension`), so its `orig` operand is the
    # target (`ToVec`), not the source. That makes `orig` a `vt` (target-axis vector) param —
    # typed `ToVec::register_type` (C++) / `T::RegisterType` (Rust) while `data` stays the source
    # `Vec` — over `_mm256_inserti128_si256` / `_mm512_inserti32x4` / `_inserti64x4` + an `sImm`
    # lane-block index. Proves a parameter (not just the result) on the target type axis. sse2 +
    # avx2 + skylake, both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_insert_builds"),
        profiles=["sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_resize_and_indexed_permute_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Covers the extension-result type axis without an immediate, including
    # x86 no-op casts, zero extension, exact-width concatenation, and both
    # indexed mask policies. AVX2 exercises semantic fallbacks; Skylake covers
    # AVX-512 plus its 128/256-bit VL forms, and Ice Lake adds the VBMI byte forms.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_resize_and_indexed_permute_builds"),
        profiles=["avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_interleave_reverse_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Full-width lane interleave/reverse plus their mask counterparts. Scalar
    # covers the one-lane identities, SSE2 the native unpack and register-mask
    # paths, AVX2 the cross-128-bit-lane array/composition paths, and Skylake
    # the native-predicate mask representation. Build both public APIs.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_interleave_reverse_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_mask_binary_and_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `mask_binary_and` (the mask-algebra enabler for range comparisons): `binary_and` on the
    # lane-bitmask register (sse/avx2), raw `&` on the native `__mmaskN` (avx512), `bool & bool`
    # (scalar), and a `mask<test>`/`mask<set>` bit-loop (generic). Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_mask_binary_and_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_range_comparisons_build(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # The four range predicates compose delivered primitives: scalar `(left <= x) && (x <= right)`,
    # and elsewhere `mask_binary_and(less_than[_or_equal](left, x), less_than[_or_equal](x, right))`.
    # The comparison family + `mask_binary_and` are pulled in as the call closure. Both backends,
    # scalar + sse + avx2 + avx512. (Masked `[mask=zero]` range variants are deferred.)
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_range_comparisons_build"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_mask_boolean_algebra_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The mask boolean ops, completing `mask_binary_and`: `or`/`xor` are `binary_or`/`binary_xor`
    # on the lane-bitmask register (sse/avx2), raw `|`/`^` on the native `__mmaskN` (avx512) /
    # `bool` (scalar), generic bit-loops. `not` is native `~`/`!` (avx512/scalar) + generic loop;
    # its avx2/sse path (`binary_xor(mask, mask_true())`) prunes cleanly — `mask_true` needs the
    # not-yet-built `mask<lane_true>()` lane value (deferred). Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_mask_boolean_algebra_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_mask_true_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `mask_true` (`m:=()`) builds on all targets: native `__mmaskN` predicates have exactly the
    # low lane-count bits set (avx512 and the `_vl` sse/avx2 variants), while the non-VL
    # sse/avx2 path uses `set1(mask_lane_all_true<T>())`; scalar uses `true`, and generic uses a
    # bit-loop. The lane value
    # comes from the `::tsl::mask_lane_all_true<T>()` / `<T as TslMaskLaneValue>::all_true()`
    # substrate (all-ones bytes → int all-ones / float all-ones-bit NaN). Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_mask_true_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_imask_ops_build(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # The imask bit-manipulation ops operate on integral mask storage, not the element type.
    # `overlay_imask` preserves the former OR-overlay behavior; `insert_imask` and
    # `extract_imask` directly change mask width through a target vector type and replacement/
    # normalized-window semantics. Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_imask_ops_build"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_mask_population_count_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `mask_population_count` (`usize:=m`) counts a mask's set lanes: `to_integral` then
    # `helper<popcount>` (C++ `__builtin_popcountll` / Rust `count_ones`, returning a u32
    # count), cast to the `usize` result (`std::size_t`/`usize` — a count, not a mask). The
    # generic path is a `size_t` count loop over `mask<test>`. Exercises the new `usize`
    # signature kind + the popcount substrate. Both backends.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_mask_population_count_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_nullary_constants_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The `v:=()` / `m:=()` nullary constructors: `set_zero` (native `setzero`/`0`),
    # `set_undef` (native `undefined`/valid unspecified value), `mask_false` (`set_zero`-of-mask /
    # scalar `false`). No call closure of their own — they ARE the building blocks other
    # bodies call. Builds in C++ and Rust across scalar + SIMD.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_nullary_constants_build"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_simple_memory_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `load_scalar` (`s:=cptr`, a scalar dereference / masked-zero variant). Builds in both
    # backends across scalar + SIMD. (Deferred siblings: `memory_cp`'s `mem<copy>` directive
    # and `void`-pointer types aren't lowered for Rust yet; `compress_store`'s generic
    # fallback needs `detail::helpers::mask_test` — see test_masked_memory_build, skipped.)
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_simple_memory_build"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_modulo_build(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `mod` (`v:=(v,v)`) and `mod_imm` (`v:=(v,sImm)`, which calls `mod(x, set1(imm))`).
    # x86 has no integer-vector modulo intrinsic, so the SIMD bodies delegate to the
    # generic per-lane vector and the scalar `%` (the closure pulls `set1`/`to_array`/
    # `from_array`). Exercises cross-extension arithmetic delegation + an `sImm` forwarded
    # to a sibling call. Builds in C++ and Rust; scalar + avx2 + skylake.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_modulo_build"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_blend_add_sequence_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `blend_add` (`v:=(m,v,v,v)`, the composite `mov[mask=pass_through](mask, add(left,
    # right))`-shaped masked add) and `custom_sequence` (`v:=(s,s)`, an iota from a start
    # + stepwidth built over to_array/from_array + scalar `helper<arith_add>`). The
    # closure pulls `mov`/`add` and the array layer. Builds in C++ and Rust across scalar
    # + SIMD.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_blend_add_sequence_build"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_conflict_counting_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `conflict` (`v:=v`, avx512cd native `_mm*_conflict_*` + the array-loop fallback),
    # `conflict_free` (`m:=(m,v)` = `mask_binary_and(mask, equal(conflict(data), zero))`),
    # and `count_matches` (`s:=(v,s)` = `mask_population_count(equal(data, set1(value)))`).
    # The closure pulls the comparison + mask-algebra families. avx2 + skylake (the
    # `type::size_bytes`-gated generic conflict bound-check path skips until Phase B1).
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_conflict_counting_build"),
        profiles=["avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_bit_reductions_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # `hand`/`hor` (`s:=v` horizontal AND/OR: native reduce + the extract/shuffle x86 path,
    # plus the `to_array` + `var<typed>` accumulator loop) and `popcnt` (`v:=v`, per-lane
    # population count on the AVX512 VPOPCNTDQ/BITALG native path — hence icelake_rockerlake —
    # plus the sse/avx2 intrinsic slots), and `tzc` (`usize:=m`, `helper<ctz>` of the integral
    # mask, cast to a size value). Both backends; the generic fallbacks use width-aware
    # helper functions and no longer depend on a `vector::offset_base` query.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_bit_reductions_build"),
        profiles=["sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_leading_zeros_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Leading-zero counts: `lzc` (`v:=v`, the avx512cd `_mm*_lzcnt_epi32/64` native plus the
    # per-lane loop fallback that delegates to `lzc_scalar` over the scalar vector) and
    # `lzc_imask` (`usize:=m`, `helper<clz>` of the integral mask, cast to a size value). The
    # closure pulls `lzc_scalar` (`usize:=s`), whose integer body is `helper<clz>(data)` cast to
    # a size value — the `clz` helper is width-aware via `sizeof(T)` / Rust `leading_zeros`, so
    # no offset arg is needed. The float `lzc_scalar` bit-reinterpret path uses `mem<copy>` into
    # an unsigned carrier and the same width-aware helper. Both backends, scalar + sse2 + avx2 +
    # skylake.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_leading_zeros_build"),
        profiles=["scalar", "sse2", "avx2", "skylake", "icelake_rockerlake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_masked_memory_build(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # The masked / sparse memory family: `load_mask_repr` (`m:=cptr`) / `store_mask_repr`
    # (`void:=(ptr,m)`), `masked_set1` (`v:=(m,v,s)`), `compress` (`v:=(m,v)`),
    # `expand_load` (`v:=(m,cptr)`). avx512 native mask_compress/mask_expandload plus the
    # generic/sse/avx2 per-lane fallbacks whose loop tests the mask with `mask<test>`. That
    # region now lowers per physical mask repr: the generic vector's integer bitset uses the
    # inline `(m>>i)&1` shift, while sse/avx2 register lane-masks route to the universal
    # `tsl::detail::helpers::mask_test<Vec>` / `Self::mask_lane_test` lane-extraction helper. sse2/avx2
    # exercise the register-mask loop fallback (the path the helper fixes); skylake exercises
    # the AVX-512 native paths plus the generic fallback for the vbmi2-gated i8/i16 `compress`
    # (Skylake-X lacks VBMI2, so those `compress` bodies skip and fall back to the loop).
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_masked_memory_build"),
        profiles=["sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_memory_cp_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `memory_cp` (`void:=(ptr,cptr,s,s)`) copies raw bytes via the `mem<copy>` TSIL region:
    # `mem<copy>(cast<reinterpret>(void *, dst), cast<reinterpret>(void const *, src),
    # count_bytes)`. `mem` is a scanned keyword lowered by `MemLowerer` to the `mem_copy`
    # translate template — C++ `std::memcpy` over `void *` reinterprets, Rust
    # `crate::tsl_core::mem_copy` over `u8` byte pointers (the `void`-cast maps to `*const/*mut
    # u8`) with an explicit `usize` byte count accepted by `TslByteCount`. Same body for every
    # extension (no SIMD intrinsics), so it builds across scalar + SIMD in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_memory_cp_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_allocate_family_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # The memory-allocation family is non-vector (`allocate` ptr:=(usize), `allocate_aligned`
    # ptr:=(usize,usize), `deallocate` void:=(ptr)) — derived `is_free_function` from the
    # signature, so each emits a single plain `tsl::` free function (no simd<> template), not a
    # per-(type,ext) wrapper. Bodies lower mem<alloc|alloc_aligned|free> to paired
    # platform allocation helpers (C++) and crate::tsl_core::mem_* (Rust).
    # ISA-independent, so one slot regardless of profile; builds in C++ and Rust
    # across scalar + SIMD.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_allocate_family_builds"),
        profiles=["scalar", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_set_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `set` is authored as `v:=(lanes<s>)`: one named lane-list parameter whose length is the
    # selected vector's lane count. Fixed-width SIMD bodies expand lane accesses at generation
    # time; the generic <LANES> fallback copies from the same named lane-list parameter in an
    # emitted runtime loop. C++ and Rust both expose an array-like lane-list argument.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_set_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_to_ostream_builds(data_root: Path, machine_profiles_path: Path, tmp_path: Path) -> None:
    # `to_ostream` (`o:=(o,v,s)`) writes a vector's lanes into a text buffer. The `o` (ostream)
    # kind renders as a string buffer (C++ std::string& / Rust alloc::string::String); the body collapses
    # to_array -> io<format> -> complete(out), where io<format> calls the runtime
    # tsl::ostream_write helper (the per-lane base formatting + a TslBits as_u64 in Rust). No
    # scalar impl in the corpus, so it emits for generic + SIMD; builds in C++ and Rust.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_to_ostream_builds"),
        profiles=["scalar", "sse2", "avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"


def test_rvv_remaining_primitive_coverage_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    compiler = shutil.which("riscv64-linux-gnu-g++")
    if compiler is None:
        pytest.skip("riscv64-linux-gnu-g++ is required")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=_build_verified("test_rvv_remaining_primitive_coverage_builds"),
        profiles=["rvv"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(
        tmp_path,
        result.rendered.verify,
        tool_paths={"riscv-cpp": compiler},
    )
    if not report.commands:
        pytest.skip(f"RVV cross-build tools unavailable: {report.skipped}")
    assert report.diagnostics == (), report.diagnostics


def test_full_corpus_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    # Compile EVERY primitive together in one project (vs the per-primitive-group tests
    # above, which prune incomplete callees). Compiling the whole corpus as one translation
    # unit catches latent cross-primitive type bugs the targeted tests cannot — e.g. a body
    # that passes a base_type where a callee wants the integral-mask type, which only fails
    # when both primitives are emitted together. avx2 covers scalar/sse/avx2/generic; skylake
    # adds avx512 + the native-mask (`__mmaskN`) bodies.
    from tslc.catalog.builder import CatalogBuilder
    from tslc.compiler_assets import load_default_tsl_grammar
    from tslc.sources import SourceLoader
    from tslc.syntax.parser import TslParser

    load = SourceLoader().load(tuple(sorted(data_root.rglob("*.tsl"))))
    catalog = CatalogBuilder().build(
        TslParser(load_default_tsl_grammar()).parse(load.documents)
    ).catalog
    assert catalog is not None
    names = sorted({primitive.name for primitive in catalog.primitives})

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=names,
        profiles=["avx2", "skylake"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(tmp_path, result.rendered.verify)
    assert report.diagnostics == (), report.diagnostics
    assert report.commands, f"nothing verified; skipped={report.skipped}"
