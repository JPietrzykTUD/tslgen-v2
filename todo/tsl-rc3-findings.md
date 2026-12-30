# Findings for TSL 1.0.0-rc.3

Found while a prototype of database kernels got a version with TSL. All of them were checked against
commit `71b99e3e` of tslgen-v2 (2026-12-29), with the C++ library generated from it. Lines are those of
that commit. RISC-V and SVE ran in qemu 10.2, with GCC 15 and Clang; x86 on real processors.

| # | Finding | Kind |
| --- | --- | --- |
| 1 | `to_integral` gives no number on RISC-V and SVE, also with a fixed width | wrong, changes a public type |
| 2 | `store_mask_repr<packed>` takes a pointer of the wrong type, and is slow on RISC-V | wrong, changes a signature |
| 3 | `compress_store` with AVX2 takes a detour through an array | slow |
| 4 | Asking for the state of a function that is missing does not compile | wrong |
| 5 | `compress_store<Vec, false>` does not exist, and the error does not say so | confusing |
| 6 | The headers give 96 to 111 warnings with Clang | annoying |
| 7 | The headers alone take 6 to 8 s to compile | slow |
| 8 | The release unpacks to 3.5 GB, whatever the profile | annoying |

1 and 2 belong together and change what users write, so they are best done before 1.0.

**Already fixed since rc.2,** so not listed: `gather` of `int64` with AVX2 and GCC, the AVX-512 profiles with
GCC 13, and `compress` with AVX2, which was a branch for each lane.

## 1. `to_integral` gives no number on RISC-V and SVE

**Problem.** The description promises an integral mask with one bit for each lane,
`result = result | (1 << i)`. On RISC-V and SVE the function returns its argument, a mask in a register of its
own kind. It cannot be shifted, counted or stored like a number, and still counts as `native`.

```cpp
#include <tsl.hpp>
using V = tsl::simd<std::int32_t, tsl::rvv256m1>;      // the same with tsl::sve256
std::uint64_t bits(V::register_type a, V::register_type b) {
    return tsl::to_integral<V>(tsl::less_than<V>(a, b));
}
// error: cannot convert 'imask_type' {aka 'vbool32_t'} to 'uint64_t'
```

**Where.** `tsldata/extensions/extension.tsl`: `integral_mask_type_policy: kind "same_as_mask_type"` for `rvv`
(line 545), `sve` (451), and every fixed width of both, such as `rvv256m1` (732) and `sve256` (632).
`tsldata/primitives/conversion/mask_specific.tsl`: `to_integral` is `complete(mask);` for both. `avx512` has the
same policy, but there a mask is a number, so it is right.

**Why it is not just a slip.** With a width that is known only at run time, no number is sure to be wide enough:
SVE may have 256 lanes, RISC-V 8,192. The fixed widths inherited what is right for those.

### Three ways out

| | A number | Bits to a buffer | A type of its own |
| --- | --- | --- | --- |
| How it looks | `std::uint64_t to_integral(mask)` | `store_lane_bits(buffer, mask)` | `lane_bits<Vec> bits(mask)` |
| Up to 64 lanes, fixed | yes | yes | yes, is one number inside |
| Width at run time | no | yes | yes |
| What it costs | one instruction on RISC-V | one store | the store, and memory for the widest processor there may be: 32 bytes on SVE, up to 1 KiB on RISC-V |
| What may go wrong | nothing | a buffer that is too small | nothing |

**Suggestion: all three, one on top of the other,** as each needs little beside the one before.

1. **`to_integral` gives a number, and exists only where one is sure to suffice:** fixed widths with up to 64
   lanes. So everybody may rely on it being a number. For the open widths it is missing at compile time,
   which is better than something that is none.
2. **`store_lane_bits` is a new primitive for all processors.** It is the pointer to a buffer that always
   has enough bits, and what the hardware has anyway: `vsm.v` on RISC-V, `str` of a predicate on SVE. The
   constant `lane_bits_bytes<Vec>` says how large the buffer has to be. It takes the place of
   `store_mask_repr<packed = true>` (finding 2).
3. **`lane_bits<Vec>` is a small class by hand,** not generated: as large as the processor needs it, with
   `test(lane)`, `count()`, `any()`, `word(index)`, and `as_number()` only where all lanes fit in one number.
   Code that uses it runs on every processor without a case of its own.

