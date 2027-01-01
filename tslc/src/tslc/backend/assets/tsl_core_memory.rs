// Pointer, indexed-address, byte-copy, and allocation runtime for tsl_core.

use super::{ArrayStorage, PreconditionError};

pub fn ptr_add<T>(p: *const T, i: usize) -> *const T {
    p.wrapping_add(i)
}
pub fn ptr_add_mut<T>(p: *mut T, i: usize) -> *mut T {
    p.wrapping_add(i)
}
/// A value usable as a gather/scatter index or scale — an integer lane that converts to a byte
/// offset. Implemented for the integer bases only (floats can't index memory), so a free
/// `IndicesType: IndexVector` guarantees its lanes are valid indices.
pub trait IndexBase: Copy {
    fn as_offset(self) -> usize;
    fn checked_byte_offset(self, scale: usize) -> Result<usize, PreconditionError>;
}

macro_rules! impl_signed_index_base {
    ($($t:ty),*) => { $(impl IndexBase for $t {
        fn as_offset(self) -> usize { self as usize }
        fn checked_byte_offset(self, scale: usize) -> Result<usize, PreconditionError> {
            if self < 0 {
                return Err(PreconditionError::IndexOutOfBounds);
            }
            let index = self as u128;
            if index > usize::MAX as u128 {
                return Err(PreconditionError::AddressOverflow);
            }
            (index as usize)
                .checked_mul(scale)
                .ok_or(PreconditionError::AddressOverflow)
        }
    })* };
}

macro_rules! impl_unsigned_index_base {
    ($($t:ty),*) => { $(impl IndexBase for $t {
        fn as_offset(self) -> usize { self as usize }
        fn checked_byte_offset(self, scale: usize) -> Result<usize, PreconditionError> {
            let index = self as u128;
            if index > usize::MAX as u128 {
                return Err(PreconditionError::AddressOverflow);
            }
            (index as usize)
                .checked_mul(scale)
                .ok_or(PreconditionError::AddressOverflow)
        }
    })* };
}
impl_signed_index_base!(i8, i16, i32, i64, isize);
impl_unsigned_index_base!(u8, u16, u32, u64, usize);

#[inline]
pub(crate) fn indexed_memory_address_error<I: IndexBase, T>(
    index: I,
    scale: u32,
    extent: usize,
) -> Option<PreconditionError> {
    let bytes = match extent.checked_mul(core::mem::size_of::<T>()) {
        Some(bytes) => bytes,
        None => return Some(PreconditionError::AddressOverflow),
    };
    let offset = match index.checked_byte_offset(scale as usize) {
        Ok(offset) => offset,
        Err(error) => return Some(error),
    };
    if offset % core::mem::align_of::<T>() != 0 {
        return Some(PreconditionError::Misaligned);
    }
    if offset > bytes || core::mem::size_of::<T>() > bytes - offset {
        return Some(PreconditionError::IndexOutOfBounds);
    }
    None
}

/// The byte offset of a gather/scatter index: `index * scale` (scale in {1,2,4,8}). Used by the
/// fallback loops over a byte-reinterpreted base pointer.
pub fn idx_offset<I: IndexBase, S: IndexBase>(index: I, scale: S) -> usize {
    index.as_offset() * scale.as_offset()
}

/// A `mem<copy>` byte-count argument. This accepts the corpus' legacy base-typed counts and
/// the explicit `scalar::size`/`usize` form, normalizing either to the byte count consumed by
/// `copy_nonoverlapping`.
pub trait TslByteCount: Copy {
    fn tsl_byte_count(self) -> usize;
}
macro_rules! impl_tsl_byte_count {
    ($($t:ty),*) => { $(impl TslByteCount for $t {
        #[inline]
        fn tsl_byte_count(self) -> usize {
            self as usize
        }
    })* };
}
impl_tsl_byte_count!(i8, i16, i32, i64, u8, u16, u32, u64, f32, f64, usize);

/// `std::memcpy` counterpart: copy `count` bytes from `src` to `dst`. Byte-addressed
/// (`*const u8`/`*mut u8`), so a `void`-cast source/dest plus a base-typed byte count lower
/// identically to the C++ `mem_copy` translate template.
///
/// # Safety
///
/// `src` and `dst` must be valid for `count` bytes and must not overlap.
#[inline]
pub unsafe fn mem_copy<C: TslByteCount>(dst: *mut u8, src: *const u8, count: C) {
    core::ptr::copy_nonoverlapping(src, dst, count.tsl_byte_count());
}

