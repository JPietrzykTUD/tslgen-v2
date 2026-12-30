# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

The order was agreed on 29 December 2026. The rule behind it: what changes users' code comes before 1.0.0.

## Waits for a decision

Nothing at the moment.

## Waits for a machine

| Item | Machine |
| --- | --- |
| [Measure `compress_store`](zen4-measurement.md) | AMD Zen 4, better also Zen 5 |

## rc.4

| Item | Note |
| --- | --- |
| `to_integral` gives a number, new `store_lane_bits`, and a type for the bits of a mask | Changes public types. `store_lane_bits` should take a span, so that it can have a `_checked` version, which the mask functions lack today. Findings 1 and 2 in [the findings for rc.3](tsl-rc3-findings.md) |
| [Tests on real ARM hardware](native-hardware-runs.md) with SVE | Run test programs directly and not only in the emulator, then a CI job on GitHub's ARM machine |
| A second form of the headers without comments | They take 6 to 8 seconds to compile. Measure first whether comments matter. Finding 7 in [the findings for rc.3](tsl-rc3-findings.md) |
| Split the longest CI job (all Rust versions of the library together) | It takes 1 hour 41 minutes on our machine, 80 to 84 of the 120 allowed minutes on GitHub, and decides how long a full run takes; the other jobs run side by side. It also prints nothing until it ends, so a hang looks like progress: print a line per processor version |
| Less memory for generating the documentation reference | A GitHub runner has 16 GB. The generator needs 10.6 GB for all 54 profile builds and `rustfmt` 10.2 GB for the combined Rust crate, where one file has 415 MB. Together they ran out of memory before rc.3, so formatting is now a step of its own. Split that file, or generate the two languages one after the other |
| Smaller documentation package | In rc.3 it unpacks to 2.1 GB (rc.2: 1.0 GB). One page, the source view of the combined Rust crate, has 1.95 GB (rc.2: 0.85 GB), because that file is now really formatted: 16.4 million lines instead of 0.6 million. It is also on the website, where GitHub allows 1 GB in total. Leave the source view of this file out |
| Two generated tests that Clang rejects | For 128 lanes, the `set_mask_lane_checked` tests of `rvv1024m1` contain a mask number with more than 64 bits. GCC accepts it, and GitHub tests RISC-V only with GCC. The planner should not write such numbers, and a Clang run for RISC-V would have found it |
| Repeat a failed download in CI | On 30 December 2026 one job on `main` failed because the connection broke while it fetched the CI image, and the Intel Mac job for the editor hit a time limit twice in one day. Try the image download again a few times. A release run would fail the same way |
| Say in the user guide that `native` is no safe replacement for a missing `fixed<N>`, and explain `generic<N>`, which has N lanes in every build | A user's fallback read 16 bytes past a 16-byte array on RISC-V with 256 bits |
| Say clearly in the user guide that a build with a fixed vector length needs a processor with exactly that length, and consider a check at program start | On the RISC-V board, `rvv1024m1` on a 256-bit core gave wrong values and then crashed. The guide does not warn |

## rc.5

| Item | Note |
| --- | --- |
| [Versions for named processors](processor-specific-versions.md), such as Zen 2 and Intel | First use: `compress_store` on AMD. Start with Zen 1, which is measured, and add Zen 2 to Zen 4 after the Zen 4 measurement |
| [Stack buffers and fuzzing](stack-buffers-and-fuzzing.md) for SVE, RISC-V and Rust | A buffer is as big as one register, so small devices are fine too. Fuzzing the variable-length builds and Rust may still find wrong results |

## 1.0.0

| Item | Note |
| --- | --- |
| [Test runs on real SVE and RISC-V hardware](native-hardware-runs.md), which the final 1.0.0 needs | The official runs need the final release files. Rehearsals passed on the RISC-V board |
| Go once through the older plans in this folder | Nothing important should be hidden in them |

## After 1.0.0

| Item | Note |
| --- | --- |
| The compiler check should reject a bare `sizeof` where Rust is generated, and `type::size_bytes` should know the integral mask type | Today only the Rust build notices |
| Keep the headers free of Clang's conversion warnings | No test yet. Clang 21 also gives about 500 warnings about signs |
| [Tuner support for stores](tuning-stores.md) | For cases that nobody can predict |
| [Load tests on variable-length SVE and RVV](scalable-load-value-tests.md) | Three functions have no test of their own there |
| Headers split by function group, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md). The form without comments comes in rc.4 |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
