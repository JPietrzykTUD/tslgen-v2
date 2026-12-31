"""Which authored variant is the choice when a build names its processor.

The catalog says which processors a variant is tailored for. This module joins
that fact over the specializations of emitted profiles; the backends only spell
the condition under which a variant is chosen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from tslc.backend.emitted_profile import EmittedProfile
from tslc.diagnostics import Diagnostic, diagnostic_at
from tslc.lower.lowerer import LoweredSpecialization, varying_positions
from tslc.support_policy import DEFAULT_SUPPORT_POLICY


@dataclass(frozen=True, slots=True)
class ProcessorTests:
    """What to test again under other processor names in one profile."""

    processors: tuple[str, ...] = ()
    primitives: frozenset[str] = frozenset()


def tailored_variants(
    specialization: LoweredSpecialization,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """``(variant name, processors)`` pairs, in authored order."""

    return tuple(
        dict.fromkeys(
            (variant.name, variant.tailored_for)
            for branch in specialization.compiler_branches
            for variant in branch.variant_bodies
            if variant.tailored_for
        )
    )


def tailored_primitives(
    by_primitive: Mapping[str, tuple[LoweredSpecialization, ...]],
) -> frozenset[str]:
    return frozenset(
        name
        for name, specializations in by_primitive.items()
        if any(tailored_variants(spec) for spec in specializations)
    )


def tailored_processors(
    by_primitive: Mapping[str, tuple[LoweredSpecialization, ...]],
) -> tuple[str, ...]:
    """The processors that some variant is tailored for."""

    return tuple(
        sorted(
            {
                processor
                for specializations in by_primitive.values()
                for spec in specializations
                for _variant, processors in tailored_variants(spec)
                for processor in processors
            }
        )
    )


def processors_to_test(
    profiles: Sequence[EmittedProfile], backend_id: str
) -> dict[str, tuple[str, ...]]:
    """For each profile, the processors whose choices no earlier profile tests.

    Every other processor makes the same choices as one of them, or as a build
    that names no processor.
    """

    tested: set[frozenset[tuple[str, str, str, str]]] = {frozenset()}
    result: dict[str, tuple[str, ...]] = {}
    for profile in profiles:
        names: list[str] = []
        for processor in profile.processors:
            choices = frozenset(
                (primitive, spec.extension_name, spec.type_tag, variant)
                for primitive, specs in profile.specializations(backend_id).items()
                for spec in specs
                for variant, processors in tailored_variants(spec)
                if processor.name in processors
            )
            if choices not in tested:
                tested.add(choices)
                names.append(processor.name)
        result[profile.profile.name] = tuple(names)
    return result


def processor_tests(
    profiles: Sequence[EmittedProfile], backend_id: str
) -> dict[str, ProcessorTests]:
    processors = processors_to_test(profiles, backend_id)
    return {
        profile.profile.name: ProcessorTests(
            processors=processors[profile.profile.name],
            primitives=tailored_primitives(profile.specializations(backend_id)),
        )
        for profile in profiles
    }


def validate_tailored_shapes(
    profiles: Sequence[EmittedProfile], backend_id: str
) -> tuple[Diagnostic, ...]:
    """A processor chooses among the bodies of one vector function."""

    diagnostics: dict[str, Diagnostic] = {}
    for profile in profiles:
        by_primitive = profile.specializations(backend_id)
        for name in sorted(tailored_primitives(by_primitive)):
            specializations = by_primitive[name]
            shape = specializations[0]
            if DEFAULT_SUPPORT_POLICY.is_free_function_signature(
                shape.result_kind, shape.param_kinds
            ):
                reason = "it is not a function of a vector type"
            elif varying_positions(specializations):
                reason = "it has overloads"
            else:
                continue
            diagnostics.setdefault(
                name,
                diagnostic_at(
                    severity="error",
                    code="TSL-BACKEND-UNSUPPORTED-TAILORED-VARIANT",
                    message=(
                        f"primitive {name!r} cannot have variants with "
                        f"tailored_for, because {reason}"
                    ),
                    source=shape.source,
                ),
            )
    return tuple(diagnostics.values())


__all__ = (
    "ProcessorTests",
    "processor_tests",
    "processors_to_test",
    "tailored_primitives",
    "tailored_processors",
    "tailored_variants",
    "validate_tailored_shapes",
)
