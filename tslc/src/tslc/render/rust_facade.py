"""Render the ordinary owned Rust types from the finalized facade plan."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from tslc.backend.rust_api_arms import (
    RustCuratedMethodImplementationArm,
    RustCuratedMethodKind,
    RustFacadeAssignmentOperatorArm,
    RustFacadeBitConversionDirection,
    RustFacadeBitConversionImplementationArm,
    RustFacadeCanonicalOperatorArm,
    RustFacadeConversionImplementationArm,
    RustFacadeCoreImplementationArm,
    RustFacadeEqualityImplementation,
    RustFacadeForwardingOperatorArm,
    RustFacadeGenericMaskOperatorImplementation,
    RustFacadeOperatorImplementation,
)
from tslc.backend.rust_api_model import (
    RustCuratedMethod,
    RustFacadePlan,
    RustFacadeRepresentation,
    RustFacadeReceiverKind,
    RustFacadeShape,
    RustNativeAlias,
    RustNativeAliasSelection,
)
from tslc.backend.rust_facade_public_declarations import (
    rust_bit_conversion_declaration,
    rust_curated_method_declaration,
    rust_facade_core_declaration_holes,
    rust_facade_type_declaration_holes,
    rust_numeric_cast_declaration,
)
from tslc.compiler_assets import RenderAssets
from tslc.render.rust_facade_common import (
    UNCONDITIONAL_CFG,
    FacadeItem,
    arm_selection_cfg as _arm_selection_cfg,
    lower_call_expression as _lower_call_expression,
    native_selection_cfg as _native_selection_cfg,
    selection_cfg as _selection_cfg,
)
from tslc.render.rust_facade_comprehensive import render_comprehensive_facade


@dataclass(frozen=True, slots=True)
class RustFacadeSelectionModule:
    """Facade implementations that one target selection shares."""

    name: str
    source: str


@dataclass(frozen=True, slots=True)
class RustFacadeSources:
    module: str
    selection_modules: tuple[RustFacadeSelectionModule, ...]


def rust_facade_sources(
    plan: RustFacadePlan, assets: RenderAssets
) -> RustFacadeSources:
    """Render opaque logical values without reopening lowered specializations.

    A target selection is a condition of many kilobytes that thousands of items share, so each
    selection gets one module that states it once.
    """

    comprehensive = render_comprehensive_facade(plan)
    items_by_hole = {
        "representation_impls": _representation_impls(plan),
        "facade_impls": _facade_impls(plan),
        "conversion_pair_impls": _conversion_pair_impls(plan),
        "comprehensive_private_impls": comprehensive.private_impls,
        "element_impls": _element_impls(plan),
        "curated_impls": _curated_impls(plan),
        "operator_impls": _operator_impls(plan),
        "bit_conversion_impls": _bit_conversion_impls(plan),
    }
    sources_by_cfg: dict[str, list[str]] = {}
    for items in items_by_hole.values():
        for item in items:
            if item.cfg != UNCONDITIONAL_CFG:
                sources_by_cfg.setdefault(item.cfg, []).append(item.source)
    names_by_cfg = {
        cfg: f"selection_{index:02d}" for index, cfg in enumerate(sources_by_cfg)
    }
    module = assets.fill(
        "rust_facade.rs.tmpl",
        **rust_facade_type_declaration_holes(),
        **rust_facade_core_declaration_holes(),
        **{
            hole: _unconditional_sources(items)
            for hole, items in items_by_hole.items()
        },
        selection_modules="\n\n".join(
            f"#[cfg({cfg})]\nmod {name};" for cfg, name in names_by_cfg.items()
        ),
        comprehensive_private_traits=comprehensive.private_traits,
        comprehensive_items=comprehensive.public_items,
        conversion_methods=_conversion_methods(plan),
        array_from_impls=_array_from_impls(plan),
    )
    return RustFacadeSources(
        module=module,
        selection_modules=tuple(
            RustFacadeSelectionModule(
                name=names_by_cfg[cfg],
                source=assets.fill(
                    "rust_facade_selection.rs.tmpl", items="\n\n".join(sources)
                ),
            )
            for cfg, sources in sources_by_cfg.items()
        ),
    )


def _unconditional_sources(items: Iterable[FacadeItem]) -> str:
    return "\n\n".join(
        item.source for item in items if item.cfg == UNCONDITIONAL_CFG
    )


def _representation_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return tuple(
        _representation_impl(shape, representation)
        for shape in plan.shapes
        for representation in shape.representations
    )


def _representation_impl(
    shape: RustFacadeShape,
    representation: RustFacadeRepresentation,
) -> FacadeItem:
    descriptor = representation.vector_descriptor
    source = "\n".join(
        (
            f"impl private::Representation<{shape.lanes}> "
            f"for {shape.base_spelling} {{",
            "    type Vector = "
            f"<{descriptor} as crate::tsl_core::SimdVector>::RegisterType;",
            "    type Mask = "
            f"<{descriptor} as crate::tsl_core::SimdVector>::MaskType;",
            "}",
        )
    )
    return FacadeItem(source, _selection_cfg(representation))


def _element_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return tuple(
        _element_impl(alias, selection)
        for alias in plan.native_aliases
        for selection in alias.selections
    )


def _element_impl(
    alias: RustNativeAlias,
    selection: RustNativeAliasSelection,
) -> FacadeItem:
    cfg = _native_selection_cfg(selection)
    vector = f"Simd<{alias.base_spelling}, {selection.lanes}>"
    mask = f"Mask<{alias.base_spelling}, {selection.lanes}>"
    source = "\n".join(
        (
            f"impl private::SealedElement for {alias.base_spelling} {{}}",
            f"impl SimdElement for {alias.base_spelling} {{",
            f"    type NativeSimd = {vector};",
            f"    type NativeMask = {mask};",
            "}",
        )
    )
    return FacadeItem(source, cfg)


def _facade_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return tuple(_facade_impl(arm) for arm in plan.core_implementation_arms)


def _facade_impl(
    arm: RustFacadeCoreImplementationArm,
) -> FacadeItem:
    shape = arm.shape
    calls = {item.role: item.call for item in arm.calls}

    def invoke(name: str) -> str:
        return _lower_call_expression(calls[name])

    source = "\n".join(
        (
            f"impl private::FacadeOps<{shape.lanes}> for {shape.base_spelling} {{",
            "    #[inline]",
            "    fn vector_splat(value: Self) -> Self::Vector {",
            f"        {invoke('vector_splat')}",
            "    }",
            "",
            "    #[inline]",
            f"    fn vector_from_array(values: [Self; {shape.lanes}]) -> Self::Vector {{",
            "        let values = crate::tsl_core::ArrayStorage::from_array(values);",
            f"        {invoke('vector_from_array')}",
            "    }",
            "",
            "    #[inline]",
            f"    fn vector_to_array(value: Self::Vector) -> [Self; {shape.lanes}] {{",
            f"        {invoke('vector_to_array')}.into_array()",
            "    }",
            "",
            "    #[inline]",
            "    fn vector_zero() -> Self::Vector {",
            f"        {invoke('vector_zero')}",
            "    }",
            "",
            "    #[inline]",
            "    unsafe fn extract_lane(value: Self::Vector, index: usize) -> Self {",
            "        // SAFETY: forwarded from the private facade boundary.",
            f"        unsafe {{ {invoke('extract_lane')} }}",
            "    }",
            "",
            "    #[inline]",
            (
                "    unsafe fn insert_lane(value: Self::Vector, index: usize, "
                "lane: Self) -> Self::Vector {"
            ),
            "        // SAFETY: forwarded from the private facade boundary.",
            f"        unsafe {{ {invoke('insert_lane')} }}",
            "    }",
            "",
            "    #[inline]",
            "    unsafe fn load(source: *const Self) -> Self::Vector {",
            "        // SAFETY: forwarded from the private facade boundary.",
            f"        unsafe {{ {invoke('load')} }}",
            "    }",
            "",
            "    #[inline]",
            "    unsafe fn store(destination: *mut Self, value: Self::Vector) {",
            "        // SAFETY: forwarded from the private facade boundary.",
            (
                "        unsafe { "
                f"{invoke('store')}"
                " }"
            ),
            "    }",
            "",
            "    #[inline]",
            "    fn mask_false() -> Self::Mask {",
            f"        {invoke('mask_false')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_true() -> Self::Mask {",
            f"        {invoke('mask_true')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_from_bitmask(bits: u64) -> Self::Mask {",
            f"        {invoke('mask_from_bitmask')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_to_bitmask(value: Self::Mask) -> u64 {",
            f"        {invoke('mask_to_bitmask')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_test(value: Self::Mask, index: usize) -> bool {",
            (
                "        let bits = "
                f"{invoke('mask_to_integral_for_test')};"
            ),
            f"        {invoke('integral_mask_test')} != 0",
            "    }",
            "",
            "    #[inline]",
            "    unsafe fn mask_set(value: Self::Mask, index: usize, active: bool) -> Self::Mask {",
            "        // SAFETY: forwarded from the private facade boundary.",
            f"        unsafe {{ {invoke('mask_set_lane')} }}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_count(value: Self::Mask) -> usize {",
            f"        {invoke('mask_population_count')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_and(left: Self::Mask, right: Self::Mask) -> Self::Mask {",
            f"        {invoke('mask_and')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_or(left: Self::Mask, right: Self::Mask) -> Self::Mask {",
            f"        {invoke('mask_or')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_xor(left: Self::Mask, right: Self::Mask) -> Self::Mask {",
            f"        {invoke('mask_xor')}",
            "    }",
            "",
            "    #[inline]",
            "    fn mask_not(value: Self::Mask) -> Self::Mask {",
            f"        {invoke('mask_not')}",
            "    }",
            "}",
        )
    )
    return FacadeItem(source, _arm_selection_cfg(arm.selection))


def _conversion_methods(plan: RustFacadePlan) -> str:
    if not any(
        method.kind is RustCuratedMethodKind.NUMERIC_CAST
        for method in plan.curated_methods
    ):
        return ""
    declaration = rust_numeric_cast_declaration()
    return "\n".join(
        (
            "    /// Numerically converts each lane while preserving the lane count.",
            *(_indent(attribute, 4) for attribute in declaration.attributes),
            _indent(declaration.render_definition_head(), 4),
            "        Simd {",
            (
                "            value: <T as private::ConvertTo<U, N>>::"
                "convert(self.value),"
            ),
            "        }",
            "    }",
        )
    )


def _conversion_pair_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return tuple(
        _conversion_pair_impl(method, arm)
        for method in plan.curated_methods
        if method.kind is RustCuratedMethodKind.NUMERIC_CAST
        for arm in method.conversion_implementation_arms
    )


def _conversion_pair_impl(
    method: RustCuratedMethod,
    arm: RustFacadeConversionImplementationArm,
) -> FacadeItem:
    source_shape = arm.source_shape
    target_shape = arm.target_shape
    call = _lower_call_expression(arm.call)
    if method.lower_call_unsafe:
        call = f"unsafe {{ {call} }}"
    source = "\n".join(
        (
            (
                f"impl private::ConvertTo<{target_shape.base_spelling}, "
                f"{source_shape.lanes}> for {source_shape.base_spelling} {{"
            ),
            "    #[inline]",
            (
                "    fn convert(value: Self::Vector) -> "
                f"<{target_shape.base_spelling} as "
                f"private::Representation<{source_shape.lanes}>>::Vector {{"
            ),
            *(
                (
                    "        // SAFETY: source and target facade shapes have the "
                    "same logical lane count.",
                )
                if method.lower_call_unsafe
                else ()
            ),
            f"        {call}",
            "    }",
            "}",
        )
    )
    return FacadeItem(source, _arm_selection_cfg(arm.selection))


def _curated_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return (
        *(
            _curated_method_impl(method, arm)
            for method in plan.curated_methods
            for arm in method.implementation_arms
        ),
        *(
            FacadeItem(block)
            for implementation in plan.equality_implementations
            for block in _equality_impls(implementation)
        ),
    )


def _curated_method_impl(
    method: RustCuratedMethod,
    arm: RustCuratedMethodImplementationArm,
) -> FacadeItem:
    shape = arm.shape
    vector = f"Simd<{shape.base_spelling}, {shape.lanes}>"
    mask = f"Mask<{shape.base_spelling}, {shape.lanes}>"
    call = _lower_call_expression(arm.call)
    declaration = rust_curated_method_declaration(method, arm)
    if method.kind is RustCuratedMethodKind.SELECTION:
        source = "\n".join(
            (
                f"impl {mask} {{",
                "    /// Selects `true_values` on active lanes.",
                *(_indent(attribute, 4) for attribute in declaration.attributes),
                _indent(declaration.render_definition_head(), 4),
                f"        Simd::<{shape.base_spelling}, {shape.lanes}> {{",
                f"            value: {call},",
                "        }",
                "    }",
                "}",
            )
        )
        return FacadeItem(source, _arm_selection_cfg(arm.selection))
    source = "\n".join(
        (
            f"impl {vector} {{",
            "    /// Compares corresponding lanes.",
            *(_indent(attribute, 4) for attribute in declaration.attributes),
            _indent(declaration.render_definition_head(), 4),
            f"        Mask::<{shape.base_spelling}, {shape.lanes}> {{",
            f"            value: {call},",
            "        }",
            "    }",
            "}",
        )
    )
    return FacadeItem(source, _arm_selection_cfg(arm.selection))


def _equality_impls(
    implementation: RustFacadeEqualityImplementation,
) -> tuple[str, ...]:
    shape = implementation.shape
    vector = f"Simd<{shape.base_spelling}, {shape.lanes}>"
    partial_eq = "\n".join(
        (
            f"impl PartialEq for {vector} {{",
            "    #[inline]",
            "    fn eq(&self, other: &Self) -> bool {",
            (
                f"        (*self).{implementation.method_name}"
                "(*other).all()"
            ),
            "    }",
            "}",
        )
    )
    return (
        partial_eq,
        *((f"impl Eq for {vector} {{}}",) if implementation.implements_eq else ()),
    )


def _operator_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return (
        *(
            FacadeItem(block)
            for trait in plan.trait_implementations
            if trait.generic_mask_implementation is not None
            for block in _generic_mask_operator_blocks(
                trait.generic_mask_implementation
            )
        ),
        *(
            item
            for trait in plan.trait_implementations
            for implementation in trait.implementations
            for item in _operator_implementation_items(implementation)
        ),
    )


def _generic_mask_operator_blocks(
    implementation: RustFacadeGenericMaskOperatorImplementation,
) -> tuple[str, ...]:
    return (
        _generic_mask_canonical_operator(implementation),
        *(
            _generic_mask_forwarding_operator(implementation, arm)
            for arm in implementation.forwarding_arms
        ),
        *(
            _generic_mask_assignment_operator(implementation, arm)
            for arm in implementation.assignment_arms
        ),
    )


def _generic_mask_canonical_operator(
    implementation: RustFacadeGenericMaskOperatorImplementation,
) -> str:
    value_type = "Mask<T, N>"
    trait_use = (
        implementation.trait_path
        if implementation.rhs_type is None
        else f"{implementation.trait_path}<{implementation.rhs_type}>"
    )
    if implementation.rhs_type is None:
        signature = (
            f"    fn {implementation.method_name}(self) -> Self::Output {{"
        )
        arguments = "self.value"
    else:
        signature = (
            f"    fn {implementation.method_name}"
            f"(self, rhs: {implementation.rhs_type}) -> Self::Output {{"
        )
        arguments = "self.value, rhs.value"
    return "\n".join(
        (
            f"impl<T, const N: usize> {trait_use} for {value_type}",
            "where",
            "    T: SupportedSimd<N>,",
            "{",
            "    type Output = Self;",
            "",
            "    #[inline]",
            signature,
            "        Self {",
            (
                "            value: <T as private::FacadeOps<N>>::"
                f"{implementation.facade_method_name}({arguments}),"
            ),
            "        }",
            "    }",
            "}",
        )
    )


def _generic_mask_forwarding_operator(
    implementation: RustFacadeGenericMaskOperatorImplementation,
    arm: RustFacadeForwardingOperatorArm,
) -> str:
    value_type = "Mask<T, N>"
    if arm.rhs_type is None:
        return "\n".join(
            (
                (
                    f"impl<T, const N: usize> {implementation.trait_path} "
                    f"for {arm.self_type}"
                ),
                "where",
                "    T: SupportedSimd<N>,",
                "{",
                f"    type Output = {value_type};",
                "",
                "    #[inline]",
                (
                    f"    fn {implementation.method_name}"
                    "(self) -> Self::Output {"
                ),
                (
                    f"        <{value_type} as "
                    f"{implementation.trait_path}>::"
                    f"{implementation.method_name}({arm.self_value})"
                ),
                "    }",
                "}",
            )
        )
    assert arm.owned_rhs_type is not None
    assert arm.rhs_value is not None
    return "\n".join(
        (
            (
                f"impl<T, const N: usize> "
                f"{implementation.trait_path}<{arm.rhs_type}> "
                f"for {arm.self_type}"
            ),
            "where",
            "    T: SupportedSimd<N>,",
            "{",
            f"    type Output = {value_type};",
            "",
            "    #[inline]",
            (
                f"    fn {implementation.method_name}"
                f"(self, rhs: {arm.rhs_type}) -> Self::Output {{"
            ),
            (
                f"        <{value_type} as "
                f"{implementation.trait_path}<{arm.owned_rhs_type}>>::"
                f"{implementation.method_name}"
                f"({arm.self_value}, {arm.rhs_value})"
            ),
            "    }",
            "}",
        )
    )


def _generic_mask_assignment_operator(
    implementation: RustFacadeGenericMaskOperatorImplementation,
    arm: RustFacadeAssignmentOperatorArm,
) -> str:
    value_type = "Mask<T, N>"
    return "\n".join(
        (
            (
                f"impl<T, const N: usize> "
                f"{arm.trait_path}<{arm.rhs_type}> for {value_type}"
            ),
            "where",
            "    T: SupportedSimd<N>,",
            "{",
            "    #[inline]",
            f"    fn {arm.method_name}(&mut self, rhs: {arm.rhs_type}) {{",
            (
                f"        *self = <{value_type} as "
                f"{implementation.trait_path}<{arm.owned_rhs_type}>>::"
                f"{implementation.method_name}(*self, {arm.rhs_value});"
            ),
            "    }",
            "}",
        )
    )


def _operator_implementation_items(
    implementation: RustFacadeOperatorImplementation,
) -> tuple[FacadeItem, ...]:
    return (
        *(
            _canonical_operator_impl(implementation, arm)
            for arm in implementation.canonical_arms
        ),
        *(
            FacadeItem(_forwarding_operator_impl(implementation, arm))
            for arm in implementation.forwarding_arms
        ),
        *(
            FacadeItem(_assignment_operator_impl(implementation, arm))
            for arm in implementation.assignment_arms
        ),
    )


def _canonical_operator_impl(
    implementation: RustFacadeOperatorImplementation,
    arm: RustFacadeCanonicalOperatorArm,
) -> FacadeItem:
    value_type = _operator_value_type(implementation)
    trait_use = (
        implementation.trait_path
        if implementation.rhs_type is None
        else f"{implementation.trait_path}<{implementation.rhs_type}>"
    )
    tracking = (
        ("    #[track_caller]",)
        if implementation.track_caller
        else ()
    )
    if implementation.rhs_type is None:
        signature = (
            f"    fn {implementation.method_name}(self) -> Self::Output {{"
        )
    else:
        signature = (
            f"    fn {implementation.method_name}"
            f"(self, rhs: {implementation.rhs_type}) -> Self::Output {{"
        )
    source = "\n".join(
        (
            f"impl {trait_use} for {value_type} {{",
            "    type Output = Self;",
            "",
            "    #[inline]",
            *tracking,
            signature,
            "        Self {",
            f"            value: {_lower_call_expression(arm.call)},",
            "        }",
            "    }",
            "}",
        )
    )
    return FacadeItem(source, _arm_selection_cfg(arm.selection))


def _forwarding_operator_impl(
    implementation: RustFacadeOperatorImplementation,
    arm: RustFacadeForwardingOperatorArm,
) -> str:
    value_type = _operator_value_type(implementation)
    tracking = (
        ("    #[track_caller]",)
        if implementation.track_caller
        else ()
    )
    if arm.rhs_type is None:
        return "\n".join(
            (
                f"impl {implementation.trait_path} for {arm.self_type} {{",
                f"    type Output = {value_type};",
                "",
                "    #[inline]",
                *tracking,
                (
                    f"    fn {implementation.method_name}"
                    "(self) -> Self::Output {"
                ),
                (
                    f"        <{value_type} as "
                    f"{implementation.trait_path}>::"
                    f"{implementation.method_name}({arm.self_value})"
                ),
                "    }",
                "}",
            )
        )
    assert arm.owned_rhs_type is not None
    assert arm.rhs_value is not None
    return "\n".join(
        (
            (
                f"impl {implementation.trait_path}<{arm.rhs_type}> "
                f"for {arm.self_type} {{"
            ),
            f"    type Output = {value_type};",
            "",
            "    #[inline]",
            *tracking,
            (
                f"    fn {implementation.method_name}"
                f"(self, rhs: {arm.rhs_type}) -> Self::Output {{"
            ),
            (
                f"        <{value_type} as "
                f"{implementation.trait_path}<{arm.owned_rhs_type}>>::"
                f"{implementation.method_name}"
                f"({arm.self_value}, {arm.rhs_value})"
            ),
            "    }",
            "}",
        )
    )


def _assignment_operator_impl(
    implementation: RustFacadeOperatorImplementation,
    arm: RustFacadeAssignmentOperatorArm,
) -> str:
    value_type = _operator_value_type(implementation)
    tracking = (
        ("    #[track_caller]",)
        if implementation.track_caller
        else ()
    )
    return "\n".join(
        (
            f"impl {arm.trait_path}<{arm.rhs_type}> for {value_type} {{",
            "    #[inline]",
            *tracking,
            f"    fn {arm.method_name}(&mut self, rhs: {arm.rhs_type}) {{",
            (
                f"        *self = <{value_type} as "
                f"{implementation.trait_path}<{arm.owned_rhs_type}>>::"
                f"{implementation.method_name}(*self, {arm.rhs_value});"
            ),
            "    }",
            "}",
        )
    )


def _operator_value_type(
    implementation: RustFacadeOperatorImplementation,
) -> str:
    owner = (
        "Simd"
        if implementation.receiver_kind is RustFacadeReceiverKind.VECTOR
        else "Mask"
    )
    shape = implementation.shape
    return f"{owner}<{shape.base_spelling}, {shape.lanes}>"


def _bit_conversion_impls(plan: RustFacadePlan) -> tuple[FacadeItem, ...]:
    return tuple(
        _bit_method_impl(arm)
        for conversion in plan.bit_conversions
        for arm in conversion.implementation_arms
    )


def _bit_method_impl(
    arm: RustFacadeBitConversionImplementationArm,
) -> FacadeItem:
    float_shape = arm.float_shape
    bits_shape = arm.bits_shape
    float_vector = f"Simd<{float_shape.base_spelling}, {float_shape.lanes}>"
    bits_vector = f"Simd<{bits_shape.base_spelling}, {bits_shape.lanes}>"
    to_bits = arm.direction is RustFacadeBitConversionDirection.TO_BITS
    declaration = rust_bit_conversion_declaration(arm)
    source = "\n".join(
        (
            f"impl {float_vector} {{",
            "    /// Reinterprets the same-width lane bit patterns.",
            *(_indent(attribute, 4) for attribute in declaration.attributes),
            _indent(declaration.render_definition_head(), 4),
            (
                f"        Simd::<{bits_shape.base_spelling}, {bits_shape.lanes}> {{"
                if to_bits
                else "        Self {"
            ),
            f"            value: {_lower_call_expression(arm.conversion.call)},",
            "        }",
            "    }",
            "}",
        )
    )
    return FacadeItem(source, _arm_selection_cfg(arm.conversion.selection))


def _array_from_impls(plan: RustFacadePlan) -> str:
    blocks: list[str] = []
    for shape in plan.shapes:
        vector = f"Simd<{shape.base_spelling}, {shape.lanes}>"
        array = f"[{shape.base_spelling}; {shape.lanes}]"
        mask = f"Mask<{shape.base_spelling}, {shape.lanes}>"
        mask_array = f"[bool; {shape.lanes}]"
        blocks.extend(
            (
                "\n".join(
                    (
                        f"impl From<{vector}> for {array} {{",
                        "    #[inline]",
                        f"    fn from(value: {vector}) -> Self {{",
                        "        value.to_array()",
                        "    }",
                        "}",
                    )
                ),
                "\n".join(
                    (
                        f"impl From<{mask}> for {mask_array} {{",
                        "    #[inline]",
                        f"    fn from(value: {mask}) -> Self {{",
                        "        value.to_array()",
                        "    }",
                        "}",
                    )
                ),
            )
        )
    return "\n\n".join(blocks)


def _indent(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(f"{prefix}{line}" if line else "" for line in text.splitlines())


__all__ = (
    "RustFacadeSelectionModule",
    "RustFacadeSources",
    "rust_facade_sources",
)
