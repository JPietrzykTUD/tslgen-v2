"""Masked, SVE, and register-only lowering regressions."""

from __future__ import annotations

from _select_lower_core_support import (
    Catalog,
    create_backend_dialect,
    Lowerer,
    pytest,
    replace,
    Selector,
)
from tslc.catalog.memory import MemoryAccess
from tslc.catalog.semantics import (
    MASK_FROM_INTEGRAL_REQUIREMENT,
    MASK_TO_INTEGRAL_REQUIREMENT,
    PrimitiveOperation,
)
from tslc.backend.translation import DEFAULT_BACKEND_LOWERING_POLICY
from tslc.diagnostics import Diagnostic


@pytest.mark.parametrize("profile", ("scalar", "skylake"))
@pytest.mark.parametrize(
    "extension",
    (
        "clang_v128",
        "clang_v256",
        "clang_v512",
        "clang_v128_bool",
        "clang_v256_bool",
        "clang_v512_bool",
    ),
)
def test_clang_select_prefers_exact_compiler_vector_operation(
    catalog: Catalog,
    machine_profiles,
    profile: str,
    extension: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles[profile],
            "select",
            ("si32",),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
    )

    assert not slot.implementation.prefer_fixed_native

    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert lowered.body_text == "return ((mask) ? (true_values) : (false_values));"


@pytest.mark.parametrize("primitive", ["hadd", "hand", "hor"])
@pytest.mark.parametrize("type_tag", ["ui8", "ui16"])
def test_knl_masked_small_reductions_use_sse_quarter_composition(
    catalog: Catalog, machine_profiles, primitive: str, type_tag: str
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["knl"], primitive, (type_tag,))
        .selected
        if selected.extension.name == "avx512"
        and selected.primitive.signature == "s:=(m,v)"
    )

    for backend_id in ("cpp", "rust"):
        lowered = Lowerer().lower(
            slot, catalog, create_backend_dialect(catalog, backend_id)
        ).specialization

        assert lowered is not None
        assert lowered.body_text.count("extract") == 4
        assert "_mm512_" not in lowered.body_text
        assert "to_mask" in lowered.body_text
        assert "to_array" not in lowered.body_text
        assert "for " not in lowered.body_text


@pytest.mark.parametrize(
    ("extension", "type_tag"),
    (
        ("clang_v512", "si32"),
        ("clang_v512_bool", "f32"),
    ),
)
def test_clang_masked_hadd_delegates_to_fixed_native_mask_callable(
    catalog: Catalog,
    machine_profiles,
    extension: str,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["icelake_rockerlake"],
            "hadd",
            (type_tag,),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
        and selected.primitive.signature == "s:=(m,v)"
    )

    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert (
        "return ::tsl::hadd_mask<::tsl::dataparallel::simd_for_t<"
        in lowered.body_text
    )
    assert (
        "return ::tsl::hadd<::tsl::dataparallel::simd_for_t<"
        not in lowered.body_text
    )


@pytest.mark.parametrize("primitive", ["hmax", "hmin"])
@pytest.mark.parametrize("type_tag", ["ui8", "si32"])
def test_clang_masked_extrema_unroll_direct_lane_access(
    catalog: Catalog, machine_profiles, primitive: str, type_tag: str
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["avx2"], primitive, (type_tag,))
        .selected
        if selected.extension.name == "clang_v256"
        and selected.primitive.signature == "s:=(m,v)"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "vec[0]" in lowered.body_text
    assert "to_array" not in lowered.body_text
    assert "for " not in lowered.body_text

@pytest.mark.parametrize("primitive", ["hmax", "hmin"])
@pytest.mark.parametrize("type_tag", ["ui8", "si32"])
def test_neon_masked_extrema_unroll_semantic_lane_extracts(
    catalog: Catalog, machine_profiles, primitive: str, type_tag: str
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["neon"], primitive, (type_tag,))
        .selected
        if selected.extension.name == "neon"
        and selected.primitive.signature == "s:=(m,v)"
    )

    for backend_id in ("cpp", "rust"):
        lowered = Lowerer().lower(
            slot, catalog, create_backend_dialect(catalog, backend_id)
        ).specialization

        assert lowered is not None
        assert "extract_value" in lowered.body_text
        assert "vgetq_lane" not in lowered.body_text
        assert "to_array" not in lowered.body_text
        assert "for " not in lowered.body_text

