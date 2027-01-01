"""Promotion helpers for processor declarations."""

from __future__ import annotations

from tslc.catalog.processors import BackendProcessorMarkers, Processor
from tslc.syntax.access import child as _child
from tslc.syntax.access import children as _children
from tslc.syntax.access import field_text as _field_text
from tslc.syntax.access import list_text as _list_text
from tslc.syntax.access import source_span as _source_span
from tslc.syntax.ast import ParsedTslField


def _build_processors(
    fields: list[ParsedTslField], backend_ids: frozenset[str]
) -> dict[str, Processor]:
    processors = (
        Processor(
            vendor=vendor.key.text,
            model=entry.key.text,
            description=_field_text(_child(entry, "description")) or "",
            profiles=tuple(_list_text(_child(entry, "profiles"))),
            backends={
                backend.key.text: BackendProcessorMarkers(
                    defined_by=tuple(_list_text(_child(backend, "defined_by"))),
                    target_cpu=tuple(_list_text(_child(backend, "target_cpu"))),
                )
                for backend in _children(entry)
                if backend.key.text in backend_ids
            },
            source=_source_span(entry.source),
        )
        for field in fields
        for vendor in _children(field)
        for entry in _children(vendor)
    )
    return {processor.name: processor for processor in processors}
