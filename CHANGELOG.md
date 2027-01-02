# Changelog

This changelog describes the generated TSL library. The `tslc` compiler and the
VS Code extension have independent version lines.

## 1.0.0 — release candidate

### Added

- Stable generated C++ and Rust public declaration/reachability manifests.
- Direct unsuffixed operations plus `*_checked` companions for complete,
  representable catastrophic runtime preconditions.
- C++ `precondition_error` output/status APIs and Rust
  `Result<_, PreconditionError>` checked APIs.
- Stable C++ runtime-scalable SVE, fixed SVE128/SVE256/SVE512, and baseline RV64
  Vector 1.0 profiles, with exact exclusions and multi-vector-length tests.
- Fixed-length C++ RVV profiles `rvv256m1`, `rvv512m2`, and `rvv1024m4` for
  VLEN 256 (LMUL 1, 2, 4) and `rvv1024m1` for VLEN 1024, so
  `dataparallel::fixed<N>` maps onto RVV registers. `rvv128mf2` (VLEN 256) and
  `rvv512mf2` (VLEN 1024) use LMUL 1/2 and cover 8- to 32-bit lanes only; the
  release contract lists each profile's element types.
- `rvv256m1` and `rvv1024m1` also offer the 128- and 512-bit half register for
  8- to 32-bit lanes, for example `fixed<16>` for bytes. `extract`, `insert`,
  `concat`, `extract_imask`, `insert_imask`, and `resize_*` connect both widths.
  `native` stays at the full register.
- Stable Rust support for the exact x86 profile set in the generated support
  contract, tested on Rust 1.89 and current stable.
- Coarse `native | composed | fallback | unknown` implementation-state queries
  in both generated languages and matching compiler/editor analysis.
- Complete generated C++ Doxygen and Rustdoc entry points, checked-in compiled
  consumer examples, and machine-generated backend/profile/type support docs.
- `shift_left_checked` and `shift_right_checked` for runtime counts, with the new
  error `shift_count_out_of_range`.
- `store_lane_bits` and `load_lane_bits` keep a mask in memory with one bit per
  lane, for every vector and also for runtime-sized SVE and RVV. They access
  exactly `(lane_count + 7) / 8` bytes at any address, and
  `store_lane_bits_checked` and `load_lane_bits_checked` check that length.
- `tsl::lane_bits<Vec>` in C++ holds these bits and tests, counts, and reads them
  as 64-bit words. `Vec::max_lane_count_v` is the largest number of lanes that
  `Vec` can have on any processor.
- `tsl::with_lane_bits<Vec>` in C++ passes the same words to a function and
  needs only one register of stack for runtime-sized vectors.
- `trim_imask` clears the bits of an integral mask above the last lane. Such bits
  exist where the mask type is wider than the vector has lanes, and
  `shift_left_imask` and `overlay_imask` can set them.
- A build can name its processor, for example with `-march=znver4`,
  `TSL_PROCESSOR=amd::zen4`, or the profile `zen4`. Functions with a faster version
  for that processor then use it. These are `compress_store` and `gather`. CMake prints
  the processor, and `tsl::active_processor` in C++ and `ACTIVE_PROCESSOR` in Rust
  hold its name.
- `tsl::vector_length_matches()` in C++ tells whether the processor has the
  vector length that a build with a fixed SVE or RVV length needs.
- The generated documentation of `min`, `max`, `hmin`, `hmax`, and `hadd` states
  what happens to NaN and signed zeros, and whether the order of a sum is fixed.

### Fixed

- Masked `less_than`, `greater_than`, `less_than_or_equal`, and
  `greater_than_or_equal` compared unsigned lanes as signed on AVX-512,
  including its 128- and 256-bit forms.
- `mask_binary_not` set bits above the lane count for 2- and 4-lane masks on the
  128- and 256-bit AVX-512 forms.
- `to_mask` kept such bits from its input on the same forms, and
  `mask_population_count` then counted lanes that do not exist.
- `min` and `max` compared unsigned lanes as signed on WebAssembly.
- `load_mask_repr` with `packed=true` converted the first element to a mask
  instead of reading the mask bits. It returned wrong masks for 8-bit integers,
  `f32`, and `f64` on every target except AVX-512, SVE, and RVV, and on the
  generic target also for more lanes than one element has bits. With
  `packed=false`, the scalar target ignored some nonzero words.
