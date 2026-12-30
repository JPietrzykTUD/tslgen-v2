# A 128-bit register in the 256-bit RISC-V build

Status: tried and decided on 29 December 2026, for rc.4. It includes the eight functions and the 1,024-bit build.

## The gap

`rvv256m1` offers one register width, so `fixed<16>` does not exist for 8-bit values. AVX2 has it through SSE, and
`sve`, `sve128`, `sve256` and `sve512` have it through NEON. A user's tag table asked for `fixed<16>`, fell back to
`native` (32 lanes) and read 16 bytes past its array.

The hardware can do it: half a register (LMUL 1/2) has 128 bits. TSL already has that register as `rvv128mf2`, but only
as a build of its own.

## What the trial showed

The trial added the compile mode `rvv_vlen256_lmulf2` to the machine profile `rvv256m1`. The selector needs no change.

- **The order must change too.** `native` goes to the highest `native_sort_order`. `rvv128mf2` has 800 and `rvv256m1`
  has 760, so `native` silently became the half register for all 8- to 32-bit types. With 755 for `rvv128mf2`, `native`
  stays at 256 bits.
- **One line in `tsl_test_rvv.hpp`.** The test helper for `rvv128mf2` is switched on by its own profile only.
- After that, value tests for 11 functions passed for both widths (GCC, emulator), and all functions were generated
  without a skip. `fixed<16>` gave the right result for 16 bytes at the very end of a page, where `native` crashed.

## Open work

- Eight functions move data between two widths of one family: `concat`, `extract`, `extract_imask`, `insert`,
  `insert_imask`, `resize_down`, `resize_up_undef`, `resize_up_zero`. The release policy excuses them for RISC-V because
  a build has one width (`TSL-V1-FIXED-RVV-NO-COMPATIBLE-WIDTH`). That reason would no longer be true for this build, so
  they need bodies.
- Full value tests for both widths with GCC and Clang, then on the RISC-V board.
- Tests, records and the release policy for the larger build.
- The same for 1,024 bits: `rvv512mf2` in `rvv1024m1`. The builds with register groups (`rvv512m2`, `rvv1024m4`) can
  follow when somebody needs them.

The user's program [tsl-rc3-fixed16.cpp](tsl-rc3-fixed16.cpp) prints the widths of a build and compares 16 bytes at the
end of a page. After this change it must list 16 for `uint8` on `rvv256m1`. Run with `native`, it still has to crash.

## What stays open

- 64-bit types have no half register on RISC-V, so `fixed<2>` stays missing.
- `rvv1024m1` still has no `fixed<16>`, and the variable-length `rvv` has no `fixed<N>` at all.
- So `native` is no safe replacement for a missing `fixed<N>`, but `generic<N>` is: it has exactly N lanes in every build.
  With 16 lanes it gave the right result on `avx2`, `neon`, `rvv256m1`, `rvv1024m1` and on `rvv` with 128, 256 and 1,024
  bits. It is plain code that the compiler has to turn into vector code. For one 16-byte comparison on `rvv256m1` that
  was 22 to 36 instructions with GCC 15 and 141 with Clang 21, against 8 by hand. The time was not measured. The user
  guide should say all this.
- `to_integral` gives a mask and no number on RISC-V. Code that wants the 16 results as bits also needs that rc.4 change,
  not only `fixed<16>`.
