// Plan 004 §6: single-writer, multi-reader broadcast ring in one shared-memory segment.
//
//   offset 0        ControlLine   (64 B)   magic "CTRING01", geometry, modes
//   offset L        WriteLine     (64 B)   write_seq
//   offset 2L       ReadyLine     (64 B)   ready, writer_heartbeat
//   offset 3L + iL  Cursor[i]     (64 B)   next_seq, active, reader_pid, heartbeat
//   offset H        Slots                  H = round_up(3L + max_readers * L, 4096)
//
// L = 64 * pad_lines. Policy is block only (overwrite: later). Slot index wraps
// with a running counter, so slot_count need not be a power of two.
#pragma once
#include <fcntl.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <x86intrin.h>

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstring>
#include <string>
#include <type_traits>

#include "msg.hpp"

#ifndef MADV_POPULATE_WRITE
#define MADV_POPULATE_WRITE 23
#endif

namespace ct::ring {

enum class Commit : uint8_t { Slot = 0, Batch = 1 };
enum class Framing : uint8_t { Inline = 0, Separate = 1 };
enum class PubResult { Ok, BackPressured, NotConnected, Error };

inline constexpr char kMagic[8] = {'C', 'T', 'R', 'I', 'N', 'G', '0', '1'};
inline constexpr uint16_t kVersion = 1;
inline constexpr size_t kSlotHeader = 16; // framing: separate

struct alignas(64) ControlLine {
  char magic[8];
  uint16_t version;
  uint8_t policy;        // 0 = block
  uint8_t commit;        // Commit
  uint8_t framing;       // Framing
  uint8_t wait_strategy; // 0 = busy poll (futex / eventfd later)
  uint8_t pad_lines;     // 1 or 2
  uint8_t nt;            // writer uses NT stores: fence before commit
  uint32_t slot_size;
  uint32_t msg_size;
  uint64_t slot_count;
  uint64_t window_slots;
  uint32_t batch;
  uint32_t max_readers;
  uint32_t writer_pid;
  uint32_t cursors_used; // readers the writer waits for: cursor indices [0, cursors_used)
  uint64_t created_tsc;
};
static_assert(sizeof(ControlLine) == 64);

struct alignas(64) WriteLine {
  uint64_t write_seq;
};
struct alignas(64) ReadyLine {
  uint32_t ready;
  uint32_t pad;
  uint64_t writer_heartbeat;
};
struct alignas(64) Cursor {
  uint64_t next_seq;
  uint32_t active;
  uint32_t reader_pid;
  uint64_t heartbeat;
};
static_assert(sizeof(WriteLine) == 64 && sizeof(ReadyLine) == 64 && sizeof(Cursor) == 64);

struct SlotHeader {
  uint64_t ver; // 0 = empty, 2*seq + 2 = published
  uint32_t len;
  uint32_t pad;
};
static_assert(sizeof(SlotHeader) == kSlotHeader);

template <class T> inline T load_acq(const T* p) { return __atomic_load_n(p, __ATOMIC_ACQUIRE); }
template <class T> inline T load_rlx(const T* p) { return __atomic_load_n(p, __ATOMIC_RELAXED); }
template <class T> inline void store_rel(T* p, std::type_identity_t<T> v) { __atomic_store_n(p, v, __ATOMIC_RELEASE); }
template <class T> inline void store_rlx(T* p, std::type_identity_t<T> v) { __atomic_store_n(p, v, __ATOMIC_RELAXED); }

inline size_t round_up(size_t x, size_t a) { return (x + a - 1) / a * a; }

struct RingConfig {
  Commit commit = Commit::Slot;
  Framing framing = Framing::Inline;
  size_t msg_size = 64;
  size_t slot_align = 64;
  size_t ring_bytes = size_t{128} << 20;
  size_t window = 0; // bytes in flight; 0 = whole ring
  uint32_t batch = 1;
  uint32_t pad_lines = 1;
  uint32_t max_readers = 64;
  uint32_t readers = 1; // cursors the writer waits for
  bool nt = false;
  std::string pages = "4k"; // 4k | thp | 2m | 1g
};

// Derived sizes, shared by the writer, the tests and the summary.
struct Geometry {
  size_t line = 64;        // 64 * pad_lines
  size_t header_bytes = 0; // H
  size_t slot_size = 0;
  size_t framing_bytes = 0;
  uint64_t slot_count = 0;
  uint64_t window_slots = 0;
  size_t page = 4096;
  size_t segment_bytes = 0;
};

// Empty string = ok, else why the config is invalid.
inline std::string geometry(const RingConfig& c, Geometry& g) {
  if (c.msg_size < kHeader) return "msg_size must be >= 32 (the header)";
  if (c.slot_align < 16 || c.slot_align > 256 || (c.slot_align & (c.slot_align - 1)))
    return "slot_align must be a power of two in 16..256";
  if (c.framing == Framing::Inline && c.slot_align < 32) return "framing inline needs slot_align >= 32";
  if (c.pad_lines != 1 && c.pad_lines != 2) return "pad_lines must be 1 or 2";
  if (c.max_readers < 1 || c.readers > c.max_readers) return "readers > max_readers";
  if (c.nt && c.slot_align < 32) return "fill nt needs slot_align >= 32";
  g.line = 64 * c.pad_lines;
  g.framing_bytes = c.framing == Framing::Separate ? kSlotHeader : 0;
  g.slot_size = round_up(g.framing_bytes + c.msg_size, c.slot_align);
  g.slot_count = c.ring_bytes / g.slot_size;
  if (g.slot_count < 2) return "ring_bytes holds fewer than 2 slots";
  if (c.commit == Commit::Batch && (c.batch < 1 || c.batch > g.slot_count / 2)) return "batch must be 1..slot_count/2";
  g.window_slots = c.window ? std::clamp<uint64_t>(c.window / g.slot_size, 1, g.slot_count) : g.slot_count;
  if (c.commit == Commit::Batch && g.window_slots < c.batch) return "window holds fewer slots than one batch";
  g.header_bytes = round_up(3 * g.line + size_t(c.max_readers) * g.line, 4096);
  g.page = c.pages == "2m" ? size_t{2} << 20 : c.pages == "1g" ? size_t{1} << 30 : 4096;
  g.segment_bytes = round_up(g.header_bytes + g.slot_count * g.slot_size, g.page);
  return {};
}

// A mapped segment: pointers into it.
struct Segment {
  uint8_t* base = nullptr;
  size_t bytes = 0;
  int fd = -1;
  std::string path;
  ControlLine* ctl = nullptr;
  WriteLine* wl = nullptr;
  ReadyLine* rl = nullptr;
  uint8_t* cursors = nullptr;
  size_t line = 64;
  uint8_t* slots = nullptr;