@pytest.mark.parametrize("primitive", ["hmax", "hmin"])
@pytest.mark.parametrize("type_tag", ["ui32", "f32"])
def test_sve_masked_extrema_use_semantic_empty_mask_test(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog, machine_profiles["sve128"], primitive, (type_tag,)
        )
        .selected
        if selected.extension.name == "sve128"
        and selected.primitive.signature == "s:=(m,v)"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "mask_population_count" in lowered.body_text
    assert "to_integral" not in lowered.body_text

@pytest.mark.parametrize("primitive", ["hmax", "hmin"])
@pytest.mark.parametrize("profile", ["sse2", "avx2", "knl"])
@pytest.mark.parametrize("type_tag", ["si8", "ui16", "si32", "ui64"])
def test_x86_masked_integer_extrema_avoid_array_fallback(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    profile: str,
    type_tag: str,
) -> None:
    extension = {"sse2": "sse", "avx2": "avx2", "knl": "avx512"}[profile]
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles[profile], primitive, (type_tag,))
        .selected
        if selected.extension.name == extension
        and selected.primitive.signature == "s:=(m,v)"
    )

    for backend_id in ("cpp", "rust"):
        lowered = Lowerer().lower(
            slot, catalog, create_backend_dialect(catalog, backend_id)
        ).specialization

        assert lowered is not None
        assert "to_array" not in lowered.body_text
        assert "for " not in lowered.body_text
        if profile == "knl" and type_tag in {"si32", "ui64"}:
            assert "mask_reduce" in lowered.body_text
        else:
            assert "select" in lowered.body_text

@pytest.mark.parametrize("primitive", ["hmax", "hmin"])
@pytest.mark.parametrize(
    ("profile", "extension"),
    [
        ("sse2", "sse"),
        ("avx2", "avx2"),
        ("avx2", "clang_v256"),
        ("skylake", "avx512"),
        ("neon", "neon"),
        ("wasm32-simd128", "wasm128"),
    ],
)
@pytest.mark.parametrize("type_tag", ["f32", "f64"])
def test_masked_float_extrema_turn_inactive_lanes_into_nan(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    profile: str,
    extension: str,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles[profile], primitive, (type_tag,))
        .selected
        if selected.extension.name == extension
        and selected.primitive.signature == "s:=(m,v)"
    )

    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "::tsl::inv<Vec>(::tsl::to_vector<Vec>(mask))" in lowered.body_text
    assert f"::tsl::{primitive}<Vec>(::tsl::binary_or<Vec>(vec, inactive))" in lowered.body_text
    assert "to_array" not in lowered.body_text

@pytest.mark.parametrize("type_tag", ["si8", "ui16", "si32", "ui64", "f32", "f64"])
def test_sve_extract_value_uses_semantic_singleton_lane_mask(
    catalog: Catalog,
    machine_profiles,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["sve128"], "extract_value", (type_tag,))
        .selected
        if selected.extension.name == "sve128"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "::tsl::sequence<" in lowered.body_text
    assert "::tsl::equal<" in lowered.body_text
    assert "::tsl::set1<" in lowered.body_text
    assert "svlastb_" in lowered.body_text
    assert "svwhilelt_b" not in lowered.body_text
    assert "malloc" not in lowered.body_text
    assert "svst1" not in lowered.body_text

def test_sve_runtime_lane_counts_use_typed_query(catalog: Catalog) -> None:
    offenders: list[str] = []
    typed_query_bodies = 0
    for primitive in catalog.primitives:
        for implementation in primitive.implementations:
            bodies = [implementation.body_text]
            bodies.extend(variant.body_text for variant in implementation.variants)
            for body in bodies:
                if "value(generic::runtime_length(" in body:
                    typed_query_bodies += 1
                if "intrin<svcntb>" in body:
                    offenders.append(
                        f"{primitive.name}:{'/'.join(implementation.selector_path)}"
                    )

    assert typed_query_bodies > 0
    assert offenders == []

