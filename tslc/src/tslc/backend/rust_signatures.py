"""Rust type, generic, parameter, and call-argument spelling."""

from __future__ import annotations

from tslc.backend.checked_api import CheckedApiPlan, checked_memory_condition
from tslc.backend.rust_type_params import (
    type_param_decls,
    type_param_names,
)
from tslc.backend.signature_types import RUST_SIGNATURE_TYPES, rust_free_type
from tslc.backend.target_capability import rust_extension_tag
from tslc.catalog.arithmetic import ArithmeticNumericDomain
from tslc.catalog.memory import MemoryAccess
from tslc.catalog.model import IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER
from tslc.lower.lowerer import (
    LoweredArithmeticPrecondition,
    LoweredArithmeticPreconditionKind,
    LoweredSpecialization,
)
from tslc.support_policy import DEFAULT_SUPPORT_POLICY


def unsafe_prefix(enabled: bool) -> str:
    return "unsafe " if enabled else ""


def unsafe_call(call: str, enabled: bool) -> str:
    return f"unsafe {{ {call} }}" if enabled else call


def checked_type_where(plan: CheckedApiPlan, owner: str) -> str:
    """Format the type-domain bound that makes a conditional check callable."""

    predicates = checked_type_where_predicates(plan, owner)
    if not predicates:
        return ""
    return "\nwhere\n" + "\n".join(f"    {item}," for item in predicates)


def checked_type_where_predicates(
    plan: CheckedApiPlan, owner: str
) -> tuple[str, ...]:
    """Return typed where predicates before Rust source formatting."""

    domains = frozenset(
        condition.numeric_domain
        for condition in plan.conditions
        if condition.numeric_domain is not None
    )
    if any(condition.numeric_domain is None for condition in plan.conditions):
        return ()
    if domains == {ArithmeticNumericDomain.INTEGER}:
        return (f"{owner}::BaseType: CheckedIntegerLane",)
    raise ValueError("Rust checked wrapper has an unsupported conditional type domain")


def free_kind_type(kind: str, spec: LoweredSpecialization) -> str:
    """Map a free-function kind to its concrete Rust type."""

    return rust_free_type(
        kind,
        spec.base_type_spelling,
        base_type_tag=spec.type_tag,
    )


def impl_generic_parts(
    shape: LoweredSpecialization,
    *,
    inline_type_bounds: bool = True,
) -> tuple[list[str], list[str]]:
    """Return Rust impl generic declarations and matching turbofish names."""

    const_decls: list[str] = []
    const_names: list[str] = []
    lane_parameter = shape.lane_parameter
    if (
        shape.uses_sized_vector
        and lane_parameter is not None
        and not lane_parameter.isdigit()
    ):
        const_decls.append(f"const {lane_parameter}: usize")
        const_names.append(lane_parameter)
    if shape.immediate is not None:
        const_decls.append(f"const {shape.immediate[0]}: {shape.immediate[1]}")
        const_names.append(shape.immediate[0])
    for name, typ, _default in shape.generic_params:
        const_decls.append(f"const {name}: {typ}")
        const_names.append(name)
    return (
        [
            *(
                type_param_decls(shape)
                if inline_type_bounds
                else type_param_names(shape)
            ),
            *const_decls,
        ],
        [*type_param_names(shape), *const_names],
    )


def axis_name(key: str) -> str:
    return key.upper()


def extension_tag(extension_name: str) -> str:
    return rust_extension_tag(extension_name)


def concrete_type(spec: LoweredSpecialization, kind: str) -> str:
    return RUST_SIGNATURE_TYPES.concrete_type(
        kind,
        base=spec.base_type_spelling,
        register=spec.register_spelling,
        array=concrete_array(spec),
    )


def concrete_param_type(spec: LoweredSpecialization, kind: str) -> str:
    if DEFAULT_SUPPORT_POLICY.is_borrowed_parameter_kind(kind):
        return f"&{concrete_array(spec)}"
    return concrete_type(spec, kind)


def concrete_result_type(spec: LoweredSpecialization) -> str:
    return concrete_type(spec, spec.result_kind)


def concrete_array(spec: LoweredSpecialization) -> str:
    return f"array_type<{spec.base_type_spelling}, {spec.lane_parameter}>"


