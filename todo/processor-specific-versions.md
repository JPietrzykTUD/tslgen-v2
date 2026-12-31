# Backlog: versions tailored to named processors

Status: decided on 29 December 2026, not built. Planned for rc.5, starting with Zen 1.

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
| `compress_store`, AVX2, 32- and 64-bit lanes, one masked store | Intel, AMD Zen 5 | AMD Zen 1 to Zen 4: up to 1.9 times as slow as copying in pieces on Zen 1 and about twice on Zen 4 (both measured) |
| `compress_store`, AVX-512, 32- and 64-bit lanes, packing into memory | Intel | AMD Zen 4: 10 to 19 times as slow as packing in the register ([measured](zen4-measurement.md)), which costs Intel up to 1.5 times |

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

**To solve while building it:** how the value tests force each version on a machine that is not the named one.

**Facts checked on 29 December 2026:** SSE4a would not work as a marker anyway. It cannot tell Zen 4 from Zen 5, and
Rust 1.89 does not show it at compile time.

**What the compilers tell, checked on 31 December 2026:** GCC 15 and Clang 22 both define `__znver1__` to
`__znver5__` for the matching `-march`. For Intel, GCC defines names such as `__sapphirerapids__`, but Clang
defines none. `rustc` shows only instruction sets, so the build script has to read `-C target-cpu`.

**Open:** which version is the default for AVX-512 `compress_store` if nobody named the processor.

**Evidence:** our own runs of 29 December 2026. The records are not in this repository.
