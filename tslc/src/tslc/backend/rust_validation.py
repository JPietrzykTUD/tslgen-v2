"""Pre-render validation for Rust backend emission facts."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tslc.backend.checked_api import applicable_checked_api_plan
from tslc.backend.rust_benchmark_detection import (
    RUST_BENCHMARK_DETECTION_KINDS,
)
from tslc.backend.rust_const_args import RUST_CONST_ARG_WRAPPERS
from tslc.backend.rust_api_planner import validate_rust_facade
from tslc.backend.rust_static_selection import (
    plan_rust_static_selection,
    validate_rust_static_selection,
)
from tslc.diagnostics import Diagnostic, diagnostic_at
from tslc.lower.lowerer import LoweredSpecialization, varying_positions

if TYPE_CHECKING:
    from tslc.backend.emitted_profile import EmittedProfile
from tslc.backend.processor_choice import validate_tailored_shapes


def validate_rust_profiles(profiles: tuple[EmittedProfile, ...]) -> tuple[Diagnostic, ...]:
    static_diagnostics = validate_rust_static_selection(profiles)
    diagnostics: list[Diagnostic] = list(static_diagnostics)
    checked_name_diagnostics = _validate_checked_names(profiles)
    diagnostics.extend(checked_name_diagnostics)
    diagnostics.extend(validate_tailored_shapes(profiles, "rust"))
    if (
        not static_diagnostics
        and not checked_name_diagnostics
        and _has_complete_lowered_inventory(profiles)
    ):
        diagnostics.extend(
            validate_rust_facade(profiles, plan_rust_static_selection(profiles))
        )
    for profile in profiles:
        family = profile.profile_family
        detection = None if family is None else family.backend("rust").detection
        if (
            family is not None
            and detection is not None
            and detection not in RUST_BENCHMARK_DETECTION_KINDS
        ):
            backend_family = family.backend("rust")
            diagnostics.append(
                diagnostic_at(
                    severity="error",
                    code="TSL-BACKEND-RUST-UNSUPPORTED-BENCHMARK-DETECTION",
                    message=(
                        f"Rust profile family {family.name!r} declares unsupported "
                        f"benchmark detection strategy {detection!r}; expected one of: "
                        + ", ".join(sorted(RUST_BENCHMARK_DETECTION_KINDS))
                    ),
                    source=backend_family.source or family.source,
                )
            )
        by_primitive = profile.specializations("rust")
        for extension_name in profile.used_extensions("rust"):
            extension = profile.extensions.get(extension_name)
            if extension is None:
                diagnostics.append(
                    Diagnostic(
                        severity="error",
                        code="TSL-BACKEND-RUST-MISSING-EXTENSION",
                        message=(
                            f"Rust profile {profile.profile.name!r} emits extension "
                            f"{extension_name!r} without typed extension metadata"
                        ),
                    )
                )
            elif not extension.supports_backend("rust"):
                diagnostics.append(
                    diagnostic_at(
                        severity="error",
                        code="TSL-BACKEND-RUST-UNSUPPORTED-EXTENSION-EMITTED",
                        message=(
                            f"Rust profile {profile.profile.name!r} contains extension "
                            f"{extension.name!r}, which is declared unsupported"
                        ),
                        source=extension.source,
                    )
                )
        for primitive_name, specializations in by_primitive.items():
            positions = varying_positions(specializations)
            if len(positions) > 1:
                # Rust overload wrappers dispatch exactly one varying argument
                # position through an arg-trait; reject anything wider before
                # rendering instead of silently emitting a wrapper that ignores
                # the remaining varying positions. C++ handles the general case.
                diagnostics.append(
                    diagnostic_at(
                        severity="error",
                        code="TSL-BACKEND-RUST-UNSUPPORTED-MULTI-POSITION-OVERLOAD",
                        message=(
                            f"Rust primitive {primitive_name!r} in profile "
                            f"{profile.profile.name!r} overloads at parameter "
                            f"positions {', '.join(str(i) for i in positions)}; "
                            "the Rust backend dispatches exactly one varying "
                            "argument position"
                        ),
                        source=specializations[0].source,
                    )
                )
            for specialization in specializations:
                const_types = (
                    *((specialization.immediate[1],) if specialization.immediate else ()),
                    *(item[1] for item in specialization.generic_params),
                )
                unsupported = tuple(
                    sorted(set(const_types) - RUST_CONST_ARG_WRAPPERS.keys())
                )
                if unsupported:
                    diagnostics.append(
                        diagnostic_at(
                            severity="error",
                            code="TSL-BACKEND-RUST-UNSUPPORTED-CONST-ARG-TYPE",
                            message=(
                                f"Rust primitive {primitive_name!r} in profile "
                                f"{profile.profile.name!r} uses unsupported const argument "
                                f"type(s): {', '.join(unsupported)}"
                            ),
                            source=specialization.source,
                        )
                    )
    return tuple(diagnostics)


def _validate_checked_names(
    profiles: tuple[EmittedProfile, ...],
) -> tuple[Diagnostic, ...]:
    diagnostics: list[Diagnostic] = []
    for profile in profiles:
        primitive_specializations = profile.specializations("rust")
        emitted_names = frozenset(primitive_specializations)
        for primitive_name, specializations in sorted(
            primitive_specializations.items()
        ):
            if (
                applicable_checked_api_plan(specializations) is not None
                and f"{primitive_name}_checked" in emitted_names
            ):
                diagnostics.append(
                    diagnostic_at(
                        severity="error",
                        code="TSL-BACKEND-RUST-CHECKED-NAME-COLLISION",
                        message=(
                            f"Rust checked API {primitive_name + '_checked'!r} "
                            "collides with an emitted primitive"
                        ),
                        source=specializations[0]
                        .primitive_semantics.preconditions[0]
                        .source,
                    )
                )
    return tuple(diagnostics)


def _has_complete_lowered_inventory(profiles: tuple[EmittedProfile, ...]) -> bool:
    """Facade planning runs only on the real post-lowering backend boundary.

    Validation-only callers may carry reduced specialization projections for
    checks that precede lowering; production emission always carries
    ``LoweredSpecialization`` values.
    """

    return all(
        isinstance(spec, LoweredSpecialization)
        for profile in profiles
        for specializations in profile.specializations("rust").values()
        for spec in specializations
    )


__all__ = ("validate_rust_profiles",)
