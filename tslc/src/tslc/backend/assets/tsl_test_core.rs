//! Shared helpers for the generated value-correctness tests (mirror of tsl_test_core.hpp).
//!
//! Integers compare exactly; floats compare BITWISE with a NaN carve-out — any NaN equals any
//! NaN (INF-INF yields differing NaN signs across paths), but -0.0 and the infinities stay
//! exact. Source cases can request exact bitwise comparison when sign or payload preservation is
//! part of the primitive contract. The same expected data drives both backends, so the semantics
//! match the C++ helper.

pub trait LaneEq: Copy {
    fn lane_eq(self, expected: Self) -> bool;
    fn lane_bitwise_eq(self, expected: Self) -> bool;
}

macro_rules! int_lane_eq {
    ($($t:ty),*) => {
        $( impl LaneEq for $t {
            #[inline]
            fn lane_eq(self, expected: Self) -> bool { self == expected }
            #[inline]
            fn lane_bitwise_eq(self, expected: Self) -> bool { self == expected }
        } )*
    };
}
int_lane_eq!(i8, i16, i32, i64, u8, u16, u32, u64, usize);

impl LaneEq for f32 {
    #[inline]
    fn lane_eq(self, expected: Self) -> bool {
        (self.is_nan() && expected.is_nan()) || self.to_bits() == expected.to_bits()
    }
    #[inline]
    fn lane_bitwise_eq(self, expected: Self) -> bool {
        self.to_bits() == expected.to_bits()
    }
}
impl LaneEq for f64 {
    #[inline]
    fn lane_eq(self, expected: Self) -> bool {
        (self.is_nan() && expected.is_nan()) || self.to_bits() == expected.to_bits()
    }
    #[inline]
    fn lane_bitwise_eq(self, expected: Self) -> bool {
        self.to_bits() == expected.to_bits()
    }
}

/// Whether lane `index` is set in an integer-bitset mask (the generic reference's `u64`, or a
/// hardware mask normalized via `to_integral`). Representation-neutral: only set/clear matters.
#[inline]
pub fn mask_bit(mask: u64, index: usize) -> bool {
    (mask >> index) & 1 != 0
}

/// Whether an integer-bitset mask sets any bit above its lane count.
#[inline]
pub fn mask_has_excess_bits(mask: u64, lanes: usize) -> bool {
    lanes < 64 && mask >> lanes != 0
}

// --- Differential fuzzer ----------------------------------------------------------------------
// The same generator as in `tsl_test_core.hpp`, so a seed gives both languages the same inputs.

/// One step of a deterministic xorshift64* generator.
#[inline]
pub fn fuzz_step(state: &mut u64) -> u64 {
    *state ^= *state >> 12;
    *state ^= *state << 25;
    *state ^= *state >> 27;
    state.wrapping_mul(0x2545_F491_4F6C_DD1D)
}

pub trait FuzzLane: Copy {
    /// Width without the sign bit, for integers only.
    const INTEGER_DIGITS: Option<u32>;
    const SIGNED: bool;

    /// One pseudo-random lane. Integers span their full width. Half of the floats come from a
    /// moderate finite range, a quarter are special values, and a quarter are any bit pattern.
    fn fuzz_next(state: &mut u64) -> Self;
    /// A lane whose sum with any others is the same in every order.
    fn fuzz_exact_summand(state: &mut u64) -> Self;
    /// A count below the width of the lane.
    fn fuzz_lane_bit_count(state: &mut u64) -> Self;
    fn as_float(self) -> Option<f64>;
}

macro_rules! int_fuzz_lane {
    ($($t:ty),*) => {
        $( impl FuzzLane for $t {
            const INTEGER_DIGITS: Option<u32> = Some(<$t>::MAX.count_ones());
            const SIGNED: bool = <$t>::MIN != 0;
            #[inline]
            fn fuzz_next(state: &mut u64) -> Self { fuzz_step(state) as $t }
            #[inline]
            fn fuzz_exact_summand(state: &mut u64) -> Self { fuzz_step(state) as $t }
            #[inline]
            fn fuzz_lane_bit_count(state: &mut u64) -> Self {
                (fuzz_step(state) % <$t>::BITS as u64) as $t
            }
            #[inline]
            fn as_float(self) -> Option<f64> { None }
        } )*
    };
}
int_fuzz_lane!(i8, i16, i32, i64, u8, u16, u32, u64);

