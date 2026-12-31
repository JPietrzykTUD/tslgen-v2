# Adding A Primitive

Add primitives in `tsldata/primitives/`.

Keep primitive behavior in source data.

Change `tslc` only when the compiler lacks a real typed concept.

## 1. Define The Contract

Write the contract before the implementation.

Record:

- the operation;
- the signature;
- parameter names;
- generic axes;
- lane behavior;
- safety requirements;
- supported types and extensions.

Example:

```tsl
prim<v:=(v,v)> add(left, right):
```

The signature connects source names to typed parameter kinds:

```text
v := (v, v)
       |  |
       |  +-- right: vector
       +----- left: vector

result: vector
```

Use a literal name.

Do not hide unusual behavior behind a generic name.

## 2. Choose The Source File

Find the closest family under `tsldata/primitives/`.

Copy its local structure.

Check nearby primitives for:

- signature style;
- `generic_params`;
- `requires` maps;
- safety declarations;
- tests;
- reusable primitive calls.

Use `call<primitive=...>(...)` for reusable generated operations.

Do not add a Python branch for one primitive name.

## 3. Add Documentation

Use all three source fields:

```tsl
brief_description "Adds corresponding vector lanes."
detailed_description """
  Each output lane depends on the matching input lanes.
  Overflow follows the selected lane type.
  """
semantics """
  input: register left, register right
  for each lane i:
    result[i] = left[i] + right[i]
  return result
  """
```

| Field | Purpose |
| --- | --- |
| `brief_description` | One API sentence. |
| `detailed_description` | User-visible details and edge cases. |
| `semantics` | A direct operation listing. |

These fields are source-owned text.

They do not control lowering.

## 4. Declare Generic Axes

Use `generic_params` for public type or value axes.

```tsl
generic_params:
  IndicesType:
    kind simd_type
    constraints:
      base_types [?i64]
  N:
    kind int
    default 1
```

The compiler derives behavior from `kind`.

It must not infer a generic kind from the parameter name.

Keep source constraints in the source contract.

Primitive families are portable by default. For an operation whose public
contract is inherently target-specific and deliberately unavailable elsewhere,
declare the same portability contract on every overload:

```tsl
portability target_specific
```

Do not use target-specific portability to hide an implementation gap. Exhaust
native implementation, primitive composition, and generic fallback first.

### Typed Pointer Parameter Overrides

When a public pointer parameter needs a more specific pointee type, use an
exact target-neutral `ptr(...)` or `cptr(...)` expression around a TSIL type
query:

```tsl
param_types:
  data:
    default "cptr(type(base::in))"
```

Conditional rules use the same wrappers:

```tsl
param_types:
  ptr:
    "if aligned=true" "ptr(type(base::unsigned_of(type(base::in))))"
    "if aligned=false" "ptr(type(base::unsigned_of(type(base::in))))"
```

C/C++ declarations such as `T *` or `T const *` are rejected immediately; the
catalog carries pointer mutability and the pointee expression as typed values.

A mask in memory with one bit per lane uses the signature kinds `bptr` and
`cbptr`, a mutable and a const pointer to bytes. With a `memory` contract, the
checked twin then takes a range of bytes and requires `(lane_count + 7) / 8`.

## 5. Declare A Registered Semantic Overload Only When Needed

Use `overload` when same-name declarations differ along an axis already owned
by `tsldata/detail/overload_axes.tsl`:

```tsl
overload:
  axis registered_axis
  value registered_value
  primary true
```

The block accepts exactly `axis`, `value`, and optional boolean `primary`.
Exactly one source declaration in the complete same-name family declares
`primary true`; that value becomes primary for every sibling declaration with
the same value. The compiler validates the distinguishing operand from the
registry's signature-kind rules. It does not infer an overload from primitive
or parameter names.

Do not use this block for immediates, masks, generic parameters, result targets,
or implementation safety. Those facts retain their existing source and typed
owners. Semantic overload metadata is currently catalog/editor behavior and
does not change generated API names.

