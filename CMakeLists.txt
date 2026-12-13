cmake_minimum_required(VERSION 3.24)
project(ct VERSION 0.2.0 LANGUAGES C CXX)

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

# Aeron C client (plan 004 comparison medium). The flake provides it; without it the
# aeron_* media are skipped at plan time ("not built into this ct-core").
option(CT_AERON "Build the Aeron media when libaeron is found" ON)
find_path(AERON_INCLUDE_DIR aeronc.h PATH_SUFFIXES aeron)
find_library(AERON_LIBRARY NAMES aeron)
if(CT_AERON AND AERON_INCLUDE_DIR AND AERON_LIBRARY)
  get_filename_component(AERON_LIB_DIR ${AERON_LIBRARY} DIRECTORY)
  get_filename_component(AERON_PREFIX ${AERON_LIB_DIR} DIRECTORY)
  message(STATUS "Aeron: ${AERON_LIBRARY}")
  target_compile_definitions(ct-core PRIVATE CT_HAVE_AERON "CT_AERON_PATH=\"${AERON_PREFIX}\"")
  target_include_directories(ct-core PRIVATE ${AERON_INCLUDE_DIR})
  target_link_libraries(ct-core PRIVATE ${AERON_LIBRARY})
else()
  message(STATUS "Aeron: not found, aeron media disabled")
endif()

# uWebSockets + uSockets from source (flake inputs; CT_UWS_SRC / CT_USOCKETS_SRC point at them).
set(CT_UWS_SRC "$ENV{CT_UWS_SRC}" CACHE PATH "uWebSockets source")
set(CT_USOCKETS_SRC "$ENV{CT_USOCKETS_SRC}" CACHE PATH "uSockets source")
if(CT_UWS_SRC AND CT_USOCKETS_SRC AND EXISTS "${CT_UWS_SRC}/src/App.h")
  file(GLOB USOCKETS_C ${CT_USOCKETS_SRC}/src/*.c ${CT_USOCKETS_SRC}/src/eventing/epoll_kqueue.c)
  add_library(ct_usockets STATIC ${USOCKETS_C} src/ring/us_pump.c)
  target_compile_definitions(ct_usockets PUBLIC LIBUS_NO_SSL LIBUS_USE_EPOLL)
  target_compile_options(ct_usockets PRIVATE -O3 -w)
  target_include_directories(ct_usockets PUBLIC ${CT_USOCKETS_SRC}/src)
  message(STATUS "uWebSockets: ${CT_UWS_SRC}")
  target_compile_definitions(ct-core PRIVATE CT_HAVE_UWS UWS_NO_ZLIB "CT_UWS_PATH=\"${CT_UWS_SRC}\"")
  target_include_directories(ct-core SYSTEM PRIVATE ${CT_UWS_SRC}/src)
  target_link_libraries(ct-core PRIVATE ct_usockets)
else()
  message(STATUS "uWebSockets: CT_UWS_SRC / CT_USOCKETS_SRC not set, uws medium disabled")
endif()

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
