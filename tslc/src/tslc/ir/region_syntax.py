"""Syntax-only models and parsers for recognized TSIL region shells.

These helpers deliberately do not resolve queries, choose implementations, or
render backend code. Catalog validation and lowering consume the same parsed
shells so accepted source forms have one owner below both stages.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

from tslc.ir.segments import RawText, Region, Segment
from tslc.ir.text import skip_string, split_selector_terms, split_top_level

_CALL_NAME = re.compile(r"(@?[A-Za-z_][A-Za-z0-9_]*)")
CAST_TYPE_KINDS = frozenset({"value", "ptr", "const_ptr"})

VarSelectorKind = Literal["inferred", "typed", "init_register", "register_array"]
MaskSelectorKind = Literal[
    "lane_true",
    "lane_false",
    "none",
    "all",
    "test",
    "test_imask",
    "set",
    "clear",
    "set_to",
]


def split_arg_groups(segments: tuple[Segment, ...]) -> list[tuple[Segment, ...]]:
    """Split a segment stream into depth-zero comma-separated argument groups."""

    groups: list[list[Segment]] = [[]]
    depth = 0
    for segment in segments:
        if isinstance(segment, Region):
            groups[-1].append(segment)
            continue
        text = segment.text
        start = 0
        index = 0
        while index < len(text):
            char = text[index]
            if char == '"':
                index = skip_string(text, index)
                continue
            if char in "(<[":
                depth += 1
            elif char in ")>]" and depth > 0:
                depth -= 1
            elif char == "," and depth == 0:
                piece = text[start:index]
                if piece.strip():
                    groups[-1].append(RawText(piece))
                groups.append([])
                start = index + 1
            index += 1
        tail = text[start:]
        if tail.strip():
            groups[-1].append(RawText(tail))
    return [tuple(group) for group in groups]


def segments_text(segments: tuple[Segment, ...]) -> str:
    """Reconstruct source text for a segment group."""

    return "".join(
        segment.full_text if isinstance(segment, Region) else segment.text
        for segment in segments
    ).strip()


def strip_outer_parens(text: str) -> str:
    """Remove balanced parentheses that wrap the *whole* expression, e.g.
    ``( A && B )`` -> ``A && B``. A leading ``(`` that closes before the end
    (``( A ) && B``) is left intact — it isn't wrapping the whole text."""

    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        wraps = True
        for i, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(text) - 1:
                    wraps = False
                    break
        if not wraps:
            break
        text = text[1:-1].strip()
    return text


def _split_top_level_op(text: str, op: str) -> list[str]:
    """Split ``text`` on the two-char operator ``op`` at paren/bracket/string depth
    zero (so an operator inside a nested call is not a split point)."""

    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            i = skip_string(text, i)
            continue
        if ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth -= 1
        elif depth == 0 and text[i : i + 2] == op:
            parts.append(text[start:i])
            i += 2
            start = i
            continue
        i += 1
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()]


@dataclass(frozen=True, slots=True)
class ConditionLeaf:
    """An opaque boolean sub-condition (a query or a symbolic predicate)."""

    text: str


@dataclass(frozen=True, slots=True)
class ConditionAnd:
    """``a && b [&& …]`` — ``&&`` binds tighter than ``||``."""

    terms: tuple["ConditionTerm", ...]


@dataclass(frozen=True, slots=True)
class ConditionOr:
    """``a || b [|| …]`` of already-parsed terms."""

    terms: tuple["ConditionTerm", ...]


ConditionTerm = ConditionOr | ConditionAnd | ConditionLeaf


