"""Validation for `processors:` declarations and the variants tailored for them."""

from __future__ import annotations

from collections.abc import Collection
from difflib import get_close_matches
import re

from tslc.catalog.model import Catalog
from tslc.catalog.processors import Processor
from tslc.catalog.validation._schema_common import (
    diagnose_duplicate_fields,
    is_scalar_list,
    validate_known_fields,
)
from tslc.diagnostics import Diagnostic, SourceSpan, diagnostic_at
from tslc.syntax.access import children, source_span
from tslc.syntax.ast import ParsedTslField

KNOWN_PROCESSOR_FIELDS = frozenset({"description", "profiles"})
KNOWN_PROCESSOR_BACKEND_FIELDS = frozenset({"defined_by", "target_cpu"})
_NAME_PART_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def validate_processors(
    field: ParsedTslField,
    backend_ids: frozenset[str],
    diagnostics: list[Diagnostic],
) -> None:
    vendors = children(field)
    diagnose_duplicate_fields(vendors, diagnostics, label="processor vendor")
    for vendor in vendors:
        entries = children(vendor)
        diagnose_duplicate_fields(entries, diagnostics, label="processor")
        for part in (vendor, *entries):
            if _NAME_PART_RE.fullmatch(part.key.text) is None:
                diagnostics.append(
                    _malformed(
                        f"processor name part {part.key.text!r} must consist of "
                        "lowercase letters, digits, and underscores",
                        source_span(part.key.source),
                    )
                )
        for entry in entries:
            owner = f"processor '{vendor.key.text}::{entry.key.text}'"
            fields = children(entry)
            diagnose_duplicate_fields(fields, diagnostics, label=f"{owner} field")
            validate_known_fields(
                fields, KNOWN_PROCESSOR_FIELDS | backend_ids, diagnostics, owner=owner
            )
            for item in fields:
                if item.key.text == "profiles":
                    _validate_list(item, owner, diagnostics)
                elif item.key.text in backend_ids:
                    markers = children(item)
                    validate_known_fields(
                        markers,
                        KNOWN_PROCESSOR_BACKEND_FIELDS,
                        diagnostics,
                        owner=f"{owner} {item.key.text}",
                    )
                    for marker in markers:
                        _validate_list(marker, owner, diagnostics)


def validate_processor_catalog(
    catalog: Catalog, diagnostics: list[Diagnostic]
) -> None:
    """Every marker and profile names one processor, and every variant a known one."""

    owners: dict[tuple[str, str], Processor] = {}
    for processor in catalog.processors.values():
        claims = [("profile", name) for name in processor.profiles]
        for backend_id, markers in processor.backends.items():
            claims.extend((backend_id, name) for name in markers.defined_by)
            claims.extend((backend_id, name) for name in markers.target_cpu)
        for claim in claims:
            first = owners.setdefault(claim, processor)
            if first is not processor:
                diagnostics.append(
                    _malformed(
                        f"{claim[0]} name {claim[1]!r} stands for both processor "
                        f"{first.name!r} and {processor.name!r}",
                        processor.source,
                    )
                )

    checked: set[SourceSpan | None] = set()
    for primitive in catalog.primitives:
        for implementation in primitive.implementations:
            chosen: dict[str, str] = {}
            for variant in implementation.variants:
                for name in variant.tailored_for:
                    other = chosen.setdefault(name, variant.name)
                    if variant.source in checked:
                        continue
                    if name not in catalog.processors:
                        diagnostics.append(
                            _unknown_processor(name, variant.source, catalog.processors)
                        )
                    elif other != variant.name:
                        diagnostics.append(
                            _malformed(
                                f"variants {other!r} and {variant.name!r} of "
                                f"primitive {primitive.name!r} are both tailored "
                                f"for {name!r}",
                                variant.source,
                            )
                        )
            checked.update(variant.source for variant in implementation.variants)


def validate_processor_profiles(
    processors: Collection[Processor], profile_names: Collection[str]
) -> list[Diagnostic]:
    """Machine profiles are loaded after the catalog, so this check runs with them."""

    return [
        _malformed(
            f"processor {processor.name!r} lists unknown machine profile {name!r}",
            processor.source,
        )
        for processor in processors
        for name in processor.profiles
        if name not in profile_names
    ]


def _validate_list(
    field: ParsedTslField, owner: str, diagnostics: list[Diagnostic]
) -> None:
    if not is_scalar_list(field):
        diagnostics.append(
            _malformed(
                f"{field.key.text!r} of {owner} must be a list of names",
                source_span(field.source),
            )
        )


def _unknown_processor(
    name: str, source: SourceSpan | None, known: Collection[str]
) -> Diagnostic:
    suggestion = get_close_matches(name, sorted(known), n=1)
    return diagnostic_at(
        severity="error",
        code="TSL-CATALOG-UNKNOWN-PROCESSOR",
        message=f"unknown processor {name!r} in tailored_for",
        source=source,
        help=(
            f"did you mean {suggestion[0]!r}?"
            if suggestion
            else "processors are declared as vendor::processor in processors:"
        ),
    )


def _malformed(message: str, source: SourceSpan | None) -> Diagnostic:
    return diagnostic_at(
        severity="error",
        code="TSL-CATALOG-MALFORMED-PROCESSOR",
        message=message,
        source=source,
    )


__all__ = (
    "validate_processor_catalog",
    "validate_processor_profiles",
    "validate_processors",
)
