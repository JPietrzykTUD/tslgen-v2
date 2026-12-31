# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

The order was agreed on 29 December 2026. The rule behind it: what changes users' code comes before 1.0.0.

## rc.5

| Item | Note |
| --- | --- |
| [The build says which processor it took](processor-specific-versions.md) | Decided for rc.5 on 31 December 2026. Otherwise nobody notices the slower version, for example with Clang on Intel |
| [A faster `compress_store`](processor-specific-versions.md) for AVX2 on Zen 4 | Decided for rc.5 on 31 December 2026. Up to 1.5 times as fast in the measurement |
| Measure `gather`, `scatter`, `expand_load`, and the masked `store` on AVX2 per processor | Decided for rc.5 on 31 December 2026. The masked `store` uses the instruction that made `compress_store` slow on Zen 1 and Zen 4. The other three are only a suspicion. Each one against a simple loop; rc.5 fixes what is at least twice as slow |
| [Fuzzing](stack-buffers-and-fuzzing.md) for variable-length SVE and RISC-V, and for Rust | It may still find wrong results. The stack buffers of the same plan are done |
| Run the authored tests of `store` with one scalar value | No test pattern fits them, so its 40 cases for each language never run. Two tests that CI does not run fail because of it, and pytest then needs more than 9 GB to print why |
| Run all of `test_value_tests.py` in CI | CI runs one of its 14 tests. Two of the others fail until the next item is done |
| [Load tests on variable-length SVE and RVV](scalable-load-value-tests.md) | Three functions have no test of their own there |

## 1.0.0

| Item | Note |
| --- | --- |
| [Test runs on real SVE and RISC-V hardware](native-hardware-runs.md), which the final 1.0.0 needs | The official runs need the final release files. Rehearsals passed on the RISC-V board |
| Document `tsl::span`, `tsl::simd` and the other core types of C++ | The documentation has no entry for them. Its generator reads `tsl_core.hpp`, which only includes other files |
| Go once through the older plans in this folder | Nothing important should be hidden in them |

## After 1.0.0

| Item | Note |
| --- | --- |
| The compiler check should reject `#` comments inside a function body | They end up in the C++ code, where only the C++ compiler complains. The body needs `//` |
| The compiler check should reject a bare `sizeof` where Rust is generated, and `type::size_bytes` should know the integral mask type | Today only the Rust build notices |
| Keep the headers free of Clang's conversion warnings | No test yet. Clang 21 also gives about 500 warnings about signs |
| [Tuner support for stores](tuning-stores.md) | For cases that nobody can predict |
| Choose the RISC-V build by itself in CMake | `TSL_PROFILE=auto` never picks an `rvv` build, because the RISC-V family has no test program for it. It would also have to compare the vector length |
| Headers split by function group, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md). Headers without comments are not worth it: measured on 30 December 2026, they compile no faster. The user guide shows precompiled headers instead, which save about 85 percent |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