  Cursor* cursor(uint32_t i) const { return reinterpret_cast<Cursor*>(cursors + size_t(i) * line); }

  void bind(size_t header_bytes, size_t line_) {
    line = line_;
    ctl = reinterpret_cast<ControlLine*>(base);
    wl = reinterpret_cast<WriteLine*>(base + line);
    rl = reinterpret_cast<ReadyLine*>(base + 2 * line);
    cursors = base + 3 * line;
    slots = base + header_bytes;
  }

  void unmap() {
    if (base) munmap(base, bytes);
    if (fd >= 0) close(fd);
    base = nullptr;
    fd = -1;
  }
};

struct CreateInfo {
  uint64_t prefault_ns_ticks = 0; // TSC ticks for populate + init pass
  std::string populate_via;       // madvise | touch
};

// Creates, sizes, maps and pre-faults the segment at `path` (a /dev/shm or hugetlbfs file).
// Empty string = ok.
inline std::string create_segment(const std::string& path, const RingConfig& c, const Geometry& g, Segment& s,
                                  CreateInfo& info) {
  s.path = path;
  s.fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_EXCL, 0600);
  if (s.fd < 0) return "open(" + path + "): " + std::strerror(errno);
  if (ftruncate(s.fd, off_t(g.segment_bytes)) != 0) return std::string("ftruncate: ") + std::strerror(errno);
  void* m = mmap(nullptr, g.segment_bytes, PROT_READ | PROT_WRITE, MAP_SHARED, s.fd, 0);
  if (m == MAP_FAILED) return std::string("mmap: ") + std::strerror(errno);
  s.base = static_cast<uint8_t*>(m);
  s.bytes = g.segment_bytes;
  if (c.pages == "thp" && madvise(m, g.segment_bytes, MADV_HUGEPAGE) != 0)
    return std::string("madvise(MADV_HUGEPAGE): ") + std::strerror(errno);
  const uint64_t t0 = __rdtsc();
  if (madvise(m, g.segment_bytes, MADV_POPULATE_WRITE) == 0) {
    info.populate_via = "madvise";
  } else {
    info.populate_via = "touch";
    for (size_t off = 0; off < g.segment_bytes; off += g.page) s.base[off] = 0;
  }
  s.bind(g.header_bytes, g.line);
  // init pass: every slot empty
  if (c.framing == Framing::Inline) {
    std::memset(s.slots, 0xff, g.slot_count * g.slot_size); // seq = kEmpty; writes every byte once
  } else {
    std::memset(s.slots, 0, g.slot_count * g.slot_size);
  }
  info.prefault_ns_ticks = __rdtsc() - t0;
  ControlLine& L = *s.ctl;
  std::memcpy(L.magic, kMagic, 8);
  L.version = kVersion;
  L.policy = 0;
  L.commit = uint8_t(c.commit);
  L.framing = uint8_t(c.framing);
  L.wait_strategy = 0;
  L.pad_lines = uint8_t(c.pad_lines);
  L.nt = c.nt ? 1 : 0;
  L.slot_size = uint32_t(g.slot_size);
  L.msg_size = uint32_t(c.msg_size);
  L.slot_count = g.slot_count;
  L.window_slots = g.window_slots;
  L.batch = c.batch;
  L.max_readers = c.max_readers;
  L.writer_pid = uint32_t(getpid());
  L.cursors_used = c.readers;
  L.created_tsc = __rdtsc();
  store_rel(&s.wl->write_seq, uint64_t{0});
  store_rel(&s.rl->writer_heartbeat, __rdtsc());
  store_rel(&s.rl->ready, 1u);
  return {};
}

