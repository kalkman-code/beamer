cmake_minimum_required(VERSION 3.20)
project(beamer_screen_view_mac LANGUAGES CXX OBJCXX)
if(NOT APPLE)
    message(FATAL_ERROR "The Mac screen-view source requires Apple frameworks")
endif()
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_OBJCXX_STANDARD 17)
set(CMAKE_OBJCXX_STANDARD_REQUIRED ON)
add_library(screen-view-mac SHARED screen_view_mac.mm ../video_codec/vt_codec.cpp)
target_compile_options(screen-view-mac PRIVATE -Wall -Wextra -Werror
    $<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-arc>)
target_link_libraries(screen-view-mac PRIVATE
    "-framework AppKit" "-framework CoreGraphics" "-framework CoreMedia"
    "-framework CoreVideo" "-framework Foundation" "-framework VideoToolbox"
    "-weak_framework ScreenCaptureKit")
set_target_properties(screen-view-mac PROPERTIES OUTPUT_NAME "screen-view-mac" MACOSX_RPATH ON)
include(CTest)
if(BUILD_TESTING)
    add_executable(screen_callback_fence_test tests/callback_fence_test.cpp)
    add_test(NAME screen_callback_fence COMMAND screen_callback_fence_test)
    add_executable(screen_frame_status_test tests/frame_status_test.mm)
    target_compile_options(screen_frame_status_test PRIVATE -fobjc-arc)
    target_link_libraries(screen_frame_status_test PRIVATE "-framework CoreMedia" "-framework CoreVideo"
        "-framework Foundation" "-weak_framework ScreenCaptureKit")
    add_test(NAME screen_frame_status COMMAND screen_frame_status_test)
    set_tests_properties(screen_frame_status PROPERTIES SKIP_RETURN_CODE 77)
endif()
