#pragma once

// The processor that this build names, if it names one. Some functions have a
// version that is faster on certain processors and never changes a result.
//
// 1. The user names it: -DTSL_PROCESSOR=amd::zen4 in CMake, or the macro
//    TSL_PROCESSOR_AMD_ZEN4 in other builds.
// 2. A compiler option names it, such as -march=znver4, or -march=native on
//    that processor. Clang does not tell for Intel processors.
// 3. The profile names it.
//
// Otherwise every function takes its default version.
#if !(@{any_named})
@{detection}
#endif

// Its name, or "" if the build names none.
@{name}
