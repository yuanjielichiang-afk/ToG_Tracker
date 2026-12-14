cmake_minimum_required(VERSION 3.12)
project(tog_core C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
    set(TOG_IS_TOPLEVEL ON)
else()
    set(TOG_IS_TOPLEVEL OFF)
endif()

option(TOG_BUILD_TESTS          "Build bit-true verification executable" ${TOG_IS_TOPLEVEL})
option(TOG_BUILD_STANDALONE_DLL "Build zero-OpenCV standalone libnavi.dll (Plan B)" ${TOG_IS_TOPLEVEL})

set(TOG_CORE_SRCS
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_config.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_filters.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_subpel.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_postproc.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_landing.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_tracker.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_cpi.c
    ${CMAKE_CURRENT_SOURCE_DIR}/src/tog_bridge.c
)

set(TOG_CORE_HDRS
    ${CMAKE_CURRENT_SOURCE_DIR}/include/tog_config.h
    ${CMAKE_CURRENT_SOURCE_DIR}/include/tog_landing.h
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

if(TOG_BUILD_STANDALONE_DLL)
    set(TOG_STANDALONE_SRCS
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/src/tog_ae.c
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/src/tog_lift.c
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/src/tog_power.c
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/src/tog_opm_exports.c
    )
    set(TOG_STANDALONE_HDRS
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/include/tog_ae.h
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/include/tog_lift.h
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/include/tog_power.h
        ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/include/tog_opm_abi.h
    )
    add_library(libnavi_standalone SHARED ${TOG_STANDALONE_SRCS} ${TOG_STANDALONE_HDRS})
    target_include_directories(libnavi_standalone PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/standalone_dll/include)
    target_link_libraries(libnavi_standalone PRIVATE tog_core)
    target_compile_definitions(libnavi_standalone PRIVATE TOG_DLL_EXPORTS)
    set_target_properties(libnavi_standalone PROPERTIES
        OUTPUT_NAME "libnavi"
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/standalone_dll"
        ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/standalone_dll"
    )
    if(MSVC)
        target_compile_definitions(libnavi_standalone PRIVATE _CRT_SECURE_NO_WARNINGS)
        target_compile_options(libnavi_standalone PRIVATE /W4)
    else()
        target_compile_options(libnavi_standalone PRIVATE -Wall -Wextra)
    endif()
endif()
