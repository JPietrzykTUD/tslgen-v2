#pragma once

#include <cstddef>

#if defined(__ARM_FEATURE_SVE_BITS) && (__ARM_FEATURE_SVE_BITS > 0)
#  define TSL_DETAIL_BUILD_VECTOR_BITS __ARM_FEATURE_SVE_BITS
#elif defined(__riscv_v_fixed_vlen)
#  define TSL_DETAIL_BUILD_VECTOR_BITS __riscv_v_fixed_vlen
#else
#  define TSL_DETAIL_BUILD_VECTOR_BITS 0
#endif

#if (TSL_DETAIL_BUILD_VECTOR_BITS > 0) && defined(__linux__)
#  include <sys/auxv.h>
#endif

namespace tsl {

/**
 * Whether this processor has the vector length that this build was made for.
 *
 * A build with a fixed SVE or RISC-V vector length gives wrong results on a
 * processor with another length. Call this before the first function that uses
 * vectors. Builds without a fixed length always match.
 *
 * It compares only the length, not the other features that the build needs. On
 * Linux it also returns false if the processor has no such vectors. On other
 * systems the processor must have them.
 *
 * \tparam BuildBits The length of this build. Leave it out: it separates the
 *   copies of this function in a program that contains several builds.
 */
@{vector_length_function_matches} {
  static_assert(BuildBits == TSL_DETAIL_BUILD_VECTOR_BITS,
                "tsl::vector_length_matches takes no template argument");
#if TSL_DETAIL_BUILD_VECTOR_BITS > 0
#  if defined(__linux__) && defined(__riscv)
  constexpr unsigned long has_vectors = 1UL << ('V' - 'A');
#  elif defined(__linux__)
  constexpr unsigned long has_vectors = HWCAP_SVE;
#  endif
#  if defined(__linux__)
  if ((getauxval(AT_HWCAP) & has_vectors) == 0) {
    return false;
  }
#  endif
  // `svcntb()` and `__riscv_vlenb()` may return the length of the build.
  unsigned long bytes = 0;
#  if defined(__riscv)
  __asm__ volatile("csrr %0, vlenb" : "=r"(bytes));
#  else
  __asm__ volatile("rdvl %0, #1" : "=r"(bytes));
#  endif
  return bytes * 8 == BuildBits;
#else
  return true;
#endif
}

}  // namespace tsl

#undef TSL_DETAIL_BUILD_VECTOR_BITS
