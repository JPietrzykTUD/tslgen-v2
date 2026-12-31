# Backlog: stack buffers for SVE and RISC-V, and fuzzing for Rust and RISC-V

Status: decided, planned for rc.5. Added 29 December 2026.

**Fuzzing** means: give thousands of random and special inputs to the SIMD version and to a simple reference version, and compare the results.

**Correction:** I said RISC-V is not fuzzed. The fixed-length variants (such as `rvv256m1`) are, with 94 primitives, and they pass. Missing are only the variable-length builds `rvv` and `sve`, and all of Rust.

## Step 1: stop asking for memory on every call
- **The problem:** some SVE and RISC-V code puts its values into a box in memory, handles them one by one, and loads them back. TSL asks the system for a new box on every call, and that often costs more than the work itself.
- **How often:** 108 places in the source, 795 in the generated RISC-V library, even where the box size is known in advance.
- **The fix:** use a box on the stack, which is memory the function already has.
  - Fixed length: a box of exactly the right size.
  - Variable length: the box is declared with the register's own type (such as `vint32m1_t box;`), so the compiler reserves exactly one register of the processor that runs the program: 16 bytes with 128-bit vectors.
  - This replaces the first idea, a box for the longest vector the standard allows (8 KiB on RISC-V), which is too much for small devices. A static box is no way out: two threads or an interrupt would overwrite each other.
- **Tried in a small program:** right results with GCC 15 and Clang 21, on RISC-V with 128, 256 and 1,024 bits and on SVE with 128, 512 and 2,048 bits, in the emulator. On RISC-V, both compilers reserve one register for the box.
- **To check first:**
  - At least 90 of the 108 boxes are one register big. About 12 may need more, such as index values for narrow lanes; look at each of them.
  - The box is read through a pointer of another type. That has to hold in all builds with full optimization.
- **Speed:** with the first idea, `convert_lanes` was 1.2 to 4.9 times faster on your board, and `reverse` and `interleave_lo` did not change. Measure again with the new box.
- **Small change:** only the translation of `var<runtime_array>` changes, not the 108 places, except for boxes that need more than one register.
- **Risk:** today's box starts filled with zeros, a stack box doesn't. A test build fills it with garbage, to find code that relies on the zeros.

**Also for masks,** decided on 31 December 2026: `tsl::with_lane_bits<Vec>(mask, function)` calls `function(words, count)` with the bits of the mask in such a box. `tsl::lane_bits` reserves room for the longest vector the standard allows, up to 1 KiB on RISC-V, because a C++ type has a fixed size. The box takes 16 bytes with 128-bit vectors. Not tried yet for masks. `to_integral` stays a number and does not exist for variable lengths.

## Step 2: fuzz the variable-length builds
- **The problem:** the reference must know the vector length when it is compiled. These builds learn it only when they run.
- **The trick:** compare in pieces of 128 bits. If each result lane depends only on the same input lane, the reference can check piece by piece, for any length.
- **Run it** at 128, 256 and 512 bits in the emulator, with the same program.
- **Not covered this way:** primitives that move or combine lanes, such as `reverse`, `compress` and `hmax`. Most of their code is shared with the fixed-length variants, which are fuzzed.

## Step 3: fuzz Rust
- **Today:** Rust runs only the hand-written tests on real SIMD types. The old wrong `cast` was in Rust too, and nobody noticed.
- **What is missing:** the Rust version of the fuzz loop, for normal primitives and for conversions. The planning part already exists.
- **Same random numbers as in C++,** so a failure can be repeated in both languages.
- **Targets:** x86, NEON and WASM. Rust has no SVE and no RISC-V in TSL.
- **Is it worth it?** I plant a few Rust-only mistakes. If the hand-written tests already catch them all and fuzzing finds nothing, it runs only on demand, not in every CI run.

## Order and checks
- One reviewable change per step, in this order. Step 2 then also tests the new memory code.
- After each step: all targets with strict warnings, GCC and Clang, plus timings on your board after step 1.
