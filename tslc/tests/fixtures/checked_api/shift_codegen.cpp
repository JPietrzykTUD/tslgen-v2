#include "tsl_avx2.hpp"

#include <cstdint>

using Vec = tsl::simd<std::int8_t, tsl::avx2>;

extern "C" Vec::register_type unchecked_shift(
    Vec::register_type data, std::int8_t count) {
  return tsl::shift_right<Vec>(data, count);
}

extern "C" Vec::register_type checked_shift(
    Vec::register_type data, std::int8_t count, tsl::precondition_error& error) {
  return tsl::shift_right_checked<Vec>(data, count, error);
}

extern "C" Vec::register_type unchecked_shift_lanes(
    Vec::register_type data, Vec::register_type counts) {
  return tsl::shift_right<Vec>(data, counts);
}
