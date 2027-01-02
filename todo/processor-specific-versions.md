# Backlog: versions tailored to named processors

Status: built on 31 December 2026 for rc.5. The first use is `compress_store`. The user guide describes it under
"Naming the processor", and `docs/add-primitive.md` tells authors how to write such a version.

**What was built differently from the proposal below:** names have the form `amd::zen4`, vendor first. The list of
processors is `tsldata/detail/processors.tsl`. For native builds the compiler tells the processor; TSL does not ask it.

**Measured with the generated library** (10 percent or more of the rows kept, time compared with rc.4):

| Build | Processor named | Not named |
| --- | --- | --- |
| Zen 4, AVX-512 | 0.05 to 0.10 | 0.06 to 0.10 |
| Zen 4, AVX2 | 0.78 to 0.93 | 0.99 to 1.00 |
| Zen 1, AVX2 | 0.75 to 1.02, 64-bit lanes gain nothing | not measured, the code is the same |
| Sapphire Rapids, AVX-512 | 0.95 to 1.04 | 0.92 to 1.36, median 1.30 |
| Cascade Lake, AVX-512 | 0.96 to 1.03 | 0.94 to 1.48, median 1.18 |

**Open:**

- AVX2 on Zen 4 and Zen 1: a plain loop is still faster than every version with AVX2, except on Zen 1 with 32-bit
  lanes and nearly all rows kept.
- Zen 2 and Zen 3 are not measured. They take the version for Zen 1 and Zen 4.
- Clang does not reveal Intel processors, so its users have to name them.

**A mistake that was found in time:** the first AVX2 version for AMD copied the lanes in pieces from an array. It
looked up to 3.2 times as fast as the masked store, because the test repeated 65,536 rows and the processor learned
the jumps. With 64 selections in rotation it was up to 2.2 times as slow. The version of today makes no jump that
depends on the data.

The rest of this file is the plan as it was decided. Its numbers for AVX2 come from the old test.

**Decisions of the user:**

- Authors name processors in plain words, and C++ and Rust recognise them in the same way.
- `tailored_for` lists **single processors**, no groups. Groups can come later if the same list appears several times.
- A build looks at the processor of the computer **only on request**. Without a request it takes the default, so that
  nobody gets a program for the wrong machine by accident.
- Choosing the profile `zen4` counts as naming the processor (31 December 2026).

**Example, Zen 2 against an Intel processor with AVX2:** both have the same instruction sets, so TSL cannot tell them
apart today. With this proposal, `-march=znver2` in C++ and `-C target-cpu=znver2` in Rust are enough. With only
`-mavx2` the compiler does not know the processor either, so the user names it or gets the default. A finished program
that runs on both always contains the default, as the choice is made when it is compiled.

**Need:** some bodies are right for one processor and wrong for another with the same instruction sets. TSL can
only choose by instruction set today.

| Case | Fast on | Slow on |
| --- | --- | --- |
| `compress_store`, AVX2, 32- and 64-bit lanes, one masked store | Intel, AMD Zen 5 | AMD Zen 1 to Zen 4: storing both halves (`store_halves`) takes 17 to 25 percent less time for 32-bit lanes on Zen 1 and Zen 4. Copying in pieces only looked faster, because the measurement repeated its data |
| `compress_store`, AVX-512, 32- and 64-bit lanes, packing into memory | Intel | AMD Zen 4: 10 to 19 times as slow as packing in the register ([measured](zen4-measurement.md)), which costs Intel up to 1.5 times |
| `gather`, 256 bits, 32- and 64-bit lanes, one instruction | AMD Zen 4, Intel Sapphire Rapids | Intel Cascade Lake: 2.9 to 4.1 times as slow as loading lane by lane, because its microcode protects against gather data sampling. The version `load_lanes` does that |

**Requirements from the user:**

- The author of a primitive names what a version is tailored for, in plain words. No detour through a marker
  such as "requires SSE4a", which only AMD has.
- C++ and Rust detect the processor directly.

**Proposal for the source:** extend the existing `variants:` instead of adding a second mechanism.

```tsl
variants:
  copy_in_pieces:
    tailored_for [amd_zen1, amd_zen2, amd_zen3, amd_zen4]
    reason "a masked store takes 6 to 12 cycles on these processors"
    tsil """
      ...
    """
```

- `requires` keeps saying what a processor must be able to do. `tailored_for` says where a version is faster. It
  must never change a result, so an unknown processor can always take the default.
- One source file lists the known processors with vendor, family, models and compiler names. Only this file and
  the backends know how a processor is recognised.
- An unknown name after `tailored_for` is an error, and `reason` is required.

**Proposal for the detection**, in this order, in both languages:

1. The user names the processor.
2. The compiler option names it: `-march=znver3` in C++, `-C target-cpu=znver3` in Rust. The Rust build script
   already reads that option.
3. The build is explicitly for the machine it runs on: ask the processor. The Rust benchmark code already reads
   vendor, family and model.
4. Otherwise: unknown, take the default.

The build prints the processor it found and how. It must not look at the build machine unless the user asked for a
native build, or a package would carry the taste of the machine it was built on.

**Relation to tuning:** both choose among the same variants. A measured policy wins over the named processor, and
the named processor over the default.

**Tests:** the value tests run once more for each named processor that changes a version, with the name set by hand.

**Facts checked on 29 December 2026:** SSE4a would not work as a marker anyway. It cannot tell Zen 4 from Zen 5, and
Rust 1.89 does not show it at compile time.

**What the compilers tell, checked on 31 December 2026:** GCC 15 and Clang 22 both define `__znver1__` to
`__znver5__` for the matching `-march`. For Intel, GCC defines names such as `__sapphirerapids__`, but Clang
defines none. `rustc` shows only instruction sets, so the build script has to read `-C target-cpu`.

**Default for AVX-512 `compress_store`** if nobody named the processor: packing in the register (31 December 2026).

**Evidence:** our own runs of 29 December 2026. The records are not in this repository.
