#pragma once

#include <cstddef>
#include <cstdint>
#include <type_traits>

#include "tsl_core.hpp"

// Included by the profile headers that provide `store_lane_bits`.

namespace tsl {

/**
 * The lanes of a mask as bits in 64-bit words, for every vector.
 *
 * Lane `i` is bit `i % 64` of word `i / 64`, and the bits after the last lane
 * are zero. The object has room for `Vec::max_lane_count_v` lanes, which is up
 * to 1 KiB for runtime-sized RISC-V vectors. Only the words in use are written
 * and read.
 */
@{lane_bits_declaration} {
 public:
  /** Stores the bits of `mask`. */
@{lane_bits_constructor} {
    // The store writes whole bytes, which may not fill the last word.
    words_[word_count() - 1] = 0;
    ::tsl::store_lane_bits<Vec>(reinterpret_cast<std::uint8_t*>(words_), mask);
  }

  /** Whether `lane` is active. `lane` must be less than `Vec::lane_count()`. */
@{lane_bits_method_test} {
    return ((words_[lane / 64] >> (lane % 64)) & 1) != 0;
  }

  /** The number of active lanes. */
@{lane_bits_method_count} {
    std::size_t active = 0;
    for (std::size_t index = 0; index < word_count(); ++index) {
      active += detail::helpers::popcount(words_[index]);
    }
    return active;
  }

  /** Whether at least one lane is active. */
@{lane_bits_method_any} {
    std::uint64_t bits = 0;
    for (std::size_t index = 0; index < word_count(); ++index) {
      bits |= words_[index];
    }
    return bits != 0;
  }

  /** The number of words that hold the lanes. */
@{lane_bits_method_word_count} {
    return (Vec::lane_count() + 63) / 64;
  }

  /** The word `index`, which must be less than `word_count()`. */
@{lane_bits_method_word} {
    return words_[index];
  }

  /** All lanes as one number. Exists only if no vector has more than 64 lanes. */
@{lane_bits_method_as_number} {
    return words_[0];
  }

 private:
  /// \cond
  std::uint64_t words_[(Vec::max_lane_count_v + 63) / 64];
  /// \endcond
};

/**
 * Calls `function(words, word_count)` with the lanes of `mask` as bits.
 *
 * The words are laid out as in `lane_bits`, but take only as much of the stack
 * as this processor needs: one register for runtime-sized vectors. They exist
 * only during the call. Returns what `function` returns.
 */
@{lane_bits_function_with} {
  constexpr std::size_t lanes_in_word = 64;
  const std::size_t word_count = (Vec::lane_count() + lanes_in_word - 1) / lanes_in_word;
  const auto call = [&](std::uint64_t* words) {
    // The store writes whole bytes, which may not fill the last word.
    words[word_count - 1] = 0;
    ::tsl::store_lane_bits<Vec>(reinterpret_cast<std::uint8_t*>(words), mask);
    return function(static_cast<const std::uint64_t*>(words), word_count);
  };
  if constexpr (Vec::has_static_lane_count_v) {
    std::uint64_t words[(Vec::max_lane_count_v + lanes_in_word - 1) / lanes_in_word];
    return call(words);
  } else {
    typename Vec::template with_base_type<std::uint64_t>::register_type storage;
    return call(reinterpret_cast<std::uint64_t*>(&storage));
  }
}

}  // namespace tsl
