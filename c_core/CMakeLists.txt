cmake_minimum_required(VERSION 3.12)
project(tog_core C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

option(TOG_BUILD_TESTS "Build bit-true verification executable" ON)

set(TOG_CORE_SRCS
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_config.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_filters.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_subpel.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_postproc.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_tracker.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_cpi.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_bridge.c
)

set(TOG_CORE_HDRS
    ${CMAKE_CURRENT_SOURCE_DIR}/include/tog_config.h
    ${CMAKE_CURRENT_SOURCE_DIR}/include/tog_tracker.h
    ${CMAKE_CURRENT_SOURCE_DIR}/include/tog_cpi.h
    ${CMAKE_CURRENT_SOURCE_DIR}/include/tog_bridge.h
)

add_library(tog_core STATIC ${TOG_CORE_SRCS} ${TOG_CORE_HDRS})
target_include_directories(tog_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)

if(MSVC)
    target_compile_definitions(tog_core PRIVATE _CRT_SECURE_NO_WARNINGS)
    target_compile_options(tog_core PRIVATE /W4)
else()
    target_compile_options(tog_core PRIVATE -Wall -Wextra)
endif()

if(TOG_BUILD_TESTS)
    add_executable(test_bittrue ${CMAKE_CURRENT_SOURCE_DIR}/test/test_bittrue.c)
    target_link_libraries(test_bittrue PRIVATE tog_core)
    if(MSVC)
        target_compile_definitions(test_bittrue PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_options(test_bittrue PRIVATE /W4)
    endif()
endif()
