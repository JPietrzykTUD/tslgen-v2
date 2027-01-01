"""Read the C++ value tests of a generated project, which may span several files."""

from __future__ import annotations

from collections.abc import Mapping

from tslc.compiler_assets import RenderAssets
from tslc.value_tests.model import ValueTestProfilePlan
from tslc.value_tests.render_cpp import render_cpp_values_files


def cpp_value_tests(artifacts: Mapping[str, str], profile_stem: str) -> str:
    """All sources of the test program of one profile."""

    stem = f"cpp/tests/values_{profile_stem}"
    sources = [artifacts[f"{stem}.cpp"]]
    while (part := artifacts.get(f"{stem}_part{len(sources)}.cpp")) is not None:
        sources.append(part)
    return "\n".join(sources)


def render_cpp_value_tests(profile: ValueTestProfilePlan, assets: RenderAssets) -> str:
    return "\n".join(render_cpp_values_files(profile, assets))