def test_sve_plain_load_store_intrinsics_stay_in_typed_memory_owners(
    catalog: Catalog,
) -> None:
    offenders: list[str] = []
    for primitive in catalog.primitives:
        for implementation in primitive.implementations:
            bodies = [implementation.body_text]
            bodies.extend(variant.body_text for variant in implementation.variants)
            for body in bodies:
                has_plain_load = any(
                    token in body for token in ("intrin<svld1>", "intrin<svld1,")
                )
                has_plain_store = any(
                    token in body for token in ("intrin<svst1>", "intrin<svst1,")
                )
                owns_load = (
                    primitive.operation is not None
                    and primitive.operation.kind is PrimitiveOperation.LOAD
                    and primitive.memory is not None
                    and primitive.memory.access is MemoryAccess.READ
                )
                owns_store = (
                    primitive.operation is not None
                    and primitive.operation.kind is PrimitiveOperation.STORE
                    and primitive.memory is not None
                    and primitive.memory.access is MemoryAccess.WRITE
                )
                if (has_plain_load and not owns_load) or (
                    has_plain_store and not owns_store
                ):
                    offenders.append(
                        f"{primitive.name}:{'/'.join(implementation.selector_path)}"
                    )

    assert offenders == []

def test_clang_mask_load_uses_vector_comparison(
    catalog: Catalog,
    machine_profiles,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["avx2"], "load_mask_repr", ("ui32",))
        .selected
        if selected.extension.name == "clang_v256"
        and selected.primitive.attributes["aligned"] == "false"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "::tsl::load<" in lowered.body_text
    assert "::tsl::nequal<" in lowered.body_text
    assert "for " not in lowered.body_text
    assert "mask<set>" not in lowered.body_text

def test_sve_mask_load_uses_semantic_mask_operations(
    catalog: Catalog,
    machine_profiles,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["sve128"],
            "load_mask_repr",
            ("ui32",),
        )
        .selected
        if selected.extension.name == "sve128"
        and selected.primitive.attributes["aligned"] == "false"
    )

    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "nequal" in lowered.body_text
    assert "svcmpne_n" not in lowered.body_text
    assert "svpfalse_b" not in lowered.body_text

@pytest.mark.parametrize(
    ("profile", "primitive", "intrinsic"),
    [
        ("sve", "store_lane_bits", "svst1b_u64"),
        ("sve", "load_lane_bits", "svld1ub_u64"),
        ("rvv", "store_lane_bits", "__riscv_vsm_v_b32"),
        ("rvv", "load_lane_bits", "__riscv_vlm_v_b32"),
    ],
)
def test_runtime_sized_masks_move_as_lane_bits_without_a_lane_loop(
    catalog: Catalog,
    machine_profiles,
    profile: str,
    primitive: str,
    intrinsic: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles[profile], primitive, ("ui32",))
        .selected
        if selected.extension.name == profile
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert intrinsic in lowered.body_text
    assert "for (" not in lowered.body_text

@pytest.mark.parametrize("primitive", ["compress", "expand"])
def test_clang_compress_expand_use_direct_vector_lanes(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["avx2"], primitive, ("ui32",))
        .selected
        if selected.extension.name == "clang_v256"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "[0]" in lowered.body_text
    assert "to_array" not in lowered.body_text
    assert "from_array" not in lowered.body_text
    assert "for " not in lowered.body_text


