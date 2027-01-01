# Backlog: stack buffers for SVE and RISC-V, and fuzzing for Rust and RISC-V

Status: done on 1 January 2027. Added 29 December 2026.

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
Done on 1 January 2027, on the branch `rc5-processor-report`.

- **The same random numbers as in C++,** so a failure repeats in both languages. A test compiles both and compares the numbers.
- **Targets:** x86, NEON and WASM. Rust has no SVE and no RISC-V in TSL.
- **Worth it:** I planted six mistakes only in the Rust code. The hand-written tests caught two of them, the random tests all six. So they run in every CI run.
- **Before:** with AVX-512, tests called only 51 of 161 functions on the real type, because most hand-written tests are too short for 512 bits.

## Step 4: every function on every type
Added on 1 January 2027, because the count for step 2 showed the same gap elsewhere.

- **The gap:** with AVX2, tests never called 39 of 164 functions on the real type, and many functions with an immediate ran with one type only.
- **Now:** every function with its own code for a target runs there with every type. Left out are only functions without a comparable result: memory allocation, copying, printing, random numbers, undefined values, and arrays, which every test uses anyway. `tzc` and `lzc_imask` depend on the width of the mask type and have only hand-written tests.
- **Equal lanes:** two random 32-bit lanes are practically never equal, so `equal` and `conflict` were fuzzed with unequal lanes only. One iteration in four now takes its lanes from four values.
- **Found and fixed:** four mistakes. No test had called these functions on that target with such types or values.
  - `convert_down` on WebAssembly returned 0 for unsigned lanes with the highest bit set.
  - `convert_down` from `f64` to `f32` returned the largest finite value instead of an infinity in scalar code and in lane-by-lane versions.
  - `load_convert_up` from `f32` to `f64` on SVE took every second value.
  - `shift_right` with an immediate and without the sign did not compile for `si8` and `si16` on RISC-V.
- **Real machines:** the same programs passed on a Cortex-A53 and a Cortex-A73 (NEON), on the RISC-V board (256 bits), and on a Zen 4.

## Order and checks
- One reviewable change per step, in this order. Step 2 then also tests the new memory code.
- After each step: all targets with strict warnings, GCC and Clang, plus timings on your board after step 1.
