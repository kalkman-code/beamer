cmake_minimum_required(VERSION 3.20)
project(beamer_screen_view_native LANGUAGES CXX)
if(NOT WIN32)
    message(FATAL_ERROR "The screen-view helper ABI is Windows-only")
endif()
add_library(screen_view_native SHARED screen_view_helper.cpp local_input_gate.cpp
    capture_win.cpp mf_surface_encoder.cpp ../video_codec/mf_codec.cpp)
target_compile_features(screen_view_native PRIVATE cxx_std_20)
target_compile_options(screen_view_native PRIVATE /W4 /WX)
target_link_libraries(screen_view_native PRIVATE
    advapi32 d3d11 d3dcompiler dxgi gdi32 mf mfplat mfuuid ole32 user32
    windowsapp wmcodecdspuuid wtsapi32)
set_target_properties(screen_view_native PROPERTIES OUTPUT_NAME "screen_view_native")