@pytest.mark.parametrize(
    (
        "profile",
        "extension",
        "type_tag",
        "index_type",
        "fixed_isa",
        "width",
        "lane_bits",
        "features",
    ),
    [
        (
            "avx2",
            "clang_v256",
            "si32",
            "ui32",
            "avx2",
            256,
            32,
            {"avx", "avx2"},
        ),
        (
            "skylake",
            "clang_v128",
            "f64",
            "si64",
            "sse",
            128,
            64,
            {"avx512f", "avx512vl", "sse", "sse2"},
        ),
        (
            "skylake",
            "clang_v256",
            "ui16",
            "si16",
            "avx2",
            256,
            16,
            {"avx", "avx512f", "avx512vl", "avx512bw"},
        ),
        (
            "skylake",
            "clang_v512",
            "f32",
            "ui32",
            "avx512",
            512,
            32,
            {"avx512f"},
        ),
        (
            "icelake_rockerlake",
            "clang_v512",
            "ui8",
            "si8",
            "avx512",
            512,
            8,
            {"avx512f", "avx512vbmi"},
        ),
        (
            "skylake",
            "clang_v128_bool",
            "f64",
            "si64",
            "sse",
            128,
            64,
            {"avx512f", "avx512vl", "sse", "sse2"},
        ),
        (
            "avx2",
            "clang_v256_bool",
            "si32",
            "ui32",
            "avx2",
            256,
            32,
            {"avx", "avx2"},
        ),
        (
            "icelake_rockerlake",
            "clang_v512_bool",
            "ui8",
            "si8",
            "avx512",
            512,
            8,
            {"avx512f", "avx512vbmi"},
        ),
    ],
)
def test_clang_runtime_permute_delegates_to_fixed_native_leaf(
    catalog: Catalog,
    machine_profiles,
    profile: str,
    extension: str,
    type_tag: str,
    index_type: str,
    fixed_isa: str,
    width: int,
    lane_bits: int,
    features: set[str],
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles[profile],
            "permute_lanes",
            (type_tag,),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
        and any(
            binding.param_name == "IndicesType" and binding.base_tag == index_type
            for binding in selected.simd_type_base_bindings
        )
    )

    assert slot.implementation.extension == extension
    assert slot.implementation.type_group == "arith"
    assert slot.implementation.prefer_fixed_native
    assert slot.fixed_native_fallback_extension is not None
    assert slot.fixed_native_fallback_extension.isa_name == fixed_isa
    assert slot.required_features == frozenset()

    backend = create_backend_dialect(catalog, "cpp")
    lowered = Lowerer().lower(slot, catalog, backend).specialization

    assert lowered is not None
    assert lowered.body_text.count(f"fixed<{width // lane_bits}>") >= 2
    assert "::tsl::permute_lanes<" in lowered.body_text
    assert "::tsl::bit_cast<" in lowered.body_text
    assert "[0]" not in lowered.body_text
    assert {
        (origin.dependency.primitive, origin.dependency.source.extension_isa)
        for origin in lowered.call_dependency_origins
    } == {("permute_lanes", fixed_isa)}

    policy_disabled = Lowerer().lower(
        slot,
        catalog,
        replace(backend, lowering_policy=DEFAULT_BACKEND_LOWERING_POLICY),
    ).specialization
    assert policy_disabled is not None
    assert "fixed<" not in policy_disabled.body_text
    assert not any(
        origin.dependency.primitive == "permute_lanes"
        and origin.dependency.source.extension_isa == fixed_isa
        for origin in policy_disabled.call_dependency_origins
    )


@pytest.mark.parametrize(
    ("profile", "extension", "type_tag", "index_type"),
    [
        ("avx2", "clang_v128", "si32", "ui32"),
        ("avx2", "clang_v512", "si32", "ui32"),
        ("skylake", "clang_v256", "ui8", "si8"),
        ("avx2", "clang_v128_bool", "si32", "ui32"),
        ("avx2", "clang_v512_bool", "si32", "ui32"),
        ("skylake", "clang_v256_bool", "ui8", "si8"),
    ],
)
def test_clang_runtime_permute_keeps_direct_lane_fallback_without_native_leaf(
    catalog: Catalog,
    machine_profiles,
    profile: str,
    extension: str,
    type_tag: str,
    index_type: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles[profile],
            "permute_lanes",
            (type_tag,),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
        and any(
            binding.param_name == "IndicesType" and binding.base_tag == index_type
            for binding in selected.simd_type_base_bindings
        )
    )

    assert slot.implementation.extension == extension
    assert slot.implementation.type_group == "arith"
    assert slot.implementation.prefer_fixed_native
    assert slot.fixed_native_fallback_extension is None
    assert slot.required_features == frozenset()
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "result[i] = data[source]" in lowered.body_text
    assert "::tsl::permute_lanes<" not in lowered.body_text
    assert "fixed<" not in lowered.body_text


@pytest.mark.parametrize(
    ("primitive", "operation"),
    (
        ("to_mask", PrimitiveOperation.MASK_FROM_INTEGRAL),
        ("to_integral", PrimitiveOperation.MASK_TO_INTEGRAL),
    ),
)
def test_fixed_native_mask_bridges_use_semantic_operation_not_primitive_name(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    operation: PrimitiveOperation,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["avx2"],
            primitive,
            ("si32",),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == "clang_v256"
        and not selected.required_compiler_capabilities
    )
    assert slot.primitive.operation is not None
    assert slot.primitive.operation.kind is operation
    assert slot.fixed_native_fallback_extension is not None
    fixed_isa = slot.fixed_native_fallback_extension.isa_name
    opted_in = replace(
        slot,
        implementation=replace(slot.implementation, prefer_fixed_native=True),
    )

    renamed = replace(
        opted_in,
        primitive=replace(
            opted_in.primitive,
            name=f"renamed_{primitive}",
        ),
    )
    renamed_lowered = Lowerer().lower(
        renamed,
        catalog,
        create_backend_dialect(catalog, "cpp"),
    ).specialization
    assert renamed_lowered is not None
    assert (
        f"renamed_{primitive}",
        fixed_isa,
    ) not in {
        (origin.dependency.primitive, origin.dependency.source.extension_isa)
        for origin in renamed_lowered.call_dependency_origins
    }

    name_only = replace(
        opted_in,
        primitive=replace(opted_in.primitive, operation=None),
    )
    name_only_lowered = Lowerer().lower(
        name_only,
        catalog,
        create_backend_dialect(catalog, "cpp"),
    ).specialization
    assert name_only_lowered is not None
    assert (primitive, fixed_isa) in {
        (origin.dependency.primitive, origin.dependency.source.extension_isa)
        for origin in name_only_lowered.call_dependency_origins
    }


