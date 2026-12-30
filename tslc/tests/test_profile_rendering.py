"""Backend selection, profile-name sanitization, and feature-flag spelling."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from tslc.api import generate_project
from tslc.benchmark.identity import (
    benchmark_slot_identity_hash,
    implementation_body_hash,
    implementation_choice_body_hash,
)
from tslc.backend.cpp_build_policy import (
    cpp_profile_compile_options,
    cpp_profile_flags,
    cpp_profile_target,
)
from tslc.backend.cpp_algorithm import CppAlgorithmHelperForm
from tslc.backend.cpp_profile_model import cpp_project_render_model
from tslc.backend.emitted_profile import EmittedProfile
from tslc.backend.helper_requirements import BackendHelperPlan, CPP_HELPER_MANIFEST
from tslc.backend.cpp_detection import x86_profile_detection_source
from tslc.backend.rust_verification import (
    rust_linker,
    rust_target,
    rust_target_features,
)
from tslc.catalog.machine_profiles import MachineProfile, load_machine_profiles_checked
from tslc.catalog.model import Catalog
from tslc.catalog.target_families import (
    BackendProfileFamily,
    ProfileFamilyCapability,
    TargetFeatureCapability,
)
from tslc.diagnostics import has_errors
from tslc.compiler_assets import RenderAssets
from tslc.lower.lowerer import LoweredImplementationVariant, LoweredSpecialization
from tslc.render._common import slug
from tslc.render.cpp_project import cpp_artifacts
from tslc.select.selector import Selector


def _roots(result) -> set[str]:
    return {a.logical_path.split("/")[0] for a in result.artifacts.artifacts}


def _gen(data_root, mp, **kw):
    return generate_project([data_root], machine_profiles_path=mp, **kw)


@pytest.fixture(scope="module")
def sve_value_project(data_root: Path, machine_profiles_path: Path):
    return _gen(
        data_root,
        machine_profiles_path,
        primitives=[
            "add",
            "equal",
            "mask_binary_and",
            "mask_false",
            "mask_true",
            "store_mask_repr",
            "to_integral",
            "to_mask",
            "to_vector",
        ],
        profiles=["sve"],
        backends=["cpp"],
        test_harness=True,
    )


@pytest.fixture(scope="module")
def sve_value_artifacts(sve_value_project) -> dict[str, str]:
    return {
        artifact.logical_path: artifact.content
        for artifact in sve_value_project.artifacts.artifacts
    }


def test_backend_selection_is_honored(data_root: Path, machine_profiles_path: Path) -> None:
    rust_only = _gen(
        data_root, machine_profiles_path, primitives=["add"], profiles=["avx2"], backends=["rust"]
    )
    assert _roots(rust_only) == {"docs", "rust"}

    cpp_only = _gen(
        data_root, machine_profiles_path, primitives=["add"], profiles=["avx2"], backends=["cpp"]
    )
    assert _roots(cpp_only) == {"cpp", "docs"}
    # verify description only covers the requested backend
    assert [b.backend_id for b in cpp_only.rendered.verify.backends] == ["cpp"]


def test_cpp_consumer_respects_filtered_primitive_set(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["conflict"],
        profiles=["sse"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    consumer = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "cpp/tests/consumer.cpp"
    )

    assert "#include <tsl.hpp>" in consumer
    assert "int main() { return 0; }" in consumer
    assert "tsl::add" not in consumer
    assert "tsl::load" not in consumer
    assert "tsl::store" not in consumer


def test_cpp_profile_excludes_inactive_target_vector_registrations(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add", "insert_imask"],
        profiles=["avx2"],
        type_tags=["si32"],
        backends=["cpp"],
    )

    assert not has_errors(result.diagnostics), result.diagnostics
    cpp = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "cpp/include/tsl_avx2.hpp"
    )
    assert "struct simd<T, avx512>" not in cpp
    assert (
        "struct simd_for<native, int32_t> {\n"
        "    using type = ::tsl::simd<int32_t, ::tsl::avx2>;"
        in cpp
    )
    assert "struct simd_for<fixed<16>, int32_t>" not in cpp


def test_unknown_requested_compiler_capability_is_diagnosed(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["lzc"],
        profiles=["sse2"],
        backends=["cpp"],
        compiler_capabilities={"cpp": ("missing_capability",)},
        render_artifacts=False,
    )

    assert "TSL-PIPELINE-UNKNOWN-COMPILER-CAPABILITY" in {
        diagnostic.code for diagnostic in result.diagnostics
    }


def test_cpp_project_probes_and_retains_compiler_capability_alternatives(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["lzc", "to_integral", "to_mask"],
        profiles=["sse2"],
        type_tags=["ui32"],
        backends=["cpp"],
    )

    assert not has_errors(result.diagnostics), result.diagnostics
    specialization = next(
        spec
        for profile in result.emitted_profiles
        for spec in profile.specializations("cpp")["lzc"]
        if spec.extension_name == "clang_v128"
        and spec.type_tag == "ui32"
        and spec.mask_policy is None
    )
    assert specialization.required_compiler_capabilities == frozenset()
    assert len(specialization.compiler_alternatives) == 1
    assert specialization.compiler_alternatives[
        0
    ].required_compiler_capabilities == frozenset({"elementwise_clzg"})

    fallback_only = replace(specialization, compiler_alternatives=())
    assert benchmark_slot_identity_hash(
        "sse2", specialization
    ) != benchmark_slot_identity_hash("sse2", fallback_only)
    assert implementation_choice_body_hash(
        specialization
    ) != implementation_body_hash(specialization.body_text)

    capability_branch = specialization.compiler_alternatives[0]
    branch_variant = LoweredImplementationVariant(
        "capability_only",
        capability_branch.body,
        implementation_state=capability_branch.implementation_state,
        safety=capability_branch.safety,
    )
    branch_with_variant = replace(
        capability_branch,
        variant_bodies=(branch_variant,),
    )
    specialization_with_variant = replace(
        specialization,
        compiler_alternatives=(branch_with_variant,),
    )
    assert specialization_with_variant.variant_names == ("capability_only",)
    assert implementation_choice_body_hash(
        specialization_with_variant, "capability_only"
    ) != implementation_body_hash(branch_variant.body_text)

    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in result.artifacts.artifacts
    }
    clang_header = artifacts["cpp/include/tsl_sse2_clang.hpp"]
    assert "#if TSL_COMPILER_HAS_ELEMENTWISE_CLZG" in clang_header
    assert "__builtin_elementwise_clzg" in clang_header
    assert "#if TSL_COMPILER_HAS_EXT_VECTOR_BOOLEAN_MASK_BRIDGE" in clang_header
    assert "__builtin_convertvector" in clang_header
    assert "::tsl::detail::helpers::imask_low_bits" in clang_header
    assert "#else" in clang_header
    assert "if (mask[0] != 0)" in clang_header
    assert "if (mask[0])" in clang_header
    assert "binary_or<" in clang_header

    primitive_tags = artifacts["cpp/include/tsl_primitives.hpp"]
    assert "#ifndef __has_builtin" in primitive_tags
    assert "#ifndef __has_feature" in primitive_tags
    assert "__has_builtin(__builtin_elementwise_clzg)" in primitive_tags
    assert "__has_feature(ext_vector_type_boolean)" in primitive_tags
    assert "__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__" in primitive_tags

    cmake = artifacts["cpp/CMakeLists.txt"]
    assert "include(CheckCXXSourceCompiles)" in cmake
    assert "check_cxx_source_compiles" in cmake
    assert "__builtin_elementwise_clzg" in cmake
    assert "using tsl_probe_boolean = bool" in cmake
    assert "__builtin_convertvector" in cmake
    assert (
        "TSL_COMPILER_HAS_ELEMENTWISE_CLZG=$<BOOL:"
        "${TSL_COMPILER_HAS_ELEMENTWISE_CLZG}>"
    ) in cmake
    assert (
        "TSL_COMPILER_HAS_EXT_VECTOR_BOOLEAN_MASK_BRIDGE=$<BOOL:"
        "${TSL_COMPILER_HAS_EXT_VECTOR_BOOLEAN_MASK_BRIDGE}>"
    ) in cmake


def test_x86_narrow_reductions_render_capability_fallbacks(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["hadd", "hand", "hor", "hmax", "hmin"],
        profiles=["skylake"],
        type_tags=("ui8", "ui16"),
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in result.artifacts.artifacts
    }

    profile_header = artifacts["cpp/include/tsl_skylake.hpp"]
    assert "#if TSL_COMPILER_HAS_X86_NARROW_REDUCTIONS" in profile_header
    assert "_mm256_reduce_add_epi16" in profile_header
    assert "_mm_mask_reduce_min_epu8" in profile_header
    assert "#else" in profile_header
    assert "::tsl::extract<Vec" in profile_header
    assert "::tsl::select<Vec>" in profile_header

    primitive_tags = artifacts["cpp/include/tsl_primitives.hpp"]
    assert "#  if !defined(_MSC_VER)" in primitive_tags
    assert "TSL_COMPILER_HAS_X86_NARROW_REDUCTIONS" in primitive_tags


def test_cpp_smoke_compiles_native_and_portable_scale_branches(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["gather"],
        profiles=["avx2"],
        type_tags=("si64", "f32"),
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    smoke = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "cpp/tests/smoke_avx2.cpp"
    )

    integer = "tsl::simd<int64_t, tsl::avx2>"
    assert f"&tsl::gather<{integer}, {integer}, 0, 1>" in smoke
    assert f"&tsl::gather<{integer}, {integer}, 8, 1>" in smoke
    # Native gathers index with integers, also for floating-point lanes.
    floating = "tsl::simd<float, tsl::avx2>, tsl::simd<int32_t, tsl::avx2>"
    assert f"&tsl::gather<{floating}, 0, 1>" in smoke
    assert f"&tsl::gather<{floating}, 4, 1>" in smoke


def test_x86_pointer_and_enum_arguments_use_the_intrinsic_types(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["gather", "permute_lanes"],
        profiles=["skylake"],
        type_tags=("si32", "si64"),
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    header = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "cpp/include/tsl_skylake.hpp"
    )

    assert (
        "_mm256_i64gather_epi64(reinterpret_cast<long long const *>(base_ptr)"
        in header
    )
    assert "_mm256_i64gather_epi64(reinterpret_cast<int64_t const *>" not in header
    assert (
        "_mm512_shuffle_epi32(data, static_cast<_MM_PERM_ENUM>(control))" in header
    )


def test_rust_profile_module_is_compiled_only_for_its_target_contract(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["avx2"],
        backends=["rust"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    profile = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "rust/src/tsl_avx2.rs"
    )

    assert "#![cfg(any(" in profile
    assert 'all(target_arch = "x86_64"' in profile
    assert (
        'all(feature = "runtime-dispatch", target_arch = "x86_64")'
        in profile
    )
    assert 'target_feature = "avx"' in profile
    assert 'target_feature = "avx2"' in profile
    assert 'target_feature = "rdrand"' in profile
    assert "TSL_RUST_PROFILE_TARGET_FEATURE_MISMATCH" not in profile


def test_generated_project_carries_apache_license_notices(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["scalar"],
        backends=["cpp", "rust"],
    )
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in result.artifacts.artifacts
    }

    assert "Apache License" in artifacts["cpp/LICENSE"]
    assert "Apache License" in artifacts["rust/LICENSE"]
    assert artifacts["cpp/include/tsl.hpp"].startswith(
        "/*\n * Copyright 2026 Johannes Pietrzyk and TSL(c) contributors\n"
    )
    assert artifacts["rust/src/lib.rs"].startswith(
        "// Copyright 2026 Johannes Pietrzyk and TSL(c) contributors\n"
    )
    assert artifacts["cpp/CMakeLists.txt"].startswith(
        "# Copyright 2026 Johannes Pietrzyk and TSL(c) contributors\n"
    )
    assert artifacts["rust/Cargo.toml"].startswith(
        "# Copyright 2026 Johannes Pietrzyk and TSL(c) contributors\n"
    )
    assert artifacts["docs/specializations/specializations.json"].startswith("{")


def test_representative_project_shape_is_byte_stable(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["scalar", "avx2"],
        backends=["cpp", "rust"],
    )
    expected = {
        "cpp/CMakeLists.txt": "f096373317dac48c61f2a4bc183e5a360cccb50dc74c403e7e11fc530eb8738c",
        "cpp/docs/input/tsl_api_docs.hpp": "3b7898a9e436f5325651d31f71447662d9504af61bbf1fe66e0fb793fc117d5c",
        "cpp/include/tsl.hpp": "fdebd390b5777e6806b13f994ec33e3289bbf163cd91f9a3a6b183bbbc5ae5cb",
        "cpp/include/tsl_algorithm_detail_aggregate.hpp": "97520ffd902fbf7408cfe97de238b03dc3bb4ff4fa181f5d2a3d6623fdb91be8",
        "cpp/include/tsl_algorithm_detail_consume.hpp": "59938d6ce8907fd931931bccdfca0a12c7f435ef1ab4cf56ca84f4ef846f42d2",
        "cpp/include/tsl_algorithm_detail_core.hpp": "6e8ea11b772475069d8299c1e929733ac40fd32f8a75237468aeb7fdba3006ea",
        "cpp/include/tsl_algorithm_detail_count.hpp": "30159f2b9310e07a0b2e6f2916622a44422f7892c449a14a174f04d495a07994",
        "cpp/include/tsl_algorithm_detail_iteration.hpp": "e9040b5ec44e55e78da818de009126ef8f0d4d4c1f4f7bf496634a7b08c14b10",
        "cpp/include/tsl_algorithm_detail_mask.hpp": "2861975b36ef108ec03963f6109f6438f1b1f052064d8f142b077355a14406da",
        "cpp/include/tsl_algorithm_detail_predicate.hpp": "9f3ed230010da5e2a3105d5f498b30b47e983d0777086178feeacc6686225273",
        "cpp/include/tsl_algorithm_detail_select.hpp": "ddc7036aff252135e6f312b3b37726504bced2791f32ac263c14568bc338c9d5",
        "cpp/include/tsl_algorithm_detail_transform.hpp": "bae76ac37791a9be0ee51e59bb925da891e4b55208533cd6053196cc4cac1434",
        "cpp/include/tsl_primitives.hpp": "f46e96ae1f6b9c380454ab088c2c79031f7de0b9985e8f400868fb65dcd1cdda",
        "cpp/include/tsl_scalar.hpp": "20224bca2bd82bc0f2b020eec142d31ca63a8e1a65b6f077b648006ad2bdf9ef",
        "cpp/tests/smoke_scalar.cpp": "a6ca86174b06389d9674c9f4aca347213d1774df171e1ef237aca7182e1dfccb",
        "rust/Cargo.toml": "994e9d912db23d0ba8d6f4763b54bdea83c838f6b8427af8e038be42b2f5f860",
        "rust/src/lib.rs": "c93adfa1f81739dcce7fcb241aa0cc7bb3720bb0bedb092cabd9b3bd28d1268f",
        "rust/src/tsl_documentation.rs": "692e748c71537d60935a6f97d5943e9ad355bc52c9d23300900c5db87b533c6c",
        "rust/src/tsl_scalar.rs": "ade558ac5eacc25fb548962a6e722b906f1d0c207a7e4e9f568e963c9ebdfe06",
        "rust/tests/smoke.rs": "a4d108f502689e7f29ba5259e22779e8ef0afa36ab83c239022e2772d68d6b44",
    }
    actual = {
        artifact.logical_path: sha256(artifact.content.encode()).hexdigest()
        for artifact in result.artifacts.artifacts
        if artifact.logical_path in expected
    }

    assert actual == expected


def test_cpp_algorithm_assets_follow_renamed_semantic_providers(
    data_root: Path,
    machine_profiles_path: Path,
    catalog: Catalog,
    render_assets: RenderAssets,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["scalar", "avx2"],
        backends=["cpp"],
    )
    renamed_sources = {
        "load": "read_contiguous",
        "store": "write_contiguous",
        "gather_narrow": "read_selected_rows",
        "to_integral": "mask_to_bits",
        "to_mask": "mask_from_bits",
        "compress_store": "write_compacted",
        "mask_population_count": "count_active_mask_lanes",
        "mask_binary_and": "intersect_masks",
    }
    renamed_catalog = replace(
        catalog,
        primitives=tuple(
            replace(
                primitive,
                name=renamed_sources.get(primitive.name, primitive.name),
            )
            for primitive in catalog.primitives
        ),
    )
    helper_plan = BackendHelperPlan.resolve(CPP_HELPER_MANIFEST, renamed_catalog)
    renamed_profiles = tuple(
        _renamed_cpp_helper_profile(profile, renamed_sources)
        for profile in result.emitted_profiles
    )
    model = cpp_project_render_model(renamed_profiles, helper_plan)
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in cpp_artifacts(
            renamed_profiles,
            render_assets,
            media_type="text/plain",
            model=model,
        )
    }
    detail = "\n".join(
        content
        for path, content in artifacts.items()
        if path.startswith("cpp/include/tsl_algorithm_detail_")
    )

    assert model.algorithm.helper(
        CppAlgorithmHelperForm.CONTIGUOUS_READ
    ).emitted_callable_name == "read_contiguous"
    assert model.algorithm.helper(
        CppAlgorithmHelperForm.MASKED_WRITE
    ).emitted_callable_name == "write_contiguous_mask"
    assert all(
        f"::tsl::{name}<" in detail
        for name in (
            "read_contiguous",
            "write_contiguous",
            "write_contiguous_mask",
            "read_selected_rows",
            "mask_to_bits",
            "mask_from_bits",
            "write_compacted",
            "count_active_mask_lanes",
            "intersect_masks",
        )
    )
    assert all(
        f"::tsl::{name}<" not in detail
        for name in (
            "load",
            "store",
            "store_mask",
            "gather_narrow",
            "to_integral",
            "to_mask",
            "compress_store",
            "mask_population_count",
            "mask_binary_and",
        )
    )


def _renamed_cpp_helper_profile(
    profile: EmittedProfile,
    renamed_sources: dict[str, str],
) -> EmittedProfile:
    by_primitive: dict[str, list[LoweredSpecialization]] = {}
    for specializations in profile.specializations("cpp").values():
        for specialization in specializations:
            source_name = renamed_sources.get(
                specialization.source_primitive_name,
                specialization.source_primitive_name,
            )
            emitted_name = specialization.primitive_name
            if specialization.source_primitive_name in renamed_sources:
                suffix = emitted_name[len(specialization.source_primitive_name) :]
                emitted_name = f"{source_name}{suffix}"
            renamed = replace(
                specialization,
                source_primitive_name=source_name,
                primitive_name=emitted_name,
            )
            by_primitive.setdefault(emitted_name, []).append(renamed)
    return EmittedProfile(
        profile.profile,
        {"cpp": {name: tuple(items) for name, items in by_primitive.items()}},
        profile.extensions,
        profile.profile_family,
        immediate_split_names=frozenset(),
    )


def test_clang_vector_overlay_is_split_guarded_and_uses_hardware_facade(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add", "hadd", "load", "store"],
        profiles=["avx2"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    by = {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts}

    base = by["cpp/include/tsl_avx2.hpp"]
    overlay = by["cpp/include/tsl_avx2_clang.hpp"]
    dispatch = by["cpp/include/tsl.hpp"]
    cmake = by["cpp/CMakeLists.txt"]
    consumer = by["cpp/tests/consumer.cpp"]
    base_smoke = by["cpp/tests/smoke_avx2.cpp"]
    overlay_smoke = by["cpp/tests/smoke_avx2_clang.cpp"]
    manifest_records = json.loads(by["cpp/public-api.json"])["declarations"]
    clang_policy = next(
        record
        for record in manifest_records
        if record["identity"] == "tsl::dataparallel::clang_fixed#avx2"
    )

    assert "enable-macro:TSL_ENABLE_CLANG" in clang_policy["reachability"]
    assert "compiler-ids:AppleClang,Clang" in clang_policy["reachability"]
    assert any(
        fact.startswith("guard:") for fact in clang_policy["reachability"]
    )
    assert "clang_v128" not in base
    assert "clang_v256" not in base
    assert "clang_v512" not in base
    assert "clang_v128" not in base_smoke
    assert "clang_fixed" not in base
    assert "clang_v128" in overlay_smoke
    assert "#include <tsl.hpp>" in consumer
    assert "store_checked<Vec, false>" in consumer
    assert "simd_for_t<tsl::dataparallel::native, float>" in consumer
    assert "std::int32_t" not in consumer
    assert "option(TSL_STRICT_WARNINGS" in cmake
    assert "-Wall -Wextra -Werror" in cmake
    assert "GNU|Clang|AppleClang|IntelLLVM" in cmake
    assert "/W4 /WX" in cmake
    assert (
        "target_compile_options(tsl_smoke PRIVATE "
        "$<$<CXX_COMPILER_ID:MSVC>:/bigobj>)"
    ) in cmake
    assert (
        "target_compile_options(tsl_values PRIVATE "
        "$<$<CXX_COMPILER_ID:MSVC>:/bigobj>)"
    ) in cmake
    assert (
        "target_compile_options(tsl_smoke PRIVATE $<$<CXX_COMPILER_ID:GNU>:-O1>)"
    ) in cmake
    assert (
        "target_compile_options(tsl_values PRIVATE "
        "$<$<CXX_COMPILER_ID:GNU,Clang,AppleClang,IntelLLVM>:-fwrapv>)"
    ) in cmake
    assert (
        "target_compile_options(tsl_consumer PRIVATE "
        "$<$<CXX_COMPILER_ID:MSVC>:/bigobj>)"
    ) not in cmake
    assert "add_executable(tsl_consumer tests/consumer.cpp)" in cmake
    assert "add_custom_target(tsl_quality DEPENDS tsl_smoke tsl_consumer)" in cmake
    assert "struct clang_v128 {};" in overlay
    assert "struct clang_v256 {};" in overlay
    assert "struct clang_v512 {};" in overlay
    assert "struct clang_v128_bool {};" in overlay
    assert "struct clang_v256_bool {};" in overlay
    assert "struct clang_v512_bool {};" in overlay
    assert "using mask_type = decltype(register_type{} == register_type{});" in overlay
    assert "using mask_type = bool __attribute__((ext_vector_type(4)));" in overlay
    assert "struct clang_fixed" in overlay
    assert "namespace clang_mask" in overlay
    assert "struct comparison_vector {};" in overlay
    assert "struct boolean_vector {};" in overlay
    assert "tsl::dataparallel::clang_fixed<N> requires N > 0" in overlay
    assert (
        "struct simd_for<clang_fixed<4, clang_mask::comparison_vector>, int32_t>"
        in overlay
    )
    assert "using type = ::tsl::simd<int32_t, ::tsl::clang_v128>;" in overlay
    assert (
        "struct simd_for<clang_fixed<8, clang_mask::comparison_vector>, int32_t>"
        in overlay
    )
    assert "using type = ::tsl::simd<int32_t, ::tsl::clang_v256>;" in overlay
    assert (
        "struct simd_for<clang_fixed<16, clang_mask::comparison_vector>, int32_t>"
        in overlay
    )
    assert "using type = ::tsl::simd<int32_t, ::tsl::clang_v512>;" in overlay
    assert (
        "struct simd_for<clang_fixed<4, clang_mask::boolean_vector>, int32_t>"
        in overlay
    )
    assert "using type = ::tsl::simd<int32_t, ::tsl::clang_v128_bool>;" in overlay
    assert overlay.startswith("#if (defined(__clang__))\n")
    assert (
        "#if TSL_COMPILER_HAS_CLANG_VECTOR_TYPES && "
        "TSL_COMPILER_HAS_EXT_VECTOR_TYPE_BOOLEAN"
        in overlay
    )
    assert "return (left + right);" in overlay
    assert "return __builtin_reduce_add(vec);" in overlay
    assert "struct hadd_impl<tsl::simd<int32_t, tsl::clang_v512>>" in overlay
    assert "using type = ::tsl::simd<int32_t, ::tsl::clang_v256>;" not in base
    assert "#if defined(TSL_ENABLE_CLANG)" in dispatch
    assert '#  include "tsl_avx2_clang.hpp"' in dispatch
    assert 'if(CMAKE_CXX_COMPILER_ID MATCHES "^(AppleClang|Clang)$")' in cmake
    assert "add_library(tsl::avx2_clang ALIAS tsl_profile_avx2_clang)" in cmake
    assert "target_compile_definitions(tsl_profile_avx2_clang INTERFACE TSL_ENABLE_CLANG)" in cmake
    assert "add_executable(tsl_values_clang tests/values_${TSL_SELECTED_PROFILE}.cpp)" in cmake
    assert "add_dependencies(tsl_values tsl_values_clang)" in cmake
    assert "add_test(NAME values_clang COMMAND tsl_values_clang)" in cmake
    assert "&& __clang__ == 1" not in cmake


def test_clang_overlay_declares_primitive_missing_from_hardware_profile(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["insert"],
        profiles=["wasm32-simd128"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    by = {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts}

    base = by["cpp/include/tsl_wasm32_simd128.hpp"]
    overlay = by["cpp/include/tsl_wasm32_simd128_clang.hpp"]
    declaration = "struct insert_impl;"
    specialization = "struct insert_impl<tsl::simd<int8_t, tsl::clang_v128>"

    assert declaration not in base
    assert declaration in overlay
    assert "inline typename ToVec::register_type insert(" in overlay
    assert specialization in overlay
    assert overlay.index(declaration) < overlay.index(specialization)


def test_base_header_declares_variant_defined_only_by_clang_overlay(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["permute_lanes"],
        profiles=["wasm32-simd128"],
        backends=["cpp"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    by = {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts}

    base = by["cpp/include/tsl_wasm32_simd128.hpp"]
    overlay = by["cpp/include/tsl_wasm32_simd128_clang.hpp"]

    assert "scalar_lanes_fallback," in base
    assert "struct permute_lanes_imm_impl_scalar_lanes_fallback;" in base
    assert "struct permute_lanes_imm_impl_scalar_lanes_fallback<" in overlay


def test_profile_name_sanitized_to_valid_identifiers(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["icelake_rockerlake-oneapi"],
    )
    by = {a.logical_path: a.content for a in result.artifacts.artifacts}
    # No raw hyphen leaks into any generated C++ or Rust source.
    for path, content in by.items():
        if path.endswith((".hpp", ".cpp", ".rs")):
            assert "icelake_rockerlake-oneapi" not in content, path
    assert "#if defined(TSL_PROFILE_ICELAKE_ROCKERLAKE_ONEAPI)" in by["cpp/include/tsl.hpp"]
    assert "cpp/include/tsl_icelake_rockerlake_oneapi.hpp" in by
    assert "pub mod tsl_icelake_rockerlake_oneapi;" in by["rust/src/lib.rs"]
    assert "icelake_rockerlake_oneapi = []" not in by["rust/Cargo.toml"]
    assert "default = []" in by["rust/Cargo.toml"]
    cpp_manifest = json.loads(by["cpp/public-api.json"])
    cpp_identities = {
        record["identity"] for record in cpp_manifest["declarations"]
    }
    assert (
        "tsl::profiles::icelake_rockerlake_oneapi#namespace"
        in cpp_identities
    )
    assert (
        "tsl::profiles::icelake_rockerlake-oneapi#namespace"
        not in cpp_identities
    )


def test_oneapi_sized_vector_is_distinct_from_generic(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["cascadelake-oneapi"],
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    by = {a.logical_path: a.content for a in result.artifacts.artifacts}

    cpp = by["cpp/include/tsl_cascadelake_oneapi.hpp"]
    system_headers = by["cpp/include/tsl_system_headers_oneapi_fpga.hpp"]
    assert "template <std::size_t LANES>\nstruct oneapi_fpga" in cpp
    system_include = cpp.index(
        "#include <tsl_system_headers_oneapi_fpga.hpp>"
    )
    core = cpp.index('#include "tsl_core.hpp"')
    generated = cpp.index("template <std::size_t LANES>\nstruct oneapi_fpga")
    assert system_include < core < generated
    assert "#  pragma clang system_header" in system_headers
    assert "#  pragma GCC system_header" in system_headers
    assert "#  pragma warning(push, 0)" in system_headers
    assert "#  pragma warning(pop)" in system_headers
    assert "#include <sycl/ext/intel/ac_types/ac_int.hpp>" in system_headers
    assert "using mask_type = ac_int<LANES, false>;" in cpp
    assert "using imask_type = ac_int<LANES, false>;" in cpp
    assert "struct add_impl<tsl::simd<int32_t, tsl::generic<LANES>>>" in cpp
    assert "struct add_impl<tsl::simd<int32_t, tsl::oneapi_fpga<LANES>>>" in cpp
    assert cpp.count("struct add_impl<tsl::simd<int32_t, tsl::generic<LANES>>>") == 1
    assert cpp.count("struct add_impl<tsl::simd<int32_t, tsl::oneapi_fpga<LANES>>>") == 1
    cpp_records = json.loads(by["cpp/public-api.json"])["declarations"]
    cpp_by_identity = {record["identity"]: record for record in cpp_records}
    assert cpp_by_identity[
        "tsl::reg_param#oneapi_fpga-registration"
    ]["classification_scope"] == "descendants"
    cpp_verify = next(
        backend
        for backend in result.rendered.verify.backends
        if backend.backend_id == "cpp"
    ).profiles[0]
    assert cpp_verify.preflight_headers == (
        "immintrin.h",
        "sycl/ext/intel/ac_types/ac_int.hpp",
    )

    rust = by["rust/src/tsl_cascadelake_oneapi.rs"]
    assert "pub struct OneapiFpga<const LANES: usize>;" in rust
    assert "impl<const LANES: usize> AddImpl for Simd<i32, Generic<LANES>>" in rust
    assert "impl<const LANES: usize> AddImpl for Simd<i32, OneapiFpga<LANES>>" in rust
    rust_records = json.loads(by["rust/public-api.json"])["declarations"]
    rust_tag = next(
        record
        for record in rust_records
        if record["identity"]
        == "crate::profile::OneapiFpga#cascadelake-oneapi"
    )
    assert rust_tag["generic_parameters"] == [
        {
            "name": "LANES",
            "kind": "const",
            "declaration": "const LANES: usize",
            "bounds": [],
            "type": "usize",
            "default": None,
        }
    ]
    rust_fallback = by["rust/src/tsl_target_fallback.rs"]
    assert "OneapiFpga" not in rust_fallback
    assert "impl<const LANES: usize> AddImpl for Simd<i32, Generic<LANES>>" in (
        rust_fallback
    )


def test_feature_flag_spelling(data_root: Path, machine_profiles_path: Path) -> None:
    # zen4 carries features that need real spelling: avx512_vnni -> avx512vnni, and
    # alternatives avx512_gfni -> gfni, avx512_vpclmulqdq -> vpclmulqdq.
    cmake = {
        a.logical_path: a.content
        for a in _gen(
            data_root, machine_profiles_path, primitives=["add"], profiles=["zen4"], backends=["cpp"]
        ).artifacts.artifacts
    }["cpp/CMakeLists.txt"]
    assert "-mgfni" in cmake and "-mvpclmulqdq" in cmake and "-mavx512vnni" in cmake
    # the naive (wrong) spellings must not appear
    assert "-mavx512_gfni" not in cmake
    assert "-mavx512_vnni" not in cmake
    assert 'add_library(tsl::zen4 ALIAS tsl_profile_zen4)' in cmake
    assert (
        "target_compile_definitions(tsl_profile_zen4 INTERFACE TSL_PROFILE_ZEN4"
        in cmake
    )
    assert 'set(TSL_PROFILE "auto" CACHE STRING' in cmake
    assert 'add_library(tsl::tsl ALIAS tsl_generated)' in cmake
    assert "target_link_libraries(tsl_generated INTERFACE tsl_profile_${TSL_SELECTED_PROFILE})" in cmake
    assert "check_cxx_source_runs" in cmake
    assert '__builtin_cpu_supports("avx2")' in cmake
    assert "TSL_AUTO_ONEAPI_FPGA" not in cmake
    assert "auto-oneapi-fpga" not in cmake


def test_cpp_auto_detection_uses_cpuid_for_unsupported_clang_builtins() -> None:
    capabilities = {
        name: TargetFeatureCapability(name=name, backend_spellings={"cpp": spelling})
        for name, spelling in (
            ("rdrand", "rdrnd"),
            ("avx512_vaes", "vaes"),
            ("avx512_fp16", "avx512fp16"),
        )
    }
    profile = MachineProfile(
        name="sapphire_rapids",
        family="x86",
        features=frozenset(
            {"avx2", "avx512f", "rdrand", "avx512_vaes", "avx512_fp16"}
        ),
        alternatives={},
        feature_capabilities=capabilities,
    )

    source = x86_profile_detection_source(profile)

    assert cpp_profile_flags(profile) == (
        "-mavx2",
        "-mavx512fp16",
        "-mvaes",
        "-mavx512f",
        "-mrdrnd",
    )
    assert '__builtin_cpu_supports("avx2")' in source
    assert '__builtin_cpu_supports("avx512f")' in source
    assert "#include <cpuid.h>" in source
    assert "__get_cpuid(1, &tsl_cpuid_1_eax" in source
    assert "__get_cpuid_count(7, 0, &tsl_cpuid_7_0_eax" in source
    assert "(tsl_cpuid_1_ecx & (1u << 30)) != 0" in source
    assert "(tsl_cpuid_7_0_ecx & (1u << 9)) != 0" in source
    assert "(tsl_cpuid_7_0_edx & (1u << 23)) != 0" in source
    assert '__builtin_cpu_supports("rdrnd")' not in source
    assert '__builtin_cpu_supports("vaes")' not in source
    assert '__builtin_cpu_supports("avx512fp16")' not in source

    source_without_rdrand = x86_profile_detection_source(
        MachineProfile("avx", "x86", frozenset({"avx"}), {})
    )
    assert '__builtin_cpu_supports("avx")' in source_without_rdrand
    assert "#include <cpuid.h>" not in source_without_rdrand
    assert "__get_cpuid" not in source_without_rdrand


def test_oneapi_fpga_profiles_are_opt_in_for_cmake_auto_detection(
    data_root: Path, machine_profiles_path: Path
) -> None:
    cmake = {
        a.logical_path: a.content
        for a in _gen(
            data_root,
            machine_profiles_path,
            primitives=["add"],
            profiles=["cascadelake", "cascadelake-oneapi"],
            backends=["cpp"],
        ).artifacts.artifacts
    }["cpp/CMakeLists.txt"]

    assert '"auto-oneapi-fpga"' in cmake
    assert "TSL_AUTO_ONEAPI_FPGA" not in cmake
    assert 'elseif(_TSL_REQUESTED_PROFILE STREQUAL "auto-oneapi-fpga")' in cmake
    assert "_tsl_detect_oneapi_fpga(_TSL_GATE_READY _TSL_GATE_REASON)" in cmake
    assert "_tsl_detect_profile_gate" not in cmake
    assert "sycl-ls" in cmake
    assert "clinfo" in cmake
    assert "aocl list-devices" in cmake
    assert "aocl diagnose" in cmake

    base_selection = 'set(TSL_SELECTED_PROFILE "cascadelake")'
    oneapi_selection = 'set(TSL_SELECTED_PROFILE "cascadelake_oneapi")'
    cpu_auto = 'if(_TSL_REQUESTED_PROFILE STREQUAL "auto")'
    fpga_auto = 'elseif(_TSL_REQUESTED_PROFILE STREQUAL "auto-oneapi-fpga")'

    assert base_selection in cmake
    assert oneapi_selection in cmake
    assert cmake.index(cpu_auto) < cmake.index(base_selection) < cmake.index(fpga_auto)
    assert cmake.index(fpga_auto) < cmake.index(oneapi_selection)
    assert cmake.index("    check_cxx_source_runs", cmake.index(fpga_auto)) < cmake.index(
        oneapi_selection
    )


def test_cpu_auto_detection_uses_declared_default_fallback(
    data_root: Path, tmp_path: Path
) -> None:
    profiles = tmp_path / "machine_profiles.json"
    profiles.write_text(
        '{"generic": ['
        '{"name": "scalar", "target_features": "NOSIMD-INVALID"}, '
        '{"name": "portable", "target_features": "NOSIMD-INVALID", '
        '"default_build_fallback": true}]}\n',
        encoding="utf-8",
    )

    cmake = {
        artifact.logical_path: artifact.content
        for artifact in _gen(
            data_root,
            profiles,
            primitives=["add"],
            profiles=["scalar", "portable"],
            backends=["cpp"],
        ).artifacts.artifacts
    }["cpp/CMakeLists.txt"]

    assert 'set(TSL_SELECTED_PROFILE "portable")' in cmake


def test_cpu_auto_detection_has_no_gated_profile_fallback(
    data_root: Path, machine_profiles_path: Path
) -> None:
    cmake = {
        a.logical_path: a.content
        for a in _gen(
            data_root,
            machine_profiles_path,
            primitives=["add"],
            profiles=["cascadelake-oneapi"],
            backends=["cpp"],
        ).artifacts.artifacts
    }["cpp/CMakeLists.txt"]

    assert 'set(TSL_SELECTED_PROFILE "")' in cmake
    assert "TSL_PROFILE=auto has no ungated generated profiles" in cmake
    assert "auto-oneapi-fpga" in cmake


def test_cpp_profile_flags_are_profile_family_owned() -> None:
    profile = MachineProfile(
        name="sve",
        family="aarch64",
        features=frozenset({"sve"}),
        alternatives={},
        backend_flags={"cpp": ("-march=armv8-a+sve",)},
    )
    capability = ProfileFamilyCapability(
        "aarch64",
        backends={
            "cpp": BackendProfileFamily(
                feature_flags=False,
                target="aarch64-linux-gnu",
            )
        },
    )

    assert cpp_profile_flags(profile, capability) == ("-march=armv8-a+sve",)
    assert cpp_profile_target(profile, capability) == "aarch64-linux-gnu"


@pytest.mark.parametrize(
    ("features", "expected"),
    [
        ({"sse"}, "/arch:SSE2"),
        ({"sse", "sse2", "sse4_2"}, "/arch:SSE4.2"),
        ({"sse", "sse2", "avx"}, "/arch:AVX"),
        ({"sse", "sse2", "avx", "avx2"}, "/arch:AVX2"),
        ({"sse", "sse2", "avx", "avx2", "avx512f"}, "/arch:AVX512"),
    ],
)
def test_cpp_x86_profiles_map_to_msvc_architecture_option(
    features: set[str],
    expected: str,
) -> None:
    profile = MachineProfile(
        name="x86-test",
        family="x86",
        features=frozenset(features),
        alternatives={},
    )
    capability = ProfileFamilyCapability(
        "x86",
        backends={"cpp": BackendProfileFamily(feature_flags=True)},
    )

    options = cpp_profile_compile_options(profile, capability)

    assert options[-1].flag == expected
    assert options[-1].compiler_ids == ("MSVC",)


def test_rust_profile_toolchain_is_profile_family_owned() -> None:
    profile = MachineProfile(
        name="neon",
        family="aarch64",
        features=frozenset({"neon"}),
        alternatives={},
    )
    capability = ProfileFamilyCapability(
        "aarch64",
        backends={
            "rust": BackendProfileFamily(
                feature_flags=True,
                target="aarch64-unknown-linux-musl",
                linker="rust-lld",
            )
        },
    )

    assert rust_target_features(profile, capability) == ("+neon",)
    assert rust_target(profile, capability) == "aarch64-unknown-linux-musl"
    assert rust_linker(profile, capability) == "rust-lld"
    assert rust_target_features(
        profile,
        ProfileFamilyCapability(
            "generic",
            backends={"rust": BackendProfileFamily(feature_flags=False)},
        ),
    ) == ()

    fixed_sve = MachineProfile(
        name="sve512",
        family="aarch64",
        features=frozenset({"sve"}),
        alternatives={},
        compile_modes=frozenset({"sve_vector_bits_512"}),
    )
    assert rust_target_features(fixed_sve, capability) == ("+sve",)


def test_omitted_profiles_use_all_loaded_profiles(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    profile_result = load_machine_profiles_checked(machine_profiles_path)
    assert profile_result.diagnostics == ()
    expected = sorted(slug(name) for name in profile_result.profiles)

    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        backends=["cpp"],
    )

    assert result.rendered is not None
    actual = sorted(result.rendered.verify.backends[0].profiles, key=lambda p: p.profile_name)
    assert [profile.file_stem for profile in actual] == expected
    neon_profile = next(profile for profile in actual if profile.profile_name == "neon")
    assert neon_profile.target == "aarch64-linux-gnu"
    assert neon_profile.flags == ()
    assert neon_profile.runner is not None
    assert neon_profile.runner.kind == "qemu-aarch64"
    assert neon_profile.runner.profile == "cortex-a76"
    assert "cpp/include/tsl_neon.hpp" in {
        artifact.logical_path for artifact in result.artifacts.artifacts
    }


def test_neon_profile_registers_native_simd_types(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=["neon"],
        backends=["cpp", "rust"],
    )
    by_path = {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts}

    cpp = by_path["cpp/include/tsl_neon.hpp"]
    assert "namespace tsl::profiles::neon" in cpp
    assert 'inline constexpr char const* name = "neon";' in cpp
    assert 'inline constexpr char const* family = "aarch64";' in cpp
    assert "active_profile = profiles::neon::name" in cpp
    assert "#include <arm_neon.h>" in cpp
    assert "struct neon {};" in cpp
    assert "struct simd<int32_t, neon>" in cpp
    assert "using extension_type = neon;" in cpp
    assert "using with_base_type = simd<ToBase, neon>;" in cpp
    assert "using with_extension = simd<int32_t, ToExtension>;" in cpp
    assert "using register_type = int32x4_t;" in cpp
    assert "return vaddq_s32(left, right);" in cpp

    rust = by_path["rust/src/tsl_neon.rs"]
    rust_lib = by_path["rust/src/lib.rs"]
    assert "#![cfg(any(" in rust
    assert 'all(target_arch = "aarch64", target_feature = "neon")' in rust
    assert (
        'all(feature = "runtime-dispatch", target_arch = "aarch64")'
        in rust
    )
    assert (
        '#[cfg(all(not(doc), all(target_arch = "aarch64", '
        'target_feature = "neon")))]' in rust_lib
    )
    assert 'target_arch = "x86_64"' not in rust_lib
    assert 'pub const ACTIVE_PROFILE: &str = "neon";' in rust
    assert 'pub const ACTIVE_PROFILE_FAMILY: &str = "aarch64";' in rust
    assert "use core::arch::aarch64::*;" in rust
    assert "pub struct Neon;" in rust
    assert "impl SimdVector for Simd<i32, Neon>" in rust
    assert "impl StaticSimdVector for Simd<i32, Neon>" in rust
    assert "type Extension = Neon;" in rust
    assert "type WithBaseType<ToBase> = Simd<ToBase, Neon>;" in rust
    assert "type WithExtension<ToExtension> = Simd<i32, ToExtension>;" in rust
    assert "fn lane_count() -> usize { 4 }" in rust
    assert "type RegisterType = core::arch::aarch64::int32x4_t;" in rust
    assert "return core::arch::aarch64::vaddq_s32(left, right);" in rust


@pytest.mark.parametrize(("width", "lanes"), [(128, 4), (256, 8), (512, 16)])
def test_fixed_sve_profile_registers_guarded_static_cpp_simd_types(
    width: int,
    lanes: int,
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    profile = f"sve{width}"
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        profiles=[profile],
        backends=["cpp"],
    )
    assert result.rendered is not None
    by_path = {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts}

    cpp = by_path[f"cpp/include/tsl_{profile}.hpp"]
    cmake = by_path["cpp/CMakeLists.txt"]
    dispatch = by_path["cpp/include/tsl.hpp"]
    assert "#include <vector>" in cpp
    assert cpp.startswith(
        f"#if (defined(__ARM_FEATURE_SVE_BITS) && "
        f"(__ARM_FEATURE_SVE_BITS == {width}))\n"
    )
    assert (
        f'#  error "TSL {profile} profile requires -msve-vector-bits={width}"'
        in cpp
    )
    assert f"struct {profile} {{}};" in cpp
    assert "struct sve {};" not in cpp
    assert f"struct simd<int32_t, {profile}>" in cpp
    assert (
        "using register_type = "
        f"svint32_t __attribute__((arm_sve_vector_bits({width})));"
    ) in cpp
    assert (
        "using mask_type = "
        f"svbool_t __attribute__((arm_sve_vector_bits({width})));"
    ) in cpp
    assert "static constexpr bool has_static_lane_count_v = true;" in cpp
    assert f"static constexpr std::size_t lane_count_v = {lanes};" in cpp
    assert "return svadd_s32_x(::tsl::mask_true<Vec>(), left, right);" in cpp
    assert f"#if defined(TSL_PROFILE_SVE{width})" in dispatch
    assert (
        f"target_compile_options(tsl_profile_sve{width} INTERFACE "
        "$<$<CXX_COMPILER_ID:GNU,Clang,AppleClang,IntelLLVM>:-march=armv8.2-a+sve> "
        f"$<$<CXX_COMPILER_ID:GNU,Clang,AppleClang,IntelLLVM>:-msve-vector-bits={width}>)"
    ) in cmake
    assert f"__ARM_FEATURE_SVE_BITS == {width}" in cmake


def test_sve_profile_registers_scalable_cpp_simd_types(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    by_path = sve_value_artifacts

    cpp = by_path["cpp/include/tsl_sve.hpp"]
    cmake = by_path["cpp/CMakeLists.txt"]
    values = by_path["cpp/tests/values_sve.cpp"]
    test_core = by_path["cpp/include/tsl_test_core.hpp"]
    test_sve = by_path["cpp/include/tsl_test_sve.hpp"]
    assert "#include <arm_sve.h>" in cpp
    assert "struct sve {};" in cpp
    assert "struct simd<int32_t, sve>" in cpp
    assert "using register_type = svint32_t;" in cpp
    assert "using mask_type = svbool_t;" in cpp
    assert "using imask_type = svbool_t;" in cpp
    sve_i32_start = cpp.index("struct simd<int32_t, sve>")
    sve_i32_end = cpp.index("};", sve_i32_start)
    sve_i32_registration = cpp[sve_i32_start:sve_i32_end]
    assert "static constexpr bool has_static_lane_count_v = false;" in sve_i32_registration
    assert "static constexpr std::size_t lane_count_v =" not in sve_i32_registration
    assert "static constexpr std::size_t vector_element_count =" not in sve_i32_registration
    assert "static std::size_t lane_count() noexcept" in sve_i32_registration
    assert "return svcntb() / sizeof(int32_t);" in sve_i32_registration
    assert "struct simd_for<native, int32_t>" in cpp
    assert "using type = ::tsl::simd<int32_t, ::tsl::sve>;" in cpp
    inferred_i32_blocks = [
        block for block in cpp.split("template <>") if "struct simd_for<fixed<" in block
    ]
    assert inferred_i32_blocks
    assert all("::tsl::sve" not in block for block in inferred_i32_blocks)
    assert "static constexpr std::size_t vector_alignment = 4;" in cpp
    assert "static constexpr std::size_t simd_register_alignment_v = vector_alignment;" in cpp
    assert "return svadd_s32_x(::tsl::mask_true<Vec>(), left, right);" in cpp
    assert 'add_library(tsl::sve ALIAS tsl_profile_sve)' in cmake
    assert (
        "target_compile_definitions(tsl_profile_sve INTERFACE TSL_PROFILE_SVE"
        in cmake
    )
    assert (
        "target_compile_options(tsl_profile_sve INTERFACE "
        "$<$<CXX_COMPILER_ID:GNU,Clang,AppleClang,IntelLLVM>:-march=armv8.2-a+sve> "
        "$<$<CXX_COMPILER_ID:GNU,Clang,AppleClang,IntelLLVM>:"
        "-msve-vector-bits=scalable>)"
    ) in cmake
    assert any(
        case.kind == "scalable_golden"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert any(
        case.kind == "scalable_masked"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "using Vec = tsl::simd<int32_t, tsl::sve>;" in values
    assert '#include "tsl_test_sve.hpp"' in values
    assert "svcntb() / sizeof(int32_t)" in values
    assert "::tsl::test::mask_from_bits<tsl::simd<int32_t, tsl::sve>>" in values
    assert "tsl::load<Vec, false>" in values
    assert "tsl::store<Vec, false>" in values
    assert "sve_mask_from_bits" not in values
    assert "check_sve_mask_bits" not in values
    assert "sve_mask_from_bits" not in test_core
    assert "check_sve_mask_bits" not in test_core
    assert "arm_sve.h" not in test_core
    assert "mask_bits_adapter<::tsl::simd<Base, ::tsl::sve>>" in test_sve
    assert "#include <arm_sve.h>" in test_sve


def test_sve_profile_plans_scalable_mask_result_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_mask_result"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_equal_equal_si32_basic" in values
    assert "::tsl::test::check_mask_bits<tsl::simd<int32_t, tsl::sve>>" in values
    assert "typename Vec::mask_type result = tsl::equal<Vec>(v0, v1);" in values


def test_sve_profile_plans_scalable_masked_mask_result_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_masked_mask_result"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_equal_maskz" in values
    assert "::tsl::test::mask_from_bits<tsl::simd<int32_t, tsl::sve>>" in values
    assert "::tsl::test::check_mask_bits<tsl::simd<int32_t, tsl::sve>>" in values
    assert "typename Vec::mask_type result = tsl::equal_maskz<Vec>(m0, v0, v1);" in values


def test_sve_profile_plans_scalable_mask_logic_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_mask_logic"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_mask_binary_and" in values
    assert "::tsl::test::mask_from_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "::tsl::test::check_mask_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "typename Vec::mask_type result = tsl::mask_binary_and<Vec>(m0, m1);" in values


def test_sve_profile_plans_scalable_mask_constant_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_mask_constant"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_mask_true" in values
    assert "test_scalable_sve_mask_false" in values
    assert "::tsl::test::check_mask_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "typename Vec::mask_type result = tsl::mask_true<Vec>();" in values
    assert "typename Vec::mask_type result = tsl::mask_false<Vec>();" in values


def test_sve_profile_plans_scalable_mask_conversion_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_mask_conversion"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_to_integral" in values
    assert "test_scalable_sve_to_mask" in values
    assert "::tsl::test::mask_from_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "::tsl::test::check_mask_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "typename Vec::mask_type input = " in values
    assert "typename Vec::imask_type input = " in values
    assert "typename Vec::imask_type result = tsl::to_integral<Vec>(input);" in values
    assert "typename Vec::mask_type result = tsl::to_mask<Vec>(input);" in values


def test_sve_profile_plans_scalable_mask_to_vector_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_masked"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_to_vector" in values
    assert "::tsl::test::mask_from_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "typename Vec::register_type result = tsl::to_vector<Vec>(mask);" in values
    assert "tsl::store<Vec, false>(actual.data(), result);" in values


def test_sve_profile_plans_scalable_mask_store_values(
    sve_value_project,
    sve_value_artifacts: dict[str, str],
) -> None:
    result = sve_value_project
    assert result.rendered is not None
    values = sve_value_artifacts["cpp/tests/values_sve.cpp"]

    assert any(
        case.kind == "scalable_mask_store"
        and case.scalable is not None
        and case.scalable.source_extension == "sve"
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "test_scalable_sve_store_mask_repr" in values
    assert "::tsl::test::mask_from_bits<tsl::simd<uint32_t, tsl::sve>>" in values
    assert "std::vector<uint32_t> actual(1 + lanes);" in values
    assert "tsl::store_mask_repr<Vec, false, false>(" in values
    assert "reinterpret_cast<typename Vec::base_type *>(actual.data() + 1), mask);" in values

def _rvv_project(
    data_root: Path,
    machine_profiles_path: Path,
    *,
    primitives: list[str],
    type_tags: list[str],
    backends: list[str] | None = None,
):
    return _gen(
        data_root,
        machine_profiles_path,
        primitives=primitives,
        profiles=["rvv"],
        type_tags=type_tags,
        backends=["cpp"] if backends is None else backends,
    )


def test_catalog_target_families_own_backend_runtime_capabilities(catalog) -> None:
    x86 = catalog.target_families.profile_family("x86")
    wasm = catalog.target_families.profile_family("wasm32")

    assert x86 is not None
    assert wasm is not None
    assert x86.backend("rust").detection == "x86_builtin"
    assert x86.backend("rust").runtime_failure_observable
    assert not wasm.backend("cpp").runtime_failure_observable
    assert not wasm.backend("rust").runtime_failure_observable


def test_rvv_catalog_is_scalable_lmul1_cpp_only(catalog, machine_profiles) -> None:
    extension = catalog.extensions["rvv"]
    profile = machine_profiles["rvv"]
    family = catalog.target_families.profile_family("riscv")

    assert extension.family == "rvv"
    assert extension.vector_bits_kind == "scalable"
    assert extension.runtime_lane_count["cpp"] == (
        "__riscv_vlenb() / sizeof({base_type})"
    )
    register_types = {
        "si8": ("vint8m1_t", "i8m1"),
        "ui8": ("vuint8m1_t", "u8m1"),
        "si16": ("vint16m1_t", "i16m1"),
        "ui16": ("vuint16m1_t", "u16m1"),
        "si32": ("vint32m1_t", "i32m1"),
        "ui32": ("vuint32m1_t", "u32m1"),
        "si64": ("vint64m1_t", "i64m1"),
        "ui64": ("vuint64m1_t", "u64m1"),
        "f32": ("vfloat32m1_t", "f32m1"),
        "f64": ("vfloat64m1_t", "f64m1"),
    }
    for type_tag, (register, suffix) in register_types.items():
        assert extension.direct_vector_register_type("cpp", type_tag) == register
        assert extension.compose_suffix_by_type[type_tag] == suffix
    assert extension.mask_policy.kind == "native_predicate_by_type"
    assert extension.mask_policy.spelling_for_type("cpp", "si32") == "vbool32_t"
    assert extension.mask_policy.spelling_for_type("cpp", "f64") == "vbool64_t"
    assert extension.supports_backend("cpp")
    assert not extension.supports_backend("rust")
    assert profile.supported_backends == frozenset({"cpp"})
    assert profile.supports_backend("cpp")
    assert not profile.supports_backend("rust")
    assert family is not None
    cpp = family.backend("cpp")
    assert cpp.compiler_role == "riscv-cpp"
    assert cpp.cmake_system_name == "Linux"
    assert cpp.cmake_system_processor == "riscv64"
    assert not cpp.pass_target_to_compiler

def test_fixed_rvv_profiles_follow_the_register_group(catalog, machine_profiles) -> None:
    lmul1 = catalog.extensions["rvv256m1"]
    lmul2 = catalog.extensions["rvv512m2"]

    for extension, lmul in ((lmul1, 1), (lmul2, 2)):
        assert extension.inherits == "rvv"
        assert extension.vector_bits_kind == "fixed"
        assert extension.vector_bits == 256 * lmul
        assert f"rvv_vlen256_lmul{lmul}" in machine_profiles[extension.name].compile_modes
    assert lmul1.direct_vector_register_type("cpp", "si32") == (
        "vint32m1_t __attribute__((riscv_rvv_vector_bits(256)))"
    )
    assert lmul1.compose_suffix_by_type["si32"] == "i32m1"
    assert lmul1.intrinsic_composition.mask_suffix_by_type["si32"] == "b32"

    composition = lmul2.intrinsic_composition
    assert lmul2.direct_vector_register_type("cpp", "si32") == (
        "vint32m2_t __attribute__((riscv_rvv_vector_bits(512)))"
    )
    assert lmul2.compose_suffix_by_type["si32"] == "i32m2"
    assert composition.mask_suffix_by_type["si8"] == "b4"
    assert composition.mask_suffix_by_type["si32"] == "b16"
    assert composition.single_register_suffix_by_type["si32"] == "i32m1"
    assert lmul2.mask_policy.spelling_for_type("cpp", "si32") == "vbool16_t"

    lmul4 = catalog.extensions["rvv1024m4"]
    assert lmul4.compose_suffix_by_type["si32"] == "i32m4"
    assert lmul4.intrinsic_composition.mask_suffix_by_type["si32"] == "b8"
    assert lmul4.intrinsic_composition.single_register_suffix_by_type["si32"] == "i32m1"
    assert machine_profiles["rvv1024m4"].compile_modes == frozenset({"rvv_vlen256_lmul4"})

    vlen1024 = catalog.extensions["rvv1024m1"]
    assert vlen1024.direct_vector_register_type("cpp", "si32") == (
        "vint32m1_t __attribute__((riscv_rvv_vector_bits(1024)))"
    )
    assert vlen1024.compose_suffix_by_type["si32"] == "i32m1"

    for name, vlen in (("rvv128mf2", 256), ("rvv512mf2", 1024)):
        half = catalog.extensions[name]
        assert half.vector_bits == vlen // 2
        assert half.direct_vector_register_type("cpp", "si32") == (
            f"vint32mf2_t __attribute__((riscv_rvv_vector_bits({vlen // 2})))"
        )
        assert half.compose_suffix_by_type["si32"] == "i32mf2"
        assert half.intrinsic_composition.mask_suffix_by_type["si32"] == "b64"
        assert half.intrinsic_composition.single_register_suffix_by_type["si32"] == "i32m1"
        assert machine_profiles[name].compile_modes == frozenset({f"rvv_vlen{vlen}_lmulf2"})
        # LMUL 1/2 has no SEW 64, so the profile drops its parent's 64-bit types.
        assert [
            tag for tag in ("si32", "si64", "ui64", "f64")
            if catalog.extension_offers_type(half, tag)
        ] == ["si32"]


@pytest.mark.parametrize(
    ("full", "half"), [("rvv256m1", "rvv128mf2"), ("rvv1024m1", "rvv512mf2")]
)
def test_single_register_rvv_profiles_offer_half_a_register(
    catalog, machine_profiles, full: str, half: str
) -> None:
    emitted = Selector().emitted_extensions(catalog, machine_profiles[full], backend_id="cpp")
    assert [name for name in emitted if catalog.extensions[name].family == "rvv"] == sorted(
        [full, half]
    )
    # `native` takes the highest order and must stay at full width.
    assert (
        catalog.extensions[half].metadata.native_sort_order
        < catalog.extensions[full].metadata.native_sort_order
    )
    # The half-register profile keeps its single width.
    alone = Selector().emitted_extensions(catalog, machine_profiles[half], backend_id="cpp")
    assert full not in alone



def test_rvv_core_operations_lower_exact_intrinsics_and_emits_no_rust_profile(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    integer_types = {
        "i8m1": 8,
        "u8m1": 8,
        "i16m1": 16,
        "u16m1": 16,
        "i32m1": 32,
        "u32m1": 32,
        "i64m1": 64,
        "u64m1": 64,
    }
    integer_type_tags = [
        "si8",
        "ui8",
        "si16",
        "ui16",
        "si32",
        "ui32",
        "si64",
        "ui64",
    ]
    all_type_tags = [*integer_type_tags, "f32", "f64"]
    # Bound peak memory by releasing each generated slice before starting the next.
    slices = (
        (
            ["set1", "set_zero", "load", "store", "add", "sub", "mul"],
            all_type_tags,
        ),
        (
            ["binary_and", "binary_or", "binary_xor", "inv", "binary_andnot"],
            integer_type_tags,
        ),
        (["max", "min", "neg", "abs"], all_type_tags),
        (["div", "mod"], all_type_tags),
        (["mul_imm", "mod_imm"], ["si32", "f32", "f64"]),
    )
    header_parts: list[str] = []
    value_parts: list[str] = []
    scalable_kinds: set[str] = set()
    for primitives, type_tags in slices:
        project = _rvv_project(
            data_root,
            machine_profiles_path,
            primitives=primitives,
            type_tags=type_tags,
        )
        assert not has_errors(project.diagnostics), project.diagnostics
        assert project.rendered is not None
        artifacts = {
            artifact.logical_path: artifact.content
            for artifact in project.artifacts.artifacts
        }
        header_parts.append(artifacts["cpp/include/tsl_rvv.hpp"])
        value_parts.append(artifacts["cpp/tests/values_rvv.cpp"])
        scalable_kinds.update(
            case.kind
            for profile in project.rendered.value_tests.profiles_for("cpp")
            for case in profile.cases
            if case.scalable is not None
            and case.scalable.source_extension == "rvv"
        )
        del artifacts, project

    header = "\n".join(header_parts)
    for suffix, width in integer_types.items():
        for stem in (
            "vmv_v_x",
            f"vle{width}_v",
            f"vse{width}_v",
            "vadd_vv",
            "vand_vv",
            "vor_vv",
            "vnot_v",
            "vxor_vv",
            "vmul_vv",
            "vsub_vv",
        ):
            assert f"__riscv_{stem}_{suffix}" in header
        if suffix.startswith("i"):
            assert f"__riscv_vneg_v_{suffix}" in header
        else:
            assert f"__riscv_vneg_v_{suffix}" not in header
        division_stem = "vdivu_vv" if suffix.startswith("u") else "vdiv_vv"
        assert f"__riscv_{division_stem}_{suffix}" in header
        remainder_stem = "vremu_vv" if suffix.startswith("u") else "vrem_vv"
        assert f"__riscv_{remainder_stem}_{suffix}" in header
        extrema_stems = (
            ("vmaxu_vv", "vminu_vv")
            if suffix.startswith("u")
            else ("vmax_vv", "vmin_vv")
        )
        for stem in extrema_stems:
            assert f"__riscv_{stem}_{suffix}" in header
        assert f"__riscv_vle{width}_v_{suffix}_mu" in header
        assert f"__riscv_vse{width}_v_{suffix}_m" in header
    for suffix, width in (("f32m1", 32), ("f64m1", 64)):
        for stem in (
            "vfmv_v_f",
            f"vle{width}_v",
            f"vse{width}_v",
            "vfadd_vv",
            "vfmul_vv",
            "vfsub_vv",
            "vfneg_v",
            "vfabs_v",
            "vfdiv_vv",
        ):
            assert f"__riscv_{stem}_{suffix}" in header
        assert header.count(f"__riscv_vfdiv_vv_{suffix}") == 3
        assert header.count(f"__riscv_vfdiv_vv_{suffix}_mu") == 2
        assert f"__riscv_vle{width}_v_{suffix}_mu" in header
        assert f"__riscv_vse{width}_v_{suffix}_m" in header
        assert f"__riscv_vfmax_vv_{suffix}" not in header
        assert f"__riscv_vfmin_vv_{suffix}" not in header
    assert "return ::tsl::set1<Vec>(static_cast<int32_t>(0));" in header
    assert "::tsl::add<Vec>(left, right),\n" in header
    assert "::tsl::binary_and<Vec>(left, right),\n" in header
    assert "::tsl::binary_or<Vec>(left, right),\n" in header
    assert "::tsl::binary_xor<Vec>(left, right),\n" in header
    assert "::tsl::inv<Vec>(left),\n" in header
    assert "::tsl::binary_andnot<Vec>(left, right),\n" in header
    assert "::tsl::less_than<Vec>(vec_a, vec_b),\n" in header
    assert "::tsl::sub<Vec>(left, right),\n" in header
    assert "::tsl::mul<Vec>(factor1, factor2),\n" in header
    assert "::tsl::less_than<Vec>(data, zero)" in header
    assert "::tsl::neg<Vec>(data),\n" in header
    assert "::tsl::set_zero<Vec>()" in header
    assert "#include <vector>" in header
    assert "std::vector<float> dividends_storage" in header
    assert "std::vector<double> divisors_storage" in header
    assert "::tsl::mod<tsl::simd<float, tsl::scalar>>" in header
    assert "::tsl::mod<tsl::simd<double, tsl::scalar>>" in header
    assert header.count("return ::tsl::select<Vec>(") >= 40

    values = "\n".join(value_parts)
    assert "scalable_masked_pointer_load" in scalable_kinds
    assert "scalable_masked_pointer_store" in scalable_kinds
    assert "test_scalable_rvv_load_maskz_load_ui32_mask_zero_alternating" in values
    assert "test_scalable_rvv_load_mask_load_ui32_mask_merge_alternating" in values
    assert "test_scalable_rvv_store_mask_store_ui8_store_basic" in values
    assert "test_scalable_rvv_mul_ui64_rvv_basic_rvv" in values
    assert "test_scalable_rvv_mul_si64_rvv_edge_rvv" in values
    assert "test_scalable_rvv_mul_mask_mul_si32_rvv_mask_basic_rvv" in values
    assert "test_scalable_rvv_mul_maskz_mul_si32_rvv_maskz_basic_rvv" in values
    for operation in ("binary_and", "binary_or", "binary_xor"):
        assert f"test_scalable_rvv_{operation}_ui64_rvv_edge_rvv" in values
        assert (
            f"test_scalable_rvv_{operation}_mask_{operation}_ui64_rvv_"
            f"{operation}_mask_edge_rvv"
        ) in values
        assert (
            f"test_scalable_rvv_{operation}_maskz_{operation}_ui64_rvv_"
            f"{operation}_maskz_edge_rvv"
        ) in values
    assert "test_scalable_rvv_inv_ui64_edge" in values
    assert "test_scalable_rvv_inv_mask_inv_ui64_rvv_mask_edge_rvv" in values
    assert "test_scalable_rvv_inv_maskz_inv_ui64_rvv_maskz_edge_rvv" in values
    assert "test_scalable_rvv_binary_andnot_ui64_rvv_edge_rvv" in values
    assert (
        "test_scalable_rvv_binary_andnot_mask_binary_andnot_ui64_rvv_"
        "binary_andnot_mask_edge_rvv"
    ) in values
    assert (
        "test_scalable_rvv_binary_andnot_maskz_binary_andnot_ui64_rvv_"
        "binary_andnot_maskz_edge_rvv"
    ) in values
    for operation in ("max", "min"):
        assert f"test_scalable_rvv_{operation}_si64_rvv_edge_rvv" in values
        assert f"test_scalable_rvv_{operation}_ui64_rvv_edge_rvv" in values
        assert (
            f"test_scalable_rvv_{operation}_f32_nan_ordered"
        ) in values
    assert "test_scalable_rvv_neg_si64_signed_min_wrapping" in values
    assert "test_scalable_rvv_neg_f32_float_sign_bits" in values
    assert "test_scalable_rvv_abs_ui64_basic" in values
    assert "test_scalable_rvv_abs_si64_signed_min" in values
    assert "test_scalable_rvv_abs_f32_float_sign" in values
    assert "test_scalable_rvv_div_f32_basic" in values
    assert "test_scalable_rvv_div_si32_basic" in values
    assert "test_scalable_rvv_div_si32_edge_overflow_signs" in values
    assert "test_scalable_rvv_div_si32_basic__checked_active_zero" in values
    assert (
        "test_scalable_rvv_div_mask_div_si32_mask_inactive_zero"
        "__checked_active_zero"
    ) in values
    assert (
        "test_scalable_rvv_div_maskz_div_si32_maskz_inactive_zero"
        "__checked_active_zero"
    ) in values
    assert "test_scalable_rvv_div_maskz_div_si32_maskz_inactive_zero" in values
    assert "test_scalable_rvv_div_mask_div_si32_mask_inactive_zero" in values
    assert "test_scalable_rvv_mod_si32_basic" in values
    assert "test_scalable_rvv_mod_si32_edge_overflow" in values
    assert "test_scalable_rvv_mod_si32_basic__checked_active_zero" in values
    assert (
        "test_scalable_rvv_mod_mask_mod_si32_mask_inactive_zero"
        "__checked_active_zero"
    ) in values
    assert (
        "test_scalable_rvv_mod_maskz_mod_si32_maskz_inactive_zero"
        "__checked_active_zero"
    ) in values
    assert "test_scalable_rvv_mod_maskz_mod_si32_maskz_inactive_zero" in values
    assert "test_scalable_rvv_mod_mask_mod_si32_mask_inactive_zero" in values
    assert "test_scalable_rvv_mod_f32_basic_float" in values
    assert "mod_f32_rvv_maskz_float_rvv" in values
    assert "mod_f64_rvv_mask_float_rvv" in values
    assert "test_scalable_rvv_mul_imm_si32_rvv_basic_rvv" in values
    assert (
        "test_scalable_rvv_mul_imm_maskz_mul_imm_si32_rvv_maskz_basic_rvv"
        in values
    )
    assert (
        "test_scalable_rvv_mul_imm_mask_mul_imm_si32_rvv_mask_basic_rvv"
        in values
    )
    assert "test_scalable_rvv_mod_imm_si32_rvv_basic_rvv" in values
    assert (
        "test_scalable_rvv_mod_imm_maskz_mod_imm_si32_rvv_maskz_basic_rvv"
        in values
    )
    assert (
        "test_scalable_rvv_mod_imm_mask_mod_imm_si32_rvv_mask_basic_rvv"
        in values
    )
    assert "test_scalable_rvv_mod_imm_f64_rvv_basic_float_rvv" in values
    assert "mod_imm_f32_rvv_maskz_float_rvv" in values
    assert "mod_imm_f64_rvv_mask_float_rvv" in values
    assert (
        "test_scalable_rvv_div_maskz_div_f32_rvv_"
        "maskz_inactive_zero_rvv"
    ) in values
    assert (
        "test_scalable_rvv_div_mask_div_f32_rvv_"
        "mask_inactive_zero_rvv"
    ) in values
    assert "tsl::load_maskz<Vec, true>(mask, memory.data() + 0);" in values
    assert "tsl::load_mask<Vec, true>(mask, memory.data() + 0, v1);" in values
    assert "tsl::store_mask<Vec, true>(mask, actual.data() + 0, v0);" in values
    assert "static constexpr bool has_static_lane_count_v = false;" in header
    assert "__riscv_vlenb() / sizeof(int32_t)" in header
    assert "__riscv_vlenb() / sizeof(uint32_t)" in header
    backend_project = _rvv_project(
        data_root,
        machine_profiles_path,
        primitives=["add"],
        type_tags=["ui32"],
        backends=["cpp", "rust"],
    )
    assert not has_errors(backend_project.diagnostics), backend_project.diagnostics
    assert backend_project.rendered is not None
    backend_paths = {
        artifact.logical_path for artifact in backend_project.artifacts.artifacts
    }
    assert "rust/src/tsl_rvv.rs" not in backend_paths
    assert backend_project.emitted_profiles[0].supports_backend("cpp")
    assert not backend_project.emitted_profiles[0].supports_backend("rust")

    cpp_verify = next(
        backend for backend in backend_project.rendered.verify.backends
        if backend.backend_id == "cpp"
    ).profiles[0]
    assert cpp_verify.compiler_role == "riscv-cpp"
    assert cpp_verify.cmake_system_name == "Linux"
    assert cpp_verify.cmake_system_processor == "riscv64"
    assert not cpp_verify.pass_target_to_compiler
    assert cpp_verify.preflight_headers == ("riscv_vector.h", "vector")


@pytest.fixture(scope="module")
def rvv_reinterpret_project(data_root: Path, machine_profiles_path: Path):
    return _gen(
        data_root,
        machine_profiles_path,
        primitives=["reinterpret", "cast"],
        profiles=["rvv"],
        type_tags=["si32", "ui32", "si64", "ui64", "f32", "f64"],
        backends=["cpp"],
    )


def test_rvv_reinterpret_uses_runtime_lane_conversion_values(
    rvv_reinterpret_project,
) -> None:
    assert not has_errors(
        rvv_reinterpret_project.diagnostics
    ), rvv_reinterpret_project.diagnostics
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_reinterpret_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]
    assert "__riscv_vreinterpret_v_i32m1_u32m1" in header
    assert "__riscv_vreinterpret_v_i32m1_f32m1" in header
    assert any(
        case.kind == "scalable_repr_cast"
        and case.scalable is not None
        and case.scalable.source_extension == "rvv"
        for profile in rvv_reinterpret_project.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
    )
    assert "using ToVec = tsl::simd<uint32_t, tsl::rvv>;" in values
    assert "tsl::reinterpret<Vec, ToVec>(v0)" in values
    assert "tsl::store<ToVec, false>(actual.data(), result);" in values
    assert "check_lanes_bitwise<uint32_t>" in values


def test_rvv_reinterpret_narrow_type_filter_emits_target_store(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = _gen(
        data_root,
        machine_profiles_path,
        primitives=["reinterpret"],
        profiles=["rvv"],
        type_tags=["si32", "ui32"],
        backends=["cpp"],
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in result.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]
    assert "using ToVec = tsl::simd<float, tsl::rvv>;" in values
    assert "tsl::store<ToVec, false>(actual.data(), result);" in values
    assert "struct store_impl<tsl::simd<float, tsl::rvv>, false>" in header


def test_rvv_same_width_numeric_casts_use_value_comparisons(
    rvv_reinterpret_project,
) -> None:
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_reinterpret_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]
    for intrinsic in (
        "__riscv_vfcvt_rtz_x_f_v_i32m1",
        "__riscv_vfcvt_rtz_xu_f_v_u32m1",
        "__riscv_vfcvt_rtz_x_f_v_i64m1",
        "__riscv_vfcvt_rtz_xu_f_v_u64m1",
        "__riscv_vfcvt_f_x_v_f32m1",
        "__riscv_vfcvt_f_xu_v_f32m1",
        "__riscv_vfcvt_f_x_v_f64m1",
        "__riscv_vfcvt_f_xu_v_f64m1",
    ):
        assert intrinsic in header
    assert "test_scalable_rvv_cast_cast_f32_rvv_to_ui32_basic_rvv" in values
    assert "test_scalable_rvv_cast_cast_f64_rvv_to_si64_truncate_rvv" in values
    assert 'check_lanes<uint32_t>("cast_f32_rvv_to_ui32_basic_rvv"' in values
    assert "check_lanes_bitwise<uint32_t>" in values


@pytest.fixture(scope="module")
def rvv_immediate_shift_project(data_root: Path, machine_profiles_path: Path):
    return _gen(
        data_root,
        machine_profiles_path,
        primitives=[
            "shift_left",
            "shift_right",
            "shift_left_wrapping",
            "shift_right_wrapping",
        ],
        profiles=["rvv"],
        type_tags=["si8", "ui8"],
        backends=["cpp"],
    )


def test_rvv_immediate_shifts_render_large_count_and_sign_policies(
    rvv_immediate_shift_project,
) -> None:
    assert not has_errors(
        rvv_immediate_shift_project.diagnostics
    ), rvv_immediate_shift_project.diagnostics
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_immediate_shift_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    assert "__riscv_vsll_vx_i8m1" in header
    assert "__riscv_vsll_vx_u8m1" in header
    assert "__riscv_vsra_vx_i8m1" in header
    assert "__riscv_vsrl_vx_u8m1" in header
    assert "__riscv_vsrl_vx_i8m1" not in header
    # Only the compile-time forms may ask for a large count.
    assert "if constexpr (static_cast<uint64_t>(shift) >= 8)" in header
    assert "if (static_cast<uint64_t>(shift) >= 8)" not in header
    assert "::tsl::binary_and<Vec>(" in header
    assert "::tsl::shift_left_imm<Vec, shift>(data)" in header

    values = artifacts["cpp/tests/values_rvv.cpp"]
    assert "test_scalable_rvv_shift_left_si8_rvv_imm_large_count_rvv" in values
    assert (
        "test_scalable_rvv_shift_left_mask_shift_left_si8_rvv_"
        "mask_passthrough_imm_large_count_rvv"
    ) in values
    assert "test_scalable_rvv_shift_right_si8_rvv_imm_large_count_rvv" in values


def test_rvv_scalar_shifts_plan_runtime_lanes_and_wrapping(
    rvv_immediate_shift_project,
) -> None:
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_immediate_shift_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]
    assert any(
        case.kind == "scalable_scalar_vector"
        and case.scalable is not None
        and case.scalable.source_extension == "rvv"
        for profile in rvv_immediate_shift_project.rendered.value_tests.profiles_for(
            "cpp"
        )
        for case in profile.cases
    )
    assert header.count("__riscv_vsll_vx_i8m1") >= 2
    assert header.count("__riscv_vsra_vx_i8m1") >= 2
    assert header.count("__riscv_vsrl_vx_u8m1") >= 2
    assert "::tsl::shift_left<Vec>(" in header
    assert "static_cast<int8_t>(effective)" in header
    assert "::tsl::shift_right<Vec, true>(" in header
    assert "test_scalable_rvv_shift_left_shift_left_si8_basic" in values
    assert (
        "test_scalable_rvv_shift_left_wrapping_"
        "shift_left_wrapping_si8_negative_count"
    ) in values
    assert (
        "test_scalable_rvv_shift_right_wrapping_"
        "shift_right_wrapping_si8_negative_count"
    ) in values


def test_rvv_per_lane_shifts_check_counts_only_in_the_checked_twin(
    rvv_immediate_shift_project,
) -> None:
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_immediate_shift_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]
    assert "__riscv_vsll_vv_i8m1" in header
    assert "__riscv_vsra_vv_i8m1" in header
    assert "__riscv_vsrl_vv_u8m1" in header
    assert "::tsl::select<Vec>(valid" not in header
    assert "shift_right_checked(" in header
    # A scalable vector has no array form, so its check compares whole vectors.
    assert "in_range = ::tsl::mask_population_count<Vec>(below_width)" in header
    assert "test_scalable_rvv_shift_left_si8_vector_byte_signed" in values
    assert "test_scalable_rvv_shift_right_si8_vector_byte_signed" in values
    assert (
        "test_scalable_rvv_shift_left_wrapping_si8_mixed_negative_count"
        in values
    )
    assert (
        "test_scalable_rvv_shift_right_wrapping_si8_mixed_negative_count"
        in values
    )


@pytest.fixture(scope="module")
def rvv_float_shift_project(data_root: Path, machine_profiles_path: Path):
    return _gen(
        data_root,
        machine_profiles_path,
        primitives=["shift_left", "shift_right"],
        profiles=["rvv"],
        type_tags=["f32", "f64"],
        backends=["cpp"],
    )


def test_rvv_float_shifts_use_same_width_integer_bit_patterns(
    rvv_float_shift_project,
) -> None:
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_float_shift_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]
    assert "::tsl::reinterpret<Vec, tsl::simd<uint32_t, tsl::rvv>>(data)" in header
    assert "::tsl::cast<Vec, tsl::simd<uint32_t, tsl::rvv>>(shift)" in header
    assert (
        "::tsl::shift_left_imm<tsl::simd<uint32_t, tsl::rvv>, shift>(bits)"
        in header
    )
    assert (
        "::tsl::shift_right_imm<tsl::simd<int64_t, tsl::rvv>, shift, true>(bits)"
        in header
    )
    assert "::tsl::shift_right<tsl::simd<uint32_t, tsl::rvv>, false>" in header
    assert "::tsl::shift_right<tsl::simd<int64_t, tsl::rvv>, true>" in header
    assert "test_scalable_rvv_shift_left_shift_left_f32_basic" in values
    assert "test_scalable_rvv_shift_left_shift_left_f64_basic" in values
    assert "test_scalable_rvv_shift_right_shift_right_f32_preserve_sign" in values
    assert "test_scalable_rvv_shift_right_shift_right_f64_preserve_sign" in values


@pytest.fixture(scope="module")
def rvv_mask_project(data_root: Path, machine_profiles_path: Path):
    return _gen(
        data_root,
        machine_profiles_path,
        primitives=[
            "mask_false",
            "mask_true",
            "mask_binary_and",
            "mask_binary_or",
            "mask_binary_xor",
            "mask_binary_not",
            "mask_population_count",
            "equal",
            "nequal",
            "less_than",
            "greater_than",
            "less_than_or_equal",
            "greater_than_or_equal",
            "select",
        ],
        profiles=["rvv"],
        type_tags=[
            "si8",
            "ui8",
            "si16",
            "ui16",
            "si32",
            "ui32",
            "si64",
            "ui64",
            "f32",
            "f64",
        ],
        backends=["cpp"],
    )


def test_rvv_native_masks_comparisons_and_select_render_exact_intrinsics(
    rvv_mask_project,
) -> None:
    assert not has_errors(rvv_mask_project.diagnostics), rvv_mask_project.diagnostics
    artifacts = {
        artifact.logical_path: artifact.content
        for artifact in rvv_mask_project.artifacts.artifacts
    }
    header = artifacts["cpp/include/tsl_rvv.hpp"]
    helper = artifacts["cpp/include/tsl_test_rvv.hpp"]
    values = artifacts["cpp/tests/values_rvv.cpp"]

    for width in (8, 16, 32, 64):
        for stem in (
            "vmclr_m",
            "vmset_m",
            "vmand_mm",
            "vmor_mm",
            "vmxor_mm",
            "vmnot_m",
        ):
            assert f"__riscv_{stem}_b{width}" in header
        assert f"__riscv_vcpop_m_b{width}" in header
    integer_types = (
        ("i8m1", 8, "vmslt", "vmsle"),
        ("u8m1", 8, "vmsltu", "vmsleu"),
        ("i16m1", 16, "vmslt", "vmsle"),
        ("u16m1", 16, "vmsltu", "vmsleu"),
        ("i32m1", 32, "vmslt", "vmsle"),
        ("u32m1", 32, "vmsltu", "vmsleu"),
        ("i64m1", 64, "vmslt", "vmsle"),
        ("u64m1", 64, "vmsltu", "vmsleu"),
    )
    for suffix, width, less, less_equal in integer_types:
        assert f"__riscv_vmseq_vv_{suffix}_b{width}" in header
        assert f"__riscv_vmsne_vv_{suffix}_b{width}" in header
        assert f"__riscv_{less}_vv_{suffix}_b{width}" in header
        assert f"__riscv_{less_equal}_vv_{suffix}_b{width}" in header
        assert f"__riscv_vmerge_vvm_{suffix}" in header
    for suffix, width in (("f32m1", 32), ("f64m1", 64)):
        for stem in ("vmfeq", "vmfne", "vmflt", "vmfle"):
            assert f"__riscv_{stem}_vv_{suffix}_b{width}" in header
        assert f"__riscv_vmerge_vvm_{suffix}" in header

    assert "::tsl::less_than<Vec>(right, left)" in header
    assert "::tsl::less_than_or_equal<Vec>(right, left)" in header
    assert "#include \"tsl_test_rvv.hpp\"" in values
    assert (
        "::tsl::test::mask_from_bits<tsl::simd<uint32_t, tsl::rvv>>" in values
    )
    assert "::tsl::test::check_mask_bits<tsl::simd<float, tsl::rvv>>" in values
    assert "__riscv_vid_v_u8m1" in helper
    assert "__riscv_vcpop_m_b64" in helper
    assert "test_scalable_rvv_mask_population_count_ui8_rvv_mask_popcnt_basic_rvv" in values
    assert "test_scalable_rvv_mask_population_count_ui64_rvv_mask_popcnt_basic_rvv" in values
