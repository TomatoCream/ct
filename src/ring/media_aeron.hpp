// Aeron IPC / UDP medium (plan 004 §11.1), C API, agent-invoker mode (no client thread).
//
// Writer i: one exclusive publication, stream id 1000 + i, on aeron:ipc or
// aeron:udp?endpoint=127.0.0.1:<udp_port_base + i>, term-length from the run.
// publish: try_claim when the message fits one frame, else offer from a staging buffer.
// Reader: one subscription per stream; the fragment assembler only when a message
// exceeds the max payload.
#pragma once
#ifdef CT_HAVE_AERON
#include <x86intrin.h>

extern "C" {
#include <aeronc.h>
}

#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "media.hpp"
#include "msg.hpp"
#include "shm_ring.hpp" // PubResult
#include "timing.hpp"

namespace ct::ring {

inline std::string aeron_err(const std::string& what) { return what + ": " + aeron_errmsg(); }

inline std::string aeron_channel(const std::string& medium, const MediaParams& mp, int writer) {
  std::string c = medium == "aeron_udp"
                      ? "aeron:udp?endpoint=127.0.0.1:" + std::to_string(mp.udp_port_base + writer) + "|"
                      : std::string("aeron:ipc?");
  c += "term-length=" + std::to_string(mp.term_length) + "|mtu=" + std::to_string(mp.mtu);
  return c;
}

// One client per worker process.
struct AeronClient {
  aeron_context_t* ctx = nullptr;
  aeron_t* client = nullptr;

  std::string open(const MediaParams& mp) {
    if (aeron_context_init(&ctx) < 0) return aeron_err("aeron_context_init");
    if (!mp.aeron_dir.empty() && aeron_context_set_dir(ctx, mp.aeron_dir.c_str()) < 0) return aeron_err("set_dir");
    if (aeron_context_set_use_conductor_agent_invoker(ctx, true) < 0) return aeron_err("agent invoker");
    if (aeron_init(&client, ctx) < 0) return aeron_err("aeron_init");
    if (aeron_start(client) < 0) return aeron_err("aeron_start");
    return {};
  }
  void work() { aeron_main_do_work(client); }
  ~AeronClient() {
    if (client) aeron_close(client);
    if (ctx) aeron_context_close(ctx);
  }
};

struct AeronPub {
  AeronClient* c = nullptr;
  aeron_exclusive_publication_t* pub = nullptr;
  size_t max_payload = 0;
  uint64_t seq = 0;
  std::vector<uint8_t> stage;
  std::string err;

  std::string open(AeronClient& client, const std::string& channel, int32_t stream, size_t msg_size) {
    c = &client;
    const uint64_t t0 = mono_raw_ns();
    aeron_async_add_exclusive_publication_t* async = nullptr;
    if (aeron_async_add_exclusive_publication(&async, c->client, channel.c_str(), stream) < 0)
      return aeron_err("add_exclusive_publication " + channel);
    for (int i = 0;; ++i) {
      c->work();
      const int r = aeron_async_add_exclusive_publication_poll(&pub, async);
      if (r == 1) break;
      if (r < 0) return aeron_err("add_exclusive_publication_poll " + channel);
      if (i % 1024 == 0 && mono_raw_ns() - t0 > 20000000000ull) return "publication not ready after 20 s: " + channel;
    }
    aeron_publication_constants_t k{};
    if (aeron_exclusive_publication_constants(pub, &k) < 0) return aeron_err("publication constants");
    max_payload = k.max_payload_length;
    if (msg_size > k.max_message_length) return "msg_size > Aeron max message length " + std::to_string(k.max_message_length);
    stage.assign(msg_size + 64, 0);
    return {};
  }

