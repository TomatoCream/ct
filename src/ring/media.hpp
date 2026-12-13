// Comparison media for the ring kind (plan 004 §11): Aeron IPC / UDP, uws.
// Each medium provides a Pub (publish / flush / tick / drain / error) and a Sub
// (next / poll / tick / writer_alive / failed / error / leave) with the same
// shape as the shm adapters in ring_worker.cpp.
#pragma once
#include <string>
#include <vector>

#include "json.hpp"

namespace ct::ring {

struct MediaParams {
  // aeron
  std::string aeron_dir;
  std::string channel = "ipc";     // ipc | udp
  size_t term_length = size_t{32} << 20;
  size_t mtu = 1408;
  int udp_port_base = 40100;
  // uws
  int ws_batch = 1;
  size_t ws_max_backpressure = size_t{4} << 20;
  int ws_port_base = 41100;
  int ws_readers = 1; // connections a uws writer waits for (= its readers)
  std::string ws_host = "127.0.0.1";
};

bool media_param(MediaParams& mp, const std::string& k, const std::string& v);

// Sets up the medium, prints READY (with `ready`), then calls writer(pub) or reader(subs).
// Returns false with `why` ("skip:..." for skipped) when the medium can't run here.
template <class W, class R>
bool run_medium(const std::string& medium, const std::string& role, const MediaParams& mp, J& ready, J& sum,
                std::string& why, W&& writer, R&& reader, int id, const std::vector<int>& streams, size_t msg_size,
                int cpu);

} // namespace ct::ring

#include "media_impl.hpp"
