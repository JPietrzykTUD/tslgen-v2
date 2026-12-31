"""Shared helpers for generated-project rendering."""

from __future__ import annotations

from tslc.names import identifier_slug
from tslc.output.artifacts import Artifact


def slug(profile_name: str) -> str:
    """A safe C++/Rust/CMake identifier for a profile."""

    return identifier_slug(profile_name)


def processor_file_stem(processor_name: str) -> str:
    """``amd::zen4`` -> ``amd_zen4``."""

    return processor_name.replace("::", "_")


def text(logical_path: str, content: str, *, media_type: str) -> Artifact:
    return Artifact(
        logical_path=logical_path,
        content=content,
        media_type=media_type,
    )