- `store_mask_repr` with `packed=false` wrote a compact mask instead of one word
  per lane on the Clang vector types with boolean masks.
- `load_mask_repr` and `store_mask_repr` with `packed=true, aligned=false`
  accessed the mask through a pointer that was not aligned for it, which is
  undefined behavior.
- `compress_store` and `expand_load` existed only with `aligned=true`, although
  they are mostly used at arbitrary positions. `compress_store_checked` and
  `expand_load_checked` therefore rejected those positions as misaligned. Both
  forms now exist, and in C++ `aligned=false` is the default as for `store`.
- C++ `implementation_state_v` failed to compile for a function that the profile
  lacks for the queried type. It now returns `unknown`.
- `compress` and `mask_binary_not` caused Clang warnings about implicit integer
  conversions.
- `cast` returned wrong values on SSE and AVX2 for `ui32` to `f64`, `si64` to
  `f64`, and `f64` to 64-bit integers, and rounded `ui32` to `f32` twice. On SVE,
  casts to a wider lane type read the wrong source lanes.
- Conversions from floating point to integers on Clang vectors, WebAssembly, and
  the generic and scalar targets no longer execute undefined behavior for NaN
  and out-of-range values.
- AVX2 `gather` for 64-bit integers and AVX-512 immediate `permute_lanes` for
  32-bit integers failed to compile with optimizing GCC builds.
- The Skylake and newer AVX-512 profiles failed to compile with GCC before 14 and
  Clang before 16, which lack the 8- and 16-bit reduction intrinsics. These
  compilers now use the portable reduction bodies.
- `hmin` and `hmax` treated NaN differently between targets. They now ignore NaN
  lanes everywhere and return NaN only if every reduced lane is NaN.
- SVE `mask_interleave_lo` and `mask_deinterleave_odd` use `svzip1`/`svuzp2`
  instead of per-call heap-allocating fallbacks.
- Masked clang-overlay operations compile on SVE and RVV: they keep their
  authored body instead of delegating through a scalar integral-mask bridge.
- RVV `reinterpret` between element sizes goes through the signed integer
  types, since RVV only reinterprets across sizes within one signedness.
- RVV `compress`, `compress_store`, `permute_lanes`, `reverse`, `interleave_lo`
  (and through it `mask_interleave_lo`), and `mask_deinterleave_odd` use
  `vcompress`/`vrgather` instead of per-call array fallbacks for 16- to 64-bit
  lanes.
- AVX2 `compress` for 32- and 64-bit lanes and SSSE3 `compress` for 16- to
  64-bit lanes shuffle with a left-pack index table (`vpermd`/`pshufb`) instead
  of a per-lane branch loop through memory.
- `compress_store` on AVX2, SSE, and NEON packs the lanes and stores exactly the
  active ones instead of branching for every lane. On AVX2, 32- and 64-bit lanes
  use one masked store, which is fast on Intel and on AMD Zen 5. A build that
  names an AMD processor from Zen 1 to Zen 4 stores both halves of the register
  instead, which takes 7 to 22 percent less time on Zen 4. `compress` uses vector
  shuffles for 8-bit lanes on SSSE3 and for all lane types on NEON.
- Counting the bits of a mask in C++ needs no jump any more, also for an empty
  mask.
- `gather` with 256 bits loads its lanes one after the other in builds that name
  `intel::cascade_lake`. The gather instruction is slow there, because the
  microcode protects against gather data sampling. For 32-bit lanes this is 2.9
  times as fast, and for 64-bit lanes 4.1 times.
- `expand` and `expand_load` on AVX2, SSE, NEON, and WebAssembly no longer make a
  jump for every lane. With half of the lanes active, `expand` is 5 to 50 times
  and `expand_load` 2.8 to 25 times as fast on four x86 processors. If all lanes
  are active, the old jumps were easy to predict, and `expand_load` can now take
  up to twice as long.
- `compress_store` for 8- and 16-bit lanes on AVX-512 packs in the register and
  stores with a mask, which is faster than packing into memory.
- `convert_lanes` from floating point to integers of the same width uses vector
  conversions on NEON, SVE, RVV, and, for `f32`, WebAssembly instead of a
  per-lane loop.
