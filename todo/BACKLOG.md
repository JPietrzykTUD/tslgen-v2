# Backlog

The open work on TSL, on one page. Details are in the linked files. An item leaves this page when it is done or
dropped. Last review: 29 December 2026.

The order was agreed on 29 December 2026. The rule behind it: what changes users' code comes before 1.0.0.

## Waits for a decision

| Item | Note |
| --- | --- |
| Should the library offer a function that checks the vector length? | The user guide now warns that a build with a fixed SVE or RISC-V length needs a processor with exactly that length, and shows how to ask the processor. The obvious way, `svcntb()` or `__riscv_vlenb()`, gives the length of the build and not of the processor. A check that runs by itself at program start would break programs that hold several builds and choose one at run time |
| Should CI also run the SVE and RISC-V tests with Clang? | Today only GCC runs them. On our machine Clang needs 3 to 9 minutes for one build, with random tests. No wrapper is needed: `./dev.sh test --compiler 'cpp=clang++-22 --target=riscv64-linux-gnu'` |
| Should CI run all tests that build generated projects? | It runs one of the 75 in `test_build_verify.py`. One of the others failed on `main` since the shifts got a precondition for rc.3, and nobody noticed. It is repaired |
| Should CMake compare the vector length when it chooses the SVE build? | With `TSL_PROFILE=auto` and a fixed `-msve-vector-bits`, it only checks that the processor has SVE. A 256-bit build is therefore chosen on a 128-bit processor. The test program already runs there and could ask for the length. RISC-V has no automatic choice at all. Belongs to the length check above |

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
| Run the authored tests of `store` with one scalar value | No test pattern fits them, so its 40 cases for each language never run. Two tests that CI does not run fail because of it, and pytest then needs more than 9 GB to print why |
| [Load tests on variable-length SVE and RVV](scalable-load-value-tests.md) | Three functions have no test of their own there |
| Headers split by function group, and an archive for each profile | Findings 7 and 8 in [the findings for rc.3](tsl-rc3-findings.md). Headers without comments are not worth it: measured on 30 December 2026, they compile no faster. The user guide shows precompiled headers instead, which save about 85 percent |
| Report the bugs found in SIMDe and xsimd | SIMDe takes no text written by a language model |

The other files in this folder are older plans from before 1 December 2026. `TODO` marks some of them as done. Nobody
has checked which points of the others are still open.