  template <class F> PubResult publish(F&& fill, uint64_t& t_commit) {
    const size_t len = stage.size() - 64;
    if (len <= max_payload) {
      aeron_buffer_claim_t claim;
      const int64_t r = aeron_exclusive_publication_try_claim(pub, len, &claim);
      if (r > 0) {
        fill(claim.data);
        MsgHeader* h = reinterpret_cast<MsgHeader*>(claim.data);
        h->seq = seq;
        t_commit = __rdtsc();
        h->t_commit = t_commit;
        aeron_buffer_claim_commit(&claim);
        ++seq;
        return PubResult::Ok;
      }
      return result(r);
    }
    // larger than one frame: offer from a staging buffer (fragmented by Aeron)
    uint8_t* m = stage.data();
    fill(m);
    MsgHeader* h = reinterpret_cast<MsgHeader*>(m);
    h->seq = seq;
    t_commit = __rdtsc();
    h->t_commit = t_commit;
    const int64_t r = aeron_exclusive_publication_offer(pub, m, len, nullptr, nullptr);
    if (r > 0) {
      ++seq;
      return PubResult::Ok;
    }
    return result(r);
  }

  PubResult result(int64_t r) {
    if (r == AERON_PUBLICATION_BACK_PRESSURED || r == AERON_PUBLICATION_ADMIN_ACTION) return PubResult::BackPressured;
    if (r == AERON_PUBLICATION_NOT_CONNECTED) return PubResult::NotConnected;
    err = "publication error " + std::to_string(r) + ": " + aeron_errmsg();
    return PubResult::Error;
  }
  void flush() {}
  void idle() { c->work(); }
  void tick(uint64_t) { c->work(); }
  // After END: nothing to wait for. A closed IPC publication drains (stays until every
  // subscriber has consumed it); UDP receivers hold the data in their own image.
  void drain(uint64_t) { c->work(); }
  std::string error() const { return err; }
};

struct AeronSub {
  AeronClient* c = nullptr;
  aeron_subscription_t* sub = nullptr;
  aeron_fragment_assembler_t* assembler = nullptr;
  // per poll call: the caller's handler, type-erased
  void* h = nullptr;
  void (*call)(void*, const uint8_t*, size_t) = nullptr;

  static void on_fragment(void* clientd, const uint8_t* buf, size_t len, aeron_header_t*) {
    AeronSub* s = static_cast<AeronSub*>(clientd);
    s->call(s->h, buf, len);
  }

  std::string open(AeronClient& client, const std::string& channel, int32_t stream, size_t msg_size, size_t max_payload) {
    c = &client;
    const uint64_t t0 = mono_raw_ns();
    aeron_async_add_subscription_t* async = nullptr;
    if (aeron_async_add_subscription(&async, c->client, channel.c_str(), stream, nullptr, nullptr, nullptr, nullptr) < 0)
      return aeron_err("add_subscription " + channel);
    for (int i = 0;; ++i) {
      c->work();
      const int r = aeron_async_add_subscription_poll(&sub, async);
      if (r == 1) break;
      if (r < 0) return aeron_err("add_subscription_poll " + channel);
      if (i % 1024 == 0 && mono_raw_ns() - t0 > 20000000000ull) return "subscription not ready after 20 s: " + channel;
    }
    if (msg_size > max_payload && aeron_fragment_assembler_create(&assembler, on_fragment, this) < 0)
      return aeron_err("fragment_assembler_create");
    return {};
  }

  bool has_image() const { return aeron_subscription_image_count(sub) > 0; }
  uint64_t next() const { return 0; }

  template <class H> int poll(H&& handler, int limit) {
    using HT = std::remove_reference_t<H>;
    h = const_cast<void*>(static_cast<const void*>(&handler));
    call = [](void* p, const uint8_t* b, size_t n) { (*static_cast<HT*>(p))(b, n); };
    if (assembler) return aeron_subscription_poll(sub, aeron_fragment_assembler_handler, assembler, size_t(limit));
    return aeron_subscription_poll(sub, on_fragment, this, size_t(limit));
  }
  void tick(uint64_t) { c->work(); }
  bool writer_alive(uint64_t, uint64_t) const { return has_image(); }
  bool failed() const { return false; }
  std::string error() const { return {}; }
  void leave() {}
  ~AeronSub() {
    if (assembler) aeron_fragment_assembler_delete(assembler);
  }
};

} // namespace ct::ring
#endif
