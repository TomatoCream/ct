// Store methods. Each method is one non-inlined extern "C" function that writes
// one block of consecutive messages, so tests/check_disasm.py can find its hot
// loop by symbol (wbench_block_<name>).
//
// Rules every method follows:
//  - writes exactly msg_size bytes per message, header included;
//  - msg_size is a multiple of 64 and every message starts on a 64 B line;
//  - vector methods write whole lines: line 0 (header + first 32 B of payload)
//    is built in a register and stored with the method's own store kind, so an
//    NT method never mixes cached and NT stores in one line.
#pragma once
#include <immintrin.h>
#include <unistd.h>

#include <cstdint>
#include <cstring>
#include <string_view>

#include "message.hpp"

namespace wb {

struct BlockCtx {
  uint8_t* base = nullptr;   // region start
  uint64_t stride = 0;       // bytes between message starts
  uint64_t msg_size = 0;     // bytes per message, header included
  uint64_t seq0 = 0;         // first message of this block (within the pass)
  uint64_t n = 0;            // messages in this block
  uint64_t t_write = 0;      // TSC at block start, stored in every header
  uint8_t* stage = nullptr;  // 64 B aligned staging buffer (msg_size bytes)
  int fd = -1;               // for pwrite
  int fence_per_msg = 0;     // NT methods: sfence after every message
  uint64_t syscalls = 0;     // self-count of hot-path syscalls
  int err = 0;               // errno of a failed pwrite
};

} // namespace wb

#if defined(__clang__)
#define WB_NOUNROLL _Pragma("clang loop unroll(disable) vectorize(disable) interleave(disable)")
#define WB_NOLDIST
#else
#define WB_NOUNROLL _Pragma("GCC unroll 1")
#define WB_NOLDIST __attribute__((optimize("no-tree-loop-distribute-patterns")))
#endif

#define WB_BLOCK_A(name, attr) extern "C" __attribute__((noinline)) attr void wbench_block_##name(wb::BlockCtx* c)
#define WB_BLOCK(name) WB_BLOCK_A(name, )

namespace wb::detail {

inline uint8_t* msg_ptr(const BlockCtx* c, uint64_t i) { return c->base + (c->seq0 + i) * c->stride; }

inline void header_plain(uint8_t* p, uint64_t seq, uint64_t t, uint64_t len) {
  const MsgHeader h{seq, t, uint32_t(len), 0, 0};
  std::memcpy(p, &h, sizeof h);
}

inline void header_volatile(uint8_t* p, uint64_t seq, uint64_t t, uint64_t len) {
  auto* q = reinterpret_cast<volatile uint64_t*>(p);
  q[0] = seq;
  q[1] = t;
  q[2] = len; // len | flags << 32, flags = 0
  q[3] = 0;
}

// Builds the whole message in the staging buffer: real producer work.
inline void stage_build(uint8_t* s, uint64_t seq, uint64_t t, uint64_t len) {
  header_plain(s, seq, t, len);
  std::memset(s + kHeader, pattern_byte(seq), len - kHeader);
}

} // namespace wb::detail

// ---------------------------------------------------------------- fill methods

WB_BLOCK(byte_loop) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    detail::header_volatile(p, seq, c->t_write, len);
    volatile uint8_t* q = p + kHeader;
    const uint8_t b = pattern_byte(seq);
    WB_NOUNROLL
    for (uint64_t j = 0; j < len - kHeader; ++j) q[j] = b;
  }
}

WB_BLOCK(u64_loop) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    detail::header_volatile(p, seq, c->t_write, len);
    auto* q = reinterpret_cast<volatile uint64_t*>(p + kHeader);
    const uint64_t pat = splat8(pattern_byte(seq));
    const uint64_t words = (len - kHeader) / 8;
    WB_NOUNROLL
    for (uint64_t j = 0; j < words; ++j) q[j] = pat;
  }
}

WB_BLOCK(u64_unroll8) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    auto* q = reinterpret_cast<volatile uint64_t*>(detail::msg_ptr(c, i));
    const uint64_t pat = splat8(pattern_byte(seq));
    // line 0: header + 32 B payload, 8 x 8 B
    q[0] = seq;
    q[1] = c->t_write;
    q[2] = len;
    q[3] = 0;
    q[4] = pat;
    q[5] = pat;
    q[6] = pat;
    q[7] = pat;
    const uint64_t words = len / 8;
    WB_NOUNROLL
    for (uint64_t w = 8; w < words; w += 8) {
      q[w + 0] = pat;
      q[w + 1] = pat;
      q[w + 2] = pat;
      q[w + 3] = pat;
      q[w + 4] = pat;
      q[w + 5] = pat;
      q[w + 6] = pat;
      q[w + 7] = pat;
    }
  }
}

