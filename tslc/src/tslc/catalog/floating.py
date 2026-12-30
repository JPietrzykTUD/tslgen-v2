"""Typed answers to floating-point questions that instruction sets answer differently."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from tslc.catalog.semantics import OperandBinding, PrimitiveOperation
from tslc.diagnostics import SourceSpan


class NanInputRule(StrEnum):
    IGNORED = "ignored"
    RETURNS_OPERAND = "returns_operand"


class MixedZerosRule(StrEnum):
    EITHER = "either"
    RETURNS_OPERAND = "returns_operand"


class SumOrderRule(StrEnum):
    ANY = "any"


NAN_INPUT_RULE_DESCRIPTIONS: Mapping[NanInputRule, str] = MappingProxyType(
    {
        NanInputRule.IGNORED: (
            "Skips NaN lanes; the result is NaN only if every participating lane is NaN."
        ),
        NanInputRule.RETURNS_OPERAND: (
            "Returns the lane of the bound `returned` operand if any operand lane is NaN."
        ),
    }
)
MIXED_ZEROS_RULE_DESCRIPTIONS: Mapping[MixedZerosRule, str] = MappingProxyType(
    {
        MixedZerosRule.EITHER: (
            "May return either zero if the result is zero and both signs occur."
        ),
        MixedZerosRule.RETURNS_OPERAND: (
            "Returns the lane of the bound `returned` operand if all operand lanes are zero."
        ),
    }
)
SUM_ORDER_RULE_DESCRIPTIONS: Mapping[SumOrderRule, str] = MappingProxyType(
    {
        SumOrderRule.ANY: (
            "May add the lanes in any order, so a rounded sum can differ between targets."
        ),
    }
)


@dataclass(frozen=True, slots=True)
class FloatingRulesSpec:
    """The questions one kind of primitive leaves open, with the answers it admits."""

    nan_input: frozenset[NanInputRule] = frozenset()
    mixed_zeros: frozenset[MixedZerosRule] = frozenset()
    sum_order: frozenset[SumOrderRule] = frozenset()
    returns_operand: bool = False


@dataclass(frozen=True, slots=True)
class PrimitiveFloatingRules:
    """The floating-point results one primitive declaration promises or leaves open.

    A field is ``None`` when its question does not arise for the primitive. The
    rules never apply to integer lanes.
    """

    nan_input: NanInputRule | None = None
    mixed_zeros: MixedZerosRule | None = None
    sum_order: SumOrderRule | None = None
    returned_operand: OperandBinding | None = None
    source: SourceSpan | None = None

    @property
    def values(self) -> tuple[tuple[str, str], ...]:
        """The declared answers in declaration-independent order."""

        returned = self.returned_operand
        return tuple(
            (name, value)
            for name, value in (
                ("mixed_zeros", self.mixed_zeros),
                ("nan_input", self.nan_input),
                ("returned", None if returned is None else returned.parameter_name),
                ("sum_order", self.sum_order),
            )
            if value is not None
        )


_REDUCTION_SPEC = FloatingRulesSpec(
    nan_input=frozenset({NanInputRule.IGNORED}),
    mixed_zeros=frozenset({MixedZerosRule.EITHER}),
)
FLOATING_RULES_SPECS: Mapping[PrimitiveOperation, FloatingRulesSpec] = MappingProxyType(
    {
        PrimitiveOperation.HORIZONTAL_ADD: FloatingRulesSpec(
            sum_order=frozenset({SumOrderRule.ANY})
        ),
        PrimitiveOperation.HORIZONTAL_MAX: _REDUCTION_SPEC,
        PrimitiveOperation.HORIZONTAL_MIN: _REDUCTION_SPEC,
    }
)
# A primitive without a declared operation that binds the operand it returns.
RETURNED_OPERAND_SPEC = FloatingRulesSpec(
    nan_input=frozenset({NanInputRule.RETURNS_OPERAND}),
    mixed_zeros=frozenset({MixedZerosRule.RETURNS_OPERAND}),
    returns_operand=True,
)


def floating_rules_documentation(
    rules: PrimitiveFloatingRules, *, masked: bool
) -> str:
    """The sentences a reader of the generated library needs, derived from the rules."""

    lanes = "active lane" if masked else "lane"
    sentences: list[str] = []
    if rules.nan_input is NanInputRule.IGNORED:
        sentences.append(
            f"NaN lanes are ignored; the result is NaN only if every {lanes} is NaN."
        )
    if rules.mixed_zeros is MixedZerosRule.EITHER:
        sentences.append(
            f"If the result is zero and the {lanes}s hold zeros of both signs, "
            "either zero may be returned."
        )
    if rules.returned_operand is not None:
        conditions = [
            condition
            for applies, condition in (
                (
                    rules.nan_input is NanInputRule.RETURNS_OPERAND,
                    "either lane is NaN",
                ),
                (
                    rules.mixed_zeros is MixedZerosRule.RETURNS_OPERAND,
                    "both lanes are zero",
                ),
            )
            if applies
        ]
        sentences.append(
            f"If {' or '.join(conditions)}, the result is the lane of "
            f"`{rules.returned_operand.parameter_name}`."
        )
    if rules.sum_order is SumOrderRule.ANY:
        sentences.append(
            "Floating-point lanes may be added in any order, so a rounded sum can "
            "differ between targets."
        )
    return " ".join(sentences)


def nan_input_rule_values() -> tuple[str, ...]:
    return tuple(sorted(value.value for value in NanInputRule))


def mixed_zeros_rule_values() -> tuple[str, ...]:
    return tuple(sorted(value.value for value in MixedZerosRule))


def sum_order_rule_values() -> tuple[str, ...]:
    return tuple(sorted(value.value for value in SumOrderRule))


__all__ = (
    "FLOATING_RULES_SPECS",
    "MIXED_ZEROS_RULE_DESCRIPTIONS",
    "NAN_INPUT_RULE_DESCRIPTIONS",
    "RETURNED_OPERAND_SPEC",
    "SUM_ORDER_RULE_DESCRIPTIONS",
    "FloatingRulesSpec",
    "MixedZerosRule",
    "NanInputRule",
    "PrimitiveFloatingRules",
    "SumOrderRule",
    "floating_rules_documentation",
    "mixed_zeros_rule_values",
    "nan_input_rule_values",
    "sum_order_rule_values",
)
