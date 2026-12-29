"""Render Rust profile-local algorithm facade modules."""

from __future__ import annotations

from textwrap import dedent

from tslc.backend.algorithm_surface import AlgorithmSemanticFamily
from tslc.backend.rust_algorithm_plan import (
    RustAlgorithmFamilyModulePlan,
    RustAlgorithmImplTarget,
    RustAlgorithmProfilePlan,
    RustAlgorithmSelectedLoadTarget,
)
from tslc.backend.rust_algorithm_contracts import (
    rust_algorithm_contract_holes,
    rust_profile_scaled_checked_algorithm_declarations,
)
from tslc.backend.rust_algorithm_public_declarations import (
    rust_profile_algorithm_module_declaration,
    rust_profile_algorithm_public_declarations,
    rust_profile_algorithm_support_reexports,
)
from tslc.backend.rust_facades import (
    RustAlgorithmPrimitiveFacade,
    rust_algorithm_primitive_facades,
)
from tslc.backend.rust_static_selection import RustStaticVectorMapping
from tslc.compiler_assets import RenderAssets


def rust_algorithm_module_declaration(plan: RustAlgorithmProfilePlan) -> str:
    """Public parent declaration for the generated profile algorithm module."""

    _validate_supported_plan(plan)
    return (
        "\n\n"
        + rust_profile_algorithm_module_declaration(("profile",)).render_head()
        + ";\n"
    )


def rust_algorithm_root_module(plan: RustAlgorithmProfilePlan) -> str:
    """Stable profile algorithm shell with explicit private-module re-exports."""

    _validate_supported_plan(plan)
    support_reexports = "\n".join(
        declaration.render_head() + ";"
        for declaration in rust_profile_algorithm_support_reexports(
            ("profile", "algo")
        )
    )
    support_names = tuple(
        dict.fromkeys(
            ("Profile", *(facade.function_name for facade in plan.primitive_facades))
        )
    )
    module_exports = [
        "mod support;",
        _rust_public_module_reexport("support", support_names),
    ]
    for family in plan.family_modules:
        module_exports.extend(
            (
                f"mod {family.module_name};",
                _rust_public_module_reexport(
                    family.module_name,
                    _rust_algorithm_family_export_names(family),
                ),
            )
        )
    rebind_imports = ", RebindBase, ReboundBase" if plan.requires_rebind else ""
    return (
        f"{support_reexports}\n\n"
        "use crate::dataparallel;\n"
        "use crate::tsl_algorithm::{\n"
        "    CompressStore, IntegralMask, LoadStore, MaskFromIntegral, MaskedStore,\n"
        f"    MaskPopulationCount, SelectedLoad, VectorFor{rebind_imports},\n"
        "};\n"
        "use crate::tsl_core::{\n"
        "    Generic, Scalar, Simd, SimdVector, StaticSimdVector,\n"
        "};\n\n"
        + "\n".join(module_exports)
        + "\n"
    )