/// Copy the leading `bytes` with two overlapping `BLOCK`-sized copies when at least one block
/// is due. Otherwise both copies land in a scratch block, so the size never needs a branch.
#[inline(always)]
unsafe fn store_prefix_step<const BLOCK: usize>(out: *mut u8, lanes: *const u8, bytes: usize) {
    let mut scratch = [0u8; BLOCK];
    let due = bytes >= BLOCK;
    let target = if due { out } else { scratch.as_mut_ptr() };
    let last = if due { bytes - BLOCK } else { 0 };
    core::ptr::copy_nonoverlapping(lanes, target, BLOCK);
    core::ptr::copy_nonoverlapping(lanes.add(last), target.add(last), BLOCK);
}

/// Store the first `count` lanes and touch no memory beyond them. Counterpart to C++
/// `tsl::detail::helpers::store_prefix`.
///
/// # Safety
///
/// `count` must not exceed `N`, `out` must be valid for writes of `count` lanes, and the
/// register may hold at most 512 bits.
#[inline(always)]
pub unsafe fn store_prefix<T: Copy, const N: usize>(
    out: *mut T,
    lanes: ArrayStorage<T, N>,
    count: usize,
) {
    let lane = core::mem::size_of::<T>();
    let target = out.cast::<u8>();
    let source = lanes.as_ptr().cast::<u8>();
    let bytes = count * lane;
    if N * lane > 32 {
        store_prefix_step::<32>(target, source, bytes);
    }
    if N * lane > 16 {
        store_prefix_step::<16>(target, source, bytes);
    }
    store_prefix_step::<8>(target, source, bytes);
    if lane <= 4 {
        store_prefix_step::<4>(target, source, bytes);
    }
    if lane <= 2 {
        store_prefix_step::<2>(target, source, bytes);
    }
    if lane == 1 {
        store_prefix_step::<1>(target, source, bytes);
    }
}

/// For each count of lanes, all bits set if a block of 1, 2, or 4 lanes fits into it.
/// `store_prefix_halves` chooses its targets with this table. Compilers turn a comparison with the
/// count into a jump, which is slow if the count is hard to predict.
static BLOCK_FITS: [[usize; 4]; 9] = [
    [0, 0, 0, 0],
    [usize::MAX, 0, 0, 0],
    [usize::MAX, usize::MAX, 0, 0],
    [usize::MAX, usize::MAX, 0, 0],
    [usize::MAX, usize::MAX, usize::MAX, 0],
    [usize::MAX, usize::MAX, usize::MAX, 0],
    [usize::MAX, usize::MAX, usize::MAX, 0],
    [usize::MAX, usize::MAX, usize::MAX, 0],
    [usize::MAX, usize::MAX, usize::MAX, 0],
];

/// Store `LANES` lanes at the address `out` if all bits of `due` are set, and at `scratch` if none.
#[inline(always)]
unsafe fn store_if<T: Copy, const LANES: usize>(
    due: usize,
    out: usize,
    scratch: usize,
    lanes: *const T,
) {
    let target = core::ptr::with_exposed_provenance_mut::<T>(scratch ^ ((out ^ scratch) & due));
    core::ptr::copy_nonoverlapping(lanes, target, LANES);
}

/// Store the first `count` lanes of a register that comes as two halves, and touch no memory
/// beyond them: `first` holds the first lanes, and `last` the lanes that end at `count`.
/// Counterpart to C++ `tsl::detail::helpers::store_prefix_halves`.
///
/// # Safety
///
/// `N` must be 2 or 4, `count` must not exceed `2 * N`, and `out` must be valid for writes of
/// `count` lanes.
#[inline(always)]
pub unsafe fn store_prefix_halves<T: Copy, const N: usize>(
    out: *mut T,
    first: ArrayStorage<T, N>,
    last: ArrayStorage<T, N>,
    count: usize,
) {
    let lane = core::mem::size_of::<T>();
    let mut scratch = core::mem::MaybeUninit::<[T; N]>::uninit();
    let scratch = scratch.as_mut_ptr().expose_provenance();
    let due = BLOCK_FITS.get_unchecked(count);
    let begin = out.expose_provenance();
    let end = begin.wrapping_add(count * lane);
    let (first, last) = (first.as_ptr(), last.as_ptr());
    if N == 4 {
        store_if::<T, 4>(due[2], begin, scratch, first);
        store_if::<T, 4>(due[2], end.wrapping_sub(4 * lane), scratch, last);
    }
    store_if::<T, 2>(due[1], begin, scratch, first);
    store_if::<T, 2>(due[1], end.wrapping_sub(2 * lane), scratch, last.add(N - 2));
    store_if::<T, 1>(due[0], begin, scratch, first);
}

