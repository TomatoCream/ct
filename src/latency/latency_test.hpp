// Test kind "latency": ns per dependent load over a buffer of buffer_size bytes.
#pragma once
#include "core.hpp"

namespace ct {
int run_latency(const ArgMap& args);
} // namespace ct
