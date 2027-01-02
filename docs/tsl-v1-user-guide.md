# TSL v1 generated-library user guide

TSL v1.0.0 is the generated C++/Rust SIMD library. The `tslc` compiler and the
VS Code extension are independently versioned tools and may remain on `0.x`
while generating the stable library product.

The machine-generated [support contract](tsl-v1-support.md) is authoritative
for the exact current backend/profile/type matrix, callable families, checked
companions, scalable-shape exclusions, and implementation-state meanings. This
guide explains how to consume that contract; it does not maintain a second
profile list.

## Choose a generated bundle

The release tarball contains standalone deployment bundles rather than one
monolithic all-profile project. Each C++ profile has its own bundle because a
C++ application selects one deployment profile. The Rust release profiles stay
together in one crate because Rust selects among them from compile-target
features. The root `.tsl-release-bundles.json` lists the exact bundle paths,
profiles, extracted sizes, and generated artifact-manifest digests; those rows
are derived from the machine-generated release contract rather than maintained
as another profile list.

The v1 contract provides C++ across every listed supported profile, including
runtime-scalable SVE, fixed SVE128/SVE256/SVE512, and baseline RV64 Vector 1.0.
Stable Rust is intentionally narrower and is limited to the six x86 profiles in
the generated contract. Stable Rust SVE and RVV, SVE2, optional RVV extensions,
and undeclared RVV LMULs are not part of v1.

Every matrix row supports the ten stable scalar element types. That does not
mean every callable accepts every type: a primitive's source-owned type group,
result-target constraints, and the reviewed exact exclusions still apply.

## Consume the release archive

The v1 generated-library tarball is a source package, not a system-prefix
installer. Verify it with the published `SHA256SUMS`, inspect the manifest, and
extract only the selected bundle. For example:

```bash
tar -xOf tsl-generated-v1.0.0.tar.gz \
  tsl-generated-1.0.0/.tsl-release-bundles.json | jq .
tar -xzf tsl-generated-v1.0.0.tar.gz \
  tsl-generated-1.0.0/bundles/cpp-avx2
```

Extracting every bundle is supported for auditing, but recreates the measured
all-profile stress footprint and is not the normal installation path.

For C++, point CMake `FetchContent` at the extracted `cpp/` directory and link
the stable `tsl::tsl` target:

```cmake
include(FetchContent)
set(TSL_PROFILE avx2 CACHE STRING "Generated TSL profile" FORCE)
set(TSL_BUILD_TESTS OFF CACHE BOOL "Generated TSL tests" FORCE)
FetchContent_Declare(
  tsl
  SOURCE_DIR "/path/to/tsl-generated-1.0.0/bundles/cpp-avx2/cpp"
)
FetchContent_MakeAvailable(tsl)
target_link_libraries(my_target PRIVATE tsl::tsl)
```

Parsing the headers takes several seconds for each source file. If more than
one file includes them, let CMake parse them once:

```cmake
target_precompile_headers(my_target PRIVATE <tsl.hpp>)
```

In our measurement with GCC 15 and Clang 21, a source file then needed 13 to 16
percent of the time. The precompiled file has 35 to 210 MB.

For Rust, use the extracted crate as a path dependency. Profile selection comes
from Rust compile-target features as described below; do not add a profile-named
Cargo feature.

```toml
[dependencies]
tsl = { path = "/path/to/tsl-generated-1.0.0/bundles/rust-release/rust" }
```

The release package workflow performs these steps from a fresh extraction and
builds/runs independent C++ and Rust consumers. Moving the extracted directory
after CMake configuration or Cargo resolution requires reconfiguration, as for
any source/path dependency.

## C++ consumption and profile selection

The stable C++ entry point is `#include <tsl.hpp>` and the stable namespace is
`tsl`. Link a generated CMake project through `tsl::tsl`; do not include a
physical `tsl_<profile>.hpp` header or depend on compiler-selection macros.
The checked-in [C++ examples](../examples/cpp/README.md) are compiled and run by
the generated-package CI workflow.

