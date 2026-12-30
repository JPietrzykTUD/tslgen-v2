# TSLC command-line tools

Install the package from the repository to get the `tslc` executable:

```bash
python -m pip install -e ./tslc
tslc --help
tslc --version
```

Editable installs reflect source changes after restarting the running command
or language server. Re-run the install when dependencies, entry points, or
package metadata change. Update a non-editable local install with
`python -m pip install --upgrade --force-reinstall ./tslc` (or
`'./tslc[editor]'` when editor support is needed).

`PYTHONPATH=tslc/src python -m tslc ...` provides the same command surface
without installing it. The repository `dev.sh` remains a convenience wrapper.

## Project configuration

Commands discover `tslc.toml` by walking from the current directory toward the
filesystem root. Relative paths are resolved from the configuration file:

```toml
[tslc]
sources = ["tsldata"]
machine_profiles = "supplementary/buildsystem/machine_profiles.json"
backends = ["cpp", "rust"]
authoring_profiles = ["scalar", "avx2"]
output_root = "tslctmp/generated"

[tslc.backend_profiles]
rust = ["scalar", "avx2"]

[tslc.rust_package]
name = "tsl"
version = "1.0.0"
edition = "2021"
rust_version = "1.89"
license = "Apache-2.0"
repository = "https://github.com/JPietrzykTUD/tslgen-v2"
documentation = "https://docs.rs/tsl"
readme = "README.md"

[tslc.toolchains.cpp]
compiler = "clang++"
target = "aarch64-linux-gnu"
linker = "ld.lld"
capabilities = ["elementwise_clzg"]

[tslc.runners]
qemu-aarch64 = "/usr/bin/qemu-aarch64"
qemu-riscv64 = "/usr/bin/qemu-riscv64"
```

`backend_profiles` supplies the default profile subset for an individual
backend when generation otherwise requests every machine profile. It is useful
when one generated package cannot contain two separately gated profiles with
the same target predicate. An explicit global `--profiles` filter bypasses
these configured defaults, while `--backend-profiles BACKEND=PROFILE,...`
overrides the configured entry for that backend. The repository configuration
uses the reviewed v1 Rust coexistence scope; oneAPI-gated Rust profiles remain
available through an explicit, separate generation request.

`--verify-profiles PROFILE,...` generates the same project but builds and tests
only the named profiles. CI uses it to split the test of one Rust crate that
holds every release profile. `tslc build` and `tslc test` print one
`[progress]` line when they start a step of a profile.

`tslc test --native-run` builds with the native compiler and runs the tests on
this machine instead of an emulator, for example the SVE profiles on an ARM
server. The machine needs the features of every tested profile, and exactly the
vector length of a profile with a fixed one. `tslc doctor --native-run` probes
the same setup.

The generated C++/Rust library, the Python compiler, and the VS Code extension
are independently versioned components. In this repository configuration the
generated library is `1.0.0`, while `tslc --version` reports the compiler's
current `0.x` package version and the extension retains its own `0.x` version.
Changing the generated Cargo version does not rename or imply a matching
compiler/editor release. The exact current versions are projected into the
[generated-library support contract](tsl-v1-support.md).

The Rust backend registers and parses the optional Rust package table; when
present, it supplies the complete release metadata rendered into the generated
Cargo package. Other backends may register their own typed configuration tables
without adding fields to the generic project configuration model. Toolchain and
runner tables are optional. CLI `--compiler`, `--target`, `--linker`,
`--compiler-capabilities cpp=elementwise_clzg`, and `--runner` assignments
override configured values. Capability names are backend-owned facts, not
compiler-version aliases.

For distributable C++ output, omit `capabilities`. Ordinary generation retains
a compiler-gated optimization together with its unconditional implementation.
When a downstream project calls `FetchContent_MakeAvailable`, generated CMake
compile-tests the registered construct with that project's C++ compiler and
exports the result on the generated interface targets. The primitive header
then selects the optimized or portable body with a local preprocessor branch.
This is independent from `TSL_PROFILE`: profile selection controls hardware
features, while the compile probe controls compiler support. A consumer that
includes the generated headers without CMake gets a conservative
`__has_builtin`-based default.

Configured or command-line `capabilities` are an explicit forced-selection
override for focused authoring checks or a pinned toolchain. If that selected
body is unavailable, the generated header fails with the backend-owned
diagnostic. The repository configuration supplies only portable paths and
backend defaults; keep host-specific overrides in an uncommitted configuration
or pass them on the command line.

The original flat generation form remains supported for scripts:

