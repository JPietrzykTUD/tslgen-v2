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
#include <limits>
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

// Compare `tsl::lane_bits` and `tsl::with_lane_bits` with the bytes that `store_lane_bits` wrote.
template <class Bits, class WithLaneBits>
inline int check_lane_bits(const char *name, const Bits &bits, WithLaneBits with_lane_bits,
                           const std::uint8_t *stored, std::size_t n) {
    int failures = 0;
    std::size_t active = 0;
    for (std::size_t i = 0; i < n; ++i) {
        const bool expected = ((stored[i / 8] >> (i % 8)) & 1u) != 0;
        active += expected ? 1 : 0;
        if (bits.test(i) != expected || ((bits.word(i / 64) >> (i % 64)) & 1u) != expected) {
            std::fprintf(stderr, "FAIL %s lane %zu: lane_bits expected %s\n", name, i,
                         expected ? "set" : "clear");
            ++failures;
        }
    }
    if (bits.count() != active || bits.any() != (active != 0)) {
        std::fprintf(stderr, "FAIL %s: lane_bits counted %zu of %zu active lanes\n", name,
                     bits.count(), active);
        ++failures;
    }
    failures += with_lane_bits([&](const std::uint64_t *words, std::size_t count) {
        int different = count == bits.word_count() ? 0 : 1;
        for (std::size_t i = 0; i < count; ++i) {
            different += words[i] == bits.word(i) ? 0 : 1;
        }
        if (different != 0) {
            std::fprintf(stderr, "FAIL %s: with_lane_bits differs from lane_bits\n", name);
        }
        return different;
    });
    return failures;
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

// Floating-point inputs where instruction sets disagree: NaN, both zeros, both infinities,
// subnormals, the finite limits, and the powers of two around the integer ranges.
template <class T>
inline T fuzz_special(std::uint64_t selector) {
    using Limits = std::numeric_limits<T>;
    constexpr T values[] = {
        Limits::quiet_NaN(), T{0}, Limits::infinity(), Limits::denorm_min(), Limits::min(),
        Limits::max(), T{0.5}, T{1}, T{128}, T{256}, T{32768}, T{65536},
        T{2147483648.0}, T{4294967296.0}, T{9223372036854775808.0}, T{18446744073709551616.0},
    };
    const T value = values[(selector >> 1) % (sizeof(values) / sizeof(values[0]))];
    return (selector & 1) != 0 ? -value : value;
}

// Whether converting `value` to the integer type `To` has a result every target agrees on.
template <class To, class From>
inline bool in_integer_range(From value) {
    if constexpr (std::is_floating_point_v<From> && std::is_integral_v<To>) {
        constexpr From half = static_cast<From>(
            std::uint64_t{1} << (std::numeric_limits<To>::digits - 1));
        const From limit = half + half;
        return value < limit && (std::is_signed_v<To> ? value >= -limit : value > From{-1});
    } else {
        return true;
    }
}

// A lane whose sum with any others is the same in every order: a small whole number, or now and
// then NaN or an infinity.
template <class T>
inline T fuzz_exact_summand(std::uint64_t &state) {
    using Limits = std::numeric_limits<T>;
    const std::uint64_t bits = fuzz_step(state);
    switch (bits & 63) {
        case 0: return Limits::quiet_NaN();
        case 1: return Limits::infinity();
        case 2: return -Limits::infinity();
        default: return static_cast<T>(static_cast<std::int64_t>(bits >> 53) - 1024);
    }
}

// One pseudo-random lane value. Integers span their full width. Half of the floats come from a
// moderate finite range, so that ordinary arithmetic is exercised, a quarter are special values,
// and a quarter are any bit pattern. Signalling NaNs are made quiet, because no primitive
// promises what happens to them.
template <class T>
inline T fuzz_next(std::uint64_t &state) {
    const std::uint64_t bits = fuzz_step(state);
    if constexpr (std::is_floating_point_v<T>) {
        const std::uint64_t kind = fuzz_step(state) >> 62;
        if (kind == 0) {
            return fuzz_special<T>(bits >> 32);
        }
        if (kind == 1) {
            using Bits = std::conditional_t<sizeof(T) == 4, std::uint32_t, std::uint64_t>;
            const Bits pattern = static_cast<Bits>(bits >> (64 - 8 * sizeof(T)));
            const T value = ::tsl::bit_cast<T>(pattern);
            constexpr Bits quiet = Bits{1} << (std::numeric_limits<T>::digits - 2);
            return value != value ? ::tsl::bit_cast<T>(static_cast<Bits>(pattern | quiet)) : value;
        }
        const double unit = static_cast<double>(bits >> 11) / 9007199254740992.0;  // [0, 1)
        return static_cast<T>(unit * 2048.0 - 1024.0);
    } else {
        return static_cast<T>(bits);
    }
}

// One lane of iteration `iteration`. Two random lanes of 32 bits are practically never equal, so
// one iteration in four takes all its lanes from four values.
template <class T>
inline T fuzz_lane(std::uint64_t &state, std::size_t iteration) {
    if (iteration % 4 != 3) {
        return fuzz_next<T>(state);
    }
    std::uint64_t repeated = (fuzz_step(state) >> 62) + 4 * iteration + 1;
    return fuzz_next<T>(repeated);
}

// The bits of a mask, now and then with no lane or with all lanes active.
inline std::uint64_t fuzz_mask(std::uint64_t &state, std::size_t iteration) {
    const std::uint64_t bits = fuzz_step(state);
    switch (iteration % 16) {
        case 5: return 0;
        case 10: return ~std::uint64_t{0};
        default: return bits;
    }
}

}  // namespace test
}  // namespace tsl
