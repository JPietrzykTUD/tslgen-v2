"""Value-test cases derived from a primitive's declared floating-point rules.

The expected values follow from the rules alone. They therefore also check the
``generic`` implementation, which the differential tests use as their reference.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import partial

from tslc.catalog.floating import (
    MixedZerosRule,
    NanInputRule,
    PrimitiveFloatingRules,
)
from tslc.catalog.model import Catalog, Primitive, TestArg, TestCase
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.catalog.semantics import OperandBinding, OperandRole, PrimitiveOperation
from tslc.catalog.test_cases import derive_test_case_name

_TYPE_TAGS = ("f32", "f64")
# The shortest vector of `generic` and of both scalable instruction sets.
_MINIMUM_VECTOR_BITS = 128
_NAN = "NAN"


@dataclass(frozen=True, slots=True)
class _Case:
    label: str
    vectors: tuple[tuple[str, ...], ...]
    expected: tuple[str, ...]
    active: tuple[bool, ...] | None = None


def derived_case_widths(catalog: Catalog) -> tuple[int, ...]:
    """Every vector width that a derived case must fill to reach a hardware extension."""

    return tuple(
        sorted(
            {_MINIMUM_VECTOR_BITS}
            | {
                extension.vector_bits
                for extension in catalog.extensions.values()
                if extension.default_test_target
                and extension.vector_bits >= _MINIMUM_VECTOR_BITS
            }
        )
    )


def derived_floating_cases(
    primitive: Primitive, vector_bits: tuple[int, ...]
) -> tuple[TestCase, ...]:
    """Cases for every NaN and signed-zero answer that ``primitive`` declares."""

    rules = primitive.floating_rules
    if rules is None:
        return ()
    operation = primitive.operation
    plan: Callable[[int], Iterator[_Case]]
    if rules.returned_operand is not None:
        plan = partial(
            _returned_operand_cases,
            returned=rules.returned_operand,
            operands=len(primitive.parameters),
        )
    elif operation is not None and operation.kind in (
        PrimitiveOperation.HORIZONTAL_MAX,
        PrimitiveOperation.HORIZONTAL_MIN,
    ):
        plan = partial(
            _reduction_cases,
            rules=rules,
            smaller=operation.kind is PrimitiveOperation.HORIZONTAL_MIN,
            masked=operation.binding(OperandRole.CONTROL_MASK) is not None,
        )
    else:
        return ()
    return tuple(
        _test_case(primitive, rules, type_tag, case)
        for type_tag in _TYPE_TAGS
        for bits in vector_bits
        for case in plan(bits // SCALAR_TYPE_INFOS[type_tag].bit_width)
    )


def reduce_extremum(
    values: Sequence[str], rules: PrimitiveFloatingRules, *, smaller: bool
) -> str:
    """The extremum of ``values`` under ``rules``. A zero stands for either zero."""

    if (rules.nan_input, rules.mixed_zeros) != (
        NanInputRule.IGNORED,
        MixedZerosRule.EITHER,
    ):
        raise ValueError(f"no reduction follows the floating rules {rules.values!r}")
    numbers = [value for value in values if not math.isnan(float(value))]
    if not numbers:
        return _NAN
    return min(numbers, key=float) if smaller else max(numbers, key=float)


def _finite_lanes(lanes: int) -> list[str]:
    """Distinct ordinary values in mixed order."""

    return [str(float((5 * lane + 3) % lanes - lanes // 2)) for lane in range(lanes)]


def _with_nan(values: Sequence[str], nan_lanes: Iterable[int]) -> tuple[str, ...]:
    positions = frozenset(nan_lanes)
    return tuple(
        _NAN if lane in positions else value for lane, value in enumerate(values)
    )


def _signed_zeros(lanes: int, smaller: bool) -> tuple[str, ...]:
    """Zeros of both signs that no other lane beats."""

    worse = "1.0" if smaller else "-1.0"
    return ("0.0", "-0.0", *(worse for _ in range(lanes - 4)), "-0.0", "0.0")[:lanes]


def _reduction_cases(
    lanes: int, *, rules: PrimitiveFloatingRules, smaller: bool, masked: bool
) -> Iterator[_Case]:
    finite = _finite_lanes(lanes)
    middle = lanes // 2
    # An implementation that starts from this value or replaces NaN by it must
    # still tell it apart from a vector of only NaN.
    neutral = "INFINITY" if smaller else "-INFINITY"
    every = (True,) * lanes
    even = tuple(lane % 2 == 0 for lane in range(lanes))
    upper = tuple(lane >= middle for lane in range(lanes))
    inputs = [
        ("nan_first", _with_nan(finite, range(1)), every),
        ("nan_all", (_NAN,) * lanes, every),
        ("mixed_zeros", _signed_zeros(lanes, smaller), every),
    ]
    if masked:
        inputs += [
            ("nan_inactive", _with_nan(finite, range(1, lanes, 2)), even),
            ("nan_inactive_half", _with_nan(finite, range(middle)), upper),
            ("nan_all_active", _with_nan(finite, range(0, lanes, 2)), even),
        ]
    else:
        inputs += [
            ("nan_last", _with_nan(finite, range(lanes - 1, lanes)), every),
            ("nan_lower_half", _with_nan(finite, range(middle)), every),
            ("nan_upper_half", _with_nan(finite, range(middle, lanes)), every),
            ("nan_even_lanes", _with_nan(finite, range(0, lanes, 2)), every),
            (
                "nan_except_infinity",
                tuple(neutral if lane == middle else _NAN for lane in range(lanes)),
                every,
            ),
        ]
    for label, values, active in inputs:
        used = [value for value, keep in zip(values, active, strict=True) if keep]
        yield _Case(
            label,
            (values,),
            (reduce_extremum(used, rules, smaller=smaller),),
            active if masked else None,
        )


def _returned_operand_cases(
    lanes: int, *, returned: OperandBinding, operands: int
) -> Iterator[_Case]:
    """Lanes on which the rules alone decide: the result is the returned operand's lane."""

    for label, pairs in (
        ("nan", ((_NAN, "1.0"), ("1.0", _NAN), (_NAN, "-INFINITY"), ("INFINITY", _NAN))),
        ("mixed_zeros", (("-0.0", "0.0"), ("0.0", "-0.0"))),
    ):
        repeated = [pairs[lane % len(pairs)] for lane in range(lanes)]
        result = tuple(value for value, _other in repeated)
        other = tuple(value for _result, value in repeated)
        yield _Case(
            label,
            tuple(
                result if index == returned.parameter_index else other
                for index in range(operands)
            ),
            result,
        )


def _test_case(
    primitive: Primitive,
    rules: PrimitiveFloatingRules,
    type_tag: str,
    case: _Case,
) -> TestCase:
    lanes = len(case.vectors[0])
    tags = (
        "rule",
        *(("mask",) if case.active is not None else ()),
        case.label,
        f"x{lanes}",
    )
    mask = (
        ()
        if case.active is None
        else (
            TestArg(
                kind="mask",
                mask_bits=str(
                    sum(1 << lane for lane, used in enumerate(case.active) if used)
                ),
            ),
        )
    )
    return TestCase(
        name=derive_test_case_name(
            primitive_name=primitive.name, type_tag=type_tag, tags=tags
        ),
        type_tag=type_tag,
        tags=tags,
        inputs=(
            *mask,
            *(TestArg(kind="vector", values=values) for values in case.vectors),
        ),
        expected=case.expected,
        lanes=lanes,
        source=rules.source,
    )


__all__ = ("derived_case_widths", "derived_floating_cases", "reduce_extremum")