```bash
tslc --sources tsldata \
  --machine-profiles supplementary/buildsystem/machine_profiles.json \
  --primitives add --profiles avx2 --backends cpp
```

## Validate and discover

`check` validates outer syntax, catalog schema, invariants, backend language
data, and TSIL region shells without loading machine profiles or render assets:

```bash
tslc check
tslc check tsldata/primitives/arithmetic
tslc check --format json
tslc check --watch
```

Path arguments filter displayed diagnostics, not loaded sources. The complete
configured corpus is always loaded because primitive files depend on shared
types, extensions, translations, and target-family declarations. Errors in a
hidden file still produce exit status 1 and are counted in the summary.

Supplying any slot filter opts into profile selection, dependency closure, and
lowering. This path still stops before value-test planning, benchmarking, and
rendering:

```bash
tslc check --primitive add --profile avx2 --extension avx2 --backend cpp --type si32
```

Unsupported selected slots are reported separately and do not fail the
default partial check. `--extension` restricts the requested primitive slot;
dependency closure may still select other extensions required by that slot.
Add `--strict` when every requested slot must lower.

Render one concrete specialization fragment with the registered backend's
normal primitive renderer, without constructing or writing a project:

```bash
tslc preview --primitive add --profile avx2 --type si32 --backend cpp --extension avx2
```

The output is backend source for inspection, not a standalone translation
unit. It includes the concrete selection and input-snapshot digest. Use
`tslc explain` for the detailed candidate-ranking, TSIL, lowering, dependency,
and verdict trace.

Analyze the implementation state and active lowered dependency closure without
rendering:

```bash
tslc analyze --primitive add --profile avx2 --extension avx2 --type si32 --backend cpp
tslc analyze --primitive add --profile avx2 --extension avx2 --type si32 --backend cpp --format json
```

The result is identified by the loaded input digest and labels the final state
as native, composed, fallback, or unknown. Its tree includes only dependencies
recorded by the lowered specialization, terminates cycles explicitly, and
retains symbolic trait-constrained calls and the compiler's reason for
unresolved edges. A name-only invocation conservatively aggregates every
callable form in that family. Add the exact authored `--signature` and repeat
`--attribute KEY=VALUE` for one callable identity; the VS Code explorer always
supplies those filters. This command is intended for explicit editor and
terminal inspection; it does not render, write, build, or run a project.

Generated profiles expose the same final coarse state at compile time. The
ordinary C++ and Rust query forms are:

```cpp
using Vec = tsl::simd<std::int32_t, tsl::avx2>;
constexpr auto state =
    tsl::implementation_state_v<tsl::primitive::add, Vec>;
```

```rust
use tsl::primitive::Add;
use tsl::profile::{Avx2, Profile};
use tsl::tsl_core::{ImplementationStateOf, Simd};

type Vec = Simd<i32, Avx2>;
const STATE: tsl::tsl_core::ImplementationState =
    <Profile as ImplementationStateOf<Add, Vec>>::VALUE;
```

Target types, overload argument types, Boolean axes, and immediate values are
encoded in the query's remaining arguments; the generated API reference shows
the exact order for each callable. The C++ primary template returns `unknown`
for an unsupported query. Rust intentionally has no trait implementation for
an unsupported query, so such a query fails to compile. These states describe
typed implementation structure and transitive dependencies; `native` is not a
promise of one instruction or of better performance.

Use the focused catalog commands before writing selectors or invoking
`explain`:

```bash
tslc list primitives
tslc list profiles
tslc list extensions
tslc list types
tslc list type-groups
tslc list backends
tslc list regions --format json

tslc show primitive add
tslc show profile avx2
tslc show extension avx2 --format json
tslc show region intrin
```

Their JSON output is deterministic and is suitable for completion and editor
clients.

## Language server

The editor-neutral server is an optional dependency so ordinary compiler users
do not install LSP libraries:

```bash
python -m pip install -e './tslc[editor]'
tslc lsp --stdio
```

Standard output is reserved for protocol frames. Logs use standard error, or a
path below workspace `tslctmp/` supplied through `--log-file`. See the
[editor guide](tsl-editor.md) for the VS Code client, external-server discovery,
unsaved overlays, explicit specialization preview, and troubleshooting.

## Generate and verify

The configured commands are:

```bash
tslc generate --primitives add --profiles scalar,avx2
tslc build --primitives add --profiles avx2 --backends cpp
tslc test --primitives add --profiles avx2 --backends cpp
```

### RISC-V V profile

