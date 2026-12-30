# A 128-bit register in the 256-bit RISC-V build

Status: done on 30 December 2026, for rc.4, also for the 512-bit register in the 1,024-bit build.

## The gap

`rvv256m1` offered one register width, so `fixed<16>` did not exist for 8-bit values. AVX2 has it through SSE, and
`sve`, `sve128`, `sve256` and `sve512` have it through NEON. A user's tag table asked for `fixed<16>`, fell back to
`native` (32 lanes) and read 16 bytes past its array.

The hardware can do it: half a register (LMUL 1/2) has 128 bits. TSL already had that register as `rvv128mf2`, but
only as a build of its own.

## What changed

- `rvv256m1` also activates `rvv128mf2`, and `rvv1024m1` also activates `rvv512mf2`, through a second compile mode.
- `native` goes to the highest `native_sort_order`. The half registers now sort below the full ones, so `native` stays
  at 256 and 1,024 bits.
- Eight functions move data between the two widths and got bodies: `concat`, `extract`, `extract_imask`, `insert`,
  `insert_imask`, `resize_down`, `resize_up_undef`, `resize_up_zero`. They use slides and register-group casts, so
  there is no detour through memory. For that, `intrin::suffix` accepts a vector and names that vector's register.
- A width change is only offered if the target register has the lane type. Half a register has no 64-bit lanes.
- Clang's own 128- and 512-bit vectors use the half register in these builds, as they use SSE and NEON elsewhere.

## Checks

- All value tests of both builds with random inputs: GCC 15 and Clang 22, in the emulator. For Clang, the mask number
  in two tests of `rvv1024m1` was shortened by hand (see the backlog). `rvv256m1` with GCC also ran on a RISC-V board
  with 256-bit registers.
- The eight functions against a plain reference, for all lane types, all mask positions and very large ones: GCC and
  Clang at `-O0`, `-O2` and `-O3` in the emulator, and on the board at `-O2`.

The user's program [tsl-rc3-fixed16.cpp](tsl-rc3-fixed16.cpp) prints the widths of a build and compares 16 bytes at the
end of a page. It now lists 16 for `uint8` on `rvv256m1`. Run with `native`, it still crashes, as it has to.

## What stays open

- 64-bit types have no half register on RISC-V, so `fixed<2>` stays missing.
- The builds with register groups (`rvv512m2`, `rvv1024m4`) still have one width. They can follow when somebody needs them.
- `rvv1024m1` still has no `fixed<16>`, and the variable-length `rvv` has no `fixed<N>` at all.
- So `native` is no safe replacement for a missing `fixed<N>`, but `generic<N>` is: it has exactly N lanes in every build.
  With 16 lanes it gave the right result on `avx2`, `neon`, `rvv256m1`, `rvv1024m1` and on `rvv` with 128, 256 and 1,024
  bits. It is plain code that the compiler has to turn into vector code. For one 16-byte comparison on `rvv256m1` that
  was 22 to 36 instructions with GCC 15 and 141 with Clang 21, against 8 by hand. The time was not measured. The user
  guide should say all this.
- `to_integral` gives a mask and no number on RISC-V. Code that wants the 16 results as bits also needs that rc.4 change,
  not only `fixed<16>`.
