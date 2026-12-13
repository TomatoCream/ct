// ct-core: one run of one test kind per process.
//
//   ct-core --test <kind> --key value ...   one run; summary JSON on stdout
//   ct-core --version                         build facts
//   ct-core --tests                           registered test kinds
//   ct-core --methods                         write: method table
//
// Adding a test kind: implement `int run_<kind>(const ArgMap&)` under
// src/<kind>/, add it to kKinds below, and add ct/kinds/<kind>.py.
#include <iostream>
#include <string>

#include "core.hpp"
#include "c2c.hpp"
#include "latency_test.hpp"
#include "ring_worker.hpp"
#include "write.hpp"

namespace {

struct Kind {
  const char* name;
  int (*run)(const ct::ArgMap&);
  const char* about;
};

constexpr Kind kKinds[] = {
    {"write", ct::run_write, "store messages into a shared-memory region (bandwidth, faults, fences)"},
    {"latency", ct::run_latency, "pointer-chasing load latency over a buffer (L1 / L2 / L3 / DRAM)"},
    {"ring", ct::run_ring, "M writers x N readers over a shared-memory ring / Aeron / WebSocket (one worker)"},
    {"c2c", ct::run_c2c, "core-to-core hand-off floor: ping-pong of 1..N cache lines between two CPUs"},
};

} // namespace

int main(int argc, char** argv) {
  const std::string a1 = argc > 1 ? argv[1] : "";
  if (argc == 2 && a1 == "--version") {
    std::cout << ct::version_json().dump() << std::endl;
    return 0;
  }
  if (argc == 2 && a1 == "--methods") {
    std::cout << ct::write_methods_json().dump() << std::endl;
    return 0;
  }
  if (argc == 2 && a1 == "--tests") {
    ct::J a = ct::J::arr();
    for (const auto& k : kKinds) a.push(ct::J::obj().set("name", k.name).set("about", k.about));
    std::cout << a.dump() << std::endl;
    return 0;
  }
  try {
    ct::ArgMap args = ct::parse_argv(argc, argv);
    auto it = args.find("test");
    if (it == args.end()) ct::finish(1, "failed", "missing --test (one of: write, latency, ring, c2c)");
    const std::string test = it->second;
    args.erase(it);
    for (const auto& k : kKinds)
      if (test == k.name) return k.run(args);
    ct::finish(1, "failed", "unknown test: " + test);
  } catch (const std::exception& e) {
    ct::finish(1, "failed", e.what());
  }
}
