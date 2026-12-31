"""Render C++ value-test plans."""

from __future__ import annotations

from tslc.backend.cpp_compiler_capabilities import cpp_compiler_capability
from tslc.compiler_assets import RenderAssets
from tslc.value_tests._render_cpp_dispatch import CPP_VALUE_TEST_RENDERER, render_cpp_case
from tslc.value_tests.case_plan import ValueTestCasePlan
from tslc.value_tests.model import ValueTestProfilePlan

CPP_VALUE_TEST_SUPPORT = CPP_VALUE_TEST_RENDERER.backend_support()


def render_cpp_values_runner(
    profile: ValueTestProfilePlan,
    assets: RenderAssets,
    *,
    processor_macro: str | None = None,
) -> str:
    functions = [
        _guarded(render_cpp_case(case), case) for case in profile.runner_cases
    ]
    body = "\n\n".join(functions)
    call_lines = "\n".join(
        _guarded(f"  failures += {case.function_name}();", case)
        for case in profile.runner_cases
    )
    support_includes = "".join(
        f'#include "{header}"\n' for header in profile.support_headers
    )
    return assets.fill(
        "cpp_value_tests.cpp.tmpl",
        processor=f"#define {processor_macro} 1\n" if processor_macro else "",
        support_includes=support_includes,
        body=body,
        call_lines=call_lines,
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


__all__ = ["CPP_VALUE_TEST_SUPPORT", "render_cpp_values_runner"]
