# compress_store on AMD Zen 4

Status: measured on 31 December 2026 on a Threadripper PRO 7955WX. The change to TSL is
built, see [versions for named processors](processor-specific-versions.md).

**Why:** TSL's `compress_store` was measured on Intel (Cascade Lake, Sapphire Rapids) and on an old AMD Ryzen 5 1600
(Zen 1, no AVX-512). For Zen 4 there were only published instruction costs.

All numbers are for 10 percent or more of the rows kept.

| Question | Answer | What it means |
| --- | --- | --- |
| 1. AVX-512, 32- and 64-bit lanes: is packing in the register and then storing with a mask faster than packing into memory? | Yes, 10 to 19 times as fast in all 54 cases, for 128, 256 and 512 bits. TSL packs into memory, which is 3.6 to 100 times as slow as a plain loop here. On Intel the register way is up to 1.5 times as slow. | Zen 4 needs the register way |
| 2. AVX-512, 8- and 16-bit lanes: is the new version (register, then masked store) a gain there too? | Yes, 18 to 34 times as fast in all 36 cases | The change of `0058029d` is right for AMD too |
| 3. AVX2, 32- and 64-bit lanes: how slow is the new masked store? | 1.2 to 3.2 times as slow as the old way through an array, in all 12 cases. Copying in pieces straight from the register is the fastest way in 11 of 12 cases, about twice as fast as the masked store | Zen 4 belongs to the processors that copy in pieces |

**Correction for question 3:** the test repeated its rows, and the processor learned the jumps of both faster versions.
With rows that do not repeat, the way through an array takes 0.6 to 2.2 times the time of the masked store, and the
pieces from the register up to 3.1 times. Zen 4 now has a version without such jumps, see
[versions for named processors](processor-specific-versions.md). The answers 1 and 2 stay: Clang makes no jump there, and
GCC made only one, which is removed.

A Zen 5 machine would be a useful second one: published costs say that it has neither problem.