WB_BLOCK_A(autovec, WB_NOLDIST) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    auto* q = reinterpret_cast<uint64_t*>(detail::msg_ptr(c, i));
    q[0] = seq;
    q[1] = c->t_write;
    q[2] = len;
    q[3] = 0;
    const uint64_t pat = splat8(pattern_byte(seq));
    const uint64_t words = len / 8;
    for (uint64_t w = 4; w < words; ++w) q[w] = pat;
  }
}

WB_BLOCK(memset) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    detail::header_plain(p, seq, c->t_write, len);
    std::memset(p + kHeader, pattern_byte(seq), len - kHeader);
  }
}

WB_BLOCK(rep_stosb) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    detail::header_plain(p, seq, c->t_write, len);
    void* d = p + kHeader;
    uint64_t cnt = len - kHeader;
    asm volatile("rep stosb" : "+D"(d), "+c"(cnt) : "a"(pattern_byte(seq)) : "memory");
  }
}

#ifdef __AVX2__
WB_BLOCK(avx2) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    const __m256i pv = _mm256_set1_epi8(char(pattern_byte(seq)));
    const __m256i hv = _mm256_set_epi64x(0, int64_t(len), int64_t(c->t_write), int64_t(seq));
    _mm256_store_si256(reinterpret_cast<__m256i*>(p), hv);
    _mm256_store_si256(reinterpret_cast<__m256i*>(p + 32), pv);
    for (uint64_t off = 64; off < len; off += 32) _mm256_store_si256(reinterpret_cast<__m256i*>(p + off), pv);
  }
}

WB_BLOCK(avx2_nt) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    const __m256i pv = _mm256_set1_epi8(char(pattern_byte(seq)));
    const __m256i hv = _mm256_set_epi64x(0, int64_t(len), int64_t(c->t_write), int64_t(seq));
    _mm256_stream_si256(reinterpret_cast<__m256i*>(p), hv);
    _mm256_stream_si256(reinterpret_cast<__m256i*>(p + 32), pv);
    for (uint64_t off = 64; off < len; off += 32) _mm256_stream_si256(reinterpret_cast<__m256i*>(p + off), pv);
    if (c->fence_per_msg) _mm_sfence();
  }
}

WB_BLOCK(avx2_copy) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    detail::stage_build(c->stage, seq, c->t_write, len);
    uint8_t* p = detail::msg_ptr(c, i);
    for (uint64_t off = 0; off < len; off += 32)
      _mm256_store_si256(reinterpret_cast<__m256i*>(p + off),
                         _mm256_load_si256(reinterpret_cast<const __m256i*>(c->stage + off)));
  }
}
#endif

#ifdef __AVX512F__
WB_BLOCK(avx512) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    const int64_t pat = int64_t(splat8(pattern_byte(seq)));
    const __m512i pv = _mm512_set1_epi64(pat);
    const __m512i l0 = _mm512_set_epi64(pat, pat, pat, pat, 0, int64_t(len), int64_t(c->t_write), int64_t(seq));
    _mm512_store_si512(p, l0);
    uint64_t off = 64;
    for (; off + 256 <= len; off += 256) {
      _mm512_store_si512(p + off, pv);
      _mm512_store_si512(p + off + 64, pv);
      _mm512_store_si512(p + off + 128, pv);
      _mm512_store_si512(p + off + 192, pv);
    }
    for (; off < len; off += 64) _mm512_store_si512(p + off, pv);
  }
}

WB_BLOCK(avx512_nt) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    uint8_t* p = detail::msg_ptr(c, i);
    const int64_t pat = int64_t(splat8(pattern_byte(seq)));
    const __m512i pv = _mm512_set1_epi64(pat);
    const __m512i l0 = _mm512_set_epi64(pat, pat, pat, pat, 0, int64_t(len), int64_t(c->t_write), int64_t(seq));
    _mm512_stream_si512(reinterpret_cast<__m512i*>(p), l0);
    uint64_t off = 64;
    for (; off + 256 <= len; off += 256) {
      _mm512_stream_si512(reinterpret_cast<__m512i*>(p + off), pv);
      _mm512_stream_si512(reinterpret_cast<__m512i*>(p + off + 64), pv);
      _mm512_stream_si512(reinterpret_cast<__m512i*>(p + off + 128), pv);
      _mm512_stream_si512(reinterpret_cast<__m512i*>(p + off + 192), pv);
    }
    for (; off < len; off += 64) _mm512_stream_si512(reinterpret_cast<__m512i*>(p + off), pv);
    if (c->fence_per_msg) _mm_sfence();
  }
}

WB_BLOCK(avx512_copy) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    detail::stage_build(c->stage, seq, c->t_write, len);
    uint8_t* p = detail::msg_ptr(c, i);
    for (uint64_t off = 0; off < len; off += 64) _mm512_store_si512(p + off, _mm512_load_si512(c->stage + off));
  }
}