The `rvv` machine profile targets RV64 Linux with the ratified Vector Extension
1.0, LP64D, and scalable LMUL=1 registers. It supports the C++17 backend only;
Rust generation intentionally omits this profile because stable
`core::arch::riscv64` does not expose RVV intrinsics. Vector length is runtime
state: generated calls pass an explicit `vl`, and lane counts use
`__riscv_vlenb() / sizeof(T)`.

`rvv<bits>m<lmul>` are fixed-length compatibility profiles, like the fixed SVE
ones: `rvv256m1`, `rvv512m2`, and `rvv1024m4` for VLEN 256, `rvv1024m1` for
VLEN 1024. They inherit the `rvv` bodies, spell data registers with
`riscv_rvv_vector_bits`, and compile with `-march=rv64imafdcv_zvl<VLEN>b
-mrvv-vector-bits=zvl`, so a binary needs exactly that VLEN. A profile with
LMUL > 1 groups registers: its `intrinsic_compose` declares the `m<lmul>` type
suffixes, the predicate suffixes read by `intrin::mask_suffix`, and the
one-register suffixes read by `intrin::single_register_suffix` for reductions.
`rvv128mf2` (VLEN 256) and `rvv512mf2` (VLEN 1024) use half a register (LMUL
1/2). RVV has no 64-bit lanes at that LMUL, so they declare register types only
for 8- to 32-bit lanes; an extension that declares `vector_register_types`
states its whole type set, and selection skips the types it leaves out, as the
source and as the target of a width change. The LMUL 1 profiles `rvv256m1` and
`rvv1024m1` activate the matching half register too, so `fixed<N>` finds 128 or
512 bits there and `extract`, `insert`, `concat`, and the `resize_*` operations
connect both widths. `native` stays at the full register.

The complete catalog surface is selected and build verified for RVV with no
coverage-gap or policy-deferred slots. Direct RVV intrinsics implement the
native arithmetic, bitwise, comparison, mask, load/store, shift, conversion,
and permutation operations. Operations without a ratified vector instruction,
such as floating remainder, use typed scalable compositions or runtime-lane
fallbacks while preserving the authored semantics. This includes all declared
integer and floating LMUL=1 types, mask policies, conversions, reductions,
permutations, and gather/scatter forms.

The repository resolves the `riscv-cpp` tool role to
`/usr/bin/riscv64-linux-gnu-g++`. Override that role in `[tslc.tools]` on hosts
with a different cross-compiler path. `dev.sh doctor` and `dev.sh test` discover
`qemu-riscv64` from `TSLC_QEMU_RISCV64` (default
`/usr/bin/qemu-riscv64`):

```bash
./dev.sh doctor --profile rvv --backend cpp --run
./dev.sh build --profiles rvv --backends cpp
./dev.sh test --profiles rvv --backends cpp
PYTHONPATH=tslc/src python -m tslc coverage inventory \
  --profiles rvv --backends cpp --format text
```

The default runner uses QEMU’s `max` CPU with V 1.0 and VLEN 128. CI reruns
the same generated value binary at VLEN 256 so the scalable contract is checked
at two runtime widths. Missing cross-compilers, LP64D sysroots, or runners are
reported by verifier preflight and remain skip-safe outside required CI.

`generate` renders and writes the configured output tree. `build` additionally
build-verifies it. `test` additionally emits, builds, and runs generated value
tests. Generation remains pure until the explicit output write; compiler and
target preflights are owned by the same backend verifier drivers used by
`doctor`.

`doctor` reports the effective compiler, build tool, formatter, linker, target,
and runner, including paths and versions. It runs the verifier's lightweight
compiler/target preflight for each selected profile:

```bash
tslc doctor --profile scalar
tslc doctor --profile neon --backend rust \
  --runner qemu-aarch64=/usr/bin/qemu-aarch64 --run
tslc doctor --profiles scalar,avx2 --backends cpp,rust --format json
```

Missing run support is always reported, but affects the exit status only with
`--run`. Missing build prerequisites or a failed compiler/target preflight
produce exit status 1.

## Preview, explain, inspect, audit, and coverage

```bash
tslc preview --primitive add --profile avx2 --type si32 --backend cpp
tslc analyze --primitive add --profile avx2 --extension avx2 --type si32 --backend cpp
tslc explain --primitive add --profile avx2 --type si32 --backend cpp
tslc inspect --stage lowered --primitive add --profile avx2 --type si32 --backend cpp
tslc audit metadata
tslc audit call-preconditions
tslc audit call-preconditions --format json
tslc coverage ratchet
tslc coverage target-ratchet
tslc coverage implementation-ratchet
tslc coverage inventory
tslc coverage inventory --profiles scalar,avx2 --backends cpp,rust
tslc coverage inventory --format json
tslc coverage inventory --update
tslc coverage inventory --check
tslc release contract
tslc release contract --format json
tslc release contract --check
```

