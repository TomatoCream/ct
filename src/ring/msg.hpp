// Plan 004 message: 32 B header + payload; identical on every medium.
#pragma once
#include <immintrin.h>

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>

namespace ct::ring {

struct MsgHeader {    // offset
  uint64_t seq;       //  0  0,1,2,... per writer; in the ring (framing: inline) the commit word
  uint64_t t_sched;   //  8  TSC: scheduled send time (paced) or first attempt (rate = max)
  uint64_t t_commit;  // 16  TSC: taken just before the commit store
  uint32_t len;       // 24  msg_size (header included)
  uint16_t writer_id; // 28
  uint16_t flags;     // 30  bit 0: END
};
static_assert(sizeof(MsgHeader) == 32);
static_assert(offsetof(MsgHeader, seq) == 0);
static_assert(offsetof(MsgHeader, t_sched) == 8);
static_assert(offsetof(MsgHeader, t_commit) == 16);
static_assert(offsetof(MsgHeader, len) == 24);
static_assert(offsetof(MsgHeader, writer_id) == 28);
static_assert(offsetof(MsgHeader, flags) == 30);

inline constexpr size_t kHeader = sizeof(MsgHeader);
inline constexpr uint16_t kFlagEnd = 1;
inline constexpr uint64_t kEmpty = ~0ull;

inline constexpr uint8_t pattern_byte(uint64_t seq) { return uint8_t(seq & 0xff); }
inline constexpr uint64_t splat8(uint8_t b) { return 0x0101010101010101ull * b; }

enum class Fill { Memset, Memcpy, Loop, RepStosb, Nt };

inline bool parse_fill(const std::string& s, Fill& f) {
  if (s == "memset") f = Fill::Memset;
  else if (s == "memcpy") f = Fill::Memcpy;
  else if (s == "loop") f = Fill::Loop;
  else if (s == "rep_stosb") f = Fill::RepStosb;
  else if (s == "nt") f = Fill::Nt;
  else return false;
  return true;
}

// Payload bytes [kHeader, len) = b, with the store kind of `fill` (Memcpy is handled by the caller).
inline void fill_payload(uint8_t* msg, size_t len, uint8_t b, Fill fill) {
  uint8_t* p = msg + kHeader;
  size_t n = len > kHeader ? len - kHeader : 0;
  switch (fill) {
    case Fill::Memset:
    case Fill::Memcpy:
      std::memset(p, b, n);
      break;
    case Fill::Loop: {
      const uint64_t w = splat8(b);
      volatile uint64_t* q = reinterpret_cast<volatile uint64_t*>(p);
      size_t i = 0;
      for (; i + 8 <= n; i += 8) *q++ = w;
      for (; i < n; ++i) p[i] = b;
      break;
    }
    case Fill::RepStosb: {
      void* d = p;
      size_t c = n;
      asm volatile("rep stosb" : "+D"(d), "+c"(c) : "a"(b) : "memory");
      break;
    }
    case Fill::Nt: {
#ifdef __AVX2__
      // payload starts 32 B into the message; the slot is >= 32 B aligned (checked at setup)
      const __m256i v = _mm256_set1_epi8(char(b));
      size_t i = 0;
      if ((reinterpret_cast<uintptr_t>(p) & 31) == 0)
        for (; i + 32 <= n; i += 32) _mm256_stream_si256(reinterpret_cast<__m256i*>(p + i), v);
      std::memset(p + i, b, n - i);
#else
      std::memset(p, b, n);
#endif
      break;
    }
  }
}

// Header fields except seq and t_commit (the medium writes those at commit).
inline void write_header_body(uint8_t* msg, uint64_t t_sched, uint32_t len, uint16_t writer_id, uint16_t flags) {
  MsgHeader* h = reinterpret_cast<MsgHeader*>(msg);
  h->t_sched = t_sched;
  h->len = len;
  h->writer_id = writer_id;
  h->flags = flags;
}

// Every payload byte == seq & 0xff. Returns the index of the first bad byte, or 0 when ok.
inline size_t verify_payload(const uint8_t* msg, size_t len, uint64_t seq) {
  const uint8_t b = pattern_byte(seq);
  const uint64_t w = splat8(b);
  size_t i = kHeader;
  uint64_t bad = 0;
  for (; i + 8 <= len; i += 8) {
    uint64_t x;
    std::memcpy(&x, msg + i, 8);
    bad |= x ^ w;
  }
  for (; i < len; ++i) bad |= uint64_t(msg[i] ^ b);
  if (!bad) return 0;
  for (size_t k = kHeader; k < len; ++k)
    if (msg[k] != b) return k;
  return 0;
}

} // namespace ct::ring
