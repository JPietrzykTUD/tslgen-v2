# Backlog: test runs on real SVE and RISC-V hardware

Status: the CI job for SVE runs on a Neoverse N2 and passes for `neon`, `sve` and `sve128`. The RISC-V trial on the board
passed for all seven builds.

**Need:** 1.0.0 is not published without one record of a passed test run on real SVE and one on real RISC-V hardware
(`docs/releasing-tsl-v1.md`). A record names the exact release files, so it can only be made with the final ones. It
also names a reviewer, who should be a person. Runs before that are rehearsals.

## Machines

| Target | Machine | Vector length | Cost |
| --- | --- | --- | --- |
| RISC-V | our board (SSH name `riscv`), SpacemiT K3, normal cores | 256 bits | none |
| RISC-V | the same board, AI cores | 1,024 bits | none |
| SVE | GitHub's ARM runner `ubuntu-24.04-arm`, Neoverse N2 (reported by Arm and by users, not yet checked by us) | 128 bits | none for public repositories |
| SVE, optional | AWS Graviton3, such as `c7g.large` | 256 bits | about 0.07 US dollars an hour, not in the free tier |

- **Not suitable:** Graviton2 (`t4g`, the only Graviton in the AWS free tier) and our Odroid N2+ have no SVE.
- **AI cores of the board:** a shell moves itself there with `echo $$ > /proc/set_ai_thread` before it starts the program.
- One vector length is enough for the record. A second one finds more mistakes.

## Trial run on the RISC-V board, 29 December 2026

Code of commit `fe3ae903`, built with GCC 15.2 and `-Wall -Wextra -Werror`, with random inputs. The same programs passed in
the emulator before. No test failed.

| Build | Cores | Tests |
| --- | --- | --- |
| `rvv` | normal, 256 bits | 3,454 |
| `rvv` | AI, 1,024 bits | 3,454 |
| `rvv256m1` | normal | 4,246 |
| `rvv512m2` | normal | 4,019 |
| `rvv1024m4` | normal | 3,694 |
| `rvv128mf2` | normal | 3,916 |
| `rvv1024m1` | AI | 3,694 |
| `rvv512mf2` | AI | 3,375 |

- The test program prints nothing when all is well. A build with one wrong expected value reported exactly that error on
  both kinds of cores.
- Not run yet: the example program (filter, gather, transform), which the official record also needs.
- A build with a fixed vector length only works on a processor with that length. `rvv1024m1` on a 256-bit core gave wrong
  values and then crashed.

## Steps

1. RISC-V: build here, run on the board (no compiler is installed there).
2. SVE: done in code, waits for its first run on GitHub. `./dev.sh test --native-run` runs the test programs directly. The
   CI job "Generated values on ARM hardware" uses it for `neon`, `sve` and `sve128`. It first prints the processor, and
   stops if the vector length is not 128 bits.
3. Before 1.0.0: repeat both with the final release files and write the records.