WB_BLOCK(avx512_nt_copy) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    detail::stage_build(c->stage, seq, c->t_write, len);
    uint8_t* p = detail::msg_ptr(c, i);
    for (uint64_t off = 0; off < len; off += 64)
      _mm512_stream_si512(reinterpret_cast<__m512i*>(p + off), _mm512_load_si512(c->stage + off));
    if (c->fence_per_msg) _mm_sfence();
  }
}
#endif

// ---------------------------------------------------------------- copy methods

WB_BLOCK(memcpy) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    detail::stage_build(c->stage, seq, c->t_write, len);
    std::memcpy(detail::msg_ptr(c, i), c->stage, len);
  }
}

WB_BLOCK(rep_movsb) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    detail::stage_build(c->stage, seq, c->t_write, len);
    void* d = detail::msg_ptr(c, i);
    const void* s = c->stage;
    uint64_t cnt = len;
    asm volatile("rep movsb" : "+D"(d), "+S"(s), "+c"(cnt) : : "memory");
  }
}

// Builds the message in the staging buffer, then pwrite()s it to the region's
// fd at the message's offset. Same code for pattern fill and stage.
WB_BLOCK(pwrite) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    const uint64_t seq = c->seq0 + i;
    detail::stage_build(c->stage, seq, c->t_write, len);
    const ssize_t w = ::pwrite(c->fd, c->stage, len, off_t((c->seq0 + i) * c->stride));
    ++c->syscalls;
    if (w != ssize_t(len)) {
      c->err = w < 0 ? errno : -1;
      return;
    }
  }
}

// Calibration: build the message in the staging buffer only (no copy).
WB_BLOCK(stage_only) {
  using namespace wb;
  const uint64_t len = c->msg_size;
  for (uint64_t i = 0; i < c->n; ++i) {
    detail::stage_build(c->stage, c->seq0 + i, c->t_write, len);
    asm volatile("" : : "r"(c->stage) : "memory");
  }
}

namespace wb {

enum class Pattern { Fill, Stage };

struct MethodInfo {
  std::string_view name;
  void (*fn)(BlockCtx*);  // nullptr when not compiled in
  bool fill;              // valid with pattern: fill
  bool stage;             // valid with pattern: stage
  bool nt;                // uses non-temporal stores: fence applies
  bool needs_fd;          // pwrite
  std::string_view needs; // "avx2" / "avx512" / ""
};

#ifdef __AVX2__
#define WB_AVX2(f) f
#else
#define WB_AVX2(f) nullptr
#endif
#ifdef __AVX512F__
#define WB_AVX512(f) f
#else
#define WB_AVX512(f) nullptr
#endif

inline constexpr MethodInfo kMethods[] = {
    {"byte_loop", wbench_block_byte_loop, true, false, false, false, ""},
    {"u64_loop", wbench_block_u64_loop, true, false, false, false, ""},
    {"u64_unroll8", wbench_block_u64_unroll8, true, false, false, false, ""},
    {"autovec", wbench_block_autovec, true, false, false, false, ""},
    {"memset", wbench_block_memset, true, false, false, false, ""},
    {"avx2", WB_AVX2(wbench_block_avx2), true, false, false, false, "avx2"},
    {"avx2_nt", WB_AVX2(wbench_block_avx2_nt), true, false, true, false, "avx2"},
    {"avx512", WB_AVX512(wbench_block_avx512), true, false, false, false, "avx512"},
    {"avx512_nt", WB_AVX512(wbench_block_avx512_nt), true, false, true, false, "avx512"},
    {"rep_stosb", wbench_block_rep_stosb, true, false, false, false, ""},
    {"pwrite", wbench_block_pwrite, true, true, false, true, ""},
    {"memcpy", wbench_block_memcpy, false, true, false, false, ""},
    {"avx2_copy", WB_AVX2(wbench_block_avx2_copy), false, true, false, false, "avx2"},
    {"avx512_copy", WB_AVX512(wbench_block_avx512_copy), false, true, false, false, "avx512"},
    {"avx512_nt_copy", WB_AVX512(wbench_block_avx512_nt_copy), false, true, true, false, "avx512"},
    {"rep_movsb", wbench_block_rep_movsb, false, true, false, false, ""},
};

inline const MethodInfo* find_method(std::string_view name) {
  for (const auto& m : kMethods)
    if (m.name == name) return &m;
  return nullptr;
}

inline constexpr bool kHaveAvx2 =
#ifdef __AVX2__
    true;
#else
    false;
#endif
inline constexpr bool kHaveAvx512 =
#ifdef __AVX512F__
    true;
#else
    false;
#endif

} // namespace wb