**Two traps,** both of which a first version of the prototype below fell into:

- **SVE stores a whole predicate,** a bit for each *byte* of the register, whatever the type is. So the buffer has
  to be sized by the register and not by the lanes. With 2,048 bits and `int16` the first version wrote 32 bytes
  into 16. The bits also have to be moved together first, by one `uzp1` for each doubling of the lane.
- **RISC-V does not define the bits after the last lane.** `vsm.v` writes whole bytes, so with 2 lanes six
  bits of the byte hold anything. The first version counted them with `int64` and 128 bits.

**For the fixed widths on RISC-V** this is `to_integral` and `to_mask`, here for `int32`. It was right for 8 to
64 bits, with GCC and Clang:

```cpp
// to_integral: vmv.x.s, and the bits after the last lane cut off
return __riscv_vmv_x_s_u64m1_u64(__riscv_vreinterpret_v_b32_u64m1(mask)) & all_lanes;
// to_mask: vmv.s.x
return __riscv_vreinterpret_v_u64m1_b32(__riscv_vmv_s_x_u64m1(bits, 1));
```

On SVE with a fixed width it takes the `uzp1` and the store of the prototype below, and a load of the number. NEON needs
a detour as well, so that is nothing new.

**What has to follow,** as it uses the same type: `to_mask`, `test_imask`, `extract_imask`, `insert_imask`,
`overlay_imask`, `shift_left_imask`, `shift_right_imask`, and both `*_mask_repr` with `packed`.

**Prototype.** Tested with `int8` to `int64` on RISC-V with 128, 256 and 1,024 bits known at run time and 256
fixed, SVE with 128, 256, 512 and 2,048 at run time and 256 fixed, each with GCC and Clang, on NEON with both, and on
AVX2 with GCC. Not built: the way back from bits to a mask for open widths (`vlm.v`, and `ldr` with `zip1`).

```cpp
// A prototype: the lanes of a mask as bits, for every processor, also where the number of lanes is
// known only at run time.
#pragma once
#include <tsl.hpp>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <type_traits>

namespace proposal {

/// The most lanes that `Vec` can have on any processor that the program may run on.
template <class Vec> constexpr std::size_t max_lanes() {
    if constexpr (Vec::has_static_lane_count_v) { return Vec::lane_count_v; }
#if defined(__ARM_FEATURE_SVE)
    else { return 2048 / 8 / sizeof(typename Vec::base_type); }   // The architecture ends at 2048 bits.
#elif defined(__riscv_vector)
    else { return 65536 / 8 / sizeof(typename Vec::base_type); }  // The architecture ends at 65536 bits.
#else
    else { return 64; }
#endif
}

/// Layer 1, a primitive: writes a bit for each lane to `out`, the first lane in the lowest bit of the
/// first byte, and zeros after the last lane. Writes at most lane_bits_bytes<Vec> bytes. That is what
/// the processor writes and not what the lanes need: SVE stores a whole predicate, a bit for each
/// byte of the register, whatever the type is.
#if defined(__ARM_FEATURE_SVE)
template <class Vec> constexpr std::size_t lane_bits_bytes =
    (max_lanes<Vec>() * sizeof(typename Vec::base_type) + 63) / 64 * 8;
#else
template <class Vec> constexpr std::size_t lane_bits_bytes = (max_lanes<Vec>() + 63) / 64 * 8;
#endif

template <class Vec> void store_lane_bits(std::uint64_t* out, typename Vec::mask_type mask) {
    using T = typename Vec::base_type;
#if defined(__riscv_vector)
    auto* bytes = reinterpret_cast<std::uint8_t*>(out);
    std::size_t lanes = 0;
    if constexpr (sizeof(T) == 1) { __riscv_vsm_v_b8(bytes, mask, lanes = __riscv_vsetvlmax_e8m1()); }
    else if constexpr (sizeof(T) == 2) { __riscv_vsm_v_b16(bytes, mask, lanes = __riscv_vsetvlmax_e16m1()); }
    else if constexpr (sizeof(T) == 4) { __riscv_vsm_v_b32(bytes, mask, lanes = __riscv_vsetvlmax_e32m1()); }
    else { __riscv_vsm_v_b64(bytes, mask, lanes = __riscv_vsetvlmax_e64m1()); }
    // It writes whole bytes, and what a mask holds after its last lane is not defined.
    if (lanes % 8 != 0) { bytes[lanes / 8] &= static_cast<std::uint8_t>((1U << lanes % 8) - 1); }
#elif defined(__ARM_FEATURE_SVE)
    svbool_t bits = mask; // A bit for each byte of the register: every second one, until one a lane is left.
    for (std::size_t size = sizeof(T); size > 1; size /= 2) { bits = svuzp1_b8(bits, svpfalse_b()); }
    __asm__ volatile("str %[bits], [%[out]]" : : [bits] "Upl"(bits), [out] "r"(out) : "memory");
#else
    out[0] = static_cast<std::uint64_t>(tsl::to_integral<Vec>(mask));
#endif
}

/// Layer 2, a value that is as big as the processor needs it: one number of 64 bits up to 64 lanes,
/// and several for more.
template <class Vec> class lane_bits {
public:
    static constexpr std::size_t words = lane_bits_bytes<Vec> / 8;
    explicit lane_bits(typename Vec::mask_type mask) : bits_{} { store_lane_bits<Vec>(bits_, mask); }

    bool test(std::size_t lane) const { return (bits_[lane / 64] >> lane % 64 & 1) != 0; }
    std::uint64_t word(std::size_t index) const { return bits_[index]; }
    std::size_t count() const { std::size_t n = 0; for (std::uint64_t w : bits_) { n += static_cast<std::size_t>(std::popcount(w)); } return n; }
    bool any() const { std::uint64_t all = 0; for (std::uint64_t w : bits_) { all |= w; } return all != 0; }
    /// Only where all lanes fit in one number for certain, so that nobody loses lanes without noticing.
    std::uint64_t as_number() const requires(words == 1) { return bits_[0]; }

private:
    std::uint64_t bits_[words];
};

} // namespace proposal
```