@pytest.mark.parametrize("primitive", ["compress", "expand"])
@pytest.mark.parametrize(
    ("extension", "fixed_isa", "width"),
    [
        ("clang_v128", "sse", 128),
        ("clang_v256", "avx2", 256),
        ("clang_v512", "avx512", 512),
        ("clang_v128_bool", "sse", 128),
        ("clang_v256_bool", "avx2", 256),
        ("clang_v512_bool", "avx512", 512),
    ],
)
@pytest.mark.parametrize(
    ("profile", "type_tag", "lane_bits"),
    [
        ("skylake", "ui32", 32),
        ("skylake", "f32", 32),
        ("icelake_rockerlake", "ui8", 8),
    ],
)
def test_clang_compress_expand_delegate_to_fixed_native_avx512_leaf(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    extension: str,
    fixed_isa: str,
    width: int,
    profile: str,
    type_tag: str,
    lane_bits: int,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles[profile],
            primitive,
            (type_tag,),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
    )

    assert slot.implementation.type_group == "arith"
    assert slot.implementation.prefer_fixed_native
    assert slot.fixed_native_fallback_extension is not None
    assert slot.fixed_native_fallback_extension.isa_name == fixed_isa
    assert slot.required_features == frozenset()

    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert f"fixed<{width // lane_bits}>" in lowered.body_text
    assert "::tsl::to_integral<" in lowered.body_text
    assert f"tsl::{extension}" in lowered.body_text
    assert "::tsl::to_mask<" in lowered.body_text
    assert f"::tsl::{primitive}<" in lowered.body_text
    assert "::tsl::bit_cast<" in lowered.body_text
    assert "[0]" not in lowered.body_text
    dependencies = {
        (origin.dependency.primitive, origin.dependency.source.extension_isa)
        for origin in lowered.call_dependency_origins
    }
    assert dependencies == {
        (primitive, fixed_isa),
        ("to_integral", extension),
        ("to_mask", fixed_isa),
    }


def test_fixed_native_mask_bridge_uses_resolved_provider_names(
    catalog: Catalog,
    machine_profiles,
) -> None:
    to_integral = catalog.resolve_primitive_provider(
        MASK_TO_INTEGRAL_REQUIREMENT
    )
    from_integral = catalog.resolve_primitive_provider(
        MASK_FROM_INTEGRAL_REQUIREMENT
    )
    assert not isinstance(to_integral, Diagnostic)
    assert not isinstance(from_integral, Diagnostic)
    renamed = replace(
        catalog,
        primitives=tuple(
            replace(primitive, name="renamed_mask_to_integral")
            if primitive is to_integral
            else replace(primitive, name="renamed_mask_from_integral")
            if primitive is from_integral
            else primitive
            for primitive in catalog.primitives
        ),
    )
    slot = _fixed_native_mask_slot(renamed, machine_profiles)

    result = Lowerer().lower(
        slot,
        renamed,
        create_backend_dialect(renamed, "cpp"),
    )

    assert result.diagnostics == ()
    assert result.specialization is not None
    assert "::tsl::renamed_mask_to_integral<" in result.specialization.body_text
    assert "::tsl::renamed_mask_from_integral<" in result.specialization.body_text
    dependencies = {
        origin.dependency.primitive
        for origin in result.specialization.call_dependency_origins
    }
    assert dependencies == {
        "compress",
        "renamed_mask_to_integral",
        "renamed_mask_from_integral",
    }


