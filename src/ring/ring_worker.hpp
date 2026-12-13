// ct-core test kind "ring": one writer or reader process, driven by the node agent.
#pragma once
#include "core.hpp"

namespace ct {
int run_ring(const ArgMap& args);
} // namespace ct
