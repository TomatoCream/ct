// Message layout: 32 B header + payload, every payload byte = seq & 0xff.
#pragma once
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>

namespace wb {

struct MsgHeader {
  uint64_t seq;      // message number within the pass
  uint64_t t_write;  // TSC when the writer started this message's block
  uint32_t len;      // = msg_size
  uint32_t flags;
  uint64_t reserved; // keeps the header 32 B, 2 per cache line
};
static_assert(sizeof(MsgHeader) == 32);
static_assert(offsetof(MsgHeader, seq) == 0);
static_assert(offsetof(MsgHeader, t_write) == 8);
static_assert(offsetof(MsgHeader, len) == 16);
static_assert(offsetof(MsgHeader, flags) == 20);
static_assert(offsetof(MsgHeader, reserved) == 24);

inline constexpr size_t kHeader = sizeof(MsgHeader);
inline constexpr size_t kLine = 64;
inline constexpr size_t kBlockBytes = size_t{1} << 20; // 1 MiB timing block

inline constexpr uint8_t pattern_byte(uint64_t seq) { return uint8_t(seq & 0xff); }
inline constexpr uint64_t splat8(uint8_t b) { return 0x0101010101010101ull * b; }

struct Layout {
  size_t region_size = 0;
  size_t msg_size = 0;
  size_t align = 64;
  size_t stride = 0;
  size_t msgs_per_pass = 0;
  size_t msgs_per_block = 0;
  size_t blocks_per_pass = 0;
};

// Returns an empty string when the layout is valid, else the reason.
inline std::string make_layout(size_t region_size, size_t msg_size, size_t align, Layout& out) {
  if (msg_size < kLine || msg_size % kLine != 0)
    return "msg_size must be a multiple of 64 and >= 64";
  if (align == 0 || align % kLine != 0) return "align must be a multiple of 64";
  out.region_size = region_size;
  out.msg_size = msg_size;
  out.align = align;
  out.stride = (msg_size + align - 1) / align * align;
  if (out.stride > region_size) return "msg_size larger than region_size";
  out.msgs_per_pass = region_size / out.stride;
  out.msgs_per_block = out.stride >= kBlockBytes ? 1 : kBlockBytes / out.stride;
  out.blocks_per_pass = (out.msgs_per_pass + out.msgs_per_block - 1) / out.msgs_per_block;
  return {};
}

// Checks one message in place. Empty string = ok.
inline std::string verify_msg(const uint8_t* p, uint64_t seq, size_t msg_size) {
  MsgHeader h;
  std::memcpy(&h, p, sizeof h);
  if (h.seq != seq) return "seq " + std::to_string(h.seq) + " != " + std::to_string(seq);
  if (h.len != msg_size) return "len " + std::to_string(h.len) + " != " + std::to_string(msg_size);
  if (h.flags != 0 || h.reserved != 0) return "flags/reserved not zero";
  if (h.t_write == 0) return "t_write is zero";
  const uint8_t b = pattern_byte(seq);
  for (size_t i = kHeader; i < msg_size; ++i)
    if (p[i] != b)
      return "payload byte " + std::to_string(i) + " = " + std::to_string(p[i]) + ", want " +
             std::to_string(b);
  return {};
}

} // namespace wb