## 6. Add Benchmark Facts Only When Needed

Most workload behavior comes from the signature.

Use `benchmarks:` only for missing semantic facts.

```tsl
benchmarks:
  latency_chain data
  operand_domains:
    divisor nonzero
```

The field and domain vocabularies are closed.

See [Variant benchmarking and autotuning](variant-benchmarking.md).

### A Version For Certain Processors

Some bodies are right for one processor and slow on another with the same
instructions. Keep the body that is safe everywhere as the default and add a
variant that names the processors on which it is faster:

```tsl
implementation:
  tsil """..."""
variants:
  store_halves:
    tailored_for [amd::zen1, amd::zen2]
    reason "a masked store is slow there"
    tsil """..."""
```

- `tailored_for` lists processors from `tsldata/detail/processors.tsl`, vendor
  first. An unknown name is an error, and `reason` is required.
- The variant needs no more target features than the default, and it must return
  the same results. The generated tests also run it.
- The default serves every build that names no processor, so choose the body
  whose worst case is best.
- Measure with data that does not repeat. A processor learns the jumps of a small
  test, and a version with jumps then looks faster than it is.
- A measured policy still wins over the named processor.
- Free functions and primitives with overloads cannot have such variants.

## 7. Add Tests As Data

Author expected values in `tests:`.

```tsl
tests:
  - {tags [basic], type "ui16", index_type "ui64", scale 2,
     case {inputs [[100, 101, 102, 103, 104], [0, 4]],
           expected [100, 104, 0, 0]}}
```

Common axes:

| Field | Meaning |
| --- | --- |
| `type` | Main vector scalar type. |
| `to_type` | Target scalar type. |
| `to_extension` | Target extension. |
| `index` | Compile-time lane or segment index. |
| `index_type` | Scalar type of a `vidx` input. |
| `scale` | Compile-time scale. |
| `offset` | Offset axis. |
| `src_offset` | Source offset. |
| `dst_offset` | Destination offset. |
| `alignment` | Alignment axis. |
| `attrs` | Values for wildcard attributes. |
| `role "compile"` | Compile-only case. |

Start with one `basic` case for each supported scalar type.

Add edge cases for unusual semantics.

Do not put renderer function names in source tests.

The planner derives generated test names from typed axes.

## 8. Add Implementations

Make support explicit for each extension and type group.

```tsl
impls:
  [avx2, sse, neon, generic]:
    [dword]:
      requires:
        avx2 [avx, avx2]
        sse [sse, sse2]
        neon [neon]
        generic []
      safety:
        internal_unsafe true
        caller_unsafe false
        reasons [intrinsic]
      implementation:
        tsil """
          complete(intrin<add, build>(left, right));
          """
```

Use the canonical implementation order from `tsldata/AGENTS.md`:

1. Define the observable contract and its value evidence.
2. Use a native target implementation: an exact intrinsic, compiler builtin or
   documented vector operator, or a short target-local intrinsic sequence that
   contains only irreducible representation mechanics.
3. Otherwise compose existing TSL primitives through typed calls.
4. If a stable, target-independent semantic operation is missing, add and test
   it as a prerequisite primitive first; do not promote target-local plumbing.
5. Otherwise use an explicit generic-extension fallback when its supporting
   conversions and dispatch are available.
6. Otherwise leave the slot explicitly unsupported with an actionable reason.

Native describes direct target ownership, not one instruction or a performance
promise. Keep target-local glue inside its owning native or composed body; it is
not another fallback tier.


Target features and compiler capabilities are independent requirement axes.
Use the expanded form when a specialization depends on a backend compiler
feature:

```tsl
clang_v128:
  ?i?:
    requires:
      target_features []
      compiler:
        cpp:
          capabilities [elementwise_clzg]
    implementation:
      tsil """
        complete(intrin<__builtin_elementwise_clzg>(data, set1(bitwidth)));
      """
```