The generated headers require C++17. The supplied CMake project requires CMake
3.16 or newer. `TSL_PROFILE=auto` runtime-probes the generated, ungated profiles
when building natively. During cross-compilation it cannot execute a probe and
uses the generated fallback, so set `-DTSL_PROFILE=<profile>` explicitly. Gated
accelerator modes and their toolchain probes must also be selected explicitly.

The exact release profiles are warning-clean as ordinary includes under their
CI-assigned compilers. The locally reproduced representative matrix uses GCC
15.2 for scalar, AVX2, SVE, and RVV; Clang 21 for AVX2; and WASI Clang 22.1 for
WebAssembly. CI also builds representative x86 profiles with GCC 13. Windows MSVC
and IntelLLVM/OneAPI coverage remains remote CI evidence. These are verified release toolchains, not a promise that every older
compiler is supported; see the [C++ quality evidence](../supplementary/release/tsl-v1-cpp-consumer-quality.md).

Intel's `icpx` computes floating-point values loosely by default: results for NaN,
the sign of zero, and the last digits can differ from the documented ones. Build
with `-fp-model=precise` to get the documented results. The generated tests do so,
but the CMake target does not set this option for your code.

## Rust consumption and profile selection

The generated crate uses Rust edition 2021 and declares Rust 1.89 as its MSRV.
Its stable surface is the opaque root `Simd`/`Mask` facade, reviewed root
re-exports, and the selected `profile` primitive surface. The public
`tsl_core`/`tsl_algorithm` substrate remains reachable for generated signatures
but is not a representation-stable ABI.

Normal builds select the strongest generated profile using compile-target
`cfg(target_feature)` conditions and fall back to the generated generic
implementation. Machine profiles are not Cargo features. The optional
`runtime-dispatch` feature is a separate `std`-based choice. The checked-in
[Rust examples](../examples/rust/README.md) are compiled and run in package CI;
generated crate examples are executable doctests. See the
[Rust quality evidence](../supplementary/release/tsl-v1-rust-quality.md) for the
MSRV/current-stable matrix.

## Ordinary and checked calls

An unsuffixed operation performs the requested work without hidden validation,
clamping, substitution, or fallback values. The caller must uphold documented
preconditions. A `*_checked` twin exists only when TSL can validate every
catastrophic runtime precondition before the ordinary operation and its side
effects.

For C++ value operations, the checked call returns the ordinary value type and
writes a final `tsl::precondition_error&`. A failure does not invoke the
ordinary operation. Its returned object is initialized but has no TSL-defined
semantic value; inspect the error before consuming it. Void checked operations
return `precondition_error` directly. C++ expresses remaining object-lifetime,
provenance, range, alignment, and concurrency obligations in documentation.

Rust uses `Result<T, PreconditionError>` or `Result<(), PreconditionError>` for
checked calls. An unsuffixed call is `unsafe fn` only when the caller owns an
outstanding catastrophic obligation. Internal raw-memory staging does not make
a public function unsafe by itself. Raw-pointer validity, an unchecked dynamic
index, invalid integer division input, an out-of-range runtime shift count, or
another typed caller obligation can.

Some pointer APIs intentionally have no checked twin. A bare pointer cannot
prove allocation provenance, object lifetime, layout, capacity, overlap, or
concurrency. The generated reference and checked-API census state each omission
rather than offering a partial check under a reassuring name.

## Lane counts in C++

`tsl::dataparallel::simd_for_t<Policy, T>` selects the vector type. The policy
decides how many lanes it has:

| Policy | Lanes | Where it exists |
| --- | --- | --- |
| `native` | As many as the preferred register of the build | Every build |
| `fixed<N>` | Exactly N, in one hardware register | Only where the build has such a register. `fixed<1>` is a scalar and always exists |
| `generic<N>` | Exactly N, in an array | Every build. `N * sizeof(T)` must be a multiple of 16 |