// Opens a segment a writer created. Empty string = ok.
inline std::string open_segment(const std::string& path, Segment& s) {
  s.path = path;
  s.fd = ::open(path.c_str(), O_RDWR);
  if (s.fd < 0) return "open(" + path + "): " + std::strerror(errno);
  struct stat st{};
  if (fstat(s.fd, &st) != 0) return std::string("fstat: ") + std::strerror(errno);
  void* m = mmap(nullptr, size_t(st.st_size), PROT_READ | PROT_WRITE, MAP_SHARED, s.fd, 0);
  if (m == MAP_FAILED) return std::string("mmap: ") + std::strerror(errno);
  s.base = static_cast<uint8_t*>(m);
  s.bytes = size_t(st.st_size);
  // map every page now, so the reader takes no page faults while measuring (writes nothing)
  if (madvise(m, s.bytes, MADV_POPULATE_WRITE) != 0) {
    volatile uint8_t sink = 0;
    for (size_t off = 0; off < s.bytes; off += 4096) sink = sink + s.base[off];
  }
  const ControlLine* L = reinterpret_cast<const ControlLine*>(s.base);
  if (std::memcmp(L->magic, kMagic, 8) != 0 || L->version != kVersion) return "not a CTRING01 segment: " + path;
  const ReadyLine* rl = reinterpret_cast<const ReadyLine*>(s.base + 64 * L->pad_lines * 2);
  if (load_acq(&rl->ready) != 1) return "ring not ready: " + path;
  const size_t line = 64 * L->pad_lines;
  s.bind(round_up(3 * line + size_t(L->max_readers) * line, 4096), line);
  return {};
}

// ------------------------------------------------------------------ writer

class ShmWriter {
 public:
  bool reader_died = false;
  uint64_t dead_ticks = 0; // back-pressured this long -> check reader liveness

