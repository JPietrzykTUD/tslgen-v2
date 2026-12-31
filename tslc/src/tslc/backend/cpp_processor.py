"""C++ spelling of the processor that a build names."""

from __future__ import annotations

from collections.abc import Sequence

from tslc.catalog.processors import Processor
from tslc.names import identifier_slug

CPP_PROCESSOR_HEADER = "tsl_processor.hpp"


def cpp_processor_macro(processor_name: str) -> str:
    """``amd::zen4`` -> ``TSL_PROCESSOR_AMD_ZEN4``."""

    return f"TSL_PROCESSOR_{processor_name.replace('::', '_').upper()}"


def cpp_processor_condition(processor_names: Sequence[str]) -> str:
    return " || ".join(
        f"defined({cpp_processor_macro(name)})" for name in processor_names
    )


def cpp_processor_detection(processors: Sequence[Processor]) -> str:
    """Name the processor from the compiler option, else from the profile."""

    conditions = [
        (cpp_processor_macro(processor.name), markers)
        for processor in processors
        if (markers := processor.markers("cpp").defined_by)
    ]
    conditions += [
        (
            cpp_processor_macro(processor.name),
            tuple(
                f"TSL_PROFILE_{identifier_slug(profile).upper()}"
                for profile in processor.profiles
            ),
        )
        for processor in processors
        if processor.profiles
    ]
    lines: list[str] = []
    for macro, markers in conditions:
        keyword = "elif" if lines else "if"
        condition = " || ".join(f"defined({marker})" for marker in markers)
        lines += [f"#  {keyword} {condition}", f"#    define {macro} 1"]
    return "\n".join((*lines, "#  endif")) if lines else ""


def cpp_processor_name(processors: Sequence[Processor]) -> str:
    """Define ``TSL_PROCESSOR_NAME`` as the name of the processor."""

    lines: list[str] = []
    for processor in processors:
        lines += [
            f"#{'elif' if lines else 'if'} defined({cpp_processor_macro(processor.name)})",
            f'#  define TSL_PROCESSOR_NAME "{processor.name}"',
        ]
    return "\n".join((*lines, "#else", '#  define TSL_PROCESSOR_NAME ""', "#endif"))


__all__ = (
    "CPP_PROCESSOR_HEADER",
    "cpp_processor_condition",
    "cpp_processor_detection",
    "cpp_processor_macro",
    "cpp_processor_name",
)