@pytest.mark.parametrize("ambiguous", [False, True])
def test_fixed_native_mask_bridge_reports_invalid_provider_catalogs(
    catalog: Catalog,
    machine_profiles,
    ambiguous: bool,
) -> None:
    provider = catalog.resolve_primitive_provider(MASK_TO_INTEGRAL_REQUIREMENT)
    assert not isinstance(provider, Diagnostic)
    if ambiguous:
        primitives = (*catalog.primitives, replace(provider, name="second_provider"))
        code = "TSL-CATALOG-AMBIGUOUS-PRIMITIVE-PROVIDER"
    else:
        primitives = tuple(
            replace(primitive, operation=None)
            if primitive is provider
            else primitive
            for primitive in catalog.primitives
        )
        code = "TSL-CATALOG-MISSING-PRIMITIVE-PROVIDER"
    invalid = replace(catalog, primitives=primitives)
    slot = _fixed_native_mask_slot(invalid, machine_profiles)

    result = Lowerer().lower(
        slot,
        invalid,
        create_backend_dialect(invalid, "cpp"),
    )

    assert result.specialization is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [code]
    assert result.diagnostics[0].span == slot.implementation.selector_source


def _fixed_native_mask_slot(catalog: Catalog, machine_profiles):
    return next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["skylake"],
            "compress",
            ("ui32",),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == "clang_v256"
    )


@pytest.mark.parametrize("primitive", ["compress", "expand"])
@pytest.mark.parametrize("extension", ["clang_v128", "clang_v128_bool"])
def test_clang_byte_compress_expand_delegate_to_the_ssse3_leaf_without_vbmi2(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    extension: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["skylake"],
            primitive,
            ("ui8",),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
    )

    assert slot.fixed_native_fallback_extension is not None
    assert slot.fixed_native_fallback_extension.isa_name == "sse"


@pytest.mark.parametrize(
    ("primitive", "extension"),
    [
        ("compress", "clang_v256"),
        ("compress", "clang_v512"),
        ("compress", "clang_v256_bool"),
        ("compress", "clang_v512_bool"),
        ("expand", "clang_v256"),
        ("expand", "clang_v512"),
        ("expand", "clang_v256_bool"),
        ("expand", "clang_v512_bool"),
    ],
)
def test_clang_compress_expand_keep_direct_lane_fallback_without_vbmi2(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    extension: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["skylake"],
            primitive,
            ("ui8",),
            backend_id="cpp",
        )
        .selected
        if selected.extension.name == extension
    )

    assert slot.implementation.type_group == "arith"
    assert slot.implementation.prefer_fixed_native
    assert slot.fixed_native_fallback_extension is None
    assert slot.required_features == frozenset()
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "[0]" in lowered.body_text
    assert "fixed<" not in lowered.body_text
    assert "for " not in lowered.body_text



def test_clang_conflict_unrolls_direct_vector_lanes(
    catalog: Catalog,
    machine_profiles,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["avx2"], "conflict", ("ui32",))
        .selected
        if selected.extension.name == "clang_v256"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "data[1]" in lowered.body_text
    assert "data[0]" in lowered.body_text
    assert "to_array" not in lowered.body_text
    assert "from_array" not in lowered.body_text
    assert "for " not in lowered.body_text


@pytest.mark.parametrize("backend_id", ["cpp", "rust"])
def test_x86_conflict_generation_expands_fixed_nested_loops(
    catalog: Catalog,
    machine_profiles,
    backend_id: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["avx2"], "conflict", ("ui32",))
        .selected
        if selected.extension.name == "avx2"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, backend_id)
    ).specialization

    assert lowered is not None
    assert "values[1]" in lowered.body_text
    assert "values[7]" in lowered.body_text
    assert "result[1]" in lowered.body_text
    assert "result[7]" in lowered.body_text
    assert "for " not in lowered.body_text


@pytest.mark.parametrize(
    ("profile", "extension"),
    [
        ("wasm32-simd128", "wasm128"),
        ("neon", "neon"),
    ],
)
@pytest.mark.parametrize("type_tag", ["ui8", "si16", "ui32", "si64"])
def test_conflict_unrolls_semantic_lane_primitives(
    catalog: Catalog,
    machine_profiles,
    profile: str,
    extension: str,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles[profile], "conflict", (type_tag,))
        .selected
        if selected.extension.name == extension
    )

    for backend_id in ("cpp", "rust"):
        lowered = Lowerer().lower(
            slot, catalog, create_backend_dialect(catalog, backend_id)
        ).specialization

        assert lowered is not None
        assert "extract_value" in lowered.body_text
        assert "insert_value" in lowered.body_text
        assert "extract_lane" not in lowered.body_text
        assert "replace_lane" not in lowered.body_text
        assert "vgetq_lane" not in lowered.body_text
        assert "vsetq_lane" not in lowered.body_text
        assert "to_array" not in lowered.body_text
        assert "from_array" not in lowered.body_text
        assert "for " not in lowered.body_text

