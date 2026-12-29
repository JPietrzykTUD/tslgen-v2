# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

## Waits for a decision

| Item | Question |
| --- | --- |
| [Versions for named processors](processor-specific-versions.md), such as Zen 2 and Intel | Only single processors, or also groups? Does a native build look at the processor by itself, or only on request? |
| [Stack buffers and fuzzing](stack-buffers-and-fuzzing.md) for SVE, RISC-V and Rust | Are up to 8 KiB of stack per buffer fine on RISC-V? Then: start or not? |

## Waits for a machine

| Item | Machine |
| --- | --- |
| [Measure `compress_store`](zen4-measurement.md) | AMD Zen 4, better also Zen 5 |
| Native test runs for SVE and RISC-V, which the final 1.0.0 needs ([release plan](v1-0.md)) | SVE and RVV 1.0 hardware |

## Before 1.0.0

| Item | Note |
| --- | --- |
| Start the release-package workflow by hand on the branch before merging rc.3 | GitHub does not run it for a pull request |
| `to_integral` gives a number, new `store_lane_bits`, and a type for the bits of a mask | Changes public types. Planned for rc.4. `store_lane_bits` should take a span, so that it can have a `_checked` version, which the mask functions lack today. Findings 1 and 2 in [the findings for rc.3](tsl-rc3-findings.md) |
| Run the remaining tests that compile and execute code in GitHub's CI | `test_checked_api_generation.py` (with the sanitizers and the proof that raw functions have no hidden checks), `test_algorithm_checked_api.py`, `test_checked_api_abi.py`, `test_rust_dispatch.py`, `test_rust_policy_selection.py`, `test_rust_release_selection.py` and `test_wrapping_arithmetic.py` run only by hand today. Two of them had been broken by a new Cargo version, unnoticed |
| Less memory for generating the release packages | One process holds all 54 profile builds: more than 11 GB, a GitHub runner has 16. rc.3 logs the real number |

## Later

| Item | Note |
| --- | --- |
| The compiler check should reject a bare `sizeof` where Rust is generated, and `type::size_bytes` should know the integral mask type | Today only the Rust build notices |
| Keep the headers free of Clang's conversion warnings | No test yet. Clang 21 also gives about 500 warnings about signs |
| [Tuner support for stores](tuning-stores.md) | For cases that nobody can predict |
| [Load tests on variable-length SVE and RVV](scalable-load-value-tests.md) | Three functions have no test of their own there |
| Headers that compile faster, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md) |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
