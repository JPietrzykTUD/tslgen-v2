# Backlog: stack buffers for SVE and RISC-V, and fuzzing for Rust and RISC-V

Status: steps 1 and 2 done, step 3 planned for rc.5. Added 29 December 2026.

**Fuzzing** means: give thousands of random and special inputs to the SIMD version and to a simple reference version, and compare the results.

**Correction:** I said RISC-V is not fuzzed. The fixed-length variants (such as `rvv256m1`) are, with 94 primitives, and they pass. Missing are only the variable-length builds `rvv` and `sve`, and all of Rust.

## Step 1: stop asking for memory on every call
Done on 31 December 2026, on the branch `rc5-stack-buffers`.

- **What changed:** `var<register_array>(element type, name, register type)` replaces `var<runtime_array>`. It declares one register as a local variable and gives a pointer to its lanes. All 108 boxes hold exactly one register, so none needs more.
- **Speed:** on the RISC-V board (256-bit vectors) all eleven measured functions became 1.7 to 7 times as fast with variable length, and 2 to 7 times with a fixed length.
- **Zeros:** the old box started filled with zeros, the new one doesn't. The functions with boxes also pass their tests when each box starts with garbage.
- **Masks:** `tsl::with_lane_bits<Vec>(mask, function)` passes the bits of a mask to a function, from a box of one register.

## Step 2: fuzz the variable-length builds
Done on 1 January 2027, on the branch `rc5-processor-report`.

- **The problem:** the reference must know the vector length when it is compiled. These builds learn it only when they run.
- **The solution:** each test exists for 128, 256 and 512 bits, with a reference of that length, and runs only where the machine has this length. The first plan was to compare pieces of 128 bits. That would have left out every function that moves lanes, such as `reverse` and `compress`.
- **Result:** of 147 functions, tests now call 126 directly instead of 109. All of them pass in the emulator at all three lengths.
- **Check:** three planted mistakes were found, one of them only from 256 bits on.

## Step 3: fuzz Rust
- **Today:** Rust runs only the hand-written tests on real SIMD types. The old wrong `cast` was in Rust too, and nobody noticed.
- **What is missing:** the Rust version of the fuzz loop, for normal primitives and for conversions. The planning part already exists.
- **Same random numbers as in C++,** so a failure can be repeated in both languages.
- **Targets:** x86, NEON and WASM. Rust has no SVE and no RISC-V in TSL.
- **Is it worth it?** I plant a few Rust-only mistakes. If the hand-written tests already catch them all and fuzzing finds nothing, it runs only on demand, not in every CI run.

## Order and checks
- One reviewable change per step, in this order. Step 2 then also tests the new memory code.
- After each step: all targets with strict warnings, GCC and Clang, plus timings on your board after step 1.