Capability names come from the selected backend's typed registry. Do not
encode compiler families or versions in TSL source. Ordinary project generation
retains the capability-specialized body together with the best unconditional
body for the same logical slot; an unconditional body is required because the
capability branch is an optimization, not API availability.

For C++, generated CMake performs a compile-only probe of the registered
capability construct and exports the result as a target compile definition.
The generated primitive body uses that macro in a local preprocessor branch, so
the same package selects the builtin on a supporting compiler and the portable
body otherwise. Direct header consumers get the backend's conservative
preprocessor probe as a default. An explicit generation capability set instead
forces one selection and is intended for focused authoring or pinned-toolchain
checks.

Do not put `#if`, `__has_builtin`, compiler IDs, or feature-test macros in an
implementation body. Express each alternative as a capability-selected
implementation plus an unconditional semantic fallback; the backend registry
owns the concrete probe and generated branch.

Pointer casts distinguish an existing pointer expression from address intent
through typed structure:

```tsl
cast<reinterpret, type=const_ptr>(void, address<of>(value))
cast<reinterpret, type=ptr>(void, address<borrow_mut>(value))
```

Use `address<of>` for a shared address and `address<borrow_mut>` for a mutable
borrow. Do not spell C++ `&value` or Rust `&mut value` in shared TSIL; common
lowering does not parse target-language address tokens from raw text.

Selection uses typed facts:

```text
signature + type group + extension + requires + generic axes + safety
  -> selected implementation
```

Selection must not depend on a primitive-name branch in Python.

## 9. Add Compiler Support Only For A Missing Concept

Use the smallest typed boundary.

| Need | Owner |
| --- | --- |
| New source field | Parser and catalog validation. |
| New domain fact | Frozen catalog model. |
| New shared body semantics | Typed TSIL region. |
| New backend spelling | Backend translation or asset. |
| New test shape | Typed value-test planner. |

Typical paths:

```text
tslc/src/tslc/catalog/model.py
tslc/src/tslc/catalog/validation/
tslc/src/tslc/lower/
tslc/src/tslc/value_tests/
tslc/tests/
```

Keep raw dictionaries at parsing boundaries.

Use frozen typed values downstream.

Do not repair malformed source silently.

Emit a source-located diagnostic.

## 10. Check The Full Connection

```text
primitive source
  -> catalog validation
  -> typed Primitive
  -> implementation selection
  -> TSIL scanning and lowering
  -> backend render model
  -> generated wrapper
  -> generated value test
```

Inspect at least one C++ artifact.

Inspect at least one Rust artifact.

## 11. Validate

Run focused checks:

```bash
tslc check \
  --primitive PRIMITIVE_NAME \
  --profile scalar \
  --backend cpp \
  --type si32
python -m compileall -q tslc/src/tslc
PYTHONPATH=tslc/src python -m pytest -q \
  tslc/tests/test_catalog_validation.py \
  tslc/tests/test_select_and_lower.py \
  tslc/tests/test_value_test_planning.py
git diff --check
```

Generate both backends:

```bash
./dev.sh generate \
  --primitives PRIMITIVE_NAME \
  --profiles scalar \
  --backends cpp,rust
```

Build and run generated tests when output behavior changed:

```bash
./dev.sh test \
  --primitives PRIMITIVE_NAME \
  --profiles scalar,avx2 \
  --backends cpp,rust
```

Use `./tslctmp/...` for scratch output.

Use an emulator only for a profile that requires one.

## Review Checklist

- The signature matches the parameter names.
- Documentation states special semantics.
- Tests cover supported types and edge cases.
- Requirements match the target features.
- Compiler alternatives use semantic capabilities and an unconditional fallback.
- Safety is explicit.
- Pointer overrides and address intent use typed source forms.
- Unsupported cases produce diagnostics or skips.
- Python does not branch on the primitive name.
- Renderers only format planned values.
- The next similar primitive remains mostly source data.
