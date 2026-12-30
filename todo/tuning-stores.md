# Backlog: let the tuner measure stores

Status: on the backlog, not started. Added 29 December 2026.

**Gap:** the C++ tuner (`TSL_AUTOTUNE_VARIANTS=ON`) has no scenario for primitives that write to memory. `scatter`
has variants, but no candidate set is emitted for them (see `coverage/benchmark-shape-inventory.md`, "gap").

**Use:** cases where nobody can say in advance which version is faster. Where it is known per processor, use
[processor-specific versions](processor-specific-versions.md).

**Needs:** a scenario with masks of several densities (3, 10, 50, 90 and 100 percent kept matter for
`compress_store`), a destination that stays in the first-level cache, and a correctness case that compares memory.
Rust tuning covers a single mapping today and would need its own step.