def rust_algorithm_support_module(
    plan: RustAlgorithmProfilePlan,
) -> str:
    """Private profile helper implementations and primitive policy facades."""

    _validate_supported_plan(plan)
    assert plan.read_facade is not None
    assert plan.write_facade is not None
    read_facade = plan.read_facade
    write_facade = plan.write_facade
    impl_targets = plan.implementation_targets
    mappings = _rust_algorithm_vector_mappings(plan)
    parts = ["pub struct Profile;"]
    parts.append(
        _rust_algorithm_load_store_impls(
            impl_targets,
            read_facade,
            write_facade,
        )
    )
    selected_load_impls = _rust_algorithm_selected_load_impls(
        plan,
        read_facade,
    )
    if selected_load_impls:
        parts.append(selected_load_impls)
    parts.append(
        _rust_algorithm_masked_store_impls(
            impl_targets,
            plan.helper_binding("masked_store").facade,
        )
    )
    compress_store_impls = _rust_algorithm_compress_store_impls(
        impl_targets,
        plan.helper_binding("compress_store").facade,
    )
    if compress_store_impls:
        parts.append(compress_store_impls)
    mask_population_count_impls = _rust_algorithm_mask_population_count_impls(
        impl_targets,
        plan.helper_binding("mask_population_count").facade,
    )
    if mask_population_count_impls:
        parts.append(mask_population_count_impls)
    integral_mask_impls = _rust_algorithm_integral_mask_impls(
        impl_targets,
        plan.helper_binding("integral_mask").facade,
    )
    if integral_mask_impls:
        parts.append(integral_mask_impls)
    mask_from_integral_impls = _rust_algorithm_mask_from_integral_impls(
        impl_targets,
        plan.helper_binding("mask_from_integral").facade,
    )
    if mask_from_integral_impls:
        parts.append(mask_from_integral_impls)
    if mappings:
        parts.append(mappings)
    primitive_facades = rust_algorithm_primitive_facades(
        plan.primitive_facades,
        profile_module_path="super::super",
    )
    if primitive_facades:
        parts.append(primitive_facades)
    return "use super::*;\n\n" + "\n\n".join(
        dedent(part) for part in parts if part
    ) + "\n"


def rust_algorithm_family_module(
    family: RustAlgorithmFamilyModulePlan,
    assets: RenderAssets,
) -> str:
    """One private semantic-family wrapper module."""

    return (
        "use super::*;\n\n"
        + assets.fill(
            _RUST_ALGORITHM_FAMILY_ASSETS[family.semantic_family],
            **rust_algorithm_contract_holes(
                admitted_form_names=frozenset(family.admitted_form_names)
            ),
        ).rstrip()
        + "\n"
    )


def _validate_supported_plan(plan: RustAlgorithmProfilePlan) -> None:
    if not plan.supported:
        raise ValueError("cannot format an unsupported Rust algorithm profile")
    if plan.read_facade is None or plan.write_facade is None:
        raise ValueError("supported Rust algorithm profile has no memory bindings")


def _rust_algorithm_family_export_names(
    family: RustAlgorithmFamilyModulePlan,
) -> tuple[str, ...]:
    admitted = frozenset(family.admitted_form_names)
    declarations = (
        *rust_profile_algorithm_public_declarations(
            ("profile", "algo"), admitted_form_names=admitted
        ),
        *rust_profile_scaled_checked_algorithm_declarations(
            ("profile", "algo"), admitted_form_names=admitted
        ),
    )
    return tuple(dict.fromkeys(declaration.name for declaration in declarations))


def _rust_public_module_reexport(
    module_name: str,
    names: tuple[str, ...],
) -> str:
    if not names:
        raise ValueError("Rust algorithm child modules require public exports")
    return f"pub use self::{module_name}::{{{', '.join(names)}}};"


def _rust_algorithm_load_store_impls(
    targets: tuple[RustAlgorithmImplTarget, ...],
    read_facade: RustAlgorithmPrimitiveFacade,
    write_facade: RustAlgorithmPrimitiveFacade,
) -> str:
    return "\n\n".join(
        _rust_algorithm_load_store_impl(
            target,
            read_facade,
            write_facade,
        )
        for target in targets
    )


