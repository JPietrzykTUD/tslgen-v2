// For finding 9 of tsl-rc3-findings.md: which numbers of lanes tsl::dataparallel::fixed<N> has in a
// profile, and what compares 16 bytes at once where fixed<16> is missing. TSL is the C++ library
// that tslc generates, here in <tsl>/cpp/include.
//
//     riscv64-linux-gnu-g++ -std=c++20 -O2 -march=rv64gcv_zvl256b -mrvv-vector-bits=zvl -static
//         -DTSL_PROFILE_RVV256M1 -isystem <tsl>/cpp/include tsl-rc3-fixed16.cpp -o fixed16
//     qemu-riscv64 -cpu max,vlen=256 ./fixed16
//
//     aarch64-linux-gnu-g++ -std=c++20 -O2 -march=armv8-a -static -DTSL_PROFILE_NEON ...
//     g++ -std=c++20 -O2 -march=skylake -DTSL_PROFILE_AVX2 ...
//
// With the argument "native" it does what our code did by mistake: it reads a register of the widest
// kind from 16 bytes at the end of a page. With rvv256m1 and avx2 that ends the program.

#include <tsl.hpp>

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <type_traits>
#include <utility>

#include <sys/mman.h>
#include <unistd.h>

namespace dp = tsl::dataparallel;

template <std::size_t N, class T>
concept HasFixed = requires { typename dp::simd_for_t<dp::fixed<N>, T>; };

/// Prints for which powers of two up to 128 there is a register with as many lanes.
template <class T> void print_widths(const char* type) {
    std::printf("%-6s native: %2zu lanes, fixed<N> for N =", type,
                static_cast<std::size_t>(dp::simd_for_t<dp::native, T>::lane_count_v));
    const auto print = [&]<std::size_t... power>(std::index_sequence<power...>) {
        ((HasFixed<(std::size_t{1} << power), T> ? std::printf(" %zu", std::size_t{1} << power) : 0),
         ...);
    };
    print(std::make_index_sequence<8>());
    std::puts("");
}

/// A bit for each of 16 bytes that equals `tag`, with TSL's vector `V` of 16 lanes.
template <class V> std::uint32_t equal_bytes(const std::uint8_t* tags, std::uint8_t tag) {
    static_assert(V::lane_count_v == 16 && std::is_integral_v<typename V::imask_type>);
    const auto equal = tsl::equal<V>(tsl::load<V, false>(tags), tsl::set1<V>(tag));
    return static_cast<std::uint32_t>(tsl::to_integral<V>(equal));
}

int main(int count, char** arguments) {
    print_widths<std::uint8_t>("uint8");
    print_widths<std::uint16_t>("uint16");
    print_widths<std::int32_t>("int32");
    print_widths<std::int64_t>("int64");

    // 16 bytes at the end of a page, after which nothing may be read.
    const auto page = static_cast<std::size_t>(sysconf(_SC_PAGESIZE));
    void* const memory =
        mmap(nullptr, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (memory == MAP_FAILED || mprotect(static_cast<char*>(memory) + page, page, PROT_NONE) != 0) {
        return 1;
    }
    auto* const tags = static_cast<std::uint8_t*>(memory) + page - 16;
    for (int slot = 0; slot < 16; ++slot) {
        tags[slot] = static_cast<std::uint8_t>(slot % 5 == 0 ? 0x91 : slot);
    }
    constexpr unsigned expected = 0x8421;

    const unsigned generic = equal_bytes<dp::simd_for_t<dp::generic<16>, std::uint8_t>>(tags, 0x91);
    std::printf("generic<16>: %#x, %s\n", generic, generic == expected ? "right" : "WRONG");
#ifdef __riscv_vector
    // Half a register, LMUL = 1/2, which is 128 bits if registers have 256.
    const vuint8mf2_t half = __riscv_vle8_v_u8mf2(tags, 16);
    const vbool16_t equal = __riscv_vmseq_vx_u8mf2_b16(half, 0x91, 16);
    const unsigned by_hand =
        __riscv_vmv_x_s_u16m1_u16(__riscv_vreinterpret_v_b16_u16m1(equal));
    std::printf("vuint8mf2_t by hand: %#x, %s\n", by_hand, by_hand == expected ? "right" : "WRONG");
#endif
    if (count > 1 && std::strcmp(arguments[1], "native") == 0) {
        using Native = dp::simd_for_t<dp::native, std::uint8_t>;
        std::puts("native, from 16 bytes:");
        std::fflush(stdout);
        std::uint8_t read[Native::lane_count_v];
        tsl::store<Native, false>(read, tsl::load<Native, false>(tags));
        __asm__ volatile("" : : "r"(read) : "memory"); // Or a compiler loads the first byte only.
        std::printf("read %zu bytes, the first is %#x\n", sizeof read, unsigned{read[0]});
    }
    return 0;
}
