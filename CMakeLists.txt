cmake_minimum_required(VERSION 3.24)
project(ct VERSION 0.2.0 LANGUAGES CXX)

# ct: CPU tests. One binary, ct-core, runs one run of one test kind
# (write, latency, ...); the Python driver (ct/) expands YAML testsuites.

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
# Benchmarks are meaningless unoptimized
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# Use LLVM's libc++ instead of GNU's libstdc++
if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-stdlib=libc++)
  add_link_options(-stdlib=libc++)
endif()

option(CT_NATIVE "Compile with -march=native" ON)
set(CT_OPT_FLAGS -O3 -fno-omit-frame-pointer)
if(CT_NATIVE)
  list(APPEND CT_OPT_FLAGS -march=native)
endif()
list(JOIN CT_OPT_FLAGS " " CT_FLAGS_STR)

# Build facts, regenerated on every build (git commit + dirty may change).
add_custom_target(build_info ALL
  COMMAND ${CMAKE_COMMAND}
    -DOUT=${CMAKE_BINARY_DIR}/gen/build_info.hpp
    -DSRC=${CMAKE_SOURCE_DIR}
    "-DCOMPILER=${CMAKE_CXX_COMPILER_ID}"
    "-DCOMPILER_VERSION=${CMAKE_CXX_COMPILER_VERSION}"
    "-DFLAGS=${CMAKE_CXX_FLAGS} ${CT_FLAGS_STR} -std=c++20"
    "-DBUILD_TYPE=${CMAKE_BUILD_TYPE}"
    -P ${CMAKE_SOURCE_DIR}/cmake/build_info.cmake
  BYPRODUCTS ${CMAKE_BINARY_DIR}/gen/build_info.hpp)

set(CT_INCLUDES src/common src/write src/latency src/ring src/c2c ${CMAKE_BINARY_DIR}/gen)

find_package(Threads REQUIRED)

add_library(ct_latency STATIC src/latency/latency.cpp)
target_compile_options(ct_latency PRIVATE ${CT_OPT_FLAGS} -Wall -Wextra)
target_include_directories(ct_latency PUBLIC src/latency)

add_executable(ct-core src/main.cpp src/write/write.cpp src/latency/latency_test.cpp
  src/ring/ring_worker.cpp src/c2c/c2c.cpp)
target_compile_options(ct-core PRIVATE ${CT_OPT_FLAGS} -Wall -Wextra)
target_include_directories(ct-core PRIVATE ${CT_INCLUDES})
target_link_libraries(ct-core PRIVATE ct_latency Threads::Threads)
add_dependencies(ct-core build_info)

enable_testing()
add_executable(test_write tests/test_write.cpp)
target_compile_options(test_write PRIVATE ${CT_OPT_FLAGS} -Wall -Wextra)
target_include_directories(test_write PRIVATE ${CT_INCLUDES})
add_dependencies(test_write build_info)
add_test(NAME write COMMAND test_write)

add_executable(test_ring tests/test_ring.cpp)
target_compile_options(test_ring PRIVATE ${CT_OPT_FLAGS} -Wall -Wextra)
target_include_directories(test_ring PRIVATE ${CT_INCLUDES})
target_link_libraries(test_ring PRIVATE Threads::Threads)
add_dependencies(test_ring build_info)
add_test(NAME ring COMMAND test_ring)

add_executable(test_latency tests/test_latency.cpp)
target_link_libraries(test_latency PRIVATE ct_latency)
add_test(NAME latency COMMAND test_latency)

find_package(Python3 COMPONENTS Interpreter)
if(Python3_FOUND)
  add_test(NAME disasm COMMAND ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/check_disasm.py $<TARGET_FILE:ct-core>)
endif()

install(TARGETS ct-core DESTINATION bin)