def vector_type(spec: LoweredSpecialization) -> str:
    if spec.vector_spelling is not None:
        return spec.vector_spelling
    if spec.uses_sized_vector:
        return (
            f"Simd<{spec.base_type_spelling}, "
            f"{extension_tag(spec.extension_name)}<{spec.lane_parameter}>>"
        )
    return f"Simd<{spec.base_type_spelling}, {extension_tag(spec.extension_name)}>"


def arithmetic_preconditions(spec: LoweredSpecialization) -> str:
    return "".join(
        f"        {_arithmetic_precondition(precondition)}\n"
        for precondition in spec.arithmetic_preconditions
    )


def immediate_precondition(spec: LoweredSpecialization) -> str:
    if spec.immediate is None or spec.immediate_valid_range is None:
        return ""
    name = spec.immediate[0]
    lower, upper, inclusive = spec.immediate_valid_range
    upper_operator = "<=" if inclusive else "<"
    return (
        "        const { assert!("
        f"(({name} as i128) >= {lower}) && "
        f"(({name} as i128) {upper_operator} {upper}), "
        f'"{IMMEDIATE_CONVERSION_CHUNK_INDEX_MARKER}"); }};\n'
    )


def _arithmetic_precondition(
    precondition: LoweredArithmeticPrecondition,
) -> str:
    if (
        precondition.kind
        is LoweredArithmeticPreconditionKind.INTEGER_IMMEDIATE_NONZERO
    ):
        return (
            f"const {{ assert!(({precondition.parameter_name} as "
            f"u{precondition.lane_bit_width}) != 0, "
            f'"{precondition.marker}"); }}'
        )
    raise AssertionError(f"unhandled arithmetic precondition {precondition.kind!r}")


def kind_type(kind: str, owner: str) -> str:
    return RUST_SIGNATURE_TYPES.owner_type(kind, owner=owner)


def param_kind_type(kind: str, owner: str) -> str:
    return RUST_SIGNATURE_TYPES.parameter_type(kind, owner=owner)


def params(
    shape: LoweredSpecialization,
    owner: str,
    *,
    target_owner: str | None = None,
    vidx_type: str | None = None,
) -> str:
    return ", ".join(
        f"{name}: {typ}"
        for _index, name, typ in parameter_types(
            shape,
            owner,
            target_owner=target_owner,
            vidx_type=vidx_type,
        )
    )


def parameter_types(
    shape: LoweredSpecialization,
    owner: str,
    *,
    target_owner: str | None = None,
    vidx_type: str | None = None,
) -> tuple[tuple[int, str, str], ...]:
    """Return exact runtime parameter types before textual formatting."""

    parts: list[tuple[int, str, str]] = []
    for index, (name, kind) in enumerate(zip(shape.param_names, shape.param_kinds)):
        if kind == DEFAULT_SUPPORT_POLICY.immediate_kind:
            continue
        override = shape.effective_param_type_overrides[index]
        if override is not None:
            typ = override
        elif DEFAULT_SUPPORT_POLICY.is_target_vector_parameter_kind(kind):
            assert target_owner is not None
            typ = param_kind_type(kind, target_owner)
        elif kind == DEFAULT_SUPPORT_POLICY.index_vector_kind:
            assert vidx_type is not None
            typ = vidx_type
        else:
            typ = param_kind_type(kind, owner)
        parts.append((index, name, typ))
    return tuple(parts)


def checked_params(
    shape: LoweredSpecialization,
    owner: str,
    plan: CheckedApiPlan,
    *,
    target_owner: str | None = None,
    vidx_type: str | None = None,
) -> str:
    """Render a checked signature, replacing typed memory pointers with slices."""

    return ", ".join(
        f"{name}: {typ}"
        for _index, name, typ in checked_parameter_types(
            shape,
            owner,
            plan,
            target_owner=target_owner,
            vidx_type=vidx_type,
        )
    )


