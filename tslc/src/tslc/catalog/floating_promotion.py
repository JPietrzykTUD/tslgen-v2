"""Validation and promotion for primitive ``floating_rules`` blocks."""

from __future__ import annotations

from collections.abc import Collection
from enum import StrEnum

from tslc.catalog._semantic_promotion_common import (
    closed_members,
    enum_member,
    joined,
    member_value_source,
)
from tslc.catalog.floating import (
    FLOATING_RULES_SPECS,
    RETURNED_OPERAND_SPEC,
    FloatingRulesSpec,
    MixedZerosRule,
    NanInputRule,
    PrimitiveFloatingRules,
    SumOrderRule,
    mixed_zeros_rule_values,
    nan_input_rule_values,
    sum_order_rule_values,
)
from tslc.catalog.semantic_promotion import operand_bindings
from tslc.catalog.semantics import OperandRole, PrimitiveSemanticContract
from tslc.catalog.signatures import parse_signature
from tslc.diagnostics import Diagnostic, diagnostic_at
from tslc.syntax.access import child, source_span
from tslc.syntax.ast import ParsedPrimitiveDeclaration, ParsedTslField


KNOWN_FLOATING_RULES_FIELDS = frozenset(
    {"mixed_zeros", "nan_input", "operand_roles", "sum_order"}
)
_LABEL = "floating-rules"


def build_floating_rules(
    declaration: ParsedPrimitiveDeclaration,
    semantic: PrimitiveSemanticContract | None,
    diagnostics: list[Diagnostic],
) -> PrimitiveFloatingRules | None:
    fields = declaration.fields_by_name("floating_rules")
    if not fields:
        if semantic is not None and semantic.kind in FLOATING_RULES_SPECS:
            diagnostics.append(
                diagnostic_at(
                    severity="error",
                    code="TSL-CATALOG-OPERATION-MISSING-FLOATING-RULES",
                    message=(
                        f"operation {semantic.kind.value!r} on primitive "
                        f"{declaration.name!r} requires a 'floating_rules' field "
                        "that answers "
                        + joined(_required_fields(FLOATING_RULES_SPECS[semantic.kind]))
                    ),
                    source=semantic.operation_source or semantic.source,
                )
            )
        return None
    if len(fields) != 1:
        return None
    field = fields[0].field
    spec = _rules_spec(field, semantic)
    if spec is None or (spec.returns_operand and not _has_only_vectors(declaration)):
        diagnostics.append(
            diagnostic_at(
                severity="error",
                code="TSL-CATALOG-FLOATING-RULES-OPERATION",
                message=(
                    f"primitive {declaration.name!r} leaves no floating-point "
                    "result open that floating rules could settle"
                ),
                source=source_span(field.source),
                help=(
                    "floating rules apply to "
                    + joined(item.value for item in FLOATING_RULES_SPECS)
                    + ", and to a primitive over vectors only that declares no "
                    "operation and binds the operand it returns"
                ),
            )
        )
        return None
    start_diagnostics = len(diagnostics)
    members = closed_members(
        declaration,
        field,
        KNOWN_FLOATING_RULES_FIELDS,
        _LABEL,
        diagnostics,
        required=_required_fields(spec),
    )
    nan_input = enum_member(
        declaration,
        members.get("nan_input"),
        NanInputRule,
        nan_input_rule_values(),
        "NaN input rule",
        "TSL-CATALOG-FLOATING-RULE",
        diagnostics,
    )
    mixed_zeros = enum_member(
        declaration,
        members.get("mixed_zeros"),
        MixedZerosRule,
        mixed_zeros_rule_values(),
        "mixed zeros rule",
        "TSL-CATALOG-FLOATING-RULE",
        diagnostics,
    )
    sum_order = enum_member(
        declaration,
        members.get("sum_order"),
        SumOrderRule,
        sum_order_rule_values(),
        "sum order rule",
        "TSL-CATALOG-FLOATING-RULE",
        diagnostics,
    )
    _validate_answer(declaration, members, "nan_input", nan_input, spec.nan_input, diagnostics)
    _validate_answer(
        declaration, members, "mixed_zeros", mixed_zeros, spec.mixed_zeros, diagnostics
    )
    _validate_answer(declaration, members, "sum_order", sum_order, spec.sum_order, diagnostics)
    roles_field = members.get("operand_roles")
    bindings = (
        () if roles_field is None else operand_bindings(declaration, roles_field, diagnostics)
    )
    if roles_field is not None and tuple(item.role for item in bindings) != (
        (OperandRole.RETURNED,) if spec.returns_operand else ()
    ):
        diagnostics.append(
            diagnostic_at(
                severity="error",
                code="TSL-CATALOG-FLOATING-RULES-OPERAND-ROLE",
                message=(
                    f"floating rules on primitive {declaration.name!r} "
                    + (
                        f"must bind exactly the operand role {OperandRole.RETURNED.value!r}"
                        if spec.returns_operand
                        else "do not return an operand and admit no operand role"
                    )
                ),
                source=source_span(roles_field.source),
            )
        )
    if len(diagnostics) != start_diagnostics:
        return None
    return PrimitiveFloatingRules(
        nan_input=nan_input,
        mixed_zeros=mixed_zeros,
        sum_order=sum_order,
        returned_operand=bindings[0] if bindings else None,
        source=source_span(field.source),
    )


def _rules_spec(
    field: ParsedTslField, semantic: PrimitiveSemanticContract | None
) -> FloatingRulesSpec | None:
    if semantic is not None:
        return FLOATING_RULES_SPECS.get(semantic.kind)
    return RETURNED_OPERAND_SPEC if child(field, "operand_roles") is not None else None


def _has_only_vectors(declaration: ParsedPrimitiveDeclaration) -> bool:
    shape = parse_signature(declaration.signature)
    return shape is not None and {shape.result_kind, *shape.param_kinds} == {"v"}


def _required_fields(spec: FloatingRulesSpec) -> tuple[str, ...]:
    return tuple(
        name
        for name, required in (
            ("mixed_zeros", spec.mixed_zeros),
            ("nan_input", spec.nan_input),
            ("operand_roles", spec.returns_operand),
            ("sum_order", spec.sum_order),
        )
        if required
    )


def _validate_answer(
    declaration: ParsedPrimitiveDeclaration,
    members: dict[str, ParsedTslField],
    name: str,
    answer: StrEnum | None,
    admitted: Collection[StrEnum],
    diagnostics: list[Diagnostic],
) -> None:
    if answer is None or answer in admitted:
        return
    member = members[name]
    diagnostics.append(
        diagnostic_at(
            severity="error",
            code="TSL-CATALOG-FLOATING-RULE-OPERATION",
            message=(
                f"primitive {declaration.name!r} does not admit floating rule "
                f"{name!r} with value {answer.value!r}"
            ),
            source=member_value_source(member) or source_span(member.source),
            help=(
                f"admitted values: {joined(item.value for item in admitted)}"
                if admitted
                else "the question does not arise for this primitive"
            ),
        )
    )


__all__ = ("KNOWN_FLOATING_RULES_FIELDS", "build_floating_rules")