def parse_condition(text: str) -> ConditionTerm:
    """Parse an ``if`` boolean condition into typed ``Or``/``And``/``Leaf`` terms.

    The grammar is ``||`` / ``&&`` of parenthesizable leaves (``&&`` binds
    tighter); leaves stay opaque text. Evaluation and rendering both walk this
    one parsed tree, so the accepted condition grammar has a single owner."""

    text = strip_outer_parens(text)
    ors = _split_top_level_op(text, "||")
    if len(ors) > 1:
        return ConditionOr(tuple(parse_condition(part) for part in ors))
    ands = _split_top_level_op(text, "&&")
    if len(ands) > 1:
        return ConditionAnd(tuple(parse_condition(part) for part in ands))
    return ConditionLeaf(text.strip())


@dataclass(frozen=True, slots=True)
class GenericParamReference:
    """An exact symbolic reference to a declared ``generic_params`` name:
    ``Name`` or ``!Name``. Text that merely *mentions* a declared name
    (``foo(Name)``, ``Name.bar``) is not a reference."""

    name: str
    negated: bool


def parse_generic_param_reference(
    text: str, declared_names: Collection[str]
) -> GenericParamReference | None:
    """Recognize ``ident`` / ``!ident`` where ``ident`` is a declared generic
    parameter. Returns None for any other form so callers skip instead of
    passing unresolved text through to the emitted target code."""

    term = text.strip()
    negated = term.startswith("!")
    name = term[1:] if negated else term
    if name in declared_names:
        return GenericParamReference(name=name, negated=negated)
    return None


@dataclass(frozen=True, slots=True)
class LoopSelector:
    """Parsed ``loop<variant[, modifiers…]>`` selector terms."""

    variant: str
    modifiers: tuple[str, ...] = ()


def parse_loop_selector(selector_text: str) -> LoopSelector:
    """Parse a ``loop`` selector into its variant term plus trailing modifiers.

    Both implementation-state classification and loop lowering consume this
    parse, so the two stages cannot tokenize the same selector differently."""

    terms = split_top_level(selector_text.strip())
    if not terms:
        return LoopSelector(variant="")
    return LoopSelector(variant=terms[0], modifiers=tuple(terms[1:]))


@dataclass(frozen=True, slots=True)
class ParsedCallSelector:
    primitive_ref: str
    type_args: tuple[str, ...] = ()
    attrs: tuple[tuple[str, str], ...] = ()
    forwarded_preconditions: tuple[str, ...] = ()
    discharged_preconditions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CallPreconditionSyntaxOccurrence:
    disposition: Literal["forward", "discharge"]
    condition: str
    start: int
    end: int


def parse_call_selector(selector_text: str) -> ParsedCallSelector | None:
    """Parse a primitive call selector and its precondition dispositions."""

    selector = selector_text.strip()
    if not selector.startswith("primitive="):
        return None
    rest = selector[len("primitive=") :].strip()
    match = _CALL_NAME.match(rest)
    if match is None:
        return None
    primitive_ref = match.group(1)
    rest = rest[match.end() :].strip()
    type_args: tuple[str, ...] = ()
    if rest.startswith("["):
        bracket = _take_bracket(rest)
        if bracket is None:
            return None
        type_text, rest = bracket
        type_args = tuple(split_top_level(type_text)) if type_text else ()
        rest = rest.strip()
    attrs: tuple[tuple[str, str], ...] = ()
    forwarded: tuple[str, ...] = ()
    discharged: tuple[str, ...] = ()
    seen: set[str] = set()
    order = {"attrs": 0, "forward": 1, "discharge": 2}
    last_order = -1
    while rest:
        if not rest.startswith(","):
            return None
        rest = rest[1:].strip()
        bag_match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", rest)
        if bag_match is None:
            return None
        bag_name = bag_match.group(1)
        if bag_name not in order or bag_name in seen or order[bag_name] < last_order:
            return None
        bracket = _take_bracket(rest[bag_match.end() :].lstrip())
        if bracket is None:
            return None
        bag_text, rest = bracket
        if bag_name == "attrs":
            parsed_attrs = _parse_attrs(bag_text)
            if parsed_attrs is None:
                return None
            attrs = parsed_attrs
        else:
            parsed_names = _parse_identifier_list(bag_text)
            if parsed_names is None:
                return None
            if bag_name == "forward":
                forwarded = parsed_names
            else:
                discharged = parsed_names
        seen.add(bag_name)
        last_order = order[bag_name]
        rest = rest.strip()
    return ParsedCallSelector(
        primitive_ref=primitive_ref,
        type_args=type_args,
        attrs=attrs,
        forwarded_preconditions=forwarded,
        discharged_preconditions=discharged,
    )


