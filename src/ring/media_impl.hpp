// Medium dispatch. Aeron and uws are added in plan 004 step 9.
#pragma once
#include "core.hpp"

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
bool run_medium(const std::string& medium, const std::string&, const MediaParams&, J&, J&, std::string& why, W&&,
                R&&, int, const std::vector<int>&, size_t, int) {
  why = "skip:medium " + medium + " is not built into this ct-core";
  return false;
}

} // namespace ct::ring
