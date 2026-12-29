# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

## Suggested order after rc.3

1. **rc.4, needed for 1.0.0:** a number from `to_integral` and `store_lane_bits`, test runs on real ARM hardware, and less
   memory for the release packages if rc.3 shows that it is close to the limit.
2. **Before 1.0.0 if possible:** stack buffers and fuzzing. Fuzzing the variable-length builds and Rust may still find
   wrong results.
3. **1.0.0:** the official runs on SVE and RISC-V hardware with the final files.
4. **After 1.0.0:** everything else. It adds speed or comfort and breaks nobody's code.

## Waits for a decision

Nothing at the moment.

## Waits for a machine

| Item | Machine |
| --- | --- |
| [Measure `compress_store`](zen4-measurement.md) | AMD Zen 4, better also Zen 5 |

## Before 1.0.0

| Item | Note |
| --- | --- |
| [Test runs on real SVE and RISC-V hardware](native-hardware-runs.md), which the final 1.0.0 needs | Machines are found. The official runs need the final release files |
| Start the release-package workflow by hand on the branch before merging rc.3 | GitHub does not run it for a pull request |
| `to_integral` gives a number, new `store_lane_bits`, and a type for the bits of a mask | Changes public types. Planned for rc.4. `store_lane_bits` should take a span, so that it can have a `_checked` version, which the mask functions lack today. Findings 1 and 2 in [the findings for rc.3](tsl-rc3-findings.md) |
| Less memory for generating the release packages | One process holds all 54 profile builds: more than 11 GB, a GitHub runner has 16. rc.3 logs the real number |

## Later

| Item | Note |
| --- | --- |
| [Stack buffers and fuzzing](stack-buffers-and-fuzzing.md) for SVE, RISC-V and Rust | Decided, starts after rc.3. A buffer is as big as one register, so small devices are fine too |
| [Versions for named processors](processor-specific-versions.md), such as Zen 2 and Intel | Decided, not built. First use: `compress_store` on AMD, after the Zen 4 measurement |
| The compiler check should reject a bare `sizeof` where Rust is generated, and `type::size_bytes` should know the integral mask type | Today only the Rust build notices |
| Keep the headers free of Clang's conversion warnings | No test yet. Clang 21 also gives about 500 warnings about signs |
| Say clearly in the user guide that a build with a fixed vector length needs a processor with exactly that length, and consider a check at program start | On the RISC-V board, `rvv1024m1` on a 256-bit core gave wrong values and then crashed. The guide does not warn |
| [Tuner support for stores](tuning-stores.md) | For cases that nobody can predict |
| [Load tests on variable-length SVE and RVV](scalable-load-value-tests.md) | Three functions have no test of their own there |
| Headers that compile faster, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md) |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