@pytest.mark.parametrize("type_tag", ["ui8", "si16", "ui32", "si64"])
def test_sve_conflict_accumulates_vector_matches_without_memory(
    catalog: Catalog,
    machine_profiles,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["sve128"], "conflict", (type_tag,))
        .selected
        if selected.extension.name == "sve128"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "svlastb_" in lowered.body_text
    assert "::tsl::sequence<" in lowered.body_text
    assert "::tsl::equal<" in lowered.body_text
    assert "::tsl::greater_than<" in lowered.body_text
    assert "::tsl::mask_binary_and<" in lowered.body_text
    assert "::tsl::binary_or_mask<" in lowered.body_text
    assert "::tsl::set1<" in lowered.body_text
    assert "svindex_" not in lowered.body_text
    assert "svcmpeq_n_" not in lowered.body_text
    assert "svcmpgt_n_" not in lowered.body_text
    assert "svwhilelt_b" not in lowered.body_text
    assert "svand_b_z" not in lowered.body_text
    assert "svorr_n_" not in lowered.body_text
    assert "malloc" not in lowered.body_text
    assert "svst1" not in lowered.body_text
    assert "svld1" not in lowered.body_text

def test_sve_insert_value_uses_semantic_singleton_lane_mask(
    catalog: Catalog,
    machine_profiles,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog, machine_profiles["sve128"], "insert_value", ("ui32",)
        )
        .selected
        if selected.extension.name == "sve128"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "::tsl::sequence<" in lowered.body_text
    assert "::tsl::equal<" in lowered.body_text
    assert "::tsl::mov_mask<" in lowered.body_text
    assert "imask_type" not in lowered.body_text

@pytest.mark.parametrize(
    ("primitive", "type_tag", "evidence"),
    [
        ("compress", "ui8", "svlastb_u8"),
        ("expand", "si16", "svlastb_s16"),
        ("expand", "f64", "svlastb_f64"),
        ("compress_store", "ui8", "svlastb_u8"),
        ("expand_load", "f32", "::tsl::masked_set1<"),
    ],
)
def test_sve_pack_expand_paths_stay_register_only(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    type_tag: str,
    evidence: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["sve128"], primitive, (type_tag,))
        .selected
        if selected.extension.name == "sve128"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert evidence in lowered.body_text
    assert "malloc" not in lowered.body_text
    assert "std::free" not in lowered.body_text
    assert "svst1" not in lowered.body_text
    assert "svld1" not in lowered.body_text
    assert "mask_population_count" in lowered.body_text
    assert "mask_binary_and" in lowered.body_text
    assert "::tsl::equal<" in lowered.body_text
    assert "svwhilelt_b" not in lowered.body_text
    assert "svptest_any" not in lowered.body_text

@pytest.mark.parametrize("type_tag", ["si16", "ui32", "si64", "f64"])
def test_sve_convert_down_stays_register_only(
    catalog: Catalog,
    machine_profiles,
    type_tag: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["sve128"], "convert_down", (type_tag,))
        .selected
        if selected.extension.name == "sve128"
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "svlastb_" in lowered.body_text
    assert "masked_set1" in lowered.body_text
    assert "::tsl::sequence<" in lowered.body_text
    assert "::tsl::equal<" in lowered.body_text
    assert "svwhilelt_b" not in lowered.body_text
    assert "svdup_n_" not in lowered.body_text
    assert "saturating_cast" in lowered.body_text
    assert "malloc" not in lowered.body_text
    assert "svst1" not in lowered.body_text
    assert "svld1" not in lowered.body_text

@pytest.mark.parametrize("primitive", ["convert_up", "convert_down"])
@pytest.mark.parametrize("extension", ["clang_v128", "clang_v256", "clang_v512"])
def test_clang_width_conversion_uses_direct_vector_lanes(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    extension: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(catalog, machine_profiles["avx2"], primitive, ("si16",))
        .selected
        if selected.extension.name == extension
    )
    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert "data[" in lowered.body_text
    assert "result[" in lowered.body_text
    assert "to_array" not in lowered.body_text
    assert "from_array" not in lowered.body_text
    assert "for " not in lowered.body_text