`release contract` projects the generated-library v1 product boundary from the
typed catalog, machine profiles, support policy, public-API baseline, package
metadata, and the narrow policy in
`supplementary/release/tsl-v1-policy.json`. The C++/Rust profile lists printed
by `--format json` are also consumed by distributable-package generation; CI
does not maintain a separate package profile list. `--check` compares both
`coverage/tsl-v1-support.json` and `docs/tsl-v1-support.md` with that projection.
Use `--update` only after reviewing an intentional support-contract change.

`coverage target-ratchet` checks the exact v1 C++ SVE and RVV target-support
projection in `coverage/tsl-v1-target-support.json`. Unlike the aggregate
inventory, its denominator includes applicable declaration/type/conversion
slots for which selection found no candidate. Each selected source selector,
compiler-capability alternative, monomorphization, authored variant, final
pipeline stage, and emitted `native | composed | fallback | unknown` state is
preserved. Reviewed target-specific, target-neutral, and runtime-scalable
fixed-shape exclusions carry stable reason IDs. Use `--update` only after
reviewing the line-oriented exact diff.
`--require-complete` additionally turns every current absent, selected-only,
policy-deferred, or pruned stable slot into a failing release gate; the normal
ratchet permits already-recorded gaps while rejecting new regressions.

`coverage implementation-ratchet` classifies every exact selector-owned slot
in all backend/profile scopes of the generated-library v1 contract as `native`,
`composed`, `generic_fallback`, or `unsupported`. It covers the complete TSL
corpus and stable scalar type set, including compiler-capability alternatives,
conversion targets, monomorphizations, and authored variants. The projection
consumes the final target-support trace; it never reads rendered source or
interprets opaque target text. An emitted `unknown` therefore maps fail-closed
to `unsupported` with reason `TSL-IMPLEMENTATION-UNCLASSIFIED`.

The baseline groups byte-identical outcomes across profiles to remain compact,
but deserialization restores and compares every exact profile identity. A
native-to-composed, composed-to-generic-fallback, supported-to-unsupported, lost
realization, or canonical-scope change fails. New non-emitted primitive slots
and quality improvements do not block additive corpus work. Any emitted unknown
implementation is an absolute quality failure, including during `--update`. Run
`./dev.sh implementation-ratchet --update` only after reviewing the exact diff.

`explain` and the selection/lowered `inspect` stages default to the same
automatic compiler-capability frontier as ordinary generation. Pass
`--compiler-capabilities elementwise_clzg` to inspect a known toolchain, or
`--compiler-capabilities ''` to inspect the exact no-capabilities fallback.
Target-feature selection remains profile-owned in every mode.
The `lowered` stage is explicitly a `direct-lowering` snapshot: its state,
safety, and requirements precede transitive call-graph propagation. Use
`analyze` or `explain`'s final verdict for emitted, post-closure facts.

`audit call-preconditions` validates the complete corpus and emits the exact,
source-located `forward`/`discharge` inventory. A successful report always has
zero unresolved obligations because missing, invalid, or stale dispositions
are catalog errors; JSON output is deterministic and schema-versioned.


`preview` normally renders every emitted callable matching the concrete name
and slot filters. Editor integrations can additionally pass
`--implementation-file`, `--implementation-line`, and
`--implementation-column` together to retain only lowered specializations whose
authored selector starts at that one-based source point. A stale or non-winning
source point that no longer identifies a matching lowered selector fails with
`TSL-PREVIEW-NOT-EMITTED`. Editor CodeLens calls additionally bind the point to
the checked document version so moved source is rejected before invocation.

`coverage inventory` is read-only by default. It reports corpus totals and an
emitted-specialization matrix for the configured profiles and backends; text,
Markdown, and JSON formats use the same typed inventory. Each profile/backend
shared-availability percentage uses the profile-wide union of logical
specialization candidates as its denominator, so backend availability
differences remain visible; the same cell separately reports backend-local
lowering success. Profiles are ordered by source-defined architecture order,
then target-feature count, then name.

`--update` rewrites the tracked canonical Markdown report and `--check` fails
when that report is stale. Both maintenance modes use the repository's fixed
canonical probe scope; `--help`, the default report, and `--check` do not write.

## Output and exit contract

All commands support `--help` without performing work. Successful commands
return 0, validation/readiness failures return 1, and argument/configuration
errors return 2 through `argparse`. Interrupting `check --watch` returns 130.
Text is the human default; commands intended for editor or shell integration
also accept `--format json`.
