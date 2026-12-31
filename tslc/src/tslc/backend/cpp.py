"""C++ backend: render a primitive as primary template + simd<> specializations + wrapper."""

from __future__ import annotations

from dataclasses import dataclass

from tslc.backend.cpp_compiler_capabilities import cpp_compiler_capability
from tslc.backend.checked_api import (
    CheckedConditionPlan,
    applicable_checked_api_plan,
)
from tslc.backend.cpp_checked_api import CppCheckedApiPlan, plan_cpp_checked_api
from tslc.backend.cpp_documentation import (
    cpp_dataparallel_facade_doc,
    cpp_doc as _cpp_doc,
    cpp_register_doc as _cpp_register_doc,
    cpp_target_register_doc as _cpp_target_register_doc,
)
from tslc.backend.cpp_public_declarations import (
    CppPublicDeclaration,
    CppPublicParameter,
    CppTemplateParameter,
    cpp_constraint_parameter,
    cpp_type_parameter,
    cpp_value_parameter,
)
from tslc.backend.precondition_error_rendering import cpp_precondition_error
from tslc.backend.primitive_facade import (
    DataparallelPrimitiveFacade,
    DataparallelPrimitiveFacadeKind,
    classify_dataparallel_primitive_facade,
)
from tslc.backend.primitive_rendering import body_for as _body_for
from tslc.backend.primitive_rendering import variant_names as _variant_names
from tslc.backend.processor_choice import tailored_variants
from tslc.backend.cpp_processor import cpp_processor_condition
from tslc.backend.public_declarations import (
    PublicDeclarationKind,
    PublicDeclarationStability,
)
from tslc.backend.signature_types import CPP_SIGNATURE_TYPES
from tslc.catalog.preconditions import PreconditionErrorKind, PreconditionKind
from tslc.catalog.semantics import (
    COMPARE_EQUAL_REQUIREMENT,
    COMPARE_LESS_REQUIREMENT,
    MASK_ALL_FALSE_REQUIREMENT,
    MASK_AND_REQUIREMENT,
    MASK_POPULATION_COUNT_REQUIREMENT,
    MASK_SET_LANE_REQUIREMENT,
    RUNTIME_LANE_EXTRACT_REQUIREMENT,
    VECTOR_SPLAT_REQUIREMENT,
    VECTOR_TO_ARRAY_REQUIREMENT,
    VECTOR_ZERO_REQUIREMENT,
    PrimitiveProviderRequirement,
)
from tslc.catalog.memory import (
    MemoryAccess,
    MemoryAddressing,
    MemoryIndexedLaneExtent,
    MemoryPayloadExtent,
)
from tslc.catalog.model import IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER
from tslc.lower.lowerer import (
    LoweredArithmeticPrecondition,
    LoweredArithmeticPreconditionKind,
    LoweredSpecialization,
    LoweredTypeParam,
    effective_param_types,
    varying_positions,
)
from tslc.lower.implementation_state import (
    ImplementationState,
    combine_implementation_states,
)
from tslc.support_policy import DEFAULT_SUPPORT_POLICY


def _cpp_variant_names(
    specializations: tuple[LoweredSpecialization, ...]
) -> tuple[str, ...]:
    return _variant_names(
        tuple(
            branch
            for specialization in specializations
            for branch in specialization.compiler_branches
        )
    )


def _cpp_compiler_condition(
    specialization: LoweredSpecialization,
) -> str | None:
    macros = tuple(
        cpp_compiler_capability(capability_id).condition_macro
        for capability_id in sorted(
            specialization.required_compiler_capabilities
        )
    )
    return " && ".join(macros) if macros else None


def _cpp_compiler_diagnostic(
    specializations: tuple[LoweredSpecialization, ...],
) -> str:
    capability_ids = sorted(
        {
            capability_id
            for specialization in specializations
            for capability_id in specialization.required_compiler_capabilities
        }
    )
    return "; ".join(
        cpp_compiler_capability(capability_id).diagnostic
        for capability_id in capability_ids
    )


def _cpp_precondition_error(error: PreconditionErrorKind) -> str:
    return cpp_precondition_error(error)


def _cpp_checked_failure(
    condition: CheckedConditionPlan,
    plan: CppCheckedApiPlan,
    *,
    indent: str,
    error_expression: str | None = None,
) -> str:
    error = error_expression or _cpp_precondition_error(condition.error)
    if not plan.has_value_result:
        return f"{indent}return {error};"
    if plan.failure_placeholder_expression is None:
        raise ValueError("C++ checked value result requires a failure placeholder")
    return (
        f"{indent}{plan.error_parameter_name} = {error};\n"
        f"{indent}return {plan.failure_placeholder_expression};"
    )


def _cpp_provider_name(
    owner: CheckedConditionPlan | CppCheckedApiPlan,
    requirement: PrimitiveProviderRequirement,
) -> str:
    name = owner.provider_name(requirement)
    if name is None:
        raise ValueError(
            f"C++ checked plan has no provider for {requirement.operation.value!r}"
        )
    return name


def _cpp_shift_count_condition(
    condition: CheckedConditionPlan,
    plan: CppCheckedApiPlan,
) -> str:
    """Check a scalar or per-lane count; both share one overloaded wrapper.

    A fixed vector applies the scalar rule to every lane. A scalable vector has no array
    form, so it compares all lanes at once."""

    count = condition.parameter_name
    lines = [
        "    bool in_range = true;",
        "    if constexpr (decltype(::tsl::detail::is_scalar_argument<Vec>("
        f"{count}, 0))::value) {{",
        "        in_range = ::tsl::detail::scalar_shift_count_in_range<Vec>("
        f"{count});",
    ]
    to_array = condition.provider_name(VECTOR_TO_ARRAY_REQUIREMENT)
    if to_array is not None:
        lines.extend(
            (
                "    } else if constexpr (Vec::has_static_lane_count_v) {",
                f"        auto const counts = ::tsl::{to_array}<Vec>({count});",
                "        for (std::size_t lane = 0; lane < Vec::lane_count(); ++lane) {",
                "            in_range &= ::tsl::detail::scalar_shift_count_in_range<Vec>("
                "counts[lane]);",
                "        }",
            )
        )
    if condition.provider_name(COMPARE_LESS_REQUIREMENT) is not None:
        splat = _cpp_provider_name(condition, VECTOR_SPLAT_REQUIREMENT)
        zero = _cpp_provider_name(condition, VECTOR_ZERO_REQUIREMENT)
        less = _cpp_provider_name(condition, COMPARE_LESS_REQUIREMENT)
        population = _cpp_provider_name(condition, MASK_POPULATION_COUNT_REQUIREMENT)
        lines.extend(
            (
                "    } else {",
                f"        auto const below_width = ::tsl::{less}<Vec>({count}, "
                f"::tsl::{splat}<Vec>(",
                "            static_cast<typename Vec::base_type>("
                "8 * sizeof(typename Vec::base_type))));",
                f"        in_range = ::tsl::{population}<Vec>(below_width) == "
                "Vec::lane_count();",
                "        if constexpr (std::is_signed_v<typename Vec::base_type>) {",
                f"            auto const negative = ::tsl::{less}<Vec>({count}, "
                f"::tsl::{zero}<Vec>());",
                f"            in_range &= ::tsl::{population}<Vec>(negative) == 0;",
                "        }",
            )
        )
    lines.extend(
        (
            "    }",
            "    if (!in_range) {",
            _cpp_checked_failure(condition, plan, indent="        "),
            "    }",
        )
    )
    return "\n".join(lines)