/// Read a value at an address that need not be aligned for its type. Counterpart to C++
/// `tsl::detail::helpers::load_unaligned`.
///
/// # Safety
///
/// `ptr` must be valid for reads of `size_of::<T>()` bytes that form a valid `T`.
#[inline(always)]
pub unsafe fn load_unaligned<T: Copy>(ptr: *const impl Sized) -> T {
    ptr.cast::<T>().read_unaligned()
}

/// Write a value to an address that need not be aligned for its type. Counterpart to C++
/// `tsl::detail::helpers::store_unaligned`.
///
/// # Safety
///
/// `ptr` must be valid for writes of `size_of::<T>()` bytes.
#[inline(always)]
pub unsafe fn store_unaligned<T: Copy>(ptr: *mut impl Sized, value: T) {
    ptr.cast::<T>().write_unaligned(value);
}

// The C allocator, declared directly (no `libc` crate dependency): every Rust `std` binary
// links the C runtime, so these symbols resolve. Using malloc/aligned_alloc/free here — rather
// than Rust's `Layout`-based global allocator — lets `deallocate(ptr)` free with only the
// pointer (the C contract), and mirrors the C++ `std::malloc`/`std::aligned_alloc`/`std::free`
// lowering exactly. Alloc and free MUST share an allocator, so all three go through libc.
extern "C" {
    fn malloc(size: usize) -> *mut core::ffi::c_void;
    fn aligned_alloc(alignment: usize, size: usize) -> *mut core::ffi::c_void;
    fn free(ptr: *mut core::ffi::c_void);
}

/// `std::malloc` counterpart for the `allocate` free function: a `count_bytes` block as an
/// untyped pointer. Zero-size requests and allocation failures return null.
///
/// # Safety
///
/// The returned pointer must be released exactly once with [`mem_free`] and
/// must not be dereferenced beyond the allocated byte count.
#[inline]
pub unsafe fn mem_alloc(count_bytes: usize) -> *mut core::ffi::c_void {
    if count_bytes == 0 {
        return core::ptr::null_mut();
    }
    malloc(count_bytes)
}

/// `std::aligned_alloc` counterpart for `allocate_aligned`. Argument order mirrors the
/// translate template (`alignment` then `count_bytes`). The requested size is rounded up for
/// C runtimes whose `aligned_alloc` requires a multiple of the effective alignment. Zero-size
/// requests, non-power-of-two alignments, overflow, and allocation failures return null.
///
/// # Safety
///
/// A non-null returned pointer must be released exactly once with [`mem_free`].
#[inline]
pub unsafe fn mem_alloc_aligned(alignment: usize, count_bytes: usize) -> *mut core::ffi::c_void {
    if count_bytes == 0 || !alignment.is_power_of_two() {
        return core::ptr::null_mut();
    }
    let minimum_alignment = core::mem::align_of::<*mut core::ffi::c_void>();
    let effective_alignment = core::cmp::max(alignment, minimum_alignment);
    let allocation_size = match count_bytes
        .checked_add(effective_alignment - 1)
        .map(|size| (size / effective_alignment) * effective_alignment)
    {
        Some(size) => size,
        None => return core::ptr::null_mut(),
    };
    aligned_alloc(effective_alignment, allocation_size)
}

/// `std::free` counterpart for `deallocate`: frees a malloc/aligned_alloc block by pointer
/// alone, so no `Layout` reconstruction is needed. (`free` reclaims `aligned_alloc` memory on
/// conforming platforms.)
///
/// # Safety
///
/// `ptr` must be null or a live pointer returned by [`mem_alloc`] or
/// [`mem_alloc_aligned`], and it must not be used after this call.
#[inline]
pub unsafe fn mem_free(ptr: *mut core::ffi::c_void) {
    free(ptr);
}
