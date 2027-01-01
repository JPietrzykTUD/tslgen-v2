"""Render C++ value-test plans."""

from __future__ import annotations

from tslc.backend.cpp_compiler_capabilities import cpp_compiler_capability
from tslc.compiler_assets import RenderAssets
from tslc.value_tests._render_cpp_dispatch import CPP_VALUE_TEST_RENDERER, render_cpp_case
from tslc.value_tests.case_plan import ValueTestCasePlan
from tslc.value_tests.model import ValueTestProfilePlan

CPP_VALUE_TEST_SUPPORT = CPP_VALUE_TEST_RENDERER.backend_support()


# A compiler needs memory for all tests of one file: GCC 1.4 GB for 6,000 of them, Clang
# up to 8 GB for 40,000. Several files are compiled at once.
_TESTS_PER_FILE = 3000


def render_cpp_values_files(
    profile: ValueTestProfilePlan,
    assets: RenderAssets,
    *,
    processor_macro: str | None = None,
) -> tuple[str, ...]:
    """The sources of one test program: the file with ``main``, and its further parts."""

    cases = profile.runner_cases
    chunks = [
        cases[start : start + _TESTS_PER_FILE]
        for start in range(0, max(len(cases), 1), _TESTS_PER_FILE)
    ]
    parts = [f"values_part_{number}" for number in range(1, len(chunks))]
    support_includes = "".join(
        f'#include "{header}"\n' for header in profile.support_headers
    )

    def source(chunk: tuple[ValueTestCasePlan, ...], entry: str) -> str:
        return assets.fill(
            "cpp_value_tests.cpp.tmpl",
            processor=f"#define {processor_macro} 1\n" if processor_macro else "",
            support_includes=support_includes,
            body="\n\n".join(_guarded(render_cpp_case(case), case) for case in chunk),
            entry=entry,
        )

    def calls(chunk: tuple[ValueTestCasePlan, ...]) -> list[str]:
        return [
            _guarded(f"  failures += {case.function_name}();", case) for case in chunk
        ]

    main = assets.fill(
        "cpp_value_tests_main.cpp.tmpl",
        part_declarations="".join(f"int {part}();\n" for part in parts),
        call_lines="\n".join(
            (*calls(chunks[0]), *(f"  failures += {part}();" for part in parts))
        ),
    ).rstrip("\n")
    return (
        source(chunks[0], main),
        *(
            source(
                chunk,
                "\n".join(
                    (f"int {part}() {{", "  int failures = 0;", *calls(chunk), "  return failures;", "}")
                ),
            )
            for part, chunk in zip(parts, chunks[1:], strict=True)
        ),
    )


def _guarded(text: str, case: ValueTestCasePlan) -> str:
    guarded = text
    for capability_id in reversed(case.required_compiler_capabilities):
        condition = cpp_compiler_capability(capability_id).condition_macro
        guarded = f"#if {condition}\n{guarded}\n#endif"
    if case.header_group is not None:
        macro = f"TSL_ENABLE_{case.header_group.upper()}"
        guarded = f"#if defined({macro})\n{guarded}\n#endif"
    return guarded


__all__ = ["CPP_VALUE_TEST_SUPPORT", "render_cpp_values_files"]