def _parse_attrs(attr_text: str) -> tuple[tuple[str, str], ...] | None:
    attrs: list[tuple[str, str]] = []
    for term in split_top_level(attr_text):
        key, sep, value = term.partition("=")
        if not sep or not key.strip() or not value.strip():
            return None
        attrs.append((key.strip(), value.strip()))
    return tuple(attrs)


def _parse_identifier_list(text: str) -> tuple[str, ...] | None:
    names = tuple(split_top_level(text))
    if not names or any(_CALL_NAME.fullmatch(name) is None for name in names):
        return None
    return names


def call_precondition_syntax_occurrences(
    selector_text: str,
    parsed: ParsedCallSelector | None = None,
) -> tuple[CallPreconditionSyntaxOccurrence, ...]:
    """Locate disposition condition tokens relative to the selector text."""

    selector = parsed or parse_call_selector(selector_text)
    if selector is None:
        return ()
    records: list[CallPreconditionSyntaxOccurrence] = []
    search_start = 0
    disposition_values: tuple[
        tuple[Literal["forward", "discharge"], tuple[str, ...]], ...
    ] = (
        ("forward", selector.forwarded_preconditions),
        ("discharge", selector.discharged_preconditions),
    )
    for disposition, names in disposition_values:
        if not names:
            continue
        bag_match = re.search(rf"\b{disposition}\s*\[", selector_text[search_start:])
        if bag_match is None:
            continue
        open_offset = search_start + bag_match.end() - 1
        bracket = _take_bracket(selector_text[open_offset:])
        if bracket is None:
            continue
        inner, _rest = bracket
        cursor = open_offset + 1
        for name in names:
            match = re.search(rf"\b{re.escape(name)}\b", selector_text[cursor:])
            if match is None or match.start() >= len(inner) + open_offset + 1 - cursor:
                continue
            start = cursor + match.start()
            records.append(
                CallPreconditionSyntaxOccurrence(
                    disposition=disposition,
                    condition=name,
                    start=start,
                    end=start + len(name),
                )
            )
            cursor = start + len(name)
        search_start = open_offset + len(inner) + 2
    return tuple(records)


def _take_bracket(text: str) -> tuple[str, str] | None:
    if not text.startswith("["):
        return None
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            index = skip_string(text, index)
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return text[1:index], text[index + 1 :]
        index += 1
    return None


@dataclass(frozen=True, slots=True)
class CastSelector:
    variant: str | None
    type_kind: str = "value"
    unsupported_terms: tuple[str, ...] = ()

    @property
    def is_valid(self) -> bool:
        return self.variant is not None and not self.unsupported_terms


def parse_cast_selector(text: str) -> CastSelector:
    terms = split_selector_terms(text)
    if not terms:
        return CastSelector(None)
    variant = terms[0].strip() or None
    type_kind = "value"
    unsupported: list[str] = []
    seen_type = False
    for term in terms[1:]:
        if term.startswith("type="):
            value = term[len("type=") :].strip()
            if seen_type or value not in CAST_TYPE_KINDS:
                unsupported.append(term)
            else:
                type_kind = value
                seen_type = True
            continue
        unsupported.append(term)
    return CastSelector(variant, type_kind, tuple(unsupported))


@dataclass(frozen=True, slots=True)
class VarSelector:
    variant: str
    kind: VarSelectorKind