def _cpp_checked_condition(
    condition: CheckedConditionPlan,
    plan: CppCheckedApiPlan,
) -> str:
    if condition.kind is PreconditionKind.LANE_INDEX_IN_RANGE:
        return (
            f"    if ({condition.parameter_name} >= Vec::lane_count()) {{\n"
            f"{_cpp_checked_failure(condition, plan, indent='        ')}\n"
            "    }"
        )
    if condition.kind is PreconditionKind.EQUAL_LANE_COUNT:
        if plan.result_vector_type_name is None:
            raise ValueError("C++ equal-lane-count check has no result vector type")
        return (
            "    if (Vec::lane_count() != "
            f"{plan.result_vector_type_name}::lane_count()) {{\n"
            f"{_cpp_checked_failure(condition, plan, indent='        ')}\n"
            "    }"
        )
    if condition.kind is PreconditionKind.SHIFT_COUNT_IN_RANGE:
        return _cpp_shift_count_condition(condition, plan)
    if condition.kind is not PreconditionKind.ACTIVE_DIVISOR_NONZERO:
        if condition.kind is PreconditionKind.CONTIGUOUS_MEMORY_EXTENT:
            if (
                plan.memory_parameter_name is None
                or plan.required_extent_expression is None
            ):
                raise ValueError("C++ checked extent has no finalized range plan")
            return (
                f"    if ({plan.memory_parameter_name}.size() < "
                f"{plan.required_extent_expression}) {{\n"
                f"{_cpp_checked_failure(condition, plan, indent='        ')}\n"
                "    }"
            )
        if condition.kind is PreconditionKind.SELECTED_MEMORY_ALIGNMENT:
            if (
                plan.memory_parameter_name is None
                or plan.required_alignment_expression is None
                or plan.alignment_parameter_name is None
            ):
                raise ValueError("C++ checked alignment has no finalized range plan")
            active_guard = (
                ""
                if condition.memory_addressing is not MemoryAddressing.COMPACTED
                else (
                    f"(::tsl::{_cpp_provider_name(plan, MASK_POPULATION_COUNT_REQUIREMENT)}<Vec>("
                    f"{condition.mask_parameter_name}) != 0) && "
                )
            )
            if (
                condition.memory_addressing is MemoryAddressing.COMPACTED
                and condition.mask_parameter_name is None
            ):
                raise ValueError(
                    "C++ checked compacted alignment has no mask binding"
                )
            return (
                f"    if constexpr ({plan.alignment_parameter_name}) {{\n"
                f"        if ({active_guard}(reinterpret_cast<std::uintptr_t>("
                f"{plan.memory_parameter_name}.data()) % "
                f"{plan.required_alignment_expression}) != 0) {{\n"
                f"{_cpp_checked_failure(condition, plan, indent='            ')}\n"
                "        }\n"
                "    }"
            )
        if condition.kind is PreconditionKind.INDEXED_MEMORY_ADDRESS_VALID:
            if (
                plan.memory_parameter_name is None
                or plan.index_type_parameter_name is None
                or condition.index_parameter_name is None
                or condition.scale_parameter_name is None
                or condition.memory_indexed_lane_extent is None
            ):
                raise ValueError("C++ checked indexed memory plan is incomplete")
            extract_lane = _cpp_provider_name(
                condition, RUNTIME_LANE_EXTRACT_REQUIREMENT
            )
            index_type = plan.index_type_parameter_name
            if (
                condition.memory_indexed_lane_extent
                is MemoryIndexedLaneExtent.VECTOR
            ):
                invalid_lane_extent = (
                    f"{index_type}::lane_count() < Vec::lane_count()"
                )
                accessed_lanes = "Vec::lane_count()"
            elif (
                condition.memory_indexed_lane_extent
                is MemoryIndexedLaneExtent.INDEX_VECTOR
            ):
                invalid_lane_extent = (
                    f"{index_type}::lane_count() > Vec::lane_count()"
                )
                accessed_lanes = f"{index_type}::lane_count()"
            else:  # pragma: no cover - closed enum, guarded above
                raise AssertionError("unknown indexed memory lane extent")
            active = "true"
            active_setup: tuple[str, ...] = ()
            if condition.mask_parameter_name is not None:
                mask_false = _cpp_provider_name(
                    condition, MASK_ALL_FALSE_REQUIREMENT
                )
                set_mask_lane = _cpp_provider_name(
                    condition, MASK_SET_LANE_REQUIREMENT
                )
                mask_and = _cpp_provider_name(condition, MASK_AND_REQUIREMENT)
                population = _cpp_provider_name(
                    condition, MASK_POPULATION_COUNT_REQUIREMENT
                )
                active_setup = (
                    "            auto const __tsl_lane_mask = "
                    f"::tsl::{set_mask_lane}<Vec>(",
                    f"                ::tsl::{mask_false}<Vec>(), __tsl_lane, 1);",
                    "            auto const __tsl_active = "
                    f"::tsl::{population}<Vec>(",
                    f"                ::tsl::{mask_and}<Vec>("
                    f"{condition.mask_parameter_name}, __tsl_lane_mask)) != 0;",
                )
                active = "__tsl_active"
            return "\n".join(
                (
                    "    {",
                    f"        if ({invalid_lane_extent}) {{",
                    _cpp_checked_failure(
                        condition,
                        plan,
                        indent="            ",
                    ),
                    "        }",
                    "        for (std::size_t __tsl_lane = 0; "
                    f"__tsl_lane < {accessed_lanes}; ++__tsl_lane) {{",
                    *active_setup,
                    f"            if ({active}) {{",
                    "                auto const __tsl_index = "
                    f"::tsl::{extract_lane}<{index_type}>("
                    f"{condition.index_parameter_name}, __tsl_lane);",
                    "                auto const __tsl_error = "
                    "::tsl::detail::indexed_memory_address_error<"
                    "typename Vec::base_type>(",
                    "                    __tsl_index, "
                    f"{condition.scale_parameter_name}, "
                    f"{plan.memory_parameter_name}.size());",
                    "                if (__tsl_error != "
                    "::tsl::precondition_error::none) {",
                    _cpp_checked_failure(
                        condition,
                        plan,
                        indent="                    ",
                        error_expression="__tsl_error",
                    ),
                    "                }",
                    "            }",
                    "        }",
                    "    }",
                )
            )
        if condition.kind is PreconditionKind.COMPACTED_MEMORY_EXTENT:
            if (
                plan.memory_parameter_name is None
                or condition.mask_parameter_name is None
            ):
                raise ValueError("C++ checked compacted memory plan is incomplete")
            population = _cpp_provider_name(
                condition, MASK_POPULATION_COUNT_REQUIREMENT
            )
            return (
                f"    if ({plan.memory_parameter_name}.size() < "
                f"::tsl::{population}<Vec>("
                f"{condition.mask_parameter_name})) {{\n"
                f"{_cpp_checked_failure(condition, plan, indent='        ')}\n"
                "    }"
            )
        raise ValueError(f"unsupported C++ checked condition {condition.kind.value!r}")
    zero = _cpp_provider_name(condition, VECTOR_ZERO_REQUIREMENT)
    equal = _cpp_provider_name(condition, COMPARE_EQUAL_REQUIREMENT)
    population = _cpp_provider_name(
        condition, MASK_POPULATION_COUNT_REQUIREMENT
    )
    lines = [
        "    if constexpr (std::is_integral_v<typename Vec::base_type>) {",
        f"        auto zero_divisors = ::tsl::{equal}<Vec>(",
        f"            {condition.parameter_name}, ::tsl::{zero}<Vec>());",
    ]
    checked_mask = "zero_divisors"
    if condition.mask_parameter_name is not None:
        mask_and = _cpp_provider_name(condition, MASK_AND_REQUIREMENT)
        lines.extend(
            (
                f"        auto active_zero_divisors = ::tsl::{mask_and}<Vec>(",
                f"            {condition.mask_parameter_name}, zero_divisors);",
            )
        )
        checked_mask = "active_zero_divisors"
    lines.extend(
        (
            f"        if (::tsl::{population}<Vec>({checked_mask}) != 0) {{",
            _cpp_checked_failure(condition, plan, indent="            "),
            "        }",
            "    }",
        )
    )
    return "\n".join(lines)


