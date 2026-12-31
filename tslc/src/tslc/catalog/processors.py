"""Processors that a build can name, promoted from source data."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from tslc.diagnostics import SourceSpan


@dataclass(frozen=True, slots=True)
class BackendProcessorMarkers:
    """How one backend's compiler reveals that it builds for a processor."""

    defined_by: tuple[str, ...] = ()
    target_cpu: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Processor:
    """One processor, named ``vendor::processor``.

    A processor says nothing about results or required instructions. It only
    lets an implementation variant be the choice where it is faster.
    """

    vendor: str
    model: str
    description: str = ""
    # Machine profiles whose explicit choice names this processor.
    profiles: tuple[str, ...] = ()
    backends: Mapping[str, BackendProcessorMarkers] = field(default_factory=dict)
    source: SourceSpan | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "backends",
            MappingProxyType(dict(sorted(self.backends.items()))),
        )

    @property
    def name(self) -> str:
        return f"{self.vendor}::{self.model}"

    def markers(self, backend_id: str) -> BackendProcessorMarkers:
        return self.backends.get(backend_id, BackendProcessorMarkers())


__all__ = ("BackendProcessorMarkers", "Processor")
