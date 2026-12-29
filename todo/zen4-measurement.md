# Backlog: measure compress_store on a Zen 4 machine

Status: waits for a machine with AMD Zen 4. Added 29 December 2026.

**Why:** TSL's `compress_store` was measured on Intel (Cascade Lake, Sapphire Rapids) and on an old AMD Ryzen 5 1600
(Zen 1, no AVX-512). For Zen 4 there are only published instruction costs, and they say that it is slow there.

| Question | What we know | What it decides |
| --- | --- | --- |
| 1. AVX-512, 32- and 64-bit lanes: is packing in the register and then storing with a mask faster than packing into memory? | Published for 512 bits of 32-bit lanes: 72 cycles into memory, about 1 in the register. On Intel the register way is up to 1.5 times as slow, so TSL packs into memory everywhere. | Whether `amd_zen4` gets its own version, see [processor-specific versions](processor-specific-versions.md) |
| 2. AVX-512, 8- and 16-bit lanes: is the new version (register, then masked store) a gain there too? | On one Xeon 1.1 to 2 times as fast. Never measured on AMD. | Whether the change of `0058029d` is right for AMD |
| 3. AVX2, 32- and 64-bit lanes: how slow is the new masked store? | Published: 12 cycles for 32-bit lanes and 6 for 64-bit lanes on Zen+ to Zen 4. On Zen 1 it is up to 1.8 times as slow as the old way. | Whether Zen 4 belongs into the list of processors that copy in pieces |

A Zen 5 machine would be a useful second one: published costs say that it has neither problem.

**How:** repeat the runs of 29 December 2026. The programs and their results are not in this repository.