`native` is not a replacement for a missing `fixed<N>`. It may have more lanes,
and then a load reads past the end of an N-element buffer. For example, the
`rvv512m2` profile has no `fixed<16>` for bytes, and its `native` has 64 lanes.
Fall back to `generic<N>` instead:

```cpp
namespace dp = tsl::dataparallel;

template <std::size_t N, class T, class = void>
struct exactly { using type = dp::simd_for_t<dp::generic<N>, T>; };

template <std::size_t N, class T>
struct exactly<N, T, std::void_t<dp::simd_for_t<dp::fixed<N>, T>>> {
    using type = dp::simd_for_t<dp::fixed<N>, T>;
};
```

## Scalable shapes

Runtime-scalable `sve` and `rvv` derive lane counts from the active vector type;
they do not invent a compile-time width. Fixed-shape callables whose public
contract requires `lanes<s>`, a fixed `s[]`, ordered fixed register widths, or a
fixed mask window are excluded when no truthful runtime-sized form exists.
SVE128/SVE256/SVE512, RVV128MF2/RVV256M1/RVV512M2/RVV1024M4 (VLEN 256), and
RVV512MF2/RVV1024M1 (VLEN 1024) are separate fixed-width compatibility profiles
and do not prove vector-length-agnostic behavior. RVV256M1 and RVV1024M1 also
offer half their register (`fixed<16>` and `fixed<64>` for 8-bit lanes) for 8-
to 32-bit lanes. Every other such compilation mode emits one fixed width, so
operations that require a distinct smaller or larger same-family register have
no applicable type pair in that profile.

An integral mask (`Vec::imask_type`) is an unsigned integer with one bit for
each lane. `to_integral`, `to_mask`, and the `*_imask` functions exist where one
integer can hold all lanes. They are missing for runtime-scalable `sve` and
`rvv`, and for the 128 lanes that `rvv1024m1` and `rvv1024m4` have for 8-bit
types. `Vec::imask_type` is `void` there.

The type can have more bits than the vector has lanes, for example 8 bits for 2
lanes. `to_integral` returns 0 in these bits and `to_mask` ignores them.
`shift_left_imask` and `overlay_imask` can set them. That does no harm if you call
`to_mask` next. Call `trim_imask` first if you use the number itself, for example
to count its bits, to compare it, or to shift it back:

```cpp
const auto shifted = tsl::shift_left_imask<Vec>(tsl::to_integral<Vec>(mask), 1);
const auto lanes_only = tsl::trim_imask<Vec>(shifted);
```

`store_lane_bits` and `load_lane_bits` work for every vector. They keep one bit
for each lane in memory, in `(Vec::lane_count() + 7) / 8` bytes:

```cpp
std::vector<std::uint8_t> bits((Vec::lane_count() + 7) / 8);
tsl::store_lane_bits<Vec>(bits.data(), mask);
```

In C++, `tsl::lane_bits<Vec>` does the same without a buffer of your own:

```cpp
const tsl::lane_bits<Vec> bits(mask);
if (bits.any()) {
  use(bits.count(), bits.test(0));
}
```

It also gives the bits as 64-bit words, `word(0)` to `word(word_count() - 1)`.
`as_number()` returns all of them as one number and exists only for vectors that
never have more than 64 lanes. The object has room for the widest register of
the architecture. That is one word for most vectors. With 8-bit lanes it is
32 bytes for `sve` and 1 KiB for `rvv`.

Where that is too much stack, `tsl::with_lane_bits<Vec>` passes the words to a
function and needs only one register, for example 16 bytes with 128-bit vectors:

```cpp
const std::size_t active = tsl::with_lane_bits<Vec>(
    mask, [](const std::uint64_t* words, std::size_t word_count) {
      std::size_t sum = 0;
      for (std::size_t i = 0; i < word_count; ++i) sum += my_popcount(words[i]);
      return sum;
    });
```

The words exist only during the call.

A build with a fixed SVE or RVV length needs a processor with exactly that
vector length. On any other, the program gives wrong results or crashes, and
nothing warns about it. A C++ program that may meet another processor should
check the length before its first function that uses vectors:

