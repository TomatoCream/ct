# Writes build_info.hpp; only touches the file when its content changes.
execute_process(COMMAND git -C ${SRC} rev-parse --short=12 HEAD
  OUTPUT_VARIABLE COMMIT OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET RESULT_VARIABLE rc)
if(NOT rc EQUAL 0 OR COMMIT STREQUAL "")
  set(COMMIT "unknown")
endif()
execute_process(COMMAND git -C ${SRC} status --porcelain --untracked-files=no
  OUTPUT_VARIABLE STATUS OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
if(STATUS STREQUAL "")
  set(DIRTY 0)
else()
  set(DIRTY 1)
endif()
string(STRIP "${FLAGS}" FLAGS)
set(CONTENT "#pragma once
#define WBENCH_COMPILER \"${COMPILER}\"
#define WBENCH_COMPILER_VERSION \"${COMPILER_VERSION}\"
#define WBENCH_FLAGS \"${FLAGS}\"
#define WBENCH_BUILD_TYPE \"${BUILD_TYPE}\"
#define WBENCH_GIT_COMMIT \"${COMMIT}\"
#define WBENCH_GIT_DIRTY ${DIRTY}
")
if(EXISTS ${OUT})
  file(READ ${OUT} OLD)
else()
  set(OLD "")
endif()
if(NOT OLD STREQUAL CONTENT)
  file(WRITE ${OUT} "${CONTENT}")
endif()
