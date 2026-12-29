# Backlog: test runs on real SVE and RISC-V hardware

Status: SVE part approved, starts after rc.3. RISC-V trial: `rvv` passed on the board with 256 and 1,024 bits, 3,454 tests
each (commit `fe3ae903`, 29 December 2026).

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

## Steps

1. RISC-V: build here, run on the board (no compiler is installed there).
2. SVE: let TSL's test command run programs directly on an ARM machine and not only in the emulator, then add a CI job on
   GitHub's ARM runner. First print its processor and vector length.
3. Before 1.0.0: repeat both with the final release files and write the records.
