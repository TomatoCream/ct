cmake_minimum_required(VERSION 3.24)
project(wbench CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

option(WBENCH_NATIVE "Compile with -march=native" ON)
set(WBENCH_OPT_FLAGS -O3 -fno-omit-frame-pointer)
if(WBENCH_NATIVE)
  list(APPEND WBENCH_OPT_FLAGS -march=native)
endif()
list(JOIN WBENCH_OPT_FLAGS " " WBENCH_FLAGS_STR)

# Build facts, regenerated on every build (git commit + dirty may change).
add_custom_target(build_info ALL
  COMMAND ${CMAKE_COMMAND}
    -DOUT=${CMAKE_BINARY_DIR}/gen/build_info.hpp
    -DSRC=${CMAKE_SOURCE_DIR}
    "-DCOMPILER=${CMAKE_CXX_COMPILER_ID}"
    "-DCOMPILER_VERSION=${CMAKE_CXX_COMPILER_VERSION}"
    "-DFLAGS=${CMAKE_CXX_FLAGS} ${WBENCH_FLAGS_STR} -std=c++20"
    "-DBUILD_TYPE=${CMAKE_BUILD_TYPE}"
    -P ${CMAKE_SOURCE_DIR}/cmake/build_info.cmake
  BYPRODUCTS ${CMAKE_BINARY_DIR}/gen/build_info.hpp)

add_executable(wbench-core src/main.cpp)
target_compile_options(wbench-core PRIVATE ${WBENCH_OPT_FLAGS} -Wall -Wextra)
target_include_directories(wbench-core PRIVATE src ${CMAKE_BINARY_DIR}/gen)
add_dependencies(wbench-core build_info)

enable_testing()
add_executable(wbench-tests tests/test_core.cpp)
target_compile_options(wbench-tests PRIVATE ${WBENCH_OPT_FLAGS} -Wall -Wextra)
target_include_directories(wbench-tests PRIVATE src ${CMAKE_BINARY_DIR}/gen)
add_dependencies(wbench-tests build_info)
add_test(NAME core COMMAND wbench-tests)
find_package(Python3 COMPONENTS Interpreter REQUIRED)
add_test(NAME disasm COMMAND ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/check_disasm.py $<TARGET_FILE:wbench-core>)
