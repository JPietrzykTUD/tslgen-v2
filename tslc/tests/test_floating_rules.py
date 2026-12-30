"""Floating-point rules: source contract, documentation, and derived value tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from tslc.catalog.builder import CatalogBuilder
from tslc.catalog.floating import (
    MixedZerosRule,
    NanInputRule,
    PrimitiveFloatingRules,
    SumOrderRule,
    floating_rules_documentation,
)
from tslc.catalog.model import Catalog, Primitive
from tslc.catalog.validation import validate_catalog
from tslc.catalog_cli import _primitive
from tslc.compiler_assets import load_default_tsl_grammar
from tslc.sources import SourceDocument
from tslc.syntax.parser import TslParser
from tslc.value_tests.floating_cases import (
    derived_case_widths,
    derived_floating_cases,
    reduce_extremum,
)

_PATH = Path("tslctmp/floating-rules.tsl").resolve()
_IGNORED = PrimitiveFloatingRules(
    nan_input=NanInputRule.IGNORED, mixed_zeros=MixedZerosRule.EITHER
)
_RETURNS_OPERAND = ("nan_input returns_operand", "mixed_zeros returns_operand")


def _reduction(rules: str, *, name: str = "low", masked: bool = False) -> str:
    return (
        f"prim<s:={'(m,v)' if masked else 'v'}> {name}({'mask, ' if masked else ''}vec):\n"
        "  operation horizontal_min\n"
        "  operand_roles:\n"
        + ("    control_mask mask\n" if masked else "")
        + "    primary vec\n"
        + rules
    )


def _rules(*lines: str) -> str:
    return "  floating_rules:\n" + "".join(f"    {line}\n" for line in lines)


def _pick(returned: str, *, answers: tuple[str, ...] = _RETURNS_OPERAND) -> str:
    return "prim<v:=(v,v)> pick(left, right):\n" + _rules(
        *answers, "operand_roles:", f"  returned {returned}"
    )


def _build(text: str) -> tuple[Catalog, tuple[str, ...], tuple[str, ...]]:
    parsed = TslParser(load_default_tsl_grammar()).parse(
        (SourceDocument(_PATH, text, "", "tsl"),)
    )
    assert parsed.diagnostics == ()
    built = CatalogBuilder().build(parsed)
    assert built.catalog is not None
    diagnostics = (
        *built.diagnostics,
        *validate_catalog(built.catalog, parsed, required_backends=()),
    )
    assert all(item.span is not None for item in diagnostics)
    return (
        built.catalog,
        tuple(item.code for item in diagnostics),
        tuple(item.message for item in diagnostics),
    )


def test_rules_are_promoted_for_reductions_sums_and_lane_picks() -> None:
    catalog, codes, _messages = _build(
        _reduction(_rules("nan_input ignored", "mixed_zeros either"))
        + "prim<s:=v> total(vec):\n"
        "  operation horizontal_add\n"
        "  operand_roles:\n"
        "    primary vec\n"
        + _rules("sum_order any")
        + _pick("right")
    )

    assert codes == ()
    values = {
        primitive.name: primitive.floating_rules.values
        for primitive in catalog.primitives
        if primitive.floating_rules is not None
    }
    assert values == {
        "low": (("mixed_zeros", "either"), ("nan_input", "ignored")),
        "pick": (
            ("mixed_zeros", "returns_operand"),
            ("nan_input", "returns_operand"),
            ("returned", "right"),
        ),
        "total": (("sum_order", "any"),),
    }


@pytest.mark.parametrize(
    ("source", "code", "fragment"),
    (
        (
            _reduction(""),
            "TSL-CATALOG-OPERATION-MISSING-FLOATING-RULES",
            "answers 'mixed_zeros', 'nan_input'",
        ),
        (
            _reduction(_rules("nan_input ignored")),
            "TSL-CATALOG-MISSING-FLOATING-RULES-FIELD",
            "must declare 'mixed_zeros'",
        ),
        (
            _reduction(_rules("nan_input skipped", "mixed_zeros either")),
            "TSL-CATALOG-FLOATING-RULE",
            "unknown NaN input rule 'skipped'",
        ),
        (
            _reduction(_rules("nan_input returns_operand", "mixed_zeros either")),
            "TSL-CATALOG-FLOATING-RULE-OPERATION",
            "'nan_input' with value 'returns_operand'",
        ),
        (
            _reduction(
                _rules("nan_input ignored", "mixed_zeros either", "sum_order any")
            ),
            "TSL-CATALOG-FLOATING-RULE-OPERATION",
            "'sum_order' with value 'any'",
        ),
        (
            _reduction(_rules("nan_input ignored", "mixed_zeros either", "rounding up")),
            "TSL-CATALOG-UNKNOWN-FLOATING-RULES-FIELD",
            "'rounding'",
        ),
        (
            _reduction(
                _rules(
                    "nan_input ignored",
                    "mixed_zeros either",
                    "operand_roles:",
                    "  returned vec",
                )
            ),
            "TSL-CATALOG-FLOATING-RULES-OPERAND-ROLE",
            "admit no operand role",
        ),
        (
            _pick("right").replace("returned right", "primary right"),
            "TSL-CATALOG-FLOATING-RULES-OPERAND-ROLE",
            "exactly the operand role 'returned'",
        ),
        (
            _pick("middle"),
            "TSL-CATALOG-INVALID-OPERAND-PARAMETER",
            "'middle'",
        ),
        (
            _pick("right", answers=("nan_input ignored", "mixed_zeros returns_operand")),
            "TSL-CATALOG-FLOATING-RULE-OPERATION",
            "'nan_input' with value 'ignored'",
        ),
        (
            "prim<v:=(v,v)> pick(left, right):\n" + _rules(*_RETURNS_OPERAND),
            "TSL-CATALOG-FLOATING-RULES-OPERATION",
            "no floating-point result open",
        ),
        (
            _pick("right").replace("v:=(v,v)", "m:=(v,v)"),
            "TSL-CATALOG-FLOATING-RULES-OPERATION",
            "no floating-point result open",
        ),
    ),
)
def test_unusable_rules_are_diagnosed(source: str, code: str, fragment: str) -> None:
    _catalog, codes, messages = _build(source)

    assert code in codes
    assert any(fragment in message for message in messages), messages


def test_documentation_states_the_declared_rules() -> None:
    catalog, _codes, _messages = _build(_pick("right"))
    picked = catalog.primitives[0].floating_rules
    assert picked is not None

    assert floating_rules_documentation(_IGNORED, masked=True) == (
        "NaN lanes are ignored; the result is NaN only if every active lane is NaN. "
        "If the result is zero and the active lanes hold zeros of both signs, either "
        "zero may be returned."
    )
    assert floating_rules_documentation(picked, masked=False) == (
        "If either lane is NaN or both lanes are zero, the result is the lane of "
        "`right`."
    )
    assert "any order" in floating_rules_documentation(
        PrimitiveFloatingRules(sum_order=SumOrderRule.ANY), masked=False
    )


@pytest.mark.parametrize(
    ("values", "smallest", "greatest"),
    (
        (("NAN", "-2.0", "3.0", "1.0"), "-2.0", "3.0"),
        (("1.0", "-2.0", "3.0", "NAN"), "-2.0", "3.0"),
        (("-2.0", "NAN", "NAN", "3.0"), "-2.0", "3.0"),
        (("NAN", "NAN", "-2.0", "NAN"), "-2.0", "-2.0"),
        (("NAN", "INFINITY", "NAN", "NAN"), "INFINITY", "INFINITY"),
        (("NAN", "-INFINITY", "NAN", "NAN"), "-INFINITY", "-INFINITY"),
        (("NAN", "NAN"), "NAN", "NAN"),
    ),
)
def test_reduction_oracle_matches_hand_written_results(
    values: tuple[str, ...], smallest: str, greatest: str
) -> None:
    assert reduce_extremum(values, _IGNORED, smaller=True) == smallest
    assert reduce_extremum(values, _IGNORED, smaller=False) == greatest


@pytest.mark.parametrize(("returned", "index"), (("left", 0), ("right", 1)))
def test_returned_operand_cases_expect_the_bound_operand(
    returned: str, index: int
) -> None:
    catalog, codes, _messages = _build(_pick(returned))
    assert codes == ()

    cases = {
        case.name: case
        for case in derived_floating_cases(catalog.primitives[0], (128,))
    }

    assert set(cases) == {
        f"pick_{type_tag}_rule_{label}_x{lanes}"
        for type_tag, lanes in (("f32", 4), ("f64", 2))
        for label in ("nan", "mixed_zeros")
    }
    for case in cases.values():
        assert case.expected == case.inputs[index].values
    zeros = cases["pick_f32_rule_mixed_zeros_x4"]
    assert all(
        {first, second} == {"0.0", "-0.0"}
        for first, second in zip(zeros.inputs[0].values, zeros.inputs[1].values)
    )
    # Each operand is NaN alone at least once, also in the shortest vector.
    nan = cases["pick_f64_rule_nan_x2"]
    assert all("NAN" in argument.values for argument in nan.inputs)


def test_same_name_declarations_must_agree_on_the_rules() -> None:
    _catalog, codes, messages = _build(_pick("left") + _pick("right"))

    assert codes
    assert any("floating_rules contract" in message for message in messages), messages


def test_catalog_inspection_shows_the_rules(catalog: Catalog) -> None:
    shown = _primitive(_corpus_primitives(catalog, "min")[0])

    assert shown["floating_rules"] == {
        "mixed_zeros": "returns_operand",
        "nan_input": "returns_operand",
        "returned": "vec_b",
    }


def _corpus_primitives(catalog: Catalog, name: str) -> tuple[Primitive, ...]:
    return tuple(item for item in catalog.primitives if item.name == name)


@pytest.mark.parametrize(
    ("name", "declarations", "expected"),
    (
        (
            "max",
            1,
            {
                "nan_input": "returns_operand",
                "mixed_zeros": "returns_operand",
                "returned": "vec_a",
            },
        ),
        (
            "min",
            1,
            {
                "nan_input": "returns_operand",
                "mixed_zeros": "returns_operand",
                "returned": "vec_b",
            },
        ),
        ("hmax", 2, {"nan_input": "ignored", "mixed_zeros": "either"}),
        ("hmin", 2, {"nan_input": "ignored", "mixed_zeros": "either"}),
        ("hadd", 2, {"sum_order": "any"}),
    ),
)
def test_corpus_declares_every_open_floating_result(
    catalog: Catalog, name: str, declarations: int, expected: dict[str, str]
) -> None:
    primitives = _corpus_primitives(catalog, name)

    assert len(primitives) == declarations
    for primitive in primitives:
        assert primitive.floating_rules is not None
        assert dict(primitive.floating_rules.values) == expected


def test_derived_cases_cover_every_vector_width_and_mask_shape(catalog: Catalog) -> None:
    widths = derived_case_widths(catalog)
    assert {
        extension.vector_bits
        for extension in catalog.extensions.values()
        if extension.default_test_target and extension.vector_bits >= 128
    } == set(widths)
    assert {128, 256, 512} < set(widths)

    for name in ("max", "min", "hmax", "hmin"):
        for primitive in _corpus_primitives(catalog, name):
            cases = derived_floating_cases(primitive, widths)
            masked = "m" in primitive.signature.split(":=")[1]

            assert {(case.type_tag, case.lanes) for case in cases} == {
                (type_tag, width // bits)
                for type_tag, bits in (("f32", 32), ("f64", 64))
                for width in widths
            }
            assert all(any(arg.kind == "mask" for arg in case.inputs) is masked for case in cases)
            assert len({case.name for case in cases}) == len(cases)
            assert not {case.name for case in cases} & {
                case.name for case in primitive.tests
            }
            # The source keeps an authored NaN case next to the derived ones.
            assert any("nan" in case.tags for case in primitive.tests)
    for primitive in _corpus_primitives(catalog, "hadd"):
        assert derived_floating_cases(primitive, widths) == ()


def test_derived_masked_case_ignores_inactive_lanes(catalog: Catalog) -> None:
    masked = next(
        item for item in _corpus_primitives(catalog, "hmin") if len(item.parameters) == 2
    )
    cases = {case.name: case for case in derived_floating_cases(masked, (128,))}

    skipped = cases["hmin_f32_rule_mask_nan_inactive_x4"]
    assert skipped.inputs[0].mask_bits == "5"
    assert skipped.inputs[1].values == ("1.0", "NAN", "-1.0", "NAN")
    assert skipped.expected == ("-1.0",)
    only_nan = cases["hmin_f32_rule_mask_nan_all_active_x4"]
    assert only_nan.inputs[1].values == ("NAN", "-2.0", "NAN", "0.0")
    assert only_nan.expected == ("NAN",)