## 2. `store_mask_repr<packed>` takes a pointer of the wrong type

**Problem.** With `packed = true` it writes the bits of the mask, but takes a pointer to the *values* of the
vector and casts it to one to the integral mask. With `int8` it writes 4 bytes through a pointer to one, also with
`aligned = false`:

```cpp
using V = tsl::simd<std::int8_t, tsl::avx2>;
alignas(8) std::int8_t bits[9] = {};
tsl::store_mask_repr<V, false, true>(bits + 1, tsl::mask_true<V>());
// UBSan: store to misaligned address for type 'imask_type' (aka 'unsigned int')
```

How large the memory has to be is not said either: `ptr[0] = integral_bits(mask)` reads as if it were one value.

On RISC-V it goes over the lanes one by one, each with `vmseq`, `vmand` and `vcpop`, although one `vsm.v` does it all.

**Where.** `tsldata/primitives/load_store/store.tsl`, line 279; RISC-V from line 551.

**Suggestion.** With `store_lane_bits` from finding 1, `packed` can go, and `store_mask_repr` keeps only the form with
one value for each lane. If it stays: take `std::uint8_t*`, copy with `memcpy`, say how many bytes are
written, and use `vsm.v`. The same holds for `load_mask_repr`.

## 3. `compress_store` with AVX2 takes a detour through an array

**Problem.** `compress` now orders the lanes by a table, which is fast. But then `compress_store` writes the register to
an array and copies as many bytes from there as were kept (`store_prefix`). Highway writes to the place itself with a
masked store. The mask comes with the table, as unused lanes are negative in the order.

**Where.** `tsldata/primitives/load_store/pack_expand.tsl`, line 196.

**Suggestion,** for 32 bits:

```cpp
const __m256i order = _mm256_cvtepi8_epi32(_mm_cvtsi64_si128(compress_lane_indices(to_integral(mask))));
const __m256i filled = _mm256_cmpgt_epi32(order, _mm256_set1_epi32(-1));
_mm256_maskstore_epi32(ptr, filled, _mm256_permutevar8x32_epi32(data, order));
```

**Measured** against the present version, 1.00, over 16,384 values, on two servers (Sapphire Rapids
and Cascade Lake), one run on one core, GCC 14 and Clang 18, all results equal:

| Rows kept | `int32`, as suggested | `int32`, Highway | `int64`, Highway |
| --- | --- | --- | --- |
| 100 % | 0.27 to 0.43 | 0.28 to 0.44 | 0.39 to 0.69 |
| 50 % | 0.21 to 0.32 | 0.22 to 0.30 | 0.40 to 0.53 |
| 10 % | 0.62 to 0.85 | 0.50 to 0.85 | 0.56 to 0.93 |
| 3 % | 0.89 to 1.22 | 0.78 to 1.17 | 0.94 to 1.28 |

For `int64` the same with the table for 32 bits, whose bits have to be doubled first, was **no** gain: 0.73 to 1.33
with half of the rows or more, and up to 2.7 with few. It needs a table of its own, with 16 entries, as Highway has.

## 4. Asking for the state of a missing function does not compile

**Problem.** `implementation_state_v` promises `unknown` for what it does not know. If a profile lacks a function for one
type, the question itself does not compile:

```cpp
using V = tsl::simd<std::int8_t, tsl::avx512>;                        // profile skylake
constexpr auto state = tsl::implementation_state_v<tsl::primitive::compress, V>;
// error: implicit instantiation of undefined template 'compress_impl<tsl::simd<signed char, tsl::avx512>>'
```

That is just the case in which one asks: "is there an instruction, or do I do it myself?"

**Where.** `tslc/src/tslc/backend/cpp.py`, line 1695: the generated query reads
`..._impl<Vec>::implementation_state` without checking whether that is defined.

**Suggestion.** Specialize the query only if the member is there, with `std::void_t` as the library is C++17.
Everything else then falls back to the general template, which already says `unknown`.

## 5. `compress_store<Vec, false>` does not exist

**Problem.** Like `store` and `load`, `compress_store` has a template parameter `Aligned`, but only `true` exists, which
is also the default. Whoever writes to any place takes `false`, as with `store`, and gets
`implicit instantiation of undefined template 'compress_store_impl<..., false>'`. `true` works for any place, as we use it
with AVX2 and AVX-512, but the name says the opposite.

**Where.** `tsldata/primitives/load_store/pack_expand.tsl`, line 1: `[aligned=true, op=pack]`.

**Suggestion.** Offer both, with the same code, or drop the parameter for `compress_store` and `expand_load`.

## 6. Warnings with Clang

**Problem.** With `-Wall -Wextra -Wconversion` the headers alone give 96 warnings with the profile `avx2` and 111 with
`skylake`. GCC gives none. It hurts whoever includes TSL without `-isystem`, such as by `add_subdirectory`
without `SYSTEM`.

- 96 times `-Wshorten-64-to-32`: `out_idx` is an `int` and gets a `std::size_t`, in
  `tsldata/primitives/misc/compress_expand.tsl`, such as line 119, `var<infer>(out_idx, 0)`. As a `std::size_t` from the
  start it is gone.
- 15 times `-Wimplicit-int-conversion`: `return (~mask);` is an `int` where a mask of 8 or 16 bits is returned, in
  `mask_binary_not` (`tsldata/primitives/mask/bitwise.tsl`, line 592) and its like.

## 7. The headers take long to compile

**Measured.** An empty program that includes `tsl.hpp` took 6.0 s with `avx2` (16 MB) and 7.8 s with `skylake` (22 MB), with
Clang on a Ryzen 5 1600. A benchmark of ours took 5.4 to 8.4 s with TSL on the two servers, 4.0 to 6.3 with Highway or
xsimd, and 3.5 to 5.2 with neither.

**Suggestion.** Most of a header is documentation and types nobody uses in one program. A second form without comments would
cost nothing. More would come from a header for each group of functions, as `tslc generate --primitives` already
allows by hand.

## 8. The release unpacks to 3.5 GB

**Problem.** `tsl-generated-v1.0.0-rc.2.tar.gz` has 89 MB and holds the bundles of all profiles. CMake's `FetchContent`
unpacks all of it, although a build needs one, of about 20 MB.

**Suggestion.** An archive for each profile beside the large one, such as `tsl-generated-<version>-avx2.tar.gz`.