def _cpp_body_text(
    specialization: LoweredSpecialization,
    variant_name: str | None,
) -> str | None:
    branches = specialization.compiler_branches
    rendered = tuple(
        (branch, selected_body.render())
        for branch in branches
        if (selected_body := _body_for(branch, variant_name)) is not None
    )
    if not rendered:
        return None
    if len(rendered) == 1:
        branch, body_text = rendered[0]
        condition = _cpp_compiler_condition(branch)
        if condition is None:
            return body_text
        return (
            f"#if {condition}\n"
            f"{body_text}\n"
            "#else\n"
            f"#  error \"{_cpp_compiler_diagnostic((branch,))}\"\n"
            "#endif"
        )

    lines: list[str] = []
    has_fallback = False
    for branch, body_text in rendered:
        condition = _cpp_compiler_condition(branch)
        if condition is None:
            lines.extend(("#else", body_text))
            has_fallback = True
            break
        directive = "#if" if not lines else "#elif"
        lines.extend((f"{directive} {condition}", body_text))
    if not has_fallback:
        lines.extend(
            (
                "#else",
                f"#  error \"{_cpp_compiler_diagnostic(branches)}\"",
            )
        )
    lines.append("#endif")
    return "\n".join(lines)


class CppBackend:
    backend_id = "cpp"

    def render_primitive(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        # Declarations (impl primary template + wrapper) first, then the
        # specialization bodies — see render_declarations/render_definitions.
        return (
            self.render_declarations(primitive_name, specializations)
            + "\n\n"
            + self.render_definitions(primitive_name, specializations)
        )

    def render_declarations(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        """The impl primary template + the wrapper function template. Emitted for
        *every* primitive before any specialization body, so a body may call any
        other primitive's wrapper (``::tsl::set1<Vec>(...)``) regardless of order."""

        selectors = self.render_variant_selectors(primitive_name, specializations)
        implementations = self.render_implementation_declarations(
            primitive_name, specializations
        )
        wrappers = self.render_wrappers(primitive_name, specializations)
        return "\n\n".join(
            part for part in (selectors, implementations, wrappers) if part
        )

    def render_variant_selectors(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        """Render the stable default selector before an optional policy include."""

        variants = _cpp_variant_names(specializations)
        shape = specializations[0]
        if not variants or DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind,
            shape.param_kinds,
        ):
            return ""
        enum_values = ",\n".join(
            ("    default_", *(f"    {name}" for name in variants))
        )
        params = _selector_template_params(shape, specializations)
        head = f"template <{', '.join(params)}>\n"
        default = f"{variant_enum_name(primitive_name)}::default_"
        choice = _cpp_processor_choice(primitive_name, specializations, head)
        if choice:
            arguments = ", ".join(param.rsplit(" ", 1)[1] for param in params)
            default = f"{processor_choice_name(primitive_name)}<{arguments}>::value"
        return (
            "namespace detail::variants {\n"
            f"enum class {variant_enum_name(primitive_name)} {{\n"
            f"{enum_values},\n"
            "};\n\n"
            f"{choice}"
            f"{head}"
            f"struct {variant_selector_name(primitive_name)} {{\n"
            f"    static constexpr auto value = {default};\n"
            "};\n"
            "}  // namespace detail::variants"
        )

    def render_implementation_declarations(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        """Render detail implementation templates and their state query."""

        shape = specializations[0]  # all share the same signature shape + axis keys
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind,
            shape.param_kinds,
        ):
            # A non-vector primitive: a plain prototype (the definition follows in
            # render_definitions), so a free function can still call any wrapper.
            return "\n\n".join(
                part
                for part in (
                    _free_function(shape, define=False),
                    _checked_free_function(shape, define=False),
                )
                if part
            )
        # A representation-change primitive carries a SECOND vector type (the target).
        # Its result kind projects through `ToVec`, which the caller binds.
        decl_params = "class Vec" + (
            ", class ToVec" if shape.target is not None else ""
        )
        # Free SIMD type params (gather's `IndicesType`) — a caller-bound vector type, like ToVec.
        decl_params += "".join(f", class {param.name}" for param in shape.type_params)
        decl_params += "".join(f", bool {_axis_name(k)}" for k, _ in shape.axis)
        if shape.immediate is not None:  # an `sImm` non-type template parameter
            decl_params += f", {shape.immediate[1]} {shape.immediate[0]}"
        # `generic_params` (e.g. `PreserveSign`) are free template params too (defaults go on
        # the wrapper, not the primary template).
        decl_params += "".join(f", {typ} {name}" for name, typ, _ in shape.generic_params)
        decl_params += "".join(
            f", class {_base_key_param_name(param)} = "
            f"::tsl::detail::base_type_dispatch_key_t<typename {param.name}::base_type>"
            for param in _specialized_base_type_params(shape)
        )
        variant_decls = "".join(
            f"template <{decl_params}>\nstruct {_impl_name(primitive_name, name)};\n"
            for name in _cpp_variant_names(specializations)
        )
        return (
            "namespace detail::primitives {\n"
            f"template <{decl_params}>\nstruct {_impl_name(primitive_name)};\n"
            f"{variant_decls}"
            "}  // namespace detail::primitives"
            + "\n\n"
            + _implementation_state_query(primitive_name, specializations)
        )

    def render_wrappers(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        """Render the public wrapper after policy specializations are visible."""

        shape = specializations[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind,
            shape.param_kinds,
        ):
            return ""
        ordinary = self._wrapper(primitive_name, specializations)
        checked = self._checked_wrapper(primitive_name, specializations, define=True)
        return "\n\n".join(part for part in (ordinary, checked) if part)

    def render_ordinary_wrappers(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        shape = specializations[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind, shape.param_kinds
        ):
            return ""
        return self._wrapper(primitive_name, specializations)

    def render_checked_wrappers(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        shape = specializations[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind, shape.param_kinds
        ):
            return ""
        return self._checked_wrapper(primitive_name, specializations, define=True)

    def render_definitions(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        """The `simd<>` specializations. Specs are grouped by `simd<>` + axis; an
        overloaded primitive (several signatures, e.g. store's `(ptr,v)`/`(ptr,s)`)
        emits one `apply` per signature in that group, resolved by C++ overloading."""

        shape = specializations[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind,
            shape.param_kinds,
        ):
            return "\n\n".join(
                part
                for part in (
                    _free_function(shape, define=True),
                    _checked_free_function(shape, define=True),
                )
                if part
            )
        groups: dict[tuple, list[LoweredSpecialization]] = {}
        order: list[tuple] = []
        for spec in specializations:
            # A representation-change primitive keys on the target too: same-source different-
            # target specs are distinct specializations (`si8->ui8` vs `si8->si8`), not one group.
            key = (
                spec.base_type_spelling,
                spec.extension_name,
                spec.axis,
                spec.target.vector_spelling if spec.target else None,
                _type_param_base_bindings(spec),
            )
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(spec)
        definitions_by_group: list[str] = []
        for key in order:
            group = groups[key]
            definitions_by_group.append(self._specialization(group))
            definitions_by_group.extend(
                rendered
                for name in _cpp_variant_names(tuple(group))
                if (
                    rendered := self._specialization(group, variant_name=name)
                )
            )
        definitions = "\n\n".join(definitions_by_group)
        return (
            "namespace detail::primitives {\n"
            f"{definitions}\n"
            "}  // namespace detail::primitives"
        )

    def render_documentation_api_declaration(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        """Render the public C++ API as a documentation-only declaration."""

        shape = specializations[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind,
            shape.param_kinds,
        ):
            return "\n\n".join(
                part
                for part in (
                    _free_function(shape, define=False),
                    _checked_free_function(shape, define=False),
                )
                if part
            )
        ordinary = self._wrapper_declaration(primitive_name, specializations)
        checked = self._checked_wrapper(primitive_name, specializations, define=False)
        return "\n\n".join(part for part in (ordinary, checked) if part)

    def public_declarations(
        self,
        primitive_name: str,
        specializations: tuple[LoweredSpecialization, ...],
        *,
        reachability: tuple[str, ...] = ("tsl.hpp",),
    ) -> tuple[CppPublicDeclaration, ...]:
        """Finalize the stable declarations emitted for one primitive group."""

        shape = specializations[0]
        if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
            shape.result_kind, shape.param_kinds
        ):
            ordinary = _cpp_free_function_declaration(shape, reachability=reachability)
            checked = _cpp_checked_free_function_declaration(
                shape, reachability=reachability
            )
            return (ordinary,) if checked is None else (ordinary, checked)
        signature = _wrapper_signature(specializations)
        records = [
            _cpp_vector_wrapper_declaration(
                primitive_name,
                signature,
                reachability=reachability,
            )
        ]
        facade = _cpp_dataparallel_facade_declaration(
            primitive_name,
            specializations,
            reachability=reachability,
        )
        if facade is not None:
            records.append(facade)
        checked_plan = plan_cpp_checked_api(
            specializations,
            result_kind=signature.result_kind,
            result_type=signature.result_type,
        )
        if checked_plan is not None:
            records.append(
                _cpp_checked_wrapper_declaration(
                    primitive_name,
                    shape,
                    signature,
                    checked_plan,
                    reachability=reachability,
                )
            )
        return tuple(records)

    def _checked_wrapper(
        self,
        primitive_name: str,
        specializations: tuple[LoweredSpecialization, ...],
        *,
        define: bool,
    ) -> str:
        signature = _wrapper_signature(specializations)
        plan = plan_cpp_checked_api(
            specializations,
            result_kind=signature.result_kind,
            result_type=signature.result_type,
        )
        if plan is None:
            return ""
        doc = _cpp_doc(
            specializations[0],
            context="C++ checked wrapper",
            concrete=False,
            checked_conditions=plan.conditions,
            specializations=specializations,
        )
        declaration = _cpp_checked_wrapper_declaration(
            primitive_name,
            specializations[0],
            signature,
            plan,
            reachability=("tsl.hpp",),
        )
        head = declaration.render_head()
        prefix = f"{doc}\n" if doc else ""
        if not define:
            return prefix + head + ";"
        checks = "\n".join(
            _cpp_checked_condition(condition, plan) for condition in plan.conditions
        )
        call = (
            f"::tsl::{primitive_name}<{signature.impl_args}>"
            f"({_cpp_checked_arguments(specializations[0], signature, plan)})"
        )
        success = (
            f"    {plan.error_parameter_name} = {plan.success_error_expression};\n"
            f"    return {call};"
            if plan.has_value_result
            else f"    {call};\n    return {plan.success_error_expression};"
        )
        return prefix + (
            f"{head} {{\n"
            f"{checks}\n"
            f"{success}\n"
            "}"
        )

    def documentation_register_type(self, spec: LoweredSpecialization) -> str:
        return _cpp_register_doc(spec)

    def documentation_target_register_type(self, spec: LoweredSpecialization) -> str:
        return _cpp_target_register_doc(spec)

    def _specialization(
        self,
        group: list[LoweredSpecialization],
        *,
        variant_name: str | None = None,
    ) -> str:
        first = group[0]
        vec = _vector_type(first)
        free, key = _cpp_specialization_key(first)
        head = f"template <{', '.join(free)}>" if free else "template <>"
        key += "".join(
            f", {_cpp_base_dispatch_key_tag(param.base_type_binding)}"
            for param in _specialized_base_type_params(first)
            if param.base_type_binding is not None
        )
        applies: list[str] = []
        seen: set[tuple[str, ...]] = set()
        for spec in group:
            body = _cpp_body_text(spec, variant_name)
            if body is None:
                continue
            # Dedup overloads that collapse to the same parameter types (a `v` and an
            # `s` parameter are identical where register_type == base_type, i.e. scalar).
            signature = effective_param_types(spec)
            if signature in seen:
                continue
            seen.add(signature)
            index_type = spec.type_params[0].name if spec.type_params else None
            # Implementation specializations preserve the primitive's uniform
            # parameter list even where a degenerate representation (most often
            # scalar) does not need every operand.  Mark that generated ABI fact
            # at the declaration instead of requiring source bodies to manufacture
            # dummy reads or forcing consumers to suppress library warnings.
            parameter_attribute = "[[maybe_unused]] "
            params = ", ".join(
                f"{parameter_attribute}"
                f"{_param_type_for(spec, i, kind, index_type)} {name}"
                for i, (name, kind) in enumerate(
                    zip(spec.param_names, spec.param_kinds)
                )
                if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
            )
            doc_context = (
                "C++ specialization"
                if variant_name is None
                else f"C++ specialization variant {variant_name}"
            )
            doc = _cpp_doc(spec, context=doc_context, indent="    ")
            prefix = f"{doc}\n" if doc else ""
            preconditions = (
                _cpp_immediate_precondition(spec)
                + _cpp_arithmetic_preconditions(spec)
            )
            applies.append(
                f"{prefix}"
                f"    static inline {_apply_result_type(spec)} apply({params}) {{\n"
                f"{preconditions}"
                f"        {body}\n"
                f"    }}"
            )
        if not applies:
            return ""
        # A representation-change spec exposes `ToVec` (the target vector) in the impl so a
        # target-owned params and the result can project through it.
        to_vec = (
            f"    using ToVec = {first.target.vector_spelling};\n"
            if first.target is not None
            else ""
        )
        return (
            f"{head}\nstruct {_impl_name(first.primitive_name, variant_name)}<{key}> {{\n"
            f"    static constexpr ::tsl::implementation_state implementation_state = "
            f"{_cpp_implementation_state(_group_implementation_state(group, variant_name))};\n"
            f"    using Vec = {vec};\n" + to_vec + "\n".join(applies) + "\n};"
        )

    def _wrapper(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        signature = _wrapper_signature(specializations)
        doc = _cpp_doc(
            specializations[0],
            context="C++ wrapper",
            concrete=False,
            specializations=specializations,
        )
        prefix = f"{doc}\n" if doc else ""
        declaration = _cpp_vector_wrapper_declaration(
            primitive_name,
            signature,
            reachability=("tsl.hpp",),
        )
        variants = _cpp_variant_names(specializations)
        selector = (
            f"    using selector = ::tsl::detail::variants::"
            f"{variant_selector_name(primitive_name)}<{signature.selector_args}>;\n"
            if variants
            else ""
        )
        variant_dispatch = "".join(
            "    if constexpr (selector::value == "
            f"::tsl::detail::variants::{variant_enum_name(primitive_name)}::{name}) {{\n"
            f"        return ::tsl::detail::primitives::{_impl_name(primitive_name, name)}"
            f"<{signature.impl_args}>::apply({signature.argument_expressions});\n"
            "    }\n"
            for name in variants
        )
        vector_wrapper = (
            prefix
            + f"{declaration.render_head()} {{\n"
            f"{selector}"
            f"{variant_dispatch}"
            f"    return ::tsl::detail::primitives::{_impl_name(primitive_name)}"
            f"<{signature.impl_args}>::apply("
            f"{signature.argument_expressions});\n"
            f"}}"
        )
        policy_wrapper = _dataparallel_primitive_facade_wrapper(
            primitive_name, specializations, define=True
        )
        if policy_wrapper:
            return vector_wrapper + "\n\n" + policy_wrapper
        return vector_wrapper

    def _wrapper_declaration(
        self, primitive_name: str, specializations: tuple[LoweredSpecialization, ...]
    ) -> str:
        signature = _wrapper_signature(specializations)
        doc = _cpp_doc(
            specializations[0],
            context="C++ wrapper",
            concrete=False,
            specializations=specializations,
        )
        prefix = f"{doc}\n" if doc else ""
        vector_declaration = (
            prefix
            + _cpp_vector_wrapper_declaration(
                primitive_name,
                signature,
                reachability=("tsl.hpp",),
            ).render_head()
            + ";"
        )
        policy_declaration = _dataparallel_primitive_facade_wrapper(
            primitive_name, specializations, define=False
        )
        if policy_declaration:
            return vector_declaration + "\n\n" + policy_declaration
        return vector_declaration


@dataclass(frozen=True, slots=True)
class _WrapperSignature:
    template_params: tuple[CppTemplateParameter, ...]
    parameters: tuple[CppPublicParameter, ...]
    argument_expressions: str
    runtime_argument_names: tuple[str, ...]
    impl_args: str
    selector_args: str
    result_type: str
    result_kind: str
    overload_identity: str

def _cpp_checked_parameter_records(
    shape: LoweredSpecialization,
    signature: _WrapperSignature,
    plan: CppCheckedApiPlan,
) -> tuple[CppPublicParameter, ...]:
    runtime_indexes = tuple(
        index
        for index, kind in enumerate(shape.param_kinds)
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )
    parameters: list[CppPublicParameter] = []
    for index, parameter in zip(
        runtime_indexes, signature.parameters, strict=True
    ):
        if index != plan.memory_parameter_index:
            parameters.append(parameter)
            continue
        if plan.memory_parameter_name is None or plan.memory_element_type is None:
            raise ValueError("C++ checked memory parameter is incomplete")
        parameters.append(
            CppPublicParameter(
                plan.memory_parameter_name,
                f"::tsl::span<{plan.memory_element_type}>",
                parameter.role,
            )
        )
    if plan.error_parameter_declaration is not None:
        parameters.append(
            CppPublicParameter(
                plan.error_parameter_name,
                "::tsl::precondition_error &",
                "error_output",
            )
        )
    return tuple(parameters)


def _cpp_checked_arguments(
    shape: LoweredSpecialization,
    signature: _WrapperSignature,
    plan: CppCheckedApiPlan,
) -> str:
    runtime_indexes = tuple(
        index
        for index, kind in enumerate(shape.param_kinds)
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )
    return ", ".join(
        f"{name}.data()" if index == plan.memory_parameter_index else name
        for index, name in zip(
            runtime_indexes, signature.runtime_argument_names, strict=True
        )
    )


def _wrapper_signature(
    specializations: tuple[LoweredSpecialization, ...],
) -> _WrapperSignature:
    shape = specializations[0]
    # Positions whose parameter kind differs across signatures are the overload's
    # dispatch points: they become generic template params so C++ resolves the call.
    varying = varying_positions(specializations)
    has_target = shape.target is not None
    index_type = shape.type_params[0].name if shape.type_params else None
    axis_defaults = {
        key: (
            "false"
            if "false"
            in {
                dict(specialization.axis)[key]
                for specialization in specializations
                if key in dict(specialization.axis)
            }
            else value
        )
        for key, value in shape.axis
    }
    template_params = (
        [cpp_type_parameter("Vec")]
        + ([cpp_type_parameter("ToVec")] if has_target else [])
        + [cpp_type_parameter(param.name) for param in shape.type_params]
        + [
            cpp_value_parameter(
                "bool", _axis_name(key), default=axis_defaults[key]
            )
            for key, _ in shape.axis
        ]
        + (
            [cpp_value_parameter(shape.immediate[1], shape.immediate[0])]
            if shape.immediate is not None
            else []
        )
        + [
            cpp_value_parameter(typ, name, default=default)
            for name, typ, default in shape.generic_params
        ]
        + [cpp_type_parameter(f"Arg{i}") for i in varying]
    )
    parameters = tuple(
        CppPublicParameter(
            name=name,
            type_spelling=(
                f"Arg{i}"
                if i in varying
                else _param_type_for(shape, i, kind, index_type)
            ),
            role=_cpp_public_parameter_role(shape, i, kind),
        )
        for i, (name, kind) in enumerate(zip(shape.param_names, shape.param_kinds))
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )
    runtime_argument_names = tuple(
        name
        for name, kind in zip(shape.param_names, shape.param_kinds)
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )
    arguments = ", ".join(
        _cpp_wrapper_argument(name, index, specializations)
        for index, (name, kind) in enumerate(
            zip(shape.param_names, shape.param_kinds)
        )
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )
    impl_args = (
        "Vec"
        + (", ToVec" if has_target else "")
        + "".join(f", {param.name}" for param in shape.type_params)
        + "".join(f", {_axis_name(k)}" for k, _ in shape.axis)
        + (f", {shape.immediate[0]}" if shape.immediate is not None else "")
        + "".join(f", {name}" for name, _, _ in shape.generic_params)
    )
    selector_parameter_types = tuple(f"Arg{i}" for i in varying)
    selector_args = impl_args + "".join(
        f", {parameter_type}" for parameter_type in selector_parameter_types
    )
    # The result projects through either the concrete target axis or a source-declared
    # caller-bound SIMD type parameter.
    result_owner = "ToVec" if has_target else shape.result_vector_param
    result_type = (
        CPP_SIGNATURE_TYPES.member_type(shape.result_kind, vector=result_owner)
        if result_owner is not None
        else _result_type(shape.result_kind)
    )
    return _WrapperSignature(
        template_params=tuple(template_params),
        parameters=parameters,
        argument_expressions=arguments,
        runtime_argument_names=runtime_argument_names,
        impl_args=impl_args,
        selector_args=selector_args,
        result_type=result_type,
        result_kind=shape.result_kind,
        overload_identity=_cpp_overload_identity(specializations, "vector"),
    )


def _cpp_wrapper_argument(
    name: str,
    index: int,
    specializations: tuple[LoweredSpecialization, ...],
) -> str:
    """Normalize the scalar arm of a scalar/register overload explicitly.

    The public parameter stays generic so a register argument selects the
    register overload.  All other arguments retain the scalar conversion that
    C++ overload resolution already performed, but make it explicit before the
    implementation call so strict consumers do not inherit a narrowing warning
    from the generated header.
    """

    kinds = {
        specialization.param_kinds[index] for specialization in specializations
    }
    if kinds == {"s", "v"} and all(
        specialization.effective_param_type_overrides[index] is None
        for specialization in specializations
    ):
        return f"::tsl::detail::scalar_or_register_arg<Vec>({name}, 0)"
    return name


def _cpp_public_parameter_role(
    shape: LoweredSpecialization,
    parameter_index: int,
    parameter_kind: str,
) -> str:
    operation = shape.primitive_semantics.operation
    if operation is not None:
        operation_binding = next(
            (
                item
                for item in operation.operand_bindings
                if item.parameter_index == parameter_index
            ),
            None,
        )
        if operation_binding is not None:
            return f"operation:{operation_binding.role.value}"
    arithmetic = shape.primitive_semantics.arithmetic
    if arithmetic is not None:
        arithmetic_binding = next(
            (
                item
                for item in arithmetic.operand_bindings
                if item.parameter_index == parameter_index
            ),
            None,
        )
        if arithmetic_binding is not None:
            return f"arithmetic:{arithmetic_binding.role.value}"
    return f"signature:{parameter_kind}"


def _cpp_overload_identity(
    specializations: tuple[LoweredSpecialization, ...],
    surface: str,
) -> str:
    shapes = sorted(
        {
            f"{spec.result_kind}=({','.join(spec.param_kinds)})"
            for spec in specializations
        }
    )
    return f"{surface}:" + "|".join(shapes)


def _cpp_vector_wrapper_declaration(
    primitive_name: str,
    signature: _WrapperSignature,
    *,
    reachability: tuple[str, ...],
) -> CppPublicDeclaration:
    return CppPublicDeclaration(
        identity=f"tsl::{primitive_name}#vector",
        name=primitive_name,
        owner="tsl",
        reachability=reachability,
        stability=PublicDeclarationStability.STABLE,
        kind=PublicDeclarationKind.FUNCTION,
        overload=signature.overload_identity,
        template_parameters=signature.template_params,
        parameters=signature.parameters,
        result_type=signature.result_type,
        specifiers=("inline",),
    )


def _cpp_checked_wrapper_declaration(
    primitive_name: str,
    shape: LoweredSpecialization,
    signature: _WrapperSignature,
    plan: CppCheckedApiPlan,
    *,
    reachability: tuple[str, ...],
) -> CppPublicDeclaration:
    template_parameters = signature.template_params + (
        (
            cpp_constraint_parameter(plan.template_constraint),
        )
        if plan.template_constraint is not None
        else ()
    )
    return CppPublicDeclaration(
        identity=f"tsl::{primitive_name}_checked#vector",
        name=f"{primitive_name}_checked",
        owner="tsl",
        reachability=reachability,
        stability=PublicDeclarationStability.STABLE,
        kind=PublicDeclarationKind.FUNCTION,
        overload=signature.overload_identity.replace("vector:", "checked-vector:", 1),
        template_parameters=template_parameters,
        parameters=_cpp_checked_parameter_records(shape, signature, plan),
        result_type=plan.public_result_type,
        specifiers=plan.specifiers,
        attributes=plan.attributes,
        noexcept=True,
        trailing_return=True,
        checked_of=f"tsl::{primitive_name}#vector",
        error_form=(
            "result-plus-error-reference"
            if plan.has_value_result
            else "error-result"
        ),
    )


def _selector_template_params(
    shape: LoweredSpecialization,
    specializations: tuple[LoweredSpecialization, ...],
) -> tuple[str, ...]:
    params = ["class Vec"]
    if shape.target is not None:
        params.append("class ToVec")
    params.extend(f"class {param.name}" for param in shape.type_params)
    params.extend(f"bool {_axis_name(key)}" for key, _ in shape.axis)
    if shape.immediate is not None:
        params.append(f"{shape.immediate[1]} {shape.immediate[0]}")
    params.extend(f"{typ} {name}" for name, typ, _ in shape.generic_params)
    params.extend(f"class Arg{index}" for index in varying_positions(specializations))
    return tuple(params)


def _dataparallel_primitive_facade_wrapper(
    primitive_name: str,
    specializations: tuple[LoweredSpecialization, ...],
    *,
    define: bool,
) -> str:
    facade = classify_dataparallel_primitive_facade(primitive_name, specializations)
    if facade is None:
        return ""
    declaration = _cpp_dataparallel_facade_declaration_for_facade(
        facade,
        reachability=("tsl.hpp",),
    )
    if facade.kind is DataparallelPrimitiveFacadeKind.CONTIGUOUS_MEMORY:
        return _dataparallel_memory_facade_wrapper(
            facade, declaration=declaration, define=define
        )

    shape = facade.shape
    source_type = "FromT" if shape.target is not None else "T"
    vec = f"::tsl::dataparallel::simd_for_t<Policy, {source_type}>"
    target_vec = (
        f"::tsl::dataparallel::rebind_base_t<{vec}, ToT>"
        if shape.target is not None
        else None
    )
    impl_args = vec + (f", {target_vec}" if target_vec is not None else "")
    signature = declaration.render_head()
    prototype = signature + ";"
    definition = (
        signature
        + " {\n"
        f"    return ::tsl::{primitive_name}<{impl_args}>({', '.join(shape.param_names)});\n"
        "}"
    )
    doc = cpp_dataparallel_facade_doc(facade)
    return f"{doc}\n{definition if define else prototype}"


def _dataparallel_memory_facade_wrapper(
    facade: DataparallelPrimitiveFacade,
    *,
    declaration: CppPublicDeclaration,
    define: bool,
) -> str:
    shape = facade.shape
    primitive_name = facade.primitive_name
    vec = "::tsl::dataparallel::simd_for_t<Policy, T>"
    if facade.alignment_axis_name is None:
        raise ValueError("contiguous-memory facade has no alignment axis")
    axis_name = _axis_name(facade.alignment_axis_name)
    signature = declaration.render_head()
    doc = cpp_dataparallel_facade_doc(facade)
    if not define:
        return f"{doc}\n{signature};"
    call = (
        f"::tsl::{primitive_name}<{vec}, {axis_name}>"
        f"({', '.join(shape.param_names)})"
    )
    if shape.result_kind == "void":
        definition = signature + " {\n" f"    {call};\n" "}"
    else:
        definition = signature + " {\n" f"    return {call};\n" "}"
    return f"{doc}\n{definition}"


def _cpp_dataparallel_facade_declaration(
    primitive_name: str,
    specializations: tuple[LoweredSpecialization, ...],
    *,
    reachability: tuple[str, ...],
) -> CppPublicDeclaration | None:
    facade = classify_dataparallel_primitive_facade(
        primitive_name, specializations
    )
    if facade is None:
        return None
    return _cpp_dataparallel_facade_declaration_for_facade(
        facade, reachability=reachability
    )


def _cpp_dataparallel_facade_declaration_for_facade(
    facade: DataparallelPrimitiveFacade,
    *,
    reachability: tuple[str, ...],
) -> CppPublicDeclaration:
    shape = facade.shape
    source_type = "FromT" if shape.target is not None else "T"
    vec = f"::tsl::dataparallel::simd_for_t<Policy, {source_type}>"
    target_vec = (
        f"::tsl::dataparallel::rebind_base_t<{vec}, ToT>"
        if shape.target is not None
        else None
    )
    template_parameters: list[CppTemplateParameter] = [
        cpp_type_parameter("Policy"),
        cpp_type_parameter(source_type),
    ]
    if shape.target is not None:
        template_parameters.append(cpp_type_parameter("ToT"))
    if facade.kind is DataparallelPrimitiveFacadeKind.CONTIGUOUS_MEMORY:
        if facade.alignment_axis_name is None:
            raise ValueError("contiguous-memory facade has no alignment axis")
        template_parameters.append(
            cpp_value_parameter(
                "bool",
                _axis_name(facade.alignment_axis_name),
                default="false",
            )
        )
    parameters = tuple(
        CppPublicParameter(
            name,
            _dataparallel_facade_param_type(kind, vec, target_vec),
            _cpp_public_parameter_role(shape, index, kind),
        )
        for index, (name, kind) in enumerate(
            zip(shape.param_names, shape.param_kinds)
        )
    )
    return CppPublicDeclaration(
        identity=f"tsl::{facade.primitive_name}#dataparallel-policy",
        name=facade.primitive_name,
        owner="tsl",
        reachability=reachability,
        stability=PublicDeclarationStability.STABLE,
        kind=PublicDeclarationKind.FUNCTION,
        overload=(
            "dataparallel-memory"
            if facade.kind is DataparallelPrimitiveFacadeKind.CONTIGUOUS_MEMORY
            else "dataparallel-policy"
        ),
        template_parameters=tuple(template_parameters),
        parameters=parameters,
        result_type=_dataparallel_facade_result_type(
            shape.result_kind, target_vec or vec
        ),
        specifiers=("inline",),
    )


def _dataparallel_facade_result_type(result_kind: str, vec: str) -> str:
    return CPP_SIGNATURE_TYPES.member_type(result_kind, vector=vec)


def _dataparallel_facade_param_type(
    param_kind: str, vec: str, target_vec: str | None
) -> str:
    vector = (
        target_vec
        if DEFAULT_SUPPORT_POLICY.is_target_vector_parameter_kind(param_kind)
        and target_vec is not None
        else vec
    )
    return CPP_SIGNATURE_TYPES.member_parameter_type(param_kind, vector=vector)


def _free_function(spec: LoweredSpecialization, *, define: bool) -> str:
    """A non-vector primitive (`allocate`/`deallocate`): a plain `inline` function in the `tsl`
    namespace, not a `simd<>`-templated wrapper. `define=False` emits just the prototype (so a
    free function may call any wrapper regardless of emission order); `define=True` adds the body."""

    signature = _cpp_free_function_declaration(
        spec, reachability=("tsl.hpp",)
    ).render_head()
    doc = _cpp_doc(spec, context="C++ free function")
    if not define:
        prefix = f"{doc}\n" if doc else ""
        return f"{prefix}{signature};"
    return f"{signature} {{\n    {_cpp_body_text(spec, None) or ''}\n}}"


def _checked_free_function(
    spec: LoweredSpecialization,
    *,
    define: bool,
) -> str:
    """Render a checked companion for a concrete non-vector free function."""

    plan = applicable_checked_api_plan((spec,))
    if plan is None:
        return ""
    if len(plan.conditions) != 1:
        raise ValueError("checked free functions require one complete condition")
    condition = plan.conditions[0]
    if (
        condition.kind is not PreconditionKind.CONTIGUOUS_MEMORY_EXTENT
        or condition.memory_access is None
        or condition.memory_payload_extents != (MemoryPayloadExtent.SCALAR,)
    ):
        raise ValueError(
            "checked free functions currently require one scalar memory extent"
        )
    declaration = _cpp_checked_free_function_declaration(
        spec, reachability=("tsl.hpp",)
    )
    if declaration is None:
        return ""
    memory_index = condition.parameter_index
    arguments: list[str] = []
    for index, name in enumerate(spec.param_names):
        if index == memory_index:
            arguments.append(f"{name}.data()")
        else:
            arguments.append(name)
    has_value_result = spec.result_kind != "void"
    result_type = (
        _free_kind_type(spec.result_kind, spec)
        if has_value_result
        else "::tsl::precondition_error"
    )
    head = declaration.render_head()
    doc = _cpp_doc(
        spec,
        context="C++ checked free function",
        concrete=False,
        checked_conditions=plan.conditions,
    )
    prefix = f"{doc}\n" if doc and not define else ""
    if not define:
        return prefix + head + ";"
    rendered_error = cpp_precondition_error(condition.error)
    failure = (
        f"        error = {rendered_error};\n"
        f"        return {result_type}{{}};"
        if has_value_result
        else f"        return {rendered_error};"
    )
    call = f"::tsl::{spec.primitive_name}({', '.join(arguments)})"
    success = (
        "    error = ::tsl::precondition_error::none;\n"
        f"    return {call};"
        if has_value_result
        else f"    {call};\n    return ::tsl::precondition_error::none;"
    )
    return (
        prefix
        + f"{head} {{\n"
        + f"    if ({condition.parameter_name}.size() < std::size_t{{1}}) {{\n"
        + f"{failure}\n"
        + "    }\n"
        + f"{success}\n"
        + "}"
    )


def _cpp_free_function_declaration(
    spec: LoweredSpecialization,
    *,
    reachability: tuple[str, ...],
) -> CppPublicDeclaration:
    return CppPublicDeclaration(
        identity=f"tsl::{spec.primitive_name}#free",
        name=spec.primitive_name,
        owner="tsl",
        reachability=reachability,
        stability=PublicDeclarationStability.STABLE,
        kind=PublicDeclarationKind.FUNCTION,
        overload=f"free:{spec.result_kind}=({','.join(spec.param_kinds)})",
        parameters=tuple(
            CppPublicParameter(
                name,
                _free_kind_type(kind, spec),
                _cpp_public_parameter_role(spec, index, kind),
            )
            for index, (name, kind) in enumerate(
                zip(spec.param_names, spec.param_kinds)
            )
        ),
        result_type=_free_kind_type(spec.result_kind, spec),
        specifiers=("inline",),
    )


def _cpp_checked_free_function_declaration(
    spec: LoweredSpecialization,
    *,
    reachability: tuple[str, ...],
) -> CppPublicDeclaration | None:
    plan = applicable_checked_api_plan((spec,))
    if plan is None:
        return None
    if len(plan.conditions) != 1:
        raise ValueError("checked free functions require one complete condition")
    condition = plan.conditions[0]
    if (
        condition.kind is not PreconditionKind.CONTIGUOUS_MEMORY_EXTENT
        or condition.memory_access is None
        or condition.memory_payload_extents != (MemoryPayloadExtent.SCALAR,)
    ):
        raise ValueError(
            "checked free functions currently require one scalar memory extent"
        )
    parameters: list[CppPublicParameter] = []
    for index, (name, kind) in enumerate(zip(spec.param_names, spec.param_kinds)):
        type_spelling = _free_kind_type(kind, spec)
        if index == condition.parameter_index:
            element = spec.base_type_spelling
            if condition.memory_access is MemoryAccess.READ:
                element += " const"
            type_spelling = f"::tsl::span<{element}>"
        parameters.append(
            CppPublicParameter(
                name,
                type_spelling,
                _cpp_public_parameter_role(spec, index, kind),
            )
        )
    has_value_result = spec.result_kind != "void"
    if has_value_result:
        parameters.append(
            CppPublicParameter(
                "error", "::tsl::precondition_error &", "error_output"
            )
        )
    return CppPublicDeclaration(
        identity=f"tsl::{spec.primitive_name}_checked#free",
        name=f"{spec.primitive_name}_checked",
        owner="tsl",
        reachability=reachability,
        stability=PublicDeclarationStability.STABLE,
        kind=PublicDeclarationKind.FUNCTION,
        overload=f"checked-free:{spec.result_kind}=({','.join(spec.param_kinds)})",
        parameters=tuple(parameters),
        result_type=(
            _free_kind_type(spec.result_kind, spec)
            if has_value_result
            else "::tsl::precondition_error"
        ),
        attributes=("[[nodiscard]]",),
        specifiers=("TSL_FORCE_INLINE",),
        noexcept=True,
        trailing_return=True,
        checked_of=f"tsl::{spec.primitive_name}#free",
        error_form=(
            "result-plus-error-reference" if has_value_result else "error-result"
        ),
    )


def _implementation_state_query(
    primitive_name: str,
    specializations: tuple[LoweredSpecialization, ...],
) -> str:
    shape = specializations[0]
    params = ["class Vec"]
    query_args = [f"primitive::{primitive_name}", "Vec"]
    impl_args = ["Vec"]
    if shape.target is not None:
        params.append("class ToVec")
        query_args.append("ToVec")
        impl_args.append("ToVec")
    for param in shape.type_params:
        params.append(f"class {param.name}")
        query_args.append(param.name)
        impl_args.append(param.name)
    for key, _value in shape.axis:
        name = _axis_name(key)
        params.append(f"bool {name}")
        query_args.append(f"value_arg<{name}>")
        impl_args.append(name)
    if shape.immediate is not None:
        name, typ = shape.immediate
        params.append(f"{typ} {name}")
        query_args.append(f"value_arg<{name}>")
        impl_args.append(name)
    for name, typ, _default in shape.generic_params:
        params.append(f"{typ} {name}")
        query_args.append(f"value_arg<{name}>")
        impl_args.append(name)
    variants = _cpp_variant_names(specializations)
    varying = varying_positions(specializations)
    if variants:
        selector_params = tuple(f"Arg{index}" for index in varying)
        selector = (
            f"detail::variants::{variant_selector_name(primitive_name)}"
            f"<{', '.join((*impl_args, *selector_params))}>"
        )
        variant_states = "".join(
            f"        if constexpr ({selector}::value == "
            f"detail::variants::{variant_enum_name(primitive_name)}::{name}) {{\n"
            f"            return {_state_or_unknown(primitive_name, impl_args, name)};\n"
            "        }\n"
            for name in variants
        )
        value_body = (
            "    static constexpr implementation_state selected_value() {\n"
            f"{variant_states}"
            f"        return {_state_or_unknown(primitive_name, impl_args)};\n"
            "    }\n"
            "    static constexpr implementation_state value = selected_value();\n"
        )
    else:
        value_body = (
            "    static constexpr implementation_state value = "
            f"{_state_or_unknown(primitive_name, impl_args)};\n"
        )
    query = (
        f"template <{', '.join(params)}>\n"
        f"struct implementation_state_of<{', '.join(query_args)}> {{\n"
        f"{value_body}"
        f"}};"
    )
    if not variants or not varying:
        return query
    default_query = (
        f"template <{', '.join(params)}>\n"
        f"struct implementation_state_of<{', '.join(query_args)}> {{\n"
        "    static constexpr implementation_state value = "
        f"{_state_or_unknown(primitive_name, impl_args)};\n"
        "};"
    )
    overload_params = (*params, *(f"class {name}" for name in selector_params))
    overload_query_args = (*query_args, *selector_params)
    overload_query = (
        f"template <{', '.join(overload_params)}>\n"
        f"struct implementation_state_of<{', '.join(overload_query_args)}> {{\n"
        f"{value_body}"
        "};"
    )
    return default_query + "\n\n" + overload_query


def _state_or_unknown(
    primitive_name: str, impl_args: list[str], variant_name: str | None = None
) -> str:
    implementation = _impl_name(primitive_name, variant_name)
    return (
        "detail::state_or_unknown_v<"
        f"detail::primitives::{implementation}<{', '.join(impl_args)}>>"
    )


def _group_implementation_state(
    group: list[LoweredSpecialization],
    variant_name: str | None,
) -> ImplementationState:
    states: list[ImplementationState] = []
    for spec in group:
        if variant_name is None:
            states.append(spec.implementation_state)
            continue
        for variant in spec.variant_bodies:
            if variant.name == variant_name:
                states.append(variant.implementation_state)
    return combine_implementation_states(states)


def _cpp_implementation_state(state: ImplementationState) -> str:
    return f"::tsl::implementation_state::{state.value}"


def _impl_name(primitive_name: str, variant_name: str | None = None) -> str:
    return implementation_name(primitive_name, variant_name)


def implementation_name(
    primitive_name: str, variant_name: str | None = None
) -> str:
    if variant_name is None:
        return f"{primitive_name}_impl"
    return f"{primitive_name}_impl_{variant_name}"


def variant_enum_name(primitive_name: str) -> str:
    return f"{primitive_name}_variant"


def variant_selector_name(primitive_name: str) -> str:
    return f"{primitive_name}_selector"


def processor_choice_name(primitive_name: str) -> str:
    return f"{primitive_name}_for_processor"


def _cpp_processor_choice(
    primitive_name: str,
    specializations: tuple[LoweredSpecialization, ...],
    primary_head: str,
) -> str:
    """The variant for the processor that the build names; a measured policy wins."""

    enum = variant_enum_name(primitive_name)
    name = processor_choice_name(primitive_name)
    by_processors: dict[tuple[str, ...], list[str]] = {}
    for spec in specializations:
        for variant, processors in tailored_variants(spec):
            free, key = _cpp_specialization_key(spec)
            by_processors.setdefault(processors, []).append(
                f"template <{', '.join(free)}>\n"
                f"struct {name}<{key}> {{\n"
                f"    static constexpr auto value = {enum}::{variant};\n"
                "};\n"
            )
    if not by_processors:
        return ""
    return (
        f"{primary_head}"
        f"struct {name} {{\n"
        f"    static constexpr auto value = {enum}::default_;\n"
        "};\n"
        + "".join(
            f"#if {cpp_processor_condition(processors)}\n"
            f"{''.join(definitions)}"
            "#endif\n"
            for processors, definitions in by_processors.items()
        )
        + "\n"
    )


def _cpp_specialization_key(first: LoweredSpecialization) -> tuple[list[str], str]:
    """Free template parameters and bound arguments of a (partial) specialization.

    A sized vector is parameterized by its lane parameter, so it emits as a partial
    specialization rather than a full specialization. Its lane parameter and an
    `sImm` immediate are unbound, so they appear in the head AND the key; concrete
    axis values are bound literals (key only).
    """

    free: list[str] = []
    # A monomorphized slot (numeric `lane_parameter`) is a full specialization over a concrete
    # `generic<16>`, so it adds no lane template parameter; a `LANES`-parametric sized vector
    # adds the unbound lane param to the (partial-specialization) head.
    lane_parameter = first.lane_parameter
    if (
        first.uses_sized_vector
        and lane_parameter is not None
        and not lane_parameter.isdigit()
    ):
        free.append(f"std::size_t {lane_parameter}")
    if first.immediate is not None:
        free.append(f"{first.immediate[1]} {first.immediate[0]}")
    # Free SIMD type params are unbound in the (partial) specialization — head AND key.
    free += [f"class {param.name}" for param in first.type_params]
    free += [f"{typ} {name}" for name, typ, _ in first.generic_params]
    # A boolean-wildcard attribute keys the specialization so both variants coexist.
    # A representation-change primitive keys on (source, target) so each target is its
    # own specialization (`reinterpret_impl<simd<i32,avx2>, simd<u32,avx2>>`).
    key = _vector_type(first)
    if first.target is not None:
        key += f", {first.target.vector_spelling}"
    key += "".join(f", {param.name}" for param in first.type_params)
    key += "".join(f", {value}" for _, value in first.axis)
    if first.immediate is not None:
        key += f", {first.immediate[0]}"
    key += "".join(f", {name}" for name, _, _ in first.generic_params)
    return free, key


def _specialized_base_type_params(
    spec: LoweredSpecialization,
) -> tuple[LoweredTypeParam, ...]:
    return tuple(param for param in spec.type_params if param.specialize_base)


def _type_param_base_bindings(spec: LoweredSpecialization) -> tuple[tuple[str, str | None], ...]:
    return tuple(
        (param.name, param.base_type_binding)
        for param in _specialized_base_type_params(spec)
    )


def _base_key_param_name(param: LoweredTypeParam) -> str:
    return f"{param.name}BaseKey"


def _cpp_base_dispatch_key_tag(base_tag: str | None) -> str:
    if base_tag is None:
        return "void"
    return f"::tsl::detail::base_{base_tag}_tag"


def _free_kind_type(kind: str, spec: LoweredSpecialization) -> str:
    """A free function's kind -> concrete type (no `Vec` projection). Pointer spellings
    carry their own mutability; `usize` is a size; `void` is no value."""

    return CPP_SIGNATURE_TYPES.free_type(
        kind,
        base=spec.base_type_spelling,
        base_type_tag=spec.type_tag,
    )


def _vector_type(spec: LoweredSpecialization) -> str:
    if spec.vector_spelling is not None:
        return spec.vector_spelling
    if spec.uses_sized_vector:
        lane_parameter = spec.lane_parameter
        return (
            f"tsl::simd<{spec.base_type_spelling}, "
            f"tsl::{spec.extension_name}<{lane_parameter}>>"
        )
    return f"tsl::simd<{spec.base_type_spelling}, tsl::{spec.extension_name}>"


def _axis_name(key: str) -> str:
    """An axis attribute key as a C++ template-parameter name (`aligned` -> `Aligned`)."""

    return key[:1].upper() + key[1:]


def _apply_result_type(spec: LoweredSpecialization) -> str:
    """The `apply` result type, projected through the source or target vector."""

    if spec.target is not None:
        return CPP_SIGNATURE_TYPES.member_type(
            spec.result_kind,
            vector=spec.target.vector_spelling,
        )
    if spec.result_vector_param is not None:
        return CPP_SIGNATURE_TYPES.member_type(
            spec.result_kind,
            vector=spec.result_vector_param,
        )
    return _result_type(spec.result_kind)


def _cpp_arithmetic_preconditions(spec: LoweredSpecialization) -> str:
    return "".join(
        f"        {_cpp_arithmetic_precondition(precondition)}\n"
        for precondition in spec.arithmetic_preconditions
    )


def _cpp_immediate_precondition(spec: LoweredSpecialization) -> str:
    if spec.immediate is None or spec.immediate_valid_range is None:
        return ""
    name = spec.immediate[0]
    lower, upper, inclusive = spec.immediate_valid_range
    upper_operator = "<=" if inclusive else "<"
    return (
        "        static_assert("
        f"(static_cast<std::intmax_t>({name}) >= {lower}) && "
        f"(static_cast<std::intmax_t>({name}) {upper_operator} {upper}), "
        f'"{IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER}");\n'
    )


def _cpp_arithmetic_precondition(
    precondition: LoweredArithmeticPrecondition,
) -> str:
    if (
        precondition.kind
        is LoweredArithmeticPreconditionKind.INTEGER_IMMEDIATE_NONZERO
    ):
        unsigned_type = f"std::uint{precondition.lane_bit_width}_t"
        return (
            f"static_assert(static_cast<{unsigned_type}>("
            f"{precondition.parameter_name}) != {unsigned_type}{{0}}, "
            f'"{precondition.marker}");'
        )
    raise AssertionError(f"unhandled arithmetic precondition {precondition.kind!r}")


def _result_type(kind: str) -> str:
    return CPP_SIGNATURE_TYPES.result_type(kind)


def _param_type(kind: str, index_type: str | None = None) -> str:
    return CPP_SIGNATURE_TYPES.parameter_type(
        kind,
        index_type=index_type,
        target_vector="ToVec",
    )


def _param_type_for(
    spec: LoweredSpecialization,
    index: int,
    kind: str,
    index_type: str | None = None,
) -> str:
    override = spec.effective_param_type_overrides[index]
    return override if override is not None else _param_type(kind, index_type)
