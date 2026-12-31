# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

The order was agreed on 29 December 2026. The rule behind it: what changes users' code comes before 1.0.0.

## Waits for a machine

| Item | Machine |
| --- | --- |
| [Measure `compress_store`](zen4-measurement.md) | AMD Zen 4, better also Zen 5 |

## rc.4

| Item | Note |
| --- | --- |
| [Tests on real ARM hardware](native-hardware-runs.md) with SVE | The CI job is written. Watch its first run on GitHub, because nobody has checked yet that the processor there has SVE with 128 bits |

## rc.5

| Item | Note |
| --- | --- |
| [Versions for named processors](processor-specific-versions.md), such as Zen 2 and Intel | First use: `compress_store` on AMD. Start with Zen 1, which is measured, and add Zen 2 to Zen 4 after the Zen 4 measurement |
| [Stack buffers and fuzzing](stack-buffers-and-fuzzing.md) for SVE, RISC-V and Rust | A buffer is as big as one register, so small devices are fine too. Fuzzing the variable-length builds and Rust may still find wrong results |
| `tsl::with_lane_bits` for masks on small devices | Hands the words of a mask to a function, from a stack buffer of one register. `tsl::lane_bits` needs up to 1 KiB on RISC-V, because a C++ type has a fixed size. Part of the stack buffers above. Decided on 31 December 2026: `to_integral` stays a number and does not exist for variable lengths, and `lane_bits` stays as it is |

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
| Run all of `test_value_tests.py` in CI | CI runs one of its 14 tests. Two of the others fail until the next item is done |
| Run the authored tests of `store` with one scalar value | No test pattern fits them, so its 40 cases for each language never run. Two tests that CI does not run fail because of it, and pytest then needs more than 9 GB to print why |
| [Load tests on variable-length SVE and RVV](scalable-load-value-tests.md) | Three functions have no test of their own there |
| Headers split by function group, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md). Headers without comments are not worth it: measured on 30 December 2026, they compile no faster. The user guide shows precompiled headers instead, which save about 85 percent |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