def parse_var_selector(selector_text: str, arity: int) -> VarSelector | None:
    variant = selector_text.strip()
    if variant in {"infer", "const_infer"} and arity >= 2:
        return VarSelector(variant, "inferred")
    if variant in {"typed", "const_typed"} and arity == 3:
        return VarSelector(variant, "typed")
    if variant in {"init_register", "const_init_register"} and arity == 1:
        return VarSelector(variant, "init_register")
    if variant == "register_array" and arity == 3:
        return VarSelector(variant, "register_array")
    return None


@dataclass(frozen=True, slots=True)
class MaskSelector:
    kind: MaskSelectorKind
    op: str


def parse_mask_selector(selector_text: str, arity: int) -> MaskSelector | None:
    selector_terms = tuple(split_selector_terms(selector_text))
    kind_by_shape: dict[tuple[tuple[str, ...], int], MaskSelectorKind] = {
        (("lane_true",), 0): "lane_true",
        (("lane_false",), 0): "lane_false",
        (("none",), 0): "none",
        (("all",), 0): "all",
        (("test",), 2): "test",
        (("test", "imask"), 2): "test_imask",
        (("set",), 2): "set",
        (("clear",), 2): "clear",
        (("set_to",), 3): "set_to",
    }
    kind = kind_by_shape.get((selector_terms, arity))
    return None if kind is None else MaskSelector(kind=kind, op=selector_terms[0])


@dataclass(frozen=True, slots=True)
class IntrinsicSelector:
    """Parsed selector of ``intrin<name[, build[...]]>``."""

    name: str | None
    build: bool
    modifiers: tuple[tuple[str, str], ...]
    unsupported_terms: tuple[str, ...] = ()

    @classmethod
    def parse(cls, selector_text: str) -> "IntrinsicSelector":
        terms = split_selector_terms(selector_text)
        if not terms:
            return cls(name=None, build=False, modifiers=())
        if _has_top_level_whitespace(terms[0]):
            return cls(terms[0], False, (), (terms[0],))
        modifiers: list[tuple[str, str]] = []
        unsupported_terms: list[str] = []
        build = False
        for term in terms[1:]:
            if term == "build":
                build = True
            elif term.startswith("build[") and term.endswith("]"):
                build = True
                modifiers.extend(_parse_modifier_terms(term[len("build[") : -1]))
            else:
                unsupported_terms.append(term)
        return cls(terms[0], build, tuple(modifiers), tuple(unsupported_terms))

    def get(self, key: str) -> str | None:
        for name, value in self.modifiers:
            if name == key:
                return value
        return None

    def immediate_forward(self) -> tuple[int, str] | None:
        for name, value in self.modifiers:
            match = re.fullmatch(r"immediate\((\d+)\)", name)
            if match:
                return int(match.group(1)), value
        return None


def _parse_modifier_terms(text: str) -> tuple[tuple[str, str], ...]:
    modifiers: list[tuple[str, str]] = []
    for term in split_selector_terms(text):
        key, sep, value = term.partition("=")
        if sep:
            modifiers.append((key.strip(), value.strip()))
    return tuple(modifiers)


def _has_top_level_whitespace(text: str) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "(<[":
            depth += 1
        elif char in ")>]" and depth:
            depth -= 1
        elif depth == 0 and char.isspace():
            return True
    return False


__all__ = (
    "CAST_TYPE_KINDS",
    "CastSelector",
    "ConditionAnd",
    "ConditionLeaf",
    "ConditionOr",
    "ConditionTerm",
    "CallPreconditionSyntaxOccurrence",
    "GenericParamReference",
    "IntrinsicSelector",
    "LoopSelector",
    "MaskSelector",
    "ParsedCallSelector",
    "VarSelector",
    "parse_call_selector",
    "call_precondition_syntax_occurrences",
    "parse_cast_selector",
    "parse_condition",
    "parse_generic_param_reference",
    "parse_loop_selector",
    "parse_mask_selector",
    "parse_var_selector",
    "segments_text",
    "split_arg_groups",
    "strip_outer_parens",
)