def _rust_algorithm_load_store_impl(
    target: RustAlgorithmImplTarget,
    read_facade: RustAlgorithmPrimitiveFacade,
    write_facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = target.vector
    read_name = read_facade.function_name
    write_name = write_facade.function_name
    read_trait = read_facade.trait_name
    write_trait = write_facade.trait_name
    if write_facade.overload_parameter_positions:
        write_bound = (
            f"        <{vector} as SimdVector>::RegisterType:\n"
            f"            super::super::detail::primitives::{write_trait}Arg<{vector}, false>,\n"
        )
        write_generics = f"<{vector}, false, _>"
    else:
        write_bound = (
            f"        {vector}: super::super::detail::primitives::{write_trait}<false>,\n"
        )
        write_generics = f"<{vector}, false>"
    return (
        f"    impl<{target.type_parameters}> LoadStore<{vector}> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = T>\n"
        f"            + super::super::detail::primitives::{read_trait}<false>,\n"
        f"{write_bound}"
        "    {\n"
        f"        unsafe fn load_unaligned(ptr: *const T) -> <{vector} as SimdVector>::RegisterType {{\n"
        f"            unsafe {{ super::super::{read_name}::<{vector}, false>(ptr) }}\n"
        "        }\n\n"
        f"        unsafe fn store_unaligned(ptr: *mut T, value: <{vector} as SimdVector>::RegisterType) {{\n"
        f"            unsafe {{ super::super::{write_name}::{write_generics}(ptr, value) }}\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_selected_load_impls(
    plan: RustAlgorithmProfilePlan,
    read_facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector_zero, vector_to_array, vector_from_array = (
        binding.facade for binding in plan.helper_bindings_for("selected_load")
    )
    array_facades = (vector_zero, vector_to_array, vector_from_array)
    if any(facade is None for facade in array_facades):
        return ""
    assert vector_zero is not None
    assert vector_to_array is not None
    assert vector_from_array is not None
    selected_read = plan.helper_binding("gather_narrow").facade
    parts = [
        _rust_algorithm_scalar_selected_load_impl(read_facade),
        _rust_algorithm_generic_selected_load_impl(
            vector_zero,
            vector_to_array,
            vector_from_array,
        ),
    ]
    parts.extend(
        _rust_algorithm_selected_load_impl(
            target,
            selected_read,
            vector_zero,
            vector_to_array,
            vector_from_array,
        )
        for target in plan.selected_load_targets
    )
    return "\n\n".join(parts)


def _rust_algorithm_scalar_selected_load_impl(
    read_facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = "Simd<T, Scalar>"
    read_name = read_facade.function_name
    read_trait = read_facade.trait_name
    return (
        f"    impl<T, const SCALE: u32> SelectedLoad<{vector}, SCALE> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = T>\n"
        f"            + super::super::detail::primitives::{read_trait}<false>,\n"
        "    {\n"
        f"        unsafe fn load_selected(input: *const T, indices: *const usize)\n"
        f"            -> <{vector} as SimdVector>::RegisterType {{\n"
        "            unsafe {\n"
        "                let ptr = crate::tsl_algorithm::selected_row_pointer::<T, SCALE>(\n"
        "                    input,\n"
        "                    indices.read(),\n"
        "                );\n"
        f"                super::super::{read_name}::<{vector}, false>(ptr)\n"
        "            }\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_generic_selected_load_impl(
    vector_zero: RustAlgorithmPrimitiveFacade,
    vector_to_array: RustAlgorithmPrimitiveFacade,
    vector_from_array: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = "Simd<T, Generic<N>>"
    return (
        f"    impl<T, const N: usize, const SCALE: u32> SelectedLoad<{vector}, SCALE> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = T>\n"
        f"            + super::super::detail::primitives::{vector_zero.trait_name}\n"
        f"            + super::super::detail::primitives::{vector_to_array.trait_name}\n"
        f"            + super::super::detail::primitives::{vector_from_array.trait_name},\n"
        "        T: Copy,\n"
        "    {\n"
        f"        unsafe fn load_selected(input: *const T, indices: *const usize)\n"
        f"            -> <{vector} as SimdVector>::RegisterType {{\n"
        "            unsafe {\n"
        f"                let mut result = super::super::{vector_to_array.function_name}::<{vector}>(super::super::{vector_zero.function_name}::<{vector}>());\n"
        f"                let lanes = <{vector} as StaticSimdVector>::ELEMENT_COUNT;\n"
        "                let mut lane = 0usize;\n"
        "                while lane < lanes {\n"
        "                    let ptr = crate::tsl_algorithm::selected_row_pointer::<T, SCALE>(\n"
        "                        input,\n"
        "                        indices.add(lane).read(),\n"
        "                    );\n"
        "                    result[lane] = ptr.read();\n"
        "                    lane += 1;\n"
        "                }\n"
        f"                super::super::{vector_from_array.function_name}::<{vector}>(&result)\n"
        "            }\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_selected_load_impl(
    target: RustAlgorithmSelectedLoadTarget,
    selected_read: RustAlgorithmPrimitiveFacade | None,
    vector_zero: RustAlgorithmPrimitiveFacade,
    vector_to_array: RustAlgorithmPrimitiveFacade,
    vector_from_array: RustAlgorithmPrimitiveFacade,
) -> str:
    mapping = target.mapping
    base = mapping.base_spelling
    lane_count = mapping.lanes
    default_scale = mapping.total_bits // mapping.lanes // 8
    vector = _rust_algorithm_vector_type(mapping)
    if not target.use_gather_narrow:
        return _rust_algorithm_array_selected_load_impl(
            vector,
            base,
            vector_zero,
            vector_to_array,
            vector_from_array,
        )
    if selected_read is None:
        raise ValueError("Rust selected-load target has no bound gather helper")
    index_vector = f"Simd<usize, Generic<{lane_count}>>"
    return (
        f"    impl<const SCALE: u32> SelectedLoad<{vector}, SCALE> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = {base}>\n"
        f"            + super::super::detail::primitives::{selected_read.trait_name}<{index_vector}, "
        f"<usize as crate::tsl_core::BaseTypeDispatch>::Key, {default_scale}, 1>\n"
        f"            + super::super::detail::primitives::{selected_read.trait_name}<{index_vector}, "
        f"<usize as crate::tsl_core::BaseTypeDispatch>::Key, SCALE, 1>,\n"
        "    {\n"
        f"        unsafe fn load_selected(input: *const {base}, indices: *const usize)\n"
        f"            -> <{vector} as SimdVector>::RegisterType {{\n"
        "            unsafe {\n"
        "                if SCALE == 0 {\n"
        f"                    super::super::{selected_read.function_name}::<{vector}, {index_vector}, {default_scale}, 1>(\n"
        "                        input,\n"
        "                        indices,\n"
        "                    )\n"
        "                } else {\n"
        f"                    super::super::{selected_read.function_name}::<{vector}, {index_vector}, SCALE, 1>(\n"
        "                        input,\n"
        "                        indices,\n"
        "                    )\n"
        "                }\n"
        "            }\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_array_selected_load_impl(
    vector: str,
    base: str,
    vector_zero: RustAlgorithmPrimitiveFacade,
    vector_to_array: RustAlgorithmPrimitiveFacade,
    vector_from_array: RustAlgorithmPrimitiveFacade,
) -> str:
    return (
        f"    impl<const SCALE: u32> SelectedLoad<{vector}, SCALE> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = {base}>\n"
        f"            + super::super::detail::primitives::{vector_zero.trait_name}\n"
        f"            + super::super::detail::primitives::{vector_to_array.trait_name}\n"
        f"            + super::super::detail::primitives::{vector_from_array.trait_name},\n"
        "    {\n"
        f"        unsafe fn load_selected(input: *const {base}, indices: *const usize)\n"
        f"            -> <{vector} as SimdVector>::RegisterType {{\n"
        "            unsafe {\n"
        f"                let mut result = super::super::{vector_to_array.function_name}::<{vector}>(super::super::{vector_zero.function_name}::<{vector}>());\n"
        f"                let lanes = <{vector} as StaticSimdVector>::ELEMENT_COUNT;\n"
        "                let mut lane = 0usize;\n"
        "                while lane < lanes {\n"
        f"                    let ptr = crate::tsl_algorithm::selected_row_pointer::<{base}, SCALE>(\n"
        "                        input,\n"
        "                        indices.add(lane).read(),\n"
        "                    );\n"
        "                    result[lane] = ptr.read();\n"
        "                    lane += 1;\n"
        "                }\n"
        f"                super::super::{vector_from_array.function_name}::<{vector}>(&result)\n"
        "            }\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_masked_store_impls(
    targets: tuple[RustAlgorithmImplTarget, ...],
    facade: RustAlgorithmPrimitiveFacade | None,
) -> str:
    if facade is None:
        return ""
    return "\n\n".join(
        _rust_algorithm_masked_store_impl(target, facade) for target in targets
    )


def _rust_algorithm_masked_store_impl(
    target: RustAlgorithmImplTarget,
    facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = target.vector
    return (
        f"    impl<{target.type_parameters}> MaskedStore<{vector}> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = T>\n"
        f"            + super::super::detail::primitives::{facade.trait_name}<false>,\n"
        "    {\n"
        f"        unsafe fn store_mask_unaligned(\n"
        f"            mask: <{vector} as SimdVector>::MaskType,\n"
        f"            ptr: *mut T,\n"
        f"            value: <{vector} as SimdVector>::RegisterType,\n"
        "        ) {\n"
        f"            unsafe {{ super::super::{facade.function_name}::<{vector}, false>(mask, ptr, value) }}\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_compress_store_impls(
    targets: tuple[RustAlgorithmImplTarget, ...],
    facade: RustAlgorithmPrimitiveFacade | None,
) -> str:
    if facade is None:
        return ""
    return "\n\n".join(
        _rust_algorithm_compress_store_impl(target, facade) for target in targets
    )


def _rust_algorithm_compress_store_impl(
    target: RustAlgorithmImplTarget,
    facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = target.vector
    return (
        f"    impl<{target.type_parameters}> CompressStore<{vector}> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector<BaseType = T>\n"
        f"            + super::super::detail::primitives::{facade.trait_name}<false>,\n"
        "    {\n"
        "        unsafe fn compress_store(\n"
        f"            mask: <{vector} as SimdVector>::MaskType,\n"
        "            ptr: *mut T,\n"
        f"            value: <{vector} as SimdVector>::RegisterType,\n"
        "        ) {\n"
        f"            unsafe {{ super::super::{facade.function_name}::<{vector}, false>(mask, ptr, value) }}\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_mask_population_count_impls(
    targets: tuple[RustAlgorithmImplTarget, ...],
    facade: RustAlgorithmPrimitiveFacade | None,
) -> str:
    if facade is None:
        return ""
    return "\n\n".join(
        _rust_algorithm_mask_population_count_impl(target, facade)
        for target in targets
    )


def _rust_algorithm_mask_population_count_impl(
    target: RustAlgorithmImplTarget,
    facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = target.vector
    return (
        f"    impl<{target.type_parameters}> MaskPopulationCount<{vector}> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector\n"
        f"            + super::super::detail::primitives::{facade.trait_name},\n"
        "    {\n"
        f"        fn mask_population_count(mask: <{vector} as SimdVector>::MaskType) -> usize {{\n"
        f"            super::super::{facade.function_name}::<{vector}>(mask)\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_integral_mask_impls(
    targets: tuple[RustAlgorithmImplTarget, ...],
    facade: RustAlgorithmPrimitiveFacade | None,
) -> str:
    if facade is None:
        return ""
    return "\n\n".join(
        _rust_algorithm_integral_mask_impl(target, facade) for target in targets
    )


def _rust_algorithm_integral_mask_impl(
    target: RustAlgorithmImplTarget,
    facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = target.vector
    return (
        f"    impl<{target.type_parameters}> IntegralMask<{vector}> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector\n"
        f"            + super::super::detail::primitives::{facade.trait_name},\n"
        "    {\n"
        f"        fn to_integral(mask: <{vector} as SimdVector>::MaskType)\n"
        f"            -> <{vector} as SimdVector>::ImaskType {{\n"
        f"            super::super::{facade.function_name}::<{vector}>(mask)\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_mask_from_integral_impls(
    targets: tuple[RustAlgorithmImplTarget, ...],
    facade: RustAlgorithmPrimitiveFacade | None,
) -> str:
    if facade is None:
        return ""
    return "\n\n".join(
        _rust_algorithm_mask_from_integral_impl(target, facade)
        for target in targets
    )


def _rust_algorithm_mask_from_integral_impl(
    target: RustAlgorithmImplTarget,
    facade: RustAlgorithmPrimitiveFacade,
) -> str:
    vector = target.vector
    return (
        f"    impl<{target.type_parameters}> MaskFromIntegral<{vector}> for Profile\n"
        "    where\n"
        f"        {vector}: StaticSimdVector\n"
        f"            + super::super::detail::primitives::{facade.trait_name},\n"
        "    {\n"
        f"        fn to_mask(mask: <{vector} as SimdVector>::ImaskType)\n"
        f"            -> <{vector} as SimdVector>::MaskType {{\n"
        f"            super::super::{facade.function_name}::<{vector}>(mask)\n"
        "        }\n"
        "    }"
    )


def _rust_algorithm_vector_mappings(
    plan: RustAlgorithmProfilePlan,
) -> str:
    lines: list[str] = []
    for mapping in sorted(
        plan.fixed_mappings, key=lambda item: (item.base_spelling, item.lanes)
    ):
        lines.append(
            f"    impl VectorFor<Profile, {mapping.base_spelling}> "
            f"for dataparallel::Fixed<{mapping.lanes}> {{\n"
            f"        type Vec = {_rust_algorithm_vector_type(mapping)};\n"
            "    }"
        )
    for mapping in sorted(plan.native_mappings, key=lambda item: item.base_spelling):
        lines.append(
            f"    impl VectorFor<Profile, {mapping.base_spelling}> "
            "for dataparallel::Native {\n"
            f"        type Vec = {_rust_algorithm_vector_type(mapping)};\n"
            "    }"
        )
    return "\n\n".join(lines)


def rust_fixed_vector_spelling(base: str, lane_count: int) -> str:
    """Crate-external spelling of the ``Fixed<N>`` vector admitted by VectorFor.

    Consumers outside the generated ``tsl`` crate address the dataparallel
    policy and algorithm profile through their fully qualified paths.
    """

    return (
        f"<tsl::dataparallel::Fixed<{lane_count}> as "
        f"tsl::tsl_algorithm::VectorFor<tsl::profile::algo::Profile, {base}>>::Vec"
    )


def _rust_algorithm_vector_type(mapping: RustStaticVectorMapping) -> str:
    if mapping.extension_tag_spelling is None:
        return mapping.vector_spelling
    return (
        f"Simd<{mapping.base_spelling}, "
        f"super::super::{mapping.extension_tag_spelling}>"
    )


_RUST_ALGORITHM_FAMILY_ASSETS = {
    AlgorithmSemanticFamily.UTILITY: "rust_algo_utility.rs",
    AlgorithmSemanticFamily.ITERATION: "rust_algo_iteration.rs",
    AlgorithmSemanticFamily.PREDICATE: "rust_algo_predicate.rs",
    AlgorithmSemanticFamily.COUNT: "rust_algo_count.rs",
    AlgorithmSemanticFamily.SELECT: "rust_algo_select.rs",
    AlgorithmSemanticFamily.TRANSFORM: "rust_algo_transform.rs",
    AlgorithmSemanticFamily.CONSUME: "rust_algo_consume.rs",
    AlgorithmSemanticFamily.AGGREGATE: "rust_algo_aggregate.rs",
}
if tuple(_RUST_ALGORITHM_FAMILY_ASSETS) != tuple(AlgorithmSemanticFamily):
    raise ValueError("Rust algorithm assets must follow every semantic family")


__all__ = (
    "rust_algorithm_family_module",
    "rust_algorithm_module_declaration",
    "rust_algorithm_root_module",
    "rust_algorithm_support_module",
    "rust_fixed_vector_spelling",
)
