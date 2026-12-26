#pragma once
// Shared, profile-independent helpers for the generated value-correctness tests.
// Comparison is typed: integers compare exactly; floats compare by representation except that
// the default mode treats all NaNs as equivalent. Source cases can request exact bitwise
// comparison when sign or payload preservation is part of the primitive contract. The matching
// Rust helper (`tsl_test_core.rs`) mirrors these semantics.
#include "tsl_core.hpp"

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <type_traits>

namespace tsl {
namespace test {

namespace detail {

template <class Vec>
struct mask_bits_adapter;

}  // namespace detail

// Build a backend/profile-specific mask value from a compact lane bitset. The
// implementation is provided by profile support headers such as
// `tsl_test_sve.hpp`; the public test API stays extension-agnostic.
template <class Vec>
inline typename Vec::mask_type mask_from_bits(std::uint64_t bits,
                                              std::size_t authored_lanes,
                                              std::size_t lanes) {
    return detail::mask_bits_adapter<Vec>::from_bits(bits, authored_lanes, lanes);
}

// Compare a backend/profile-specific mask value against a compact lane bitset.
// Profiles with non-integral mask representations specialize the adapter.
template <class Vec>
inline int check_mask_bits(const char *name, typename Vec::mask_type mask,
                           std::uint64_t bits, std::size_t authored_lanes,
                           std::size_t lanes) {
    return detail::mask_bits_adapter<Vec>::check(name, mask, bits, authored_lanes, lanes);
}

// Verify one runtime-indexed predicate mutation against the original tiled
// authored mask. Scalable predicate layouts provide the lane observer through
// their existing mask adapter; generated tests do not assume a bitset ABI.
template <class Vec>
inline int check_mask_lane_mutation(const char *name,
                                    typename Vec::mask_type mask,
                                    std::uint64_t original_bits,
                                    std::size_t authored_lanes,
                                    std::size_t changed_lane,
                                    bool changed_value,
                                    std::size_t lanes) {
    return detail::mask_bits_adapter<Vec>::check_lane_mutation(
        name, mask, original_bits, authored_lanes, changed_lane,
        changed_value, lanes);
}

// Lane-wise value equality. Floating-point values compare by representation except that any NaN
// matches any NaN; operations whose source contract promises representation preservation use the
// explicit bitwise helpers below.
template <class T>
inline bool lane_eq(T actual, T expected) {
    if constexpr (std::is_floating_point_v<T>) {
        // Any NaN equals any NaN (a self-unequal value is NaN): the NaN sign/payload is not
        // semantically meaningful, and INF-INF legitimately yields +nan on one path, -nan on
        // another. Otherwise compare bits so -0.0 != 0.0 and the infinities stay exact.
        if (actual != actual && expected != expected) {
            return true;
        }
        using Bits = std::conditional_t<sizeof(T) == 4, std::uint32_t, std::uint64_t>;
        return ::tsl::bit_cast<Bits>(actual) == ::tsl::bit_cast<Bits>(expected);
    } else {
        return actual == expected;
    }
}

template <class T>
inline bool lane_bitwise_eq(T actual, T expected) {
    if constexpr (std::is_floating_point_v<T>) {
        using Bits = std::conditional_t<sizeof(T) == 4, std::uint32_t, std::uint64_t>;
        return ::tsl::bit_cast<Bits>(actual) == ::tsl::bit_cast<Bits>(expected);
    } else {
        return actual == expected;
    }
}

template <class T>
inline bool lane_matches(T actual, T expected, bool bitwise) {
    return bitwise ? lane_bitwise_eq<T>(actual, expected) : lane_eq<T>(actual, expected);
}

// One lane's value rendered for a failure message (signed/unsigned/float as a 64-bit-ish form).
template <class T>
inline void print_lane(const T &value) {
    if constexpr (std::is_floating_point_v<T>) {
        std::fprintf(stderr, "%g", static_cast<double>(value));
    } else if constexpr (std::is_signed_v<T>) {
        std::fprintf(stderr, "%lld", static_cast<long long>(value));
    } else {
        std::fprintf(stderr, "%llu", static_cast<unsigned long long>(value));
    }
}

// Compare `n` lanes of `actual` (anything with operator[], e.g. an array_type) against the
// `expected` C array. Returns the number of mismatching lanes and reports each.
template <class T, class Actual>
inline int check_lanes_impl(const char *name, const Actual &actual, const T *expected,
                            std::size_t n, bool bitwise) {
    int failures = 0;
    for (std::size_t i = 0; i < n; ++i) {
        const T got = static_cast<T>(actual[i]);
        if (!lane_matches<T>(got, expected[i], bitwise)) {
            std::fprintf(stderr, "FAIL %s lane %zu: expected ", name, i);
            print_lane<T>(expected[i]);
            std::fprintf(stderr, ", got ");
            print_lane<T>(got);
            std::fprintf(stderr, "\n");
            ++failures;
        }
    }
    return failures;
}

template <class T, class Actual>
inline int check_lanes(const char *name, const Actual &actual, const T *expected,
                       std::size_t n) {
    return check_lanes_impl<T>(name, actual, expected, n, false);
}

template <class T, class Actual>
inline int check_lanes_bitwise(const char *name, const Actual &actual, const T *expected,
                               std::size_t n) {
    return check_lanes_impl<T>(name, actual, expected, n, true);
}

// Scalar-result check (a reduction's single value): compare one lane value to the expectation.
template <class T>
inline int check_scalar(const char *name, T actual, T expected) {
    if (lane_eq<T>(actual, expected)) {
        return 0;
    }
    std::fprintf(stderr, "FAIL %s: expected ", name);
    print_lane<T>(expected);
    std::fprintf(stderr, ", got ");
    print_lane<T>(actual);
    std::fprintf(stderr, "\n");
    return 1;
}

template <class T>
inline int check_scalar_bitwise(const char *name, T actual, T expected) {
    if (lane_bitwise_eq<T>(actual, expected)) {
        return 0;
    }
    std::fprintf(stderr, "FAIL %s: expected ", name);
    print_lane<T>(expected);
    std::fprintf(stderr, ", got ");
    print_lane<T>(actual);
    std::fprintf(stderr, "\n");
    return 1;
}

// Differential check: compare two computed lane containers (the hardware result vs the generic
// software reference) for the same inputs. `T` is the lane type; both are indexable.
template <class T, class A, class B>
inline int check_match_impl(const char *name, const A &actual, const B &reference,
                            std::size_t n, bool bitwise) {
    int failures = 0;
    for (std::size_t i = 0; i < n; ++i) {
        const T got = static_cast<T>(actual[i]);
        const T ref = static_cast<T>(reference[i]);
        if (!lane_matches<T>(got, ref, bitwise)) {
            std::fprintf(stderr, "FAIL %s lane %zu: reference ", name, i);
            print_lane<T>(ref);
            std::fprintf(stderr, ", hardware ");
            print_lane<T>(got);
            std::fprintf(stderr, "\n");
            ++failures;
        }
    }
    return failures;
}


template <class T, class A, class B>
inline int check_match(const char *name, const A &actual, const B &reference,
                       std::size_t n) {
    return check_match_impl<T>(name, actual, reference, n, false);
}

template <class T, class A, class B>
inline int check_match_bitwise(const char *name, const A &actual, const B &reference,
                               std::size_t n) {
    return check_match_impl<T>(name, actual, reference, n, true);
}

// Differential mask check: compare two integer-bitset masks (the hardware mask normalized via
// `to_integral` vs the generic reference's bitset) lane by lane. Representation-neutral. Bits
// above the lane count must be clear in the hardware mask.
template <class A, class B>
inline int check_mask_match(const char *name, A hw, B reference, std::size_t n) {
    int failures = 0;
    if (n < 64 && (static_cast<std::uint64_t>(hw) >> n) != 0) {
        std::fprintf(stderr, "FAIL %s: hardware mask 0x%llx sets bits above lane count %zu\n",
                     name, static_cast<unsigned long long>(hw), n);
        ++failures;
    }
    for (std::size_t i = 0; i < n; ++i) {
        const bool got = ((static_cast<std::uint64_t>(hw) >> i) & 1u) != 0;
        const bool ref = ((static_cast<std::uint64_t>(reference) >> i) & 1u) != 0;
        if (got != ref) {
            std::fprintf(stderr, "FAIL %s lane %zu: reference %s, hardware %s\n", name, i,
                         ref ? "set" : "clear", got ? "set" : "clear");
            ++failures;
        }
    }
    return failures;
}

// Differential mask check with a hardware vector in hand. Native predicate
// masks, such as SVE `svbool_t`, use the profile adapter; ordinary integral
// masks stay on the compact bitset path above.
template <class Vec, class A, class B>
inline int check_mask_match_for(const char *name, A hw, B reference, std::size_t n) {
    if constexpr (std::is_convertible_v<A, std::uint64_t>) {
        return check_mask_match(name, hw, reference, n);
    } else {
        return check_mask_bits<Vec>(name, hw, static_cast<std::uint64_t>(reference), n, n);
    }
}

// Compare a mask result against a per-lane set/clear expectation. The generic reference's mask
// is an integer bitset (bit `i` = lane `i`); `expected_set[i]` is 1 if lane `i` should be set.
// Representation-neutral: only which lanes are set is asserted, never the bit width/pattern.
template <class Mask>
inline int check_mask(const char *name, Mask mask, const int *expected_set, std::size_t n) {
    int failures = 0;
    for (std::size_t i = 0; i < n; ++i) {
        const bool got = ((static_cast<std::uint64_t>(mask) >> i) & 1u) != 0;
        const bool want = expected_set[i] != 0;
        if (got != want) {
            std::fprintf(stderr, "FAIL %s lane %zu: expected %s, got %s\n", name, i,
                         want ? "set" : "clear", got ? "set" : "clear");
            ++failures;
        }
    }
    return failures;
}

// --- Differential fuzzer ----------------------------------------------------------------------
// A deterministic xorshift64* step. The fuzz state is seeded per (primitive, type, extension), so
// a reported seed reproduces the exact input stream. The values binary is built with -fwrapv, so
// signed overflow wraps (two's complement) and matches SIMD — the scalar reference stays a faithful
// oracle even on full-width random inputs.
inline std::uint64_t fuzz_step(std::uint64_t &state) {
    state ^= state >> 12;
    state ^= state << 25;
    state ^= state >> 27;
    return state * 0x2545F4914F6CDD1DULL;
}

// One pseudo-random lane value. Integers span their full width; floats are drawn from a moderate
// finite range so ordinary arithmetic (not just NaN/inf soup) is exercised. Comparison stays
// bitwise / NaN-aware via `lane_eq`, so the infinities and NaN that the op itself produces match.
template <class T>
inline T fuzz_next(std::uint64_t &state) {
    const std::uint64_t bits = fuzz_step(state);
    if constexpr (std::is_floating_point_v<T>) {
        const double unit = static_cast<double>(bits >> 11) / 9007199254740992.0;  // [0, 1)
        return static_cast<T>(unit * 2048.0 - 1024.0);
    } else {
        return static_cast<T>(bits);
    }
}

}  // namespace test
}  // namespace tsl
