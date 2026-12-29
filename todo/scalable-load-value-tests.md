# Backlog: load value tests on variable-length SVE and RVV

Status: on the backlog, not started. Added 29 December 2026. Not needed for rc.3.

**Gap:** on the variable-length `sve` and `rvv` types, no value test calls these native bodies. The fixed-length
types (`sve128`, `sve256`, `sve512`, and the fixed RVV profiles) are covered.

- `expand_load`
- `load_mask_repr`
- `store_mask_repr` with `packed=true`

Plain `load` has no test of its own there, but other tests read their inputs through it. Both masked loads have
tests.

**Proposed way:** follow `scalable_masked_pointer_load_cases` and `scalable_mask_store_cases` in
`tslc/src/tslc/value_tests/_case_scalable_memory.py`. Repeating the authored values does not work for
`expand_load`: which element a lane reads depends on all lanes before it, so the expected lanes must be computed
at run time from the vector length.
