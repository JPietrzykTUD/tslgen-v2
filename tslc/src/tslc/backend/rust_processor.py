"""Rust spelling of the processor that a build names."""

from __future__ import annotations

from collections.abc import Sequence
import json

from tslc.catalog.processors import Processor


def rust_processor_condition(processor_names: Sequence[str]) -> str:
    """The `cfg` condition that `build.rs` makes true for one of the processors."""

    values = ", ".join(
        f"tsl_processor = {json.dumps(name)}" for name in processor_names
    )
    return values if len(processor_names) == 1 else f"any({values})"


def rust_processor_table(processors: Sequence[Processor]) -> str:
    """``(name, target-cpu names)`` rows for the build script."""

    rows = "".join(
        f"    ({json.dumps(processor.name)}, "
        f"&[{', '.join(json.dumps(cpu) for cpu in processor.markers('rust').target_cpu)}]),\n"
        for processor in processors
    )
    return f"&[\n{rows}]" if rows else "&[]"


def rust_processor_name(processors: Sequence[Processor]) -> str:
    """The name of the processor that the build names, or an empty string."""

    branches = "".join(
        f"if cfg!({rust_processor_condition((processor.name,))}) "
        f"{{ {json.dumps(processor.name)} }} else "
        for processor in processors
    )
    return f'{branches}{{ "" }}' if branches else '""'


__all__ = (
    "rust_processor_condition",
    "rust_processor_name",
    "rust_processor_table",
)
