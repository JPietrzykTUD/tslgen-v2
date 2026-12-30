"""Conversion and extension-representation value-test case-plan builders."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from itertools import product

from tslc.catalog.arithmetic import ArithmeticOperandRole
from tslc.catalog.floating import SumOrderRule
from tslc.catalog.model import Catalog, Extension, Primitive, TestCase
from tslc.catalog.preconditions import (
    PreconditionKind,
    precondition_applies_to_type,
)
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.catalog.semantics import OperandRole
from tslc.lower.lowerer import LoweredSpecialization
from tslc.support_policy import DEFAULT_SUPPORT_POLICY
from tslc.value_tests.case_helpers import (
    either_zero,
    args_match as _args_match,
    axis_args as _axis_args,
    base_spelling as _base_spelling,
    convert_match as _convert_match,
    extension_repr_match as _extension_repr_match,
    function_name as _function_name,
    immediate_value as _immediate_value,
    load_convert_match as _load_convert_match,
    lane_convert_match as _lane_convert_match,
    mask_inputs as _mask_inputs,
    maskish_inputs as _maskish_inputs,
    public_call_requires_unsafe,
    repr_cast_match as _repr_cast_match,
    sanitize as _sanitize,
    scalar_inputs as _scalar_inputs,
    valid_generic_lanes as _valid_generic_lanes,
    vector_inputs as _vector_inputs,
)
from tslc.value_tests.lane_math import (
    MASK_LITERAL_LANES,
    SEED_MIX_64,
    whole_lanes as _whole_lanes,
)
from tslc.value_tests.literals import mask_bits_value
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestBackendSupport,
    ValueTestCasePlan,
    ValueTestDifferential,
    ValueTestExpectation,
    ValueTestIndex,
    ValueTestInputs,
    ValueTestInvocation,
    ValueTestMemory,
    ValueTestRepresentation,
    ValueTestTarget,
    ValueTestTargetImaskHarness,
)


def extension_result_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    *,
    undefined_upper: bool,
) -> ValueTestCasePlan | None:
    """Plan a fixed-extension result with one or more source-width vectors.

    Undefined-width growth still has a deterministic low prefix.  The planner
    decides that comparison width here; renderers only compare the authored
    expectation carried by the plan.
    """

    if case.expected_rule is not None or case.lanes is None:
        return None
    if not harness.round_trip_ready:
        return None
    match = _extension_repr_match(case, specs)
    if match is None or case.to_extension is None:
        return None
    target_extension = catalog.extensions.get(case.to_extension)
    if (
        target_extension is None
        or target_extension.vector_bits_kind != "fixed"
        or target_extension.vector_bits <= 0
    ):
        return None
    target_lanes = _whole_lanes(target_extension.vector_bits, case.type_tag)
    if target_lanes is None:
        return None
    vector_inputs = _vector_inputs(case)
    if (
        len(vector_inputs) != len(match.param_kinds)
        or any(len(values) != case.lanes for values in vector_inputs)
    ):
        return None
    expected_lanes = case.lanes if undefined_upper else target_lanes
    if len(case.expected) != expected_lanes:
        return None
    return ValueTestCasePlan(
        kind="extension_result",
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=case.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=case.lanes,
        inputs=ValueTestInputs(vectors=vector_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        invocation=ValueTestInvocation(
            result_kind=match.result_kind,
            param_kinds=match.param_kinds,
        ),
        target=ValueTestTarget(
            type_tag=case.type_tag,
            base_spelling=match.base_type_spelling,
            lanes=target_lanes,
        ),
        representation=ValueTestRepresentation(
            source_extension=case.extension or match.extension_name,
            target_extension=case.to_extension,
            from_array_name=harness.from_array,
            to_array_name=harness.to_array,
        ),
    )

def load_convert_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    harness: HarnessPrimitiveNames | None = None,
) -> ValueTestCasePlan | None:
    if case.expected_rule is not None or case.to_type is None:
        return None
    match = _load_convert_match(case, specs)
    if match is None or match.target is None:
        return None
    if case.extension is not None and (harness is None or harness.to_array is None):
        return None
    vector_inputs = _vector_inputs(case)
    if len(vector_inputs) != 1 or len(case.expected) == 0:
        return None
    source_lanes = _valid_generic_lanes(case.type_tag, len(vector_inputs[0]))
    return ValueTestCasePlan(
        kind="load_convert",
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=case.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=source_lanes,
        inputs=ValueTestInputs(vectors=vector_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        invocation=ValueTestInvocation(
            result_kind=match.result_kind,
            param_kinds=match.param_kinds,
        ),
        target=ValueTestTarget(
            type_tag=case.to_type,
            base_spelling=match.target.base_spelling,
            lanes=len(case.expected),
        ),
        representation=(
            ValueTestRepresentation(
                source_extension=match.extension_name,
                target_extension=match.target.extension_isa,
                to_array_name=harness.to_array if harness else None,
            )
            if case.extension is not None
            else None
        ),
    )

def convert_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
) -> ValueTestCasePlan | None:
    if case.index is None or case.expected_rule is not None:
        return None
    match = _convert_match(case, specs)
    if match is None or match.target is None or match.target.lane_parameter is None:
        return None
    vector_inputs = _vector_inputs(case)
    out_lanes = int(match.target.lane_parameter)
    if (
        len(vector_inputs) != 1
        or len(vector_inputs[0]) != case.lanes
        or len(case.expected) != out_lanes
    ):
        return None
    return ValueTestCasePlan(
        kind="convert",
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=case.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=case.lanes or 0,
        inputs=ValueTestInputs(vectors=vector_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        target=ValueTestTarget(
            type_tag=case.to_type,
            base_spelling=match.target.base_spelling,
            lanes=out_lanes,
        ),
        index=ValueTestIndex(value=str(case.index)),
    )

def repr_cast_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    harness: HarnessPrimitiveNames | None = None,
) -> ValueTestCasePlan | None:
    if case.expected_rule is not None:
        return None
    match = _repr_cast_match(case, specs)
    if match is None or match.target is None:
        return None
    if case.extension is not None and (
        harness is None or not harness.round_trip_ready
    ):
        return None
    vector_inputs = _vector_inputs(case)
    if case.lanes is None or len(vector_inputs) != 1 or len(vector_inputs[0]) != case.lanes:
        return None
    target_lanes = len(case.expected)
    if target_lanes == 0:
        return None
    return ValueTestCasePlan(
        kind="repr_cast",
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=case.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=case.lanes,
        inputs=ValueTestInputs(vectors=vector_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        target=ValueTestTarget(
            type_tag=case.to_type,
            base_spelling=match.target.base_spelling,
            lanes=target_lanes,
        ),
        representation=(
            ValueTestRepresentation(
                source_extension=match.extension_name,
                target_extension=match.target.extension_isa,
                from_array_name=harness.from_array if harness else None,
                to_array_name=harness.to_array if harness else None,
            )
            if case.extension is not None
            else None
        ),
    )


def lane_convert_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    harness: HarnessPrimitiveNames,
    catalog: Catalog,
    backend_id: str,
) -> ValueTestCasePlan | None:
    if case.expected_rule is not None or case.lanes is None:
        return None
    match = _lane_convert_match(case, specs)
    if match is None or match.result_vector_param is None:
        return None
    target_param = next(
        (
            param
            for param in match.type_params
            if param.name == match.result_vector_param
            and param.base_type_binding == case.to_type
        ),
        None,
    )
    if target_param is None or target_param.base_type_binding_spelling is None:
        return None
    target_extension = (
        _unconditional_sized_fallback_extension(catalog, backend_id)
        if case.extension is not None
        else None
    )
    if case.extension is not None and (
        not harness.round_trip_ready or target_extension is None
    ):
        return None
    vector_inputs = _vector_inputs(case)
    if (
        len(vector_inputs) != 1
        or len(vector_inputs[0]) != case.lanes
        or len(case.expected) != case.lanes
    ):
        return None
    return ValueTestCasePlan(
        kind="lane_convert",
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=case.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=case.lanes,
        inputs=ValueTestInputs(vectors=vector_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        invocation=ValueTestInvocation(
            result_kind=match.result_kind,
            param_kinds=match.param_kinds,
            caller_unsafe=public_call_requires_unsafe(specs),
        ),
        target=ValueTestTarget(
            type_tag=case.to_type,
            base_spelling=target_param.base_type_binding_spelling,
            lanes=case.lanes,
        ),
        representation=(
            ValueTestRepresentation(
                source_extension=match.extension_name,
                target_extension=target_extension,
                from_array_name=harness.from_array,
                to_array_name=harness.to_array,
            )
            if case.extension is not None
            else None
        ),
    )


def _unconditional_sized_fallback_extension(
    catalog: Catalog, backend_id: str
) -> str | None:
    candidates = tuple(
        extension.name
        for extension in catalog.extensions.values()
        if extension.supports_backend(backend_id)
        and extension.is_unconditional_implementation_fallback
        and DEFAULT_SUPPORT_POLICY.uses_sized_vector(extension)
    )
    return candidates[0] if len(candidates) == 1 else None


def extension_repr_case(
    kind: str,
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    harness: HarnessPrimitiveNames,
) -> ValueTestCasePlan | None:
    if case.expected_rule is not None:
        return None
    match = _extension_repr_match(case, specs)
    if match is None:
        return None
    vector_inputs = _vector_inputs(case)
    imm_inputs = _scalar_inputs(case)
    if len(imm_inputs) != 1:
        return None
    if kind == "extension_extract":
        lanes = case.lanes or (len(vector_inputs[0]) if vector_inputs else None)
        if lanes is None or len(vector_inputs) != 1 or len(vector_inputs[0]) != lanes:
            return None
    else:
        lanes = case.lanes or (len(vector_inputs[1]) if len(vector_inputs) > 1 else None)
        if lanes is None or len(vector_inputs) != 2 or len(vector_inputs[1]) != lanes:
            return None
    return ValueTestCasePlan(
        kind=kind,
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=case.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=lanes,
        inputs=ValueTestInputs(vectors=vector_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        index=ValueTestIndex(value=imm_inputs[0]),
        representation=ValueTestRepresentation(
            source_extension=case.extension or match.extension_name,
            target_extension=case.to_extension,
            from_array_name=harness.from_array,
            to_array_name=harness.to_array,
        ),
    )


def target_imask_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    backend: ValueTestBackendSupport,
) -> ValueTestCasePlan | None:
    """Plan a direct integral-mask operation whose result belongs to ToVec."""

    if (
        case.expected_rule is not None
        or len(case.expected) != 1
        or case.extension is None
        or (case.to_type is None) == (case.to_extension is None)
    ):
        return None
    match = next(
        (
            spec
            for spec in specs
            if spec.type_tag == case.type_tag
            and spec.extension_name == case.extension
            and spec.target is not None
            and (
                (
                    case.to_type is not None
                    and spec.target.base_tag == case.to_type
                    and spec.target.extension_isa == spec.extension_name
                )
                or (
                    case.to_extension is not None
                    and spec.target.base_tag == case.type_tag
                    and spec.target.extension_isa == case.to_extension
                )
            )
        ),
        None,
    )
    if match is None or match.target is None or not _args_match(case, match.param_kinds):
        return None
    source_bits = _fixed_extension_bits(catalog, match.extension_name)
    target_bits = _fixed_extension_bits(catalog, match.target.extension_isa)
    source_lanes = (
        _whole_lanes(source_bits, match.type_tag) if source_bits is not None else None
    )
    target_lanes = (
        _whole_lanes(target_bits, match.target.base_tag)
        if target_bits is not None
        else None
    )
    mask_inputs = _mask_inputs(case)
    scalar_inputs = _scalar_inputs(case)
    if source_lanes is None or target_lanes is None or len(scalar_inputs) != 1:
        return None
    source_extension = catalog.extensions.get(match.extension_name)
    target_extension = catalog.extensions.get(match.target.extension_isa)
    if source_extension is None or target_extension is None:
        return None
    predicate_harness: ValueTestTargetImaskHarness | None = None
    source_is_predicate = source_extension.imask_policy.kind == "same_as_mask_type"
    target_is_predicate = target_extension.imask_policy.kind == "same_as_mask_type"
    if source_is_predicate != target_is_predicate:
        return None
    if source_is_predicate:
        source_template = source_extension.test_mask_from_bits.get(backend.backend_id)
        target_template = target_extension.test_mask_from_bits.get(backend.backend_id)
        check_template = target_extension.test_mask_check.get(backend.backend_id)
        parsed_masks = tuple(mask_bits_value(value) for value in mask_inputs)
        expected_bits = mask_bits_value(case.expected[0])
        if (
            source_template is None
            or target_template is None
            or check_template is None
            or expected_bits is None
            or any(value is None for value in parsed_masks)
        ):
            return None
        predicate_harness = ValueTestTargetImaskHarness(
            source_mask_from_bits_template=source_template,
            target_mask_from_bits_template=target_template,
            target_mask_check_template=check_template,
            mask_bits=tuple(value for value in parsed_masks if value is not None),
            expected_mask_bits=expected_bits,
        )
    return ValueTestCasePlan(
        kind="target_imask",
        function_name=_function_name(name, index, case),
        case_name=case.name,
        call_name=name,
        type_tag=match.type_tag,
        base_spelling=match.base_type_spelling,
        lanes=source_lanes,
        inputs=ValueTestInputs(masks=mask_inputs, scalars=scalar_inputs),
        expectation=ValueTestExpectation(
            values=case.expected,
            comparison=case.comparison,
        ),
        invocation=ValueTestInvocation(
            result_kind=match.result_kind,
            param_kinds=match.param_kinds,
        ),
        target=ValueTestTarget(
            type_tag=match.target.base_tag,
            base_spelling=match.target.base_spelling,
            lanes=target_lanes,
        ),
        representation=ValueTestRepresentation(
            source_extension=match.extension_name,
            target_extension=match.target.extension_isa,
        ),
        target_imask_harness=predicate_harness,
    )


def _fixed_extension_bits(catalog: Catalog, name: str) -> int | None:
    extension = catalog.extensions.get(name)
    if extension is not None:
        return (
            extension.vector_bits
            if extension.vector_bits_kind == "fixed" and extension.vector_bits > 0
            else None
        )
    widths = {
        candidate.vector_bits
        for candidate in catalog.extensions.values()
        if candidate.isa_name == name
        and candidate.vector_bits_kind == "fixed"
        and candidate.vector_bits > 0
    }
    return next(iter(widths)) if len(widths) == 1 else None

# Random inputs swept per (primitive, type, extension) by one compiled fuzz function. 256 keeps
# the values binary fast while covering far more of the input space than the handful of authored
# cases. Deterministic: the seed is derived from the function name, so a failure reproduces.
FUZZ_ITERATIONS = 256

# The generic reference keeps a mask in 64 bits, so it is no oracle for wider vectors.
_GENERIC_MASK_LANES = 64


def fuzz_seed(function_name: str) -> int:
    """A stable 64-bit seed from the function name (FNV-1a, mixed) — unlike ``hash()`` it is
    constant across runs, so a reported seed reproduces the exact input stream."""

    digest = 0xCBF29CE484222325
    for byte in function_name.encode("utf-8"):
        digest = ((digest ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return (digest ^ SEED_MIX_64) & 0xFFFFFFFFFFFFFFFF or 1  # xorshift must not start at 0


def differential_fuzz_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive | None = None,
    iterations: int = FUZZ_ITERATIONS,
) -> list[ValueTestCasePlan]:
    """Random-input differential cases: one runtime PRNG loop per hardware extension, comparing
    ``prim<Hw>`` against the generic scalar reference ``prim<Ref>`` over ``iterations`` random
    inputs. Needs no authored inputs — the generic impl is the oracle. Every argument must be a
    vector, a mask, a lane-typed scalar or the destination of a store; each emitted slot derives
    its own lane count from the extension width, and boolean generic parameters are swept over
    both values. A floating-point sum whose order is open gets inputs that sum exactly."""

    spec0 = specs[0]
    if harness.from_array is None:
        return []
    if (
        not spec0.param_kinds
        or any(
            kind not in ({"m", "ptr", "v"} if spec0.result_kind == "void" else {"m", "s", "v"})
            for kind in spec0.param_kinds
        )
    ):
        return []
    if spec0.result_kind == "m" and harness.to_integral is None:
        return []
    if "m" in spec0.param_kinds and harness.to_mask is None:
        return []
    emitted: list[ValueTestCasePlan] = []
    for spec, extension in fixed_hardware_specs(specs, catalog):
        lanes = _whole_lanes(extension.vector_bits, spec.type_tag)
        base_spelling = _base_spelling((spec,), spec.type_tag)
        if lanes is None or base_spelling is None or lanes > _GENERIC_MASK_LANES:
            continue
        nonzero_argument_index = _fuzz_nonzero_argument_index(
            primitive,
            spec.type_tag,
        )
        # A scalar overload shares its name with the per-lane one; keep both functions apart.
        shape = "_scalar" if "s" in spec.param_kinds else ""
        for suffix, generic_values in _fuzz_generic_values(spec):
            function_name = (
                f"fuzz_diff_{spec.extension_name}_{_sanitize(name)}{shape}"
                f"_{spec.type_tag}{axis_name_suffix(spec.axis)}{suffix}"
            )
            emitted.append(
                ValueTestCasePlan(
                    kind="differential_fuzz",
                    function_name=function_name,
                    case_name=f"{name}:fuzz",
                    call_name=name,
                    type_tag=spec.type_tag,
                    base_spelling=base_spelling,
                    lanes=lanes,
                    invocation=ValueTestInvocation(
                        result_kind=spec.result_kind,
                        param_kinds=spec.param_kinds,
                        axis_args=tuple(value for _name, value in spec.axis),
                        generic_defaults=generic_values,
                    ),
                    expectation=ValueTestExpectation(either_zero=either_zero(spec)),
                    differential=ValueTestDifferential(
                        hardware_extension=spec.extension_name,
                        from_array_name=harness.from_array,
                        to_array_name=harness.to_array,
                        to_integral_name=harness.to_integral,
                        to_mask_name=harness.to_mask,
                        mask_from_bits_template=(
                            extension.test_mask_from_bits.get(backend_id)
                            if "m" in spec.param_kinds
                            else None
                        ),
                        nonzero_argument_index=nonzero_argument_index,
                        lane_bit_count_argument_index=(
                            _fuzz_lane_bit_count_argument_index(primitive)
                        ),
                        exact_sum_inputs=_sum_order_is_open(spec),
                        fuzz_seed=fuzz_seed(function_name),
                        fuzz_iterations=iterations,
                    ),
                    memory=_store_destination(spec),
                )
            )
    return emitted


def _store_destination(spec: LoweredSpecialization) -> ValueTestMemory | None:
    """Without the alignment promise, a store goes one lane behind an aligned address."""

    if "ptr" not in spec.param_kinds or dict(spec.axis).get("aligned") != "false":
        return None
    return ValueTestMemory(buffer_offset=1)


def _sum_order_is_open(spec: LoweredSpecialization) -> bool:
    rules = spec.primitive_semantics.floating_rules
    return (
        SCALAR_TYPE_INFOS[spec.type_tag].floating
        and rules is not None
        and rules.sum_order is SumOrderRule.ANY
    )


def axis_name_suffix(axis: tuple[tuple[str, str], ...]) -> str:
    return "".join(f"_{name}_{_sanitize(value)}" for name, value in axis)


def fixed_hardware_specs(
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
) -> Iterator[tuple[LoweredSpecialization, Extension]]:
    """Specializations a fixed-width hardware test can run, with their extension."""

    for spec in specs:
        extension = catalog.extensions.get(spec.extension_name)
        if (
            extension is not None
            and extension.default_test_target
            and not spec.uses_sized_vector
            and extension.vector_bits > 0
        ):
            yield spec, extension


def hardware_checked_bases(
    base: ValueTestCasePlan,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
) -> list[ValueTestCasePlan]:
    """Repeat a generic case's operands at the width of each hardware extension.

    A checked call with an invalid operand has no expected lanes, so every width can reuse
    the authored operands and none needs its own authored case."""

    if harness.from_array is None or ("m" in base.invocation.param_kinds and harness.to_mask is None):
        return []
    emitted: list[ValueTestCasePlan] = []
    for spec, extension in fixed_hardware_specs(specs, catalog):
        lanes = _whole_lanes(extension.vector_bits, spec.type_tag)
        if spec.type_tag != base.type_tag or lanes is None:
            continue
        repeats = -(-lanes // base.lanes)
        emitted.append(
            replace(
                base,
                kind="differential",
                expectation=ValueTestExpectation(),
                function_name=(
                    f"test_diff_{spec.extension_name}_{base.function_name.removeprefix('test_')}"
                ),
                lanes=lanes,
                inputs=replace(
                    base.inputs,
                    vectors=tuple(
                        (values * repeats)[:lanes] for values in base.inputs.vectors
                    ),
                    masks=tuple(
                        _repeat_mask(mask, base.lanes, min(lanes, MASK_LITERAL_LANES))
                        for mask in base.inputs.masks
                    ),
                ),
                differential=ValueTestDifferential(
                    hardware_extension=spec.extension_name,
                    from_array_name=harness.from_array,
                    to_array_name=harness.to_array,
                    to_integral_name=harness.to_integral,
                    to_mask_name=harness.to_mask,
                    mask_from_bits_template=(
                        extension.test_mask_from_bits.get(backend_id)
                        if base.inputs.masks
                        else None
                    ),
                ),
            )
        )
    return emitted


def _repeat_mask(mask: str, source_lanes: int, lanes: int) -> str:
    bits = int(mask, 0) & ((1 << source_lanes) - 1)
    repeated = sum(bits << offset for offset in range(0, lanes, source_lanes))
    return str(repeated & ((1 << lanes) - 1))


def _fuzz_generic_values(
    spec: LoweredSpecialization,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Name suffix and values for each boolean combination; other parameters keep defaults."""

    choices = tuple(
        tuple(dict.fromkeys((default, "true", "false"))) if typ == "bool" else (default,)
        for _name, typ, default in spec.generic_params
    )
    defaults = tuple(default for _name, _typ, default in spec.generic_params)
    return tuple(
        (
            "".join(
                f"_{name}_{value}"
                for (name, _typ, default), value in zip(spec.generic_params, values)
                if value != default
            ),
            values,
        )
        for values in (product(*choices) if defaults else ((),))
    )