  void attach(Segment& s) {
    s_ = &s;
    const ControlLine& L = *s.ctl;
    slot_size_ = L.slot_size;
    slot_count_ = L.slot_count;
    window_ = L.window_slots;
    batch_ = L.commit == uint8_t(Commit::Batch) ? L.batch : 0;
    separate_ = L.framing == uint8_t(Framing::Separate);
    nt_ = L.nt != 0;
    cursors_used_ = L.cursors_used;
    seq_ = 0;
    idx_ = 0;
    cached_min_ = 0;
  }

  uint64_t seq() const { return seq_; }

  // fill(uint8_t* msg) writes the header body (write_header_body) and the payload;
  // this writes seq + t_commit and commits. Never spins.
  template <class F> PubResult publish(F&& fill, uint64_t& t_commit) {
    if (seq_ - cached_min_ >= window_) {
      cached_min_ = min_cursor();
      if (seq_ - cached_min_ >= window_) {
        on_blocked();
        return PubResult::BackPressured;
      }
    }
    bp_since_ = 0;
    uint8_t* slot = s_->slots + idx_ * slot_size_;
    uint8_t* msg = separate_ ? slot + kSlotHeader : slot;
    fill(msg);
    MsgHeader* h = reinterpret_cast<MsgHeader*>(msg);
    if (batch_) {
      if (separate_) reinterpret_cast<SlotHeader*>(slot)->len = h->len;
      t_commit = __rdtsc();
      h->t_commit = t_commit;
      h->seq = seq_;
      if (separate_) reinterpret_cast<SlotHeader*>(slot)->ver = 2 * seq_ + 2;
      advance();
      if (++pending_ >= batch_) flush();
      return PubResult::Ok;
    }
    if (separate_) {
      SlotHeader* sh = reinterpret_cast<SlotHeader*>(slot);
      sh->len = h->len;
      h->seq = seq_;
      t_commit = __rdtsc();
      h->t_commit = t_commit;
      if (nt_) _mm_sfence();
      store_rel(&sh->ver, 2 * seq_ + 2);
    } else {
      t_commit = __rdtsc();
      h->t_commit = t_commit;
      if (nt_) _mm_sfence();
      store_rel(&h->seq, seq_);
    }
    advance();
    return PubResult::Ok;
  }

  // Batch commit: publish what is filled.
  void flush() {
    if (!batch_ || !pending_) return;
    if (nt_) _mm_sfence();
    store_rel(&s_->wl->write_seq, seq_);
    pending_ = 0;
  }

  // Once per interval: advisory write_seq (slot commit) + heartbeat.
  void tick(uint64_t now) {
    if (!batch_) store_rel(&s_->wl->write_seq, seq_);
    store_rlx(&s_->rl->writer_heartbeat, now);
  }

 private:
  Segment* s_ = nullptr;
  size_t slot_size_ = 0;
  uint64_t slot_count_ = 0, window_ = 0;
  uint32_t batch_ = 0, pending_ = 0, cursors_used_ = 0;
  bool separate_ = false, nt_ = false;
  uint64_t seq_ = 0, idx_ = 0, cached_min_ = 0, bp_since_ = 0;

  void advance() {
    ++seq_;
    if (++idx_ == slot_count_) idx_ = 0;
  }

  uint64_t min_cursor() const {
    uint64_t m = seq_;
    for (uint32_t i = 0; i < cursors_used_; ++i) {
      const Cursor* c = s_->cursor(i);
      if (!load_acq(&c->active)) continue;
      const uint64_t n = load_acq(&c->next_seq);
      if (n < m) m = n;
    }
    return m;
  }

  // Dead readers MUST NOT block the writer forever (§6.5).
  void on_blocked() {
    if (!dead_ticks) return;
    const uint64_t now = __rdtsc();
    if (!bp_since_) {
      bp_since_ = now;
      return;
    }
    if (now - bp_since_ < dead_ticks) return;
    bp_since_ = now;
    for (uint32_t i = 0; i < cursors_used_; ++i) {
      Cursor* c = s_->cursor(i);
      if (!load_acq(&c->active) || load_acq(&c->next_seq) > cached_min_) continue;
      const pid_t pid = pid_t(load_rlx(&c->reader_pid));
      const bool gone = pid > 0 && kill(pid, 0) != 0 && errno == ESRCH;
      const bool stale = now - load_rlx(&c->heartbeat) > dead_ticks;
      if (gone || stale) {
        store_rel(&c->active, 0u);
        reader_died = true;
      }
    }
  }
};

