// Test kind "write": one writer stores messages into a shared-memory region.
#pragma once
#include "core.hpp"

namespace ct {
int run_write(const ArgMap& args);
J write_methods_json();
} // namespace ct
