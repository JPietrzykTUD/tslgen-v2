"""Plan generated value-correctness tests from typed catalog and lowered facts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from tslc.backend.checked_api import (
    CheckedApiPlan,
    CheckedConditionPlan,
    checked_api_plan,
)
from tslc.catalog.arithmetic import matches_numeric_domain
from tslc.catalog.model import Catalog, Primitive, TestCase
from tslc.catalog.preconditions import PreconditionKind
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.diagnostics import Diagnostic, SourceSpan
from tslc.lower.lowerer import LoweredSpecialization
from tslc.lower.lowerer import varying_positions
from tslc.support_policy import DEFAULT_SUPPORT_POLICY, SupportPolicy
from tslc.value_tests._case_conversion import (
    FUZZ_ITERATIONS,
    hardware_checked_bases,
)
from tslc.value_tests._case_scalable import scalable_runtime_failure_cases
from tslc.value_tests._pattern_base import (
    ValueTestCaseContext,
    ValueTestPrimitiveContext,
    unplanned_case_reason,
)
from tslc.value_tests.case_capabilities import DEFAULT_VALUE_TEST_CASE_REQUIREMENTS
from tslc.value_tests.case_components import (
    ValueTestCheckedPrecondition,
    ValueTestInvalidPreconditionValue,
)
from tslc.value_tests.case_plans import (
    compile_failure_case,
    compile_only_case,
    runtime_failure_case,
)
from tslc.value_tests.coverage import (
    CoverageIdentity,
    ValueTestCaseDrop,
    ValueTestCaseDropCause,
    case_coverage,
    coverage_diagnostics,
    coverage_identity,
    coverage_key,
    dropped_synthetic_coverage,
    merge_coverage,
)
from tslc.value_tests.floating_cases import (
    derived_case_widths,
    derived_floating_cases,
)
from tslc.value_tests.harness import discover_harness_primitives
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestBackendSupport,
    ValueTestCasePlan,
    ValueTestCoverageEntry,
    ValueTestProfilePlan,
    ValueTestProjectPlan,
)
from tslc.value_tests.patterns import ValueTestPattern, default_value_test_patterns
from tslc.value_tests.support_headers import support_headers_for_cases


@dataclass(frozen=True, slots=True)
class ValueTestBackendProfileInput:
    backend_id: str
    profile_name: str
    specializations: Mapping[str, tuple[LoweredSpecialization, ...]]
    observes_runtime_failures: bool = True


class ValueTestPlanner:
    def __init__(
        self,
        catalog: Catalog,
        backend_supports: tuple[ValueTestBackendSupport, ...],
        support: SupportPolicy = DEFAULT_SUPPORT_POLICY,
        patterns: tuple[ValueTestPattern, ...] | None = None,
        fuzz: bool = False,
        fuzz_iterations: int = FUZZ_ITERATIONS,
    ) -> None:
        self._catalog = catalog
        self._backend_supports = {backend.backend_id: backend for backend in backend_supports}
        self._patterns = patterns if patterns is not None else default_value_test_patterns(support)
        self._fuzz = fuzz
        self._fuzz_iterations = fuzz_iterations
        self._derived_case_widths = derived_case_widths(catalog)

    def plan(self, profiles: tuple[ValueTestBackendProfileInput, ...]) -> ValueTestProjectPlan:
        harness = discover_harness_primitives(self._catalog)
        diagnostics = list(harness.diagnostics)
        raw_coverage: list[ValueTestCoverageEntry] = []
        coverage_locations: dict[CoverageIdentity, SourceSpan | None] = {}
        profile_plans = [
            self._plan_backend_profile(
                profile,
                harness,
                raw_coverage,
                coverage_locations,
                diagnostics,
            )
            for profile in profiles
            if profile.backend_id in self._backend_supports
        ]
        coverage = merge_coverage(raw_coverage)
        diagnostics.extend(coverage_diagnostics(coverage, coverage_locations))
        diagnostics.extend(_duplicate_case_diagnostics(profile_plans))
        return ValueTestProjectPlan(
            profiles=tuple(profile_plans),
            diagnostics=tuple(diagnostics),
            coverage=tuple(sorted(coverage, key=coverage_key)),
        )

    def _plan_backend_profile(
        self,
        profile: ValueTestBackendProfileInput,
        harness: HarnessPrimitiveNames,
        coverage: list[ValueTestCoverageEntry],
        coverage_locations: dict[CoverageIdentity, SourceSpan | None],
        diagnostics: list[Diagnostic],
    ) -> ValueTestProfilePlan:
        backend = self._backend_supports[profile.backend_id]
        cases: list[ValueTestCasePlan] = []
        checked_case_keys: set[
            tuple[str, str, tuple[str, ...], str, str, PreconditionKind]
        ] = set()
        for emitted_name in sorted(profile.specializations):
            emitted_specs = profile.specializations[emitted_name]
            inferred_type_args = (
                backend.overload_inference_placeholders
                if varying_positions(emitted_specs)
                else 0
            )
            for specs in _value_test_spec_groups(emitted_specs):
                pattern = self._pattern_for(specs)
                source_name = specs[0].source_primitive_name
                primitive = (
                    pattern.source_primitive(self._catalog, source_name, specs[0])
                    if pattern is not None
                    else _primitive_overload(self._catalog, specs[0])
                )
                if primitive is None:
                    continue
                if pattern is not None:
                    primitive_context = self._primitive_context(
                        backend, emitted_name, specs, harness, primitive
                    )
                    synthetic = pattern.hardware_cases(primitive_context)
                    if self._fuzz:
                        synthetic += pattern.fuzz_cases(primitive_context)
                    synthetic_supported, synthetic_drops = self._supported_cases(
                        _with_inferred_type_args(synthetic, inferred_type_args),
                        backend,
                        profile.observes_runtime_failures,
                        profile.specializations,
                        diagnostics,
                    )
                    cases.extend(synthetic_supported)
                    for drop in synthetic_drops:
                        entry = dropped_synthetic_coverage(
                            backend=backend,
                            profile_name=profile.profile_name,
                            primitive_name=source_name,
                            drop=drop,
                        )
                        coverage.append(entry)
                        coverage_locations.setdefault(
                            coverage_identity(entry), _primitive_span(primitive)
                        )
                if not primitive.tests:
                    entry = ValueTestCoverageEntry(
                        backend_id=profile.backend_id,
                        profile_name=profile.profile_name,
                        primitive_name=source_name,
                        case_name=None,
                        status="missing_authored_tests",
                        reason="selected primitive has no authored tests",
                    )
                    coverage.append(entry)
                    coverage_locations.setdefault(
                        coverage_identity(entry), _primitive_span(primitive)
                    )
                    continue
                checked_plan = checked_api_plan(specs)
                for index, test_case in enumerate(
                    (
                        *primitive.tests,
                        *derived_floating_cases(primitive, self._derived_case_widths),
                    )
                ):
                    if not any(spec.type_tag == test_case.type_tag for spec in specs):
                        continue
                    if _case_extension_unselected(test_case, specs):
                        continue
                    if _representation_case_unselected(test_case, specs):
                        continue
                    case_context = self._case_context(
                        backend, emitted_name, index, test_case, specs, harness
                    )
                    planned: tuple[ValueTestCasePlan, ...]
                    if test_case.role == "compile":
                        plan = compile_only_case(emitted_name, index, test_case, specs)
                        planned = (plan,) if plan is not None else ()
                    elif test_case.role == "runtime_failure":
                        plan = runtime_failure_case(
                            emitted_name, index, test_case, specs
                        )
                        planned_cases = [plan] if plan is not None else []
                        planned_cases.extend(
                            scalable_runtime_failure_cases(
                                emitted_name,
                                index,
                                test_case,
                                specs,
                                self._catalog,
                                harness,
                                backend,
                            )
                        )
                        planned = tuple(planned_cases)
                    elif test_case.role == "compile_failure":
                        plan = compile_failure_case(
                            emitted_name, index, test_case, specs
                        )
                        planned = (plan,) if plan is not None else ()
                    else:
                        planned = (
                            pattern.plan_case(case_context) if pattern is not None else ()
                        )
                    planned = _with_inferred_type_args(planned, inferred_type_args)
                    supported, drops = self._supported_cases(
                        planned,
                        backend,
                        profile.observes_runtime_failures,
                        profile.specializations,
                        diagnostics,
                    )
                    cases.extend(supported)
                    checked_key = (
                        emitted_name,
                        source_name,
                        specs[0].param_kinds,
                        test_case.type_tag,
                    )
                    checked_planned = tuple(
                        case
                        for case in self._checked_precondition_cases(
                            checked_plan, supported, specs, backend, harness, profile
                        )
                        if case.checked_precondition is not None
                        and (
                            *checked_key,
                            _checked_surface(case),
                            case.checked_precondition.kind,
                        )
                        not in checked_case_keys
                    )
                    if checked_planned:
                        checked_supported, checked_drops = self._supported_cases(
                            checked_planned,
                            backend,
                            profile.observes_runtime_failures,
                            profile.specializations,
                            diagnostics,
                        )
                        cases.extend(checked_supported)
                        checked_case_keys.update(
                            (
                                *checked_key,
                                _checked_surface(case),
                                case.checked_precondition.kind,
                            )
                            for case in checked_planned
                            if case.checked_precondition is not None
                        )
                        for drop in checked_drops:
                            diagnostics.append(
                                Diagnostic(
                                    severity="error",
                                    code="TSL-VALUE-TEST-CHECKED-CASE-DROPPED",
                                    message=(
                                        f"{profile.backend_id} checked-precondition "
                                        f"case {drop.case.function_name!r} was dropped: "
                                        f"{drop.detail or drop.cause}"
                                    ),
                                    span=specs[0].source,
                                )
                            )
                    entry = case_coverage(
                        backend=backend,
                        profile_name=profile.profile_name,
                        primitive_name=source_name,
                        case_name=test_case.name,
                        planned=planned,
                        supported=supported,
                        drops=drops,
                        unplanned_reason=unplanned_case_reason(
                            pattern, planned, case_context
                        ),
                    )
                    coverage.append(entry)
                    coverage_locations.setdefault(
                        coverage_identity(entry),
                        (
                            test_case.source
                            if test_case.source is not None
                            else _primitive_span(primitive)
                        ),
                    )
        return ValueTestProfilePlan(
            backend_id=profile.backend_id,
            profile_name=profile.profile_name,
            cases=tuple(cases),
            support_headers=support_headers_for_cases(cases, self._catalog, profile.backend_id),
        )

    def _checked_precondition_cases(
        self,
        plan: CheckedApiPlan | None,
        supported: tuple[ValueTestCasePlan, ...],
        specs: tuple[LoweredSpecialization, ...],
        backend: ValueTestBackendSupport,
        harness: HarnessPrimitiveNames,
        profile: ValueTestBackendProfileInput,
    ) -> tuple[ValueTestCasePlan, ...]:
        """Checked calls on `generic`, on scalable vectors, and on every hardware type."""

        if plan is None:
            return ()
        eligible = tuple(
            case
            for case in supported
            if case.differential is None
            and case.failure is None
            and case.checked_precondition is None
        )
        generic = next((item for item in eligible if item.scalable is None), None)
        scalable = next((item for item in eligible if item.scalable is not None), None)
        hardware = (
            hardware_checked_bases(
                generic, specs, self._catalog, harness, backend.backend_id
            )
            if generic is not None
            and backend.supports_differential
            and harness.round_trip_ready
            else []
        )
        return _invalid_precondition_cases(
            plan,
            (
                *((generic,) if generic is not None else ()),
                *(
                    case
                    for case in hardware
                    if not _missing_differential_helpers(
                        case, profile.specializations, compares_result=False
                    )
                ),
                *((scalable,) if scalable is not None else ()),
            ),
        )

    def _case_context(
        self,
        backend: ValueTestBackendSupport,
        emitted_name: str,
        index: int,
        case: TestCase,
        specs: tuple[LoweredSpecialization, ...],
        harness: HarnessPrimitiveNames,
    ) -> ValueTestCaseContext:
        return ValueTestCaseContext(
            backend, emitted_name, index, case, specs, self._catalog, harness
        )

    def _primitive_context(
        self,
        backend: ValueTestBackendSupport,
        emitted_name: str,
        specs: tuple[LoweredSpecialization, ...],
        harness: HarnessPrimitiveNames,
        primitive: Primitive,
    ) -> ValueTestPrimitiveContext:
        return ValueTestPrimitiveContext(
            backend,
            emitted_name,
            specs,
            self._catalog,
            harness,
            self._fuzz_iterations,
            primitive,
        )

    def _pattern_for(self, specs: tuple[LoweredSpecialization, ...]) -> ValueTestPattern | None:
        for pattern in self._patterns:
            if pattern.matches(specs):
                return pattern
        return None

    def _supported_cases(
        self,
        cases: tuple[ValueTestCasePlan, ...],
        backend: ValueTestBackendSupport,
        observes_runtime_failures: bool,
        specializations: Mapping[str, tuple[LoweredSpecialization, ...]],
        diagnostics: list[Diagnostic],
    ) -> tuple[tuple[ValueTestCasePlan, ...], tuple[ValueTestCaseDrop, ...]]:
        """Split planned cases into renderable cases and typed per-case drops."""

        supported: list[ValueTestCasePlan] = []
        drops: list[ValueTestCaseDrop] = []
        for case in cases:
            if case.kind not in backend.case_kinds:
                cause: ValueTestCaseDropCause = (
                    "fuzz_unsupported"
                    if DEFAULT_VALUE_TEST_CASE_REQUIREMENTS[case.kind].fuzz_case
                    else "renderer_unsupported"
                )
                drops.append(ValueTestCaseDrop(case, cause))
                continue
            requirements = DEFAULT_VALUE_TEST_CASE_REQUIREMENTS[case.kind]
            if (
                requirements.requires_runtime_failure_observation
                and not observes_runtime_failures
            ):
                drops.append(
                    ValueTestCaseDrop(
                        case,
                        "profile_unsupported",
                        detail=(
                            backend.unobservable_runtime_failure_reason
                            or "the generated target cannot observe runtime failures"
                        ),
                    )
                )
                continue
            missing_helpers = _missing_differential_helpers(
                case,
                specializations,
                # A checked call with an invalid operand has no result to compare.
                compares_result=case.checked_precondition is None,
            )
            if missing_helpers:
                assert case.differential is not None
                drops.append(
                    ValueTestCaseDrop(
                        case,
                        "differential_harness_missing",
                        detail=(
                            "differential harness primitive(s) "
                            + ", ".join(repr(name) for name in missing_helpers)
                            + " are not selected for extension "
                            + repr(case.differential.hardware_extension)
                            + f" and type {case.type_tag!r} in this profile"
                        ),
                    )
                )
                continue
            resolved = self._with_header_group(case, backend.backend_id, diagnostics)
            if isinstance(resolved, ValueTestCaseDrop):
                drops.append(resolved)
                continue
            supported.append(resolved)
        return tuple(supported), tuple(drops)

    def _with_header_group(
        self,
        case: ValueTestCasePlan,
        backend_id: str,
        diagnostics: list[Diagnostic],
    ) -> ValueTestCasePlan | ValueTestCaseDrop:
        extension_names: set[str] = set()
        if case.differential is not None:
            extension_names.add(case.differential.hardware_extension)
        if case.representation is not None:
            if case.representation.source_extension is not None:
                extension_names.add(case.representation.source_extension)
            if case.representation.target_extension is not None:
                extension_names.add(case.representation.target_extension)
        from tslc.backend.registry import backend_capability

        try:
            capability = backend_capability(backend_id)
        except ValueError:
            capability = None
        groups = {
            group
            for name in extension_names
            if (extension := self._catalog.extensions.get(name)) is not None
            for group in (
                ()
                if capability is None
                else capability.extension_header_groups(extension)
            )
        }
        if len(groups) > 1:
            extensions = tuple(
                self._catalog.extensions[name]
                for name in sorted(extension_names)
                if name in self._catalog.extensions
            )
            source = next(
                (extension.source for extension in extensions if extension.source is not None),
                None,
            )
            diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="TSL-VALUE-TEST-INCOMPATIBLE-HEADER-GROUPS",
                    message=(
                        f"{backend_id} value-test case {case.function_name!r} spans "
                        f"incompatible header groups {sorted(groups)} through extensions "
                        f"{sorted(extension_names)}"
                    ),
                    span=source,
                )
            )
            return ValueTestCaseDrop(
                case,
                "header_group_conflict",
                detail=(
                    f"case spans incompatible generated header groups "
                    f"{sorted(groups)} through extensions {sorted(extension_names)}"
                ),
            )
        compiler_capabilities = tuple(
            sorted(
                {
                    capability_id
                    for name in extension_names
                    if (extension := self._catalog.extensions.get(name)) is not None
                    if (
                        metadata := extension.metadata.backend.get(backend_id)
                    ) is not None
                    for capability_id in metadata.compiler_capabilities
                }
            )
        )
        return replace(
            case,
            header_group=next(iter(groups), None),
            required_compiler_capabilities=compiler_capabilities,
        )


def _with_inferred_type_args(
    cases: tuple[ValueTestCasePlan, ...], count: int
) -> tuple[ValueTestCasePlan, ...]:
    """Let the compiler infer the type arguments that tell overloads of one name apart."""

    if not count:
        return cases
    return tuple(
        replace(case, invocation=replace(case.invocation, inferred_type_args=count))
        for case in cases
    )


def _missing_differential_helpers(
    case: ValueTestCasePlan,
    specializations: Mapping[str, tuple[LoweredSpecialization, ...]],
    *,
    compares_result: bool,
) -> tuple[str, ...]:
    """Harness helper names the profile closure does not provide for this case."""

    differential = case.differential
    if differential is None:
        return ()
    result_type = case.type_tag
    # With mask memory, the target is the buffer type and not the result type.
    if (
        case.target is not None
        and case.target.type_tag is not None
        and (case.memory is None or case.memory.storage is None)
    ):
        result_type = case.target.type_tag
    if case.invocation.result_kind == "m":
        result_role, result_helper = "to_integral", differential.to_integral_name
    else:
        result_role, result_helper = "to_array", differential.to_array_name
    index_type = None if case.index is None else case.index.type_tag
    runtime = differential.runtime_length
    if runtime is not None:
        operand_types = tuple(tag for tag in (case.type_tag, index_type) if tag is not None)
        return tuple(
            dict.fromkeys(
                name
                for name, type_tag in (
                    *((runtime.load_name, tag) for tag in operand_types),
                    *(
                        ((runtime.store_name, result_type),)
                        if compares_result and case.invocation.result_kind == "v"
                        else ()
                    ),
                )
                if not _provides(
                    specializations, name, differential.hardware_extension, type_tag
                )
            )
        )
    missing: list[str] = []
    for role, helper_name, type_tag in (
        ("from_array", differential.from_array_name, case.type_tag),
        ("from_array", differential.from_array_name, result_type),
        *(
            (("from_array", differential.from_array_name, index_type),)
            if index_type is not None
            else ()
        ),
        *(((result_role, result_helper, result_type),) if compares_result else ()),
        *(
            (("to_mask", differential.to_mask_name, case.type_tag),)
            if "m" in case.invocation.param_kinds
            and differential.mask_from_bits_template is None
            else ()
        ),
    ):
        if helper_name is None:
            missing.append(role)
            continue
        if not _provides(
            specializations, helper_name, differential.hardware_extension, type_tag
        ):
            missing.append(helper_name)
    return tuple(dict.fromkeys(missing))


def _provides(
    specializations: Mapping[str, tuple[LoweredSpecialization, ...]],
    name: str,
    extension_name: str,
    type_tag: str,
) -> bool:
    return any(
        spec.extension_name == extension_name and spec.type_tag == type_tag
        for spec in specializations.get(name, ())
    )


def _duplicate_case_diagnostics(
    profile_plans: list[ValueTestProfilePlan],
) -> tuple[Diagnostic, ...]:
    diagnostics: list[Diagnostic] = []
    for profile in profile_plans:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for case in profile.cases:
            if case.function_name in seen:
                duplicates.add(case.function_name)
            seen.add(case.function_name)
        for name in sorted(duplicates):
            diagnostics.append(
                Diagnostic(
                    severity="error",
                    code="TSL-VALUE-TEST-DUPLICATE-FUNCTION",
                    message=(
                        f"duplicate {profile.backend_id} value-test function {name!r} "
                        f"in profile {profile.profile_name!r}"
                    ),
                )
            )
    return tuple(diagnostics)


def _checked_surface(case: ValueTestCasePlan) -> str:
    """The vector family a case runs its checked call on."""

    if case.differential is not None:
        return case.differential.hardware_extension
    return "scalable" if case.scalable is not None else "generic"


def _invalid_precondition_cases(
    plan: CheckedApiPlan,
    bases: tuple[ValueTestCasePlan, ...],
) -> tuple[ValueTestCasePlan, ...]:
    """Every base called through its checked twin with one invalid operand."""

    result: list[ValueTestCasePlan] = []
    for condition in plan.conditions:
        for base in bases:
            invalid_cases: tuple[
                tuple[str, ValueTestInvalidPreconditionValue, ValueTestCasePlan], ...
            ]
            if condition.kind is PreconditionKind.LANE_INDEX_IN_RANGE:
                invalid_cases = tuple(
                    (suffix, invalid_value, base)
                    for suffix, invalid_value in (
                        ("lane_count", ValueTestInvalidPreconditionValue.LANE_COUNT),
                        ("size_max", ValueTestInvalidPreconditionValue.SIZE_MAX),
                    )
                )
            elif condition.kind is PreconditionKind.ACTIVE_DIVISOR_NONZERO:
                info = SCALAR_TYPE_INFOS.get(base.type_tag)
                invalid_base = _with_active_zero_divisor(base, condition)
                if (
                    info is None
                    or condition.numeric_domain is None
                    or not matches_numeric_domain(info, condition.numeric_domain)
                    or invalid_base is None
                ):
                    continue
                invalid_cases = ((
                    "active_zero",
                    ValueTestInvalidPreconditionValue.ACTIVE_DIVISOR_ZERO,
                    invalid_base,
                ),)
            elif condition.kind is PreconditionKind.SHIFT_COUNT_IN_RANGE:
                invalid_cases = tuple(
                    (
                        suffix,
                        ValueTestInvalidPreconditionValue.SHIFT_COUNT_OUT_OF_RANGE,
                        _with_shift_count(base, condition, count),
                    )
                    for suffix, count in _invalid_shift_counts(base.type_tag)
                )
            else:
                continue
            for suffix, invalid_value, invalid_base in invalid_cases:
                result.append(
                    replace(
                        invalid_base,
                        kind="checked_precondition",
                        function_name=f"{base.function_name}__checked_{suffix}",
                        case_name=f"{base.case_name} checked {suffix}",
                        expectation=replace(base.expectation, values=(), text=None),
                        invocation=replace(base.invocation, caller_unsafe=False),
                        checked_precondition=ValueTestCheckedPrecondition(
                            condition.kind,
                            condition.error,
                            condition.parameter_index,
                            invalid_value,
                        ),
                    )
                )
    return tuple(result)


def _invalid_shift_counts(type_tag: str) -> tuple[tuple[str, str], ...]:
    """The first count past the valid range, and the one farthest from it."""

    info = SCALAR_TYPE_INFOS[type_tag]
    return (
        ("lane_width", str(info.bit_width)),
        (
            ("negative", "-1")
            if info.signed
            else ("maximum", str((1 << info.bit_width) - 1))
        ),
    )


def _with_shift_count(
    case: ValueTestCasePlan,
    condition: CheckedConditionPlan,
    count: str,
) -> ValueTestCasePlan:
    """Replace the scalar count, or only one lane of a per-lane count.

    Fixed vectors take the last lane, to show that the check reads all of them. A scalable
    vector may load fewer lanes than were authored, so only its first lane is certain."""

    kinds = case.invocation.param_kinds
    kind = kinds[condition.parameter_index]
    ordinal = kinds[: condition.parameter_index].count(kind)
    if kind == "s":
        scalars = list(case.inputs.scalars)
        scalars[ordinal] = count
        return replace(case, inputs=replace(case.inputs, scalars=tuple(scalars)))
    vectors = list(case.inputs.vectors)
    counts = list(vectors[ordinal])
    counts[0 if case.scalable is not None else -1] = count
    vectors[ordinal] = tuple(counts)
    return replace(case, inputs=replace(case.inputs, vectors=tuple(vectors)))


def _with_active_zero_divisor(
    case: ValueTestCasePlan,
    condition: CheckedConditionPlan,
) -> ValueTestCasePlan | None:
    vector_ordinal = sum(
        kind == "v"
        for kind in case.invocation.param_kinds[: condition.parameter_index]
    )
    if vector_ordinal >= len(case.inputs.vectors):
        return None
    lane = 0
    if condition.mask_parameter_index is not None:
        mask_ordinal = sum(
            kind == "m"
            for kind in case.invocation.param_kinds[: condition.mask_parameter_index]
        )
        if mask_ordinal >= len(case.inputs.masks):
            return None
        try:
            bits = int(case.inputs.masks[mask_ordinal], 0)
        except ValueError:
            return None
        lane = next(
            (index for index in range(case.lanes) if bits & (1 << index)),
            -1,
        )
        if lane < 0:
            return None
    vectors = list(case.inputs.vectors)
    divisor = list(vectors[vector_ordinal])
    if lane >= len(divisor):
        return None
    divisor[lane] = "0"
    vectors[vector_ordinal] = tuple(divisor)
    return replace(case, inputs=replace(case.inputs, vectors=tuple(vectors)))


def _value_test_spec_groups(
    specs: tuple[LoweredSpecialization, ...],
) -> tuple[tuple[LoweredSpecialization, ...], ...]:
    """Keep overload signatures independent while retaining their type/profile matrix."""

    groups: dict[
        tuple[
            str,
            str,
            tuple[str, ...],
            str,
            str,
            tuple[str, ...],
            tuple[str, ...],
        ],
        list[LoweredSpecialization],
    ] = {}
    for spec in specs:
        key = (
            spec.source_primitive_name,
            spec.result_kind,
            spec.param_kinds,
            spec.mask_policy or "",
            spec.immediate[0] if spec.immediate is not None else "",
            tuple(name for name, _type, _default in spec.generic_params),
            tuple(param.name for param in spec.type_params),
        )
        groups.setdefault(key, []).append(spec)
    return tuple(tuple(groups[key]) for key in sorted(groups))


def _primitive_overload(
    catalog: Catalog, spec: LoweredSpecialization
) -> Primitive | None:
    """The overload a specialization came from; its name alone is ambiguous."""

    if spec.source_signature is None:
        return catalog.primitive(spec.source_primitive_name, unmasked=False)
    return next(
        (
            primitive
            for primitive in catalog.primitives_named(
                spec.source_primitive_name, unmasked=False
            )
            if primitive.signature == spec.source_signature
        ),
        None,
    )


def _primitive_span(primitive: Primitive) -> SourceSpan | None:
    return primitive.source


def _representation_case_unselected(
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
) -> bool:  # noqa: ANN001
    if case.to_extension is not None:
        return not any(
            spec.extension_name == case.extension
            and spec.type_tag == case.type_tag
            and spec.target is not None
            and spec.target.extension_isa == case.to_extension
            for spec in specs
        )
    if case.to_type is not None and case.extension is not None:
        return not any(
            spec.extension_name == case.extension
            and spec.type_tag == case.type_tag
            and spec.target is not None
            and spec.target.base_tag == case.to_type
            for spec in specs
        )
    return False


def _case_extension_unselected(
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
) -> bool:  # noqa: ANN001
    if case.extension is None:
        return False
    return not any(spec.extension_name == case.extension and spec.type_tag == case.type_tag for spec in specs)


__all__ = ("ValueTestBackendProfileInput", "ValueTestPlanner")