macro_rules! float_fuzz_lane {
    ($t:ident, $bits:ty) => {
        impl FuzzLane for $t {
            const INTEGER_DIGITS: Option<u32> = None;
            const SIGNED: bool = true;
            fn fuzz_next(state: &mut u64) -> Self {
                // Where instruction sets disagree: NaN, zeros, infinities, subnormals, the
                // finite limits, and the powers of two around the integer ranges.
                const SPECIAL: [$t; 16] = [
                    $t::NAN, 0.0, $t::INFINITY, $t::from_bits(1), $t::MIN_POSITIVE, $t::MAX,
                    0.5, 1.0, 128.0, 256.0, 32768.0, 65536.0, 2147483648.0, 4294967296.0,
                    9223372036854775808.0, 18446744073709551616.0,
                ];
                let bits = fuzz_step(state);
                match fuzz_step(state) >> 62 {
                    0 => {
                        let selector = bits >> 32;
                        let value = SPECIAL[(selector >> 1) as usize % SPECIAL.len()];
                        if selector & 1 != 0 { -value } else { value }
                    }
                    1 => {
                        let pattern = (bits >> (64 - <$bits>::BITS)) as $bits;
                        let value = $t::from_bits(pattern);
                        // No primitive promises what happens to a signalling NaN.
                        let quiet: $bits = 1 << ($t::MANTISSA_DIGITS - 2);
                        if value.is_nan() { $t::from_bits(pattern | quiet) } else { value }
                    }
                    _ => {
                        let unit = (bits >> 11) as f64 / 9007199254740992.0;
                        (unit * 2048.0 - 1024.0) as $t
                    }
                }
            }
            fn fuzz_exact_summand(state: &mut u64) -> Self {
                let bits = fuzz_step(state);
                match bits & 63 {
                    0 => $t::NAN,
                    1 => $t::INFINITY,
                    2 => -$t::INFINITY,
                    _ => ((bits >> 53) as i64 - 1024) as $t,
                }
            }
            fn fuzz_lane_bit_count(state: &mut u64) -> Self {
                (fuzz_step(state) % <$bits>::BITS as u64) as $t
            }
            #[inline]
            fn as_float(self) -> Option<f64> { Some(self as f64) }
        }
    };
}
float_fuzz_lane!(f32, u32);
float_fuzz_lane!(f64, u64);

/// One lane of iteration `iteration`. Two random lanes of 32 bits are practically never equal, so
/// one iteration in four takes all its lanes from four values.
pub fn fuzz_lane<T: FuzzLane>(state: &mut u64, iteration: usize) -> T {
    if iteration % 4 != 3 {
        return T::fuzz_next(state);
    }
    let mut repeated = (fuzz_step(state) >> 62) + 4 * iteration as u64 + 1;
    T::fuzz_next(&mut repeated)
}

/// The bits of a mask, now and then with no lane or with all lanes active.
pub fn fuzz_mask(state: &mut u64, iteration: usize) -> u64 {
    let bits = fuzz_step(state);
    match iteration % 16 {
        5 => 0,
        10 => !0,
        _ => bits,
    }
}

/// Whether converting `value` to the integer type `To` has a result every target agrees on.
pub fn in_integer_range<To: FuzzLane>(value: impl FuzzLane) -> bool {
    match (value.as_float(), To::INTEGER_DIGITS) {
        (Some(value), Some(digits)) => {
            let limit = (1u64 << (digits - 1)) as f64 * 2.0;
            value < limit && if To::SIGNED { value >= -limit } else { value > -1.0 }
        }
        _ => true,
    }
}