def checked_parameter_types(
    shape: LoweredSpecialization,
    owner: str,
    plan: CheckedApiPlan,
    *,
    target_owner: str | None = None,
    vidx_type: str | None = None,
) -> tuple[tuple[int, str, str], ...]:
    """Return exact checked runtime parameter types before formatting."""

    memory = checked_memory_condition(plan.conditions)
    if memory is None:
        return parameter_types(
            shape,
            owner,
            target_owner=target_owner,
            vidx_type=vidx_type,
        )
    memory_index = memory.parameter_index
    memory_name = memory.parameter_name
    memory_access = memory.memory_access
    parts: list[tuple[int, str, str]] = []
    for index, (name, kind) in enumerate(zip(shape.param_names, shape.param_kinds)):
        if kind == DEFAULT_SUPPORT_POLICY.immediate_kind:
            continue
        if index == memory_index:
            if name != memory_name:
                raise ValueError("Rust checked memory binding has changed parameter name")
            borrow = "&" if memory_access is MemoryAccess.READ else "&mut "
            element = "u8" if memory.covers_lane_bits else f"{owner}::BaseType"
            parts.append((index, name, f"{borrow}[{element}]"))
        elif shape.effective_param_type_overrides[index] is not None:
            override = shape.effective_param_type_overrides[index]
            assert override is not None
            parts.append((index, name, override))
        elif DEFAULT_SUPPORT_POLICY.is_target_vector_parameter_kind(kind):
            if target_owner is None:
                raise ValueError("checked target-vector parameter has no owner")
            parts.append((index, name, param_kind_type(kind, target_owner)))
        elif kind == DEFAULT_SUPPORT_POLICY.index_vector_kind:
            if vidx_type is None:
                raise ValueError("checked index-vector parameter has no type")
            parts.append((index, name, vidx_type))
        else:
            parts.append((index, name, param_kind_type(kind, owner)))
    return tuple(parts)


def runtime_names(shape: LoweredSpecialization) -> str:
    return ", ".join(
        name
        for name, kind in zip(shape.param_names, shape.param_kinds)
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )


def checked_runtime_names(
    shape: LoweredSpecialization,
    plan: CheckedApiPlan,
) -> str:
    """Render arguments forwarded from a checked slice signature to raw kernels."""

    memory = checked_memory_condition(plan.conditions)
    if memory is None:
        return runtime_names(shape)
    memory_index = memory.parameter_index
    memory_access = memory.memory_access
    return ", ".join(
        (
            f"{name}.as_ptr()"
            if index == memory_index and memory_access is MemoryAccess.READ
            else f"{name}.as_mut_ptr()"
            if index == memory_index
            else name
        )
        for index, (name, kind) in enumerate(zip(shape.param_names, shape.param_kinds))
        if kind != DEFAULT_SUPPORT_POLICY.immediate_kind
    )


def generic_decls(shape: LoweredSpecialization) -> list[str]:
    declarations = [f"const {axis_name(key)}: bool" for key, _ in shape.axis]
    if shape.immediate is not None:
        declarations.append(
            f"const {shape.immediate[0]}: {shape.immediate[1]}"
        )
    declarations.extend(
        f"const {name}: {typ}" for name, typ, _ in shape.generic_params
    )
    return declarations


def trait_args_by_name(shape: LoweredSpecialization) -> list[str]:
    args = [axis_name(key) for key, _ in shape.axis]
    if shape.immediate is not None:
        args.append(shape.immediate[0])
    args.extend(name for name, _, _ in shape.generic_params)
    return args


def trait_args_by_value(spec: LoweredSpecialization) -> list[str]:
    args = [value for _, value in spec.axis]
    if spec.immediate is not None:
        args.append(spec.immediate[0])
    args.extend(name for name, _, _ in spec.generic_params)
    return args


__all__ = (
    "arithmetic_preconditions",
    "axis_name",
    "checked_type_where",
    "checked_type_where_predicates",
    "checked_params",
    "checked_parameter_types",
    "checked_runtime_names",
    "concrete_array",
    "concrete_param_type",
    "concrete_result_type",
    "concrete_type",
    "extension_tag",
    "free_kind_type",
    "generic_decls",
    "impl_generic_parts",
    "kind_type",
    "param_kind_type",
    "params",
    "parameter_types",
    "runtime_names",
    "trait_args_by_name",
    "trait_args_by_value",
    "unsafe_call",
    "unsafe_prefix",
    "vector_type",
)
