#include "tsl_scalar.hpp"

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <type_traits>

constexpr auto kValid = tsl::precondition_error::none;
constexpr auto kInvalid = tsl::precondition_error::shift_count_out_of_range;

template <class Vec, class Count>
tsl::precondition_error left_error(Count count) {
  typename Vec::register_type data{};
  tsl::precondition_error error = kValid;
  (void)tsl::shift_left_checked<Vec>(data, count, error);
  return error;
}

template <class T>
int check() {
  constexpr std::size_t lanes = 16 / sizeof(T);
  constexpr int width = 8 * sizeof(T);
  using Vec = tsl::simd<T, tsl::generic<lanes>>;

  // The count is judged as the caller wrote it, not after narrowing to the lane type:
  // 256 would otherwise become a valid 0 for 8-bit lanes.
  if (left_error<Vec>(width - 1) != kValid || left_error<Vec>(0) != kValid) {
    return 1;
  }
  if (left_error<Vec>(width) != kInvalid || left_error<Vec>(256) != kInvalid ||
      left_error<Vec>(-1) != kInvalid ||
      left_error<Vec>(std::int64_t{1} << 32) != kInvalid ||
      left_error<Vec>(static_cast<double>(width)) != kInvalid) {
    return 2;
  }

  typename Vec::register_type data{};
  data.fill(T{1});
  typename Vec::register_type counts{};
  counts.fill(static_cast<T>(3));
  tsl::precondition_error error = kInvalid;
  const auto shifted = tsl::shift_left_checked<Vec>(data, counts, error);
  const auto expected = tsl::shift_left<Vec>(data, counts);
  if (error != kValid) {
    return 3;
  }
  for (std::size_t lane = 0; lane < lanes; ++lane) {
    if (std::memcmp(&shifted[lane], &expected[lane], sizeof(T)) != 0) {
      return 3;
    }
  }
  // One invalid lane is enough, wherever it is.
  for (std::size_t lane = 0; lane < lanes; ++lane) {
    auto invalid = counts;
    invalid[lane] = static_cast<T>(width);
    (void)tsl::shift_right_checked<Vec>(data, invalid, error);
    if (error != kInvalid) {
      return 4;
    }
    invalid[lane] = static_cast<T>(-1);
    (void)tsl::shift_right_checked<Vec, false>(data, invalid, error);
    if (error != kInvalid) {
      return 5;
    }
    if constexpr (std::is_floating_point_v<T>) {
      invalid[lane] = std::numeric_limits<T>::quiet_NaN();
      (void)tsl::shift_left_checked<Vec>(data, invalid, error);
      if (error != kInvalid) {
        return 6;
      }
    }
  }
  return 0;
}

int main() {
  int result = 0;
  result |= check<std::int8_t>();
  result |= check<std::uint8_t>();
  result |= check<std::int16_t>();
  result |= check<std::uint16_t>();
  result |= check<std::int32_t>();
  result |= check<std::uint32_t>();
  result |= check<std::int64_t>();
  result |= check<std::uint64_t>();
  result |= check<float>();
  result |= check<double>();
  return result;
}
