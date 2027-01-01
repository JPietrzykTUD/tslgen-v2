# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

The order was agreed on 29 December 2026. The rule behind it: what changes users' code comes before 1.0.0.

## rc.5

Nothing left. The last item was [random tests for variable-length SVE and RISC-V and for Rust](stack-buffers-and-fuzzing.md).

## 1.0.0

| Item | Note |
| --- | --- |
| [Test runs on real SVE and RISC-V hardware](native-hardware-runs.md), which the final 1.0.0 needs | The official runs need the final release files. Rehearsals passed on the RISC-V board |
| Document `tsl::span`, `tsl::simd` and the other core types of C++ | The documentation has no entry for them. Its generator reads `tsl_core.hpp`, which only includes other files |
| Go once through the older plans in this folder | Nothing important should be hidden in them |
| Decide: should `shift_left_imask` and `overlay_imask` drop the bits above the last lane? | Their contract keeps them, so the same call returns other numbers where the mask type has another width. `insert_imask` drops them. Dropping them everywhere is my proposal. It changes results that users may compare, so it has to happen before 1.0.0. Found on 1 January 2027 by the new random tests |

## After 1.0.0

| Item | Note |
| --- | --- |
| `gather` for other Intel processors with the protection against gather data sampling | `intel::cascade_lake` has its own version since 31 December 2026. Intel lists more processors before Sapphire Rapids. None of them has a name in TSL yet, and none was measured |
| Functions that are 1.2 to 2 times as slow as a simple loop on some processors | Measured on 31 December 2026: `gather` with 256 bits on Zen 1 and with 512 bits on Cascade Lake, the masked `store` with AVX2 on Zen 4, `scatter` with AVX-512 on Zen 4 |
| Speed comparison for `gather` with integer lanes | The benchmark tool compares versions only for lane types that have a hand-written example. `gather` has one for `f32` and `f64` only, so the version for `intel::cascade_lake` counts as a gap there for the four integer types. Its results are tested for all types |
| `expand_load` where it is still about twice as slow as a simple loop | Measured on 31 December 2026: with 64-bit lanes on Zen 1, because one masked load takes 12 cycles there, with 8-bit lanes in 128 bits on all x86 processors, and with 32- and 64-bit lanes on a Cortex-A73. For Zen 1, loading lane by lane without jumps takes 1.2 to 1.3 ns for each value instead of 1.8 to 2.1. It needs a helper that reads a zero for inactive lanes, and a version for `amd::zen1` |
| The compiler check should reject `#` comments inside a function body | They end up in the C++ code, where only the C++ compiler complains. The body needs `//` |
| The compiler check should reject a bare `sizeof` where Rust is generated, and `type::size_bytes` should know the integral mask type | Today only the Rust build notices |
| Keep the headers free of Clang's conversion warnings | No test yet. Clang 21 also gives about 500 warnings about signs |
| Idea, not decided: vector types of the compiler also for GCC and Intel | TSL offers them for Clang only (`clang_fixed`). Tried with GCC 15 on 1 January 2027: all 4,308 AVX2 tests of the layer that do not need Clang's Boolean vectors pass after two changes, the filling of a vector with one value and `abs`. First measure on a few kernels whether the layer is as fast as the hardware versions. If so, build one layer on `vector_size`, which both compilers know, instead of a second family of extensions. Its real use would be processors without own code in TSL, such as POWER. Intel's `icpx` is based on Clang, but our CMake files offer the layer only to Clang, and nobody has tested it there |
| [Tuner support for stores](tuning-stores.md) | For cases that nobody can predict |
| Choose the RISC-V build by itself in CMake | `TSL_PROFILE=auto` never picks an `rvv` build, because the RISC-V family has no test program for it. It would also have to compare the vector length |
| Headers split by function group, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md). Headers without comments are not worth it: measured on 30 December 2026, they compile no faster. The user guide shows precompiled headers instead, which save about 85 percent |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