- `load_convert_up` from `f32` to `f64` on SVE converted every second value and
  read up to twice as much memory as promised.
- `shift_right` with an immediate and `PreserveSign = false` did not compile for
  `si8` and `si16` on RVV.
- `convert_down` on WebAssembly returned 0 instead of the largest value for
  unsigned lanes with the highest bit set, for example for 40000 as `ui8`.
- `convert_down` from `f64` to `f32` returned the largest finite value for lanes
  that are too large for `f32`, in scalar code and wherever a target converts
  lane by lane. It returns an infinity on every target now.

### Changed

- The generated library package version is `1.0.0`; compiler and editor package
  versions remain independent `0.x` components.
- Release production is single-owner and draft-first, with normalized
  reproducible archives, exact checksums/manifests, and fail-closed native
  evidence requirements for the final tag.
- `compress_store` with AVX-512 and 32- or 64-bit lanes compresses in the register
  by default. That is 10 to 19 times as fast on AMD Zen 4 and up to 1.5 times as
  slow on Intel, where builds that name `intel::cascade_lake` or
  `intel::sapphire_rapids` keep the old version.
- SVE and RVV functions that handle their lanes one by one, such as `expand`,
  `table_lookup`, and `convert_up`, keep them on the stack and no longer request
  memory on every call. Eleven of them became 1.7 to 7 times as fast on a RISC-V
  processor with 256-bit vectors.
- `<tsl.hpp>` no longer includes `<vector>` for SVE and RVV. Code that uses
  `std::vector` has to include it itself.
- Unsuffixed calls have an explicit no-hidden-sanitization contract. C++ states
  caller obligations in documentation; Rust exposes an `unsafe fn` exactly when
  a catastrophic obligation remains with the caller.
- `shift_left` and `shift_right` with a runtime count follow this contract: the
  count must be nonnegative and smaller than the lane width, and Rust exposes
  them as `unsafe fn`. Use the `*_checked` companions, or the `*_wrapping` forms,
  which accept every count.
- C++ checked value operations return the ordinary value type and write a final
  error reference. A failure placeholder must not be consumed.
- Rust profile selection uses compile-target features rather than per-profile
  Cargo features, with an exact generated generic fallback.
- Runtime-scalable vectors use runtime lane counts. Fixed-width compatibility
  profiles remain distinct products.
- `to_integral` returns a number on the fixed-width SVE and RVV profiles. It
  returned the mask register itself, which could not be shifted, counted, or
  stored. `Vec::imask_type` is now an unsigned integer there too, which
  `to_mask`, `test_imask`, `overlay_imask`, `insert_imask`, `extract_imask`,
  `shift_left_imask`, and `shift_right_imask` take.
- These functions no longer exist where no integer has a bit for every lane: on
  runtime-sized `sve` and `rvv`, and for the 128 lanes of 8-bit types in
  `rvv1024m1` and `rvv1024m4`. `Vec::imask_type` is `void` there.
- `load_mask_repr` and `store_mask_repr` have no `packed` parameter any more and
  always use one word per lane. Use `load_lane_bits` and `store_lane_bits` for
  one bit per lane. They take a pointer to bytes, where the packed form took a
  pointer to values and did not say how many bytes it accessed.
- The release archive provides one standalone project per C++ profile and one
  combined Rust crate, with a contract-bound bundle index. The monolithic
  all-profile tree remains only an internal documentation and stress reference.
- The source of the combined Rust crate is much smaller. The file with its safe
  interface had 415 MB and is now split into files of 27 MB together. `rustc`
  needs less than half the memory for it.
  The documentation package unpacks to 0.2 GB instead of 2.1 GB.

### Explicitly unsupported in v1

- Stable Rust SVE and RVV.
- SVE2, undeclared optional RVV extensions, and RVV LMUL values outside the
  declared profiles.
- Fixed-shape callable identities on runtime-scalable profiles when no truthful
  runtime-sized signature exists.
- Checked twins for pointer contracts whose complete capacity, layout,
  provenance, lifetime, or overlap obligations are not representable.

See the [migration guide](docs/migrating-to-tsl-v1.md) and generated
[support contract](docs/tsl-v1-support.md) for the exact surface.
