# Backlog: stack buffers for SVE and RISC-V, and fuzzing for Rust and RISC-V

Status: planned, not started. It waits for a go, and for the decision on 8 KiB of stack below. Added 29 December 2026.

**Fuzzing** means: give thousands of random and special inputs to the SIMD version and to a simple reference version, and compare the results.

**Correction:** I said RISC-V is not fuzzed. The fixed-length variants (such as `rvv256m1`) are, with 94 primitives, and they pass. Missing are only the variable-length builds `rvv` and `sve`, and all of Rust.

## Step 1: stop asking for memory on every call
- **The problem:** some SVE and RISC-V code puts its values into a box in memory, handles them one by one, and loads them back. TSL asks the system for a new box on every call, and that often costs more than the work itself.
- **How often:** 112 places in the source, 795 in the generated RISC-V library, even where the box size is known in advance.
- **The fix:** use a box on the stack, which is memory the function already has.
  - Fixed length: a box of exactly the right size.
  - Variable length: a box for the longest vector the architecture allows (SVE 256 bytes, RISC-V 8 KiB). The unused part is never touched, so it costs almost nothing.
- **Tested on your board:** same results, and `convert_lanes` is 1.2 to 4.9 times faster. `reverse` and `interleave_lo` don't change.
- **Small change:** only the translation of `var<runtime_array>` changes, not the 112 places.
- **Risk:** today's box starts filled with zeros, a stack box doesn't. A test build fills it with garbage, to find code that relies on the zeros.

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

## Open decision
**Is up to 8 KiB of stack per box fine on RISC-V?** I suggest yes. It is no problem on Linux, but could be too much for very small embedded devices.