```cpp
if (!tsl::vector_length_matches()) {
  std::fputs("this program needs another vector length\n", stderr);
  return 1;
}
```

`tsl::vector_length_matches()` exists in every C++ build and is always true
where the build has no fixed length. It compares only the length. Whether the
processor has the other features of the build is a separate question. A program
that contains several builds can call it in each of them and use one that
matches. `svcntb()` and `__riscv_vlenb()` cannot do this, because the compiler
may replace them by the length of the build.

The exact excluded callable identities and edge scalar types are generated in
the [support contract](tsl-v1-support.md). QEMU multi-vector-length correctness
is recorded in the [scalable verification evidence](../supplementary/release/tsl-v1-scalable-verification.md);
native SVE and RVV attestations remain final-release gates.

## Naming the processor

A few functions have a version that is much faster on certain processors, for
example `compress_store` on AMD Zen 4. All versions return the same results. TSL
takes them when the build names the processor, in this order:

1. You name it. In CMake: `-DTSL_PROCESSOR=amd::zen4`. In Rust: set
   `TSL_PROCESSOR=amd::zen4` in the environment of `cargo build`. Without CMake:
   `-DTSL_PROCESSOR_AMD_ZEN4`.
2. The compiler option names it: `-march=znver4`, or `-C target-cpu=znver4` in
   Rust. With `native` it is the processor of the computer that compiles.
3. In C++, the profiles `zen4` and `zen5` name it. Profiles of Intel processors,
   such as `cascadelake`, do not, because AMD processors can run them too.

Otherwise TSL takes the default version. Naming the processor pays off: without a
name, `compress_store` with AVX-512 took up to 1.5 times as long on two Intel
processors, and with AVX2 up to 1.3 times as long on AMD Zen 4. Clang does not
reveal Intel processors, so name those yourself. The known names are
`amd::zen1` to `amd::zen5`, `intel::cascade_lake`, and `intel::sapphire_rapids`.

You can check what a build took:

- CMake prints `TSL processor = amd::zen4`. If the build names none, but a name
  can make a difference for the profile, CMake lists these names. It sees the
  options in `CMAKE_CXX_FLAGS`, but not those of a single target.
- `tsl::active_processor` in C++ and `tsl::profile::ACTIVE_PROCESSOR` in Rust hold
  the name, or an empty string.

## Implementation state

`native`, `composed`, `fallback`, and `unknown` describe implementation
structure, not semantic availability or a performance guarantee. Generated C++
and Rust expose the same final post-dependency-closure state; `tslc analyze` and
`tslc explain` report it for an exact specialization. Release gates reject
unknown state and unreviewed accelerated fallback where the support policy
requires stronger evidence.

The corpus-wide implementation-slot ratchet turns those compiler facts and
explicit non-emitted outcomes into the fail-closed release-quality classes
`native`, `composed`, `generic_fallback`, and `unsupported`. In that report only,
an emitted `unknown` is `unsupported` because the compiler lacks typed evidence
for a stronger claim; ordinary generated APIs retain the underlying `unknown`
state so no information is hidden.

Use state to inspect and qualify an implementation, then measure on the target
machine before making a performance decision. The exact meanings and query
surface are frozen in the
[implementation-awareness contract](../supplementary/release/tsl-v1-implementation-awareness.md).

## Unsupported combinations and diagnostics

An unsupported profile/backend pair, source type constraint, fixed-shape
request on a runtime-scalable vector, missing target compiler, or unavailable
checked guard is reported explicitly. It is not repaired by silently selecting
a different public operation. Use `tslc check --strict`, `tslc doctor`, and
`tslc explain` before packaging a generated slice; the
[command-line guide](tslc-cli.md) documents the exact commands.

The generated C++ Doxygen reference and Rustdoc are the declaration-level API
references. `public-api.json` in each generated backend tree is the scope-exact,
machine-readable declaration and reachability manifest.