def _fuzz_nonzero_argument_index(
    primitive: Primitive | None,
    type_tag: str,
) -> int | None:
    if primitive is None:
        return None
    contract = primitive.arithmetic
    if (
        contract is None
        or not any(
            condition.kind is PreconditionKind.ACTIVE_DIVISOR_NONZERO
            and precondition_applies_to_type(condition, type_tag)
            for condition in primitive.preconditions
        )
    ):
        return None
    binding = contract.binding(ArithmeticOperandRole.DIVISOR)
    if binding is None or binding.parameter_kind != "v":
        return None
    return binding.parameter_index


def _fuzz_lane_bit_count_argument_index(primitive: Primitive | None) -> int | None:
    """The count its caller must keep below the lane width. Wrapping shifts have no such
    precondition, so fuzzing gives them any count."""

    for condition in () if primitive is None else primitive.preconditions:
        if condition.kind is PreconditionKind.SHIFT_COUNT_IN_RANGE:
            binding = condition.binding(OperandRole.COUNT)
            return None if binding is None else binding.parameter_index
    return None


def differential_cases(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
) -> list[ValueTestCasePlan]:
    if case.lanes is None or case.expected_rule is not None or case.index is not None:
        return []
    if harness.from_array is None:
        return []
    base_spelling = _base_spelling(specs, case.type_tag)
    vector_inputs = _vector_inputs(case)
    mask_inputs = _mask_inputs(case)
    scalar_inputs = _scalar_inputs(case)
    if base_spelling is None:
        return []
    if "ptr" in specs[0].param_kinds:
        # A store's destination has no authored operand, so inputs do not line up by position.
        mask_inputs, scalar_inputs = _maskish_inputs(case), ()
        if (len(vector_inputs), len(mask_inputs)) != (
            specs[0].param_kinds.count("v"),
            specs[0].param_kinds.count("m"),
        ):
            return []
    elif not _args_match(case, specs[0].param_kinds):
        return []
    if specs[0].result_kind == "m" and harness.to_integral is None:
        return []
    if "m" in specs[0].param_kinds and harness.to_mask is None:
        return []
    immediate = None
    if "sImm" in specs[0].param_kinds:
        if len(scalar_inputs) != 1 or specs[0].immediate is None:
            return []
        immediate = _immediate_value(scalar_inputs[0], specs[0].immediate)
    emitted: list[ValueTestCasePlan] = []
    for spec, extension in fixed_hardware_specs(specs, catalog):
        if spec.type_tag != case.type_tag:
            continue
        if _whole_lanes(extension.vector_bits, case.type_tag) != case.lanes:
            continue
        axis_args = _axis_args(spec, case)
        if axis_args != tuple(value for _name, value in spec.axis):
            continue  # The case selects another specialization on this axis.
        emitted.append(
            ValueTestCasePlan(
                kind="differential",
                function_name=(
                    f"test_diff_{spec.extension_name}_{_sanitize(case.name)}"
                    f"{axis_name_suffix(tuple(item for item in spec.axis if item[0] not in case.attrs))}"
                ),
                case_name=case.name,
                call_name=name,
                type_tag=case.type_tag,
                base_spelling=base_spelling,
                lanes=case.lanes,
                inputs=ValueTestInputs(
                    vectors=vector_inputs,
                    masks=mask_inputs,
                    scalars=scalar_inputs,
                ),
                expectation=ValueTestExpectation(
                    comparison=case.comparison,
                    either_zero=either_zero(spec),
                ),
                invocation=ValueTestInvocation(
                    result_kind=specs[0].result_kind,
                    param_kinds=specs[0].param_kinds,
                    axis_args=axis_args,
                    generic_defaults=tuple(
                        default
                        for _name, _type, default in specs[0].generic_params
                    ),
                    immediate=immediate,
                    caller_unsafe=public_call_requires_unsafe(specs),
                ),
                differential=ValueTestDifferential(
                    hardware_extension=spec.extension_name,
                    from_array_name=harness.from_array,
                    to_array_name=harness.to_array,
                    to_integral_name=harness.to_integral,
                    to_mask_name=harness.to_mask,
                    mask_from_bits_template=(
                        extension.test_mask_from_bits.get(backend_id)
                        if mask_inputs
                        else None
                    ),
                ),
                memory=_store_destination(spec),
            )
        )
    return emitted

def extension_harness_available(
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
) -> bool:
    return _extension_repr_match(case, specs) is not None

__all__ = (
    "load_convert_case",
    "convert_case",
    "lane_convert_case",
    "repr_cast_case",
    "extension_repr_case",
    "axis_name_suffix",
    "differential_cases",
    "extension_harness_available",
    "fixed_hardware_specs",
    "fuzz_seed",
    "hardware_checked_bases",
)
