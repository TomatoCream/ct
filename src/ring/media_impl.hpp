// Medium dispatch. Aeron and uws are added in plan 004 step 9.
#pragma once
#include <iostream>

#include "core.hpp"
#include "media_aeron.hpp"
#include "media_uws.hpp"

namespace ct::ring {

inline bool media_param(MediaParams& mp, const std::string& k, const std::string& v) {
  if (k == "aeron_dir") mp.aeron_dir = v;
  else if (k == "term_length") mp.term_length = parse_size(v);
  else if (k == "mtu") mp.mtu = parse_size(v);
  else if (k == "udp_port_base") mp.udp_port_base = std::stoi(v);
  else if (k == "ws_batch") mp.ws_batch = std::stoi(v);
  else if (k == "ws_max_backpressure") mp.ws_max_backpressure = parse_size(v);
  else if (k == "ws_port_base") mp.ws_port_base = std::stoi(v);
  else return false;
  return true;
}

template <class W, class R>
bool run_medium(const std::string& medium, const std::string& role, const MediaParams& mp, J& ready, J& sum,
                std::string& why, W&& writer, R&& reader, int id, const std::vector<int>& streams, size_t msg_size,
                int cpu) {
#ifdef CT_HAVE_AERON
  if (medium == "aeron_ipc" || medium == "aeron_udp") {
    AeronClient client;
    if (auto e = client.open(mp); !e.empty()) {
      why = e;
      return false;
    }
    J a = J::obj();
    a.set("version", aeron_version_full()).set("dir", mp.aeron_dir).set("term_length", mp.term_length).set("mtu", mp.mtu);
    if (role == "writer") {
      const std::string ch = aeron_channel(medium, mp, id);
      AeronPub pub;
      if (auto e = pub.open(client, ch, 1000 + id, msg_size); !e.empty()) {
        why = e;
        return false;
      }
      a.set("channel", ch).set("stream_id", 1000 + id).set("max_payload", pub.max_payload);
      a.set("fragmented", msg_size > pub.max_payload);
      sum.set("aeron", a);
      ready.set("cpu", cpu);
      std::cout << "READY " << ready.dump() << std::endl;
      writer(pub);
      return true;
    }
    std::vector<AeronSub> subs(streams.size());
    J chans = J::arr();
    const size_t max_payload = mp.mtu - 32;
    for (size_t i = 0; i < streams.size(); ++i) {
      const std::string ch = aeron_channel(medium, mp, streams[i]);
      if (auto e = subs[i].open(client, ch, 1000 + streams[i], msg_size, max_payload); !e.empty()) {
        why = e;
        return false;
      }
      chans.push(ch);
    }
    // READY only when every subscribed stream has an image (plan 004 §4.4)
    const uint64_t t0 = mono_raw_ns();
    for (;;) {
      client.work();
      bool all = true;
      for (auto& s : subs) all = all && s.has_image();
      if (all) break;
      if (mono_raw_ns() - t0 > 20000000000ull) {
        why = "no image within 20 s on every subscribed stream";
        return false;
      }
    }
    a.set("channels", chans);
    sum.set("aeron", a);
    ready.set("cpu", cpu);
    std::cout << "READY " << ready.dump() << std::endl;
    reader(subs);
    return true;
  }
#endif
#ifdef CT_HAVE_UWS
  if (medium == "uws") {
    J u = J::obj();
    u.set("ws_batch", mp.ws_batch).set("ws_max_backpressure", mp.ws_max_backpressure);
    if (role == "writer") {
      UwsPub pub;
      const int port = mp.ws_port_base + id;
      if (auto e = pub.open(port, size_t(mp.ws_readers), msg_size, mp); !e.empty()) {
        why = e;
        return false;
      }
      u.set("port", port);
      sum.set("uws", u);
      ready.set("cpu", cpu);
      std::cout << "READY " << ready.dump() << std::endl;
      writer(pub);
      return true;
    }
    std::vector<UwsSub> subs(streams.size());
    J ports = J::arr();
    for (size_t i = 0; i < streams.size(); ++i) {
      const int port = mp.ws_port_base + streams[i];
      if (auto e = subs[i].open(port, msg_size); !e.empty()) {
        why = e;
        return false;
      }
      ports.push(port);
    }
    u.set("ports", ports);
    sum.set("uws", u);
    ready.set("cpu", cpu);
    std::cout << "READY " << ready.dump() << std::endl;
    reader(subs);
    for (auto& s : subs) s.leave();
    return true;
  }
#endif
  (void)role, (void)mp, (void)ready, (void)sum, (void)writer, (void)reader, (void)id, (void)streams, (void)msg_size,
      (void)cpu;
  why = "skip:medium " + medium + " is not built into this ct-core";
  return false;
}

} // namespace ct::ring