@pytest.mark.parametrize(
    ("primitive", "extension", "to_extension"),
    [
        ("extract", "clang_v512", "clang_v128"),
        ("insert", "clang_v128", "clang_v512"),
    ],
)
def test_clang_repr_chunk_operations_use_direct_vector_lanes(
    catalog: Catalog,
    machine_profiles,
    primitive: str,
    extension: str,
    to_extension: str,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles["avx2"],
            primitive,
            ("si32",),
        )
        .selected
        if selected.extension.name == extension
        and selected.to_target == to_extension
    )
    cpp = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert cpp is not None
    assert "result[" in cpp.body_text
    assert "data[" in cpp.body_text
    assert "memcpy" not in cpp.body_text
    assert "to_array" not in cpp.body_text
    assert "from_array" not in cpp.body_text
    assert "for " not in cpp.body_text


@pytest.mark.parametrize(
    (
        "profile",
        "primitive",
        "signature",
        "extension",
        "fixed_isa",
        "source_lanes",
    ),
    [
        (
            "avx2",
            "gather",
            "v:=(cptr,vidx,sImm)",
            "clang_v256",
            "avx2",
            8,
        ),
        (
            "icelake_rockerlake",
            "scatter",
            "void:=(ptr,vidx,v,sImm)",
            "clang_v512",
            "avx512",
            16,
        ),
    ],
)
def test_clang_generic_index_memory_ops_delegate_to_fixed_native_leaf(
    catalog: Catalog,
    machine_profiles,
    profile: str,
    primitive: str,
    signature: str,
    extension: str,
    fixed_isa: str,
    source_lanes: int,
) -> None:
    slot = next(
        selected
        for selected in Selector()
        .select_profile(
            catalog,
            machine_profiles[profile],
            primitive,
            ("si32",),
            backend_id="cpp",
            compiler_capabilities=frozenset(),
        )
        .selected
        if selected.extension.name == extension
        and selected.primitive.signature == signature
    )

    assert slot.implementation.prefer_fixed_native
    assert slot.fixed_native_fallback_extension is not None
    assert slot.fixed_native_fallback_extension.isa_name == fixed_isa

    lowered = Lowerer().lower(
        slot, catalog, create_backend_dialect(catalog, "cpp")
    ).specialization

    assert lowered is not None
    assert f"fixed<{source_lanes}>" in lowered.body_text
    assert "fixed<IndicesType::lane_count_v>" in lowered.body_text
    assert f"::tsl::{primitive}<" in lowered.body_text
    assert ", scale, N>" in lowered.body_text
    assert "[0]" not in lowered.body_text
    dependencies = {
        (origin.dependency.primitive, origin.dependency.source.extension_isa)
        for origin in lowered.call_dependency_origins
    }
    expected_dependencies = {
        (primitive, fixed_isa),
        ("extract_value_at", extension),
    }
    if primitive == "gather":
        expected_dependencies.add(("set_zero", extension))
    assert dependencies == expected_dependencies


@pytest.mark.parametrize("backend", ("cpp", "rust"))
@pytest.mark.parametrize(
    ("type_tag", "packs_into_memory_on_intel"),
    [("ui8", False), ("si16", False), ("si32", True), ("f64", True)],
)
def test_avx512_compress_store_packs_in_the_register(
    catalog: Catalog,
    machine_profiles,
    backend: str,
    type_tag: str,
    packs_into_memory_on_intel: bool,
) -> None:
    slots = [
        selected
        for selected in Selector()
        .select_profile(
            catalog, machine_profiles["icelake_rockerlake"], "compress_store", (type_tag,)
        )
        .selected
        if selected.extension.family == "x86"
    ]

    assert {slot.extension.vector_bits for slot in slots} == {128, 256, 512}
    for slot in slots:
        result = Lowerer().lower(slot, catalog, create_backend_dialect(catalog, backend))
        assert result.specialization is not None, slot.extension.name
        body = result.specialization.body_text
        assert "store_mask" in body
        assert "mask_compressstoreu" not in body
        into_memory = [
            variant
            for branch in result.specialization.compiler_branches
            for variant in branch.variant_bodies
            if "mask_compressstoreu" in variant.body_text
        ]
        assert len(into_memory) == packs_into_memory_on_intel
        for variant in into_memory:
            assert variant.tailored_for == (
                "intel::cascade_lake",
                "intel::sapphire_rapids",
            )