// ------------------------------------------------------------------ reader

class ShmReader {
 public:
  uint32_t cursor_every = 1;

  // Joins at the current write position (§6.5). Empty string = ok.
  std::string join(Segment& s, uint32_t index) {
    s_ = &s;
    const ControlLine& L = *s.ctl;
    if (index >= L.max_readers) return "cursor index >= max_readers";
    slot_size_ = L.slot_size;
    slot_count_ = L.slot_count;
    msg_size_ = L.msg_size;
    batch_ = L.commit == uint8_t(Commit::Batch);
    separate_ = L.framing == uint8_t(Framing::Separate);
    c_ = s.cursor(index);
    next_ = load_acq(&s.wl->write_seq);
    avail_ = next_;
    idx_ = next_ % slot_count_;
    store_rel(&c_->next_seq, next_);
    store_rlx(&c_->reader_pid, uint32_t(getpid()));
    store_rlx(&c_->heartbeat, __rdtsc());
    store_rel(&c_->active, 1u);
    return {};
  }

  void leave() {
    if (!c_) return;
    store_rel(&c_->next_seq, next_);
    store_rel(&c_->active, 0u);
  }

  void heartbeat(uint64_t now) { store_rlx(&c_->heartbeat, now); }
  uint64_t writer_heartbeat() const { return load_rlx(&s_->rl->writer_heartbeat); }
  uint64_t next() const { return next_; }

  // handler(const uint8_t* msg, size_t len); len clamped to msg_size. Returns messages handed over.
  template <class H> int poll(H&& handler, int limit) {
    int n = 0;
    if (batch_) {
      if (avail_ == next_) avail_ = load_acq(&s_->wl->write_seq);
      while (next_ < avail_ && n < limit) {
        const uint8_t* slot = s_->slots + idx_ * slot_size_;
        const uint8_t* msg = separate_ ? slot + kSlotHeader : slot;
        const MsgHeader* h = reinterpret_cast<const MsgHeader*>(msg);
        // the caller checks h->seq == expected (a wrong seq = corrupt)
        handler(msg, clamp(separate_ ? reinterpret_cast<const SlotHeader*>(slot)->len : h->len));
        advance();
        ++n;
      }
      if (n) store_rel(&c_->next_seq, next_);
      return n;
    }
    while (n < limit) {
      const uint8_t* slot = s_->slots + idx_ * slot_size_;
      const uint8_t* msg;
      uint32_t len;
      if (separate_) {
        const SlotHeader* sh = reinterpret_cast<const SlotHeader*>(slot);
        if (load_acq(&sh->ver) != 2 * next_ + 2) break;
        msg = slot + kSlotHeader;
        len = sh->len;
      } else {
        const MsgHeader* h = reinterpret_cast<const MsgHeader*>(slot);
        if (load_acq(&h->seq) != next_) break;
        msg = slot;
        len = h->len;
      }
      handler(msg, clamp(len));
      advance();
      ++n;
      if (++since_ >= cursor_every) {
        store_rel(&c_->next_seq, next_);
        since_ = 0;
      }
    }
    if (n == 0 && since_) { // idle: never hold back the writer with an unstored cursor
      store_rel(&c_->next_seq, next_);
      since_ = 0;
    }
    return n;
  }

 private:
  Segment* s_ = nullptr;
  Cursor* c_ = nullptr;
  size_t slot_size_ = 0;
  uint64_t slot_count_ = 0, next_ = 0, avail_ = 0, idx_ = 0;
  uint32_t msg_size_ = 0, since_ = 0;
  bool batch_ = false, separate_ = false;

  size_t clamp(uint32_t len) const { return len > msg_size_ ? msg_size_ : len; }
  void advance() {
    ++next_;
    if (++idx_ == slot_count_) idx_ = 0;
  }
};

} // namespace ct::ring
