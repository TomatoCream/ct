cmake_minimum_required(VERSION 3.20)
project(
  Latency
  VERSION 0.1.0
  LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Benchmarks are meaningless unoptimized
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# Use LLVM's libc++ instead of GNU's libstdc++
add_compile_options(-stdlib=libc++)
add_link_options(-stdlib=libc++)

# Export compile commands for LSP support by default
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Shared between the benchmark and its tests
add_library(latency_lib STATIC src/latency.cpp)

add_executable(main src/main.cpp)
target_link_libraries(main PRIVATE latency_lib)

# Tests
enable_testing()
add_executable(test_main tests/test_main.cpp)
target_link_libraries(test_main PRIVATE latency_lib)
add_test(NAME test_main COMMAND test_main)

# Minimal install target
install(TARGETS main DESTINATION bin)
