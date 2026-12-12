cmake_minimum_required(VERSION 3.20)
project(beamer_phone_video_source LANGUAGES CXX OBJCXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_OSX_DEPLOYMENT_TARGET 13.0)
add_library(phone-video-source SHARED physical_source.mm ../video_codec/vt_codec.cpp ../video_codec/guard.cpp)
target_compile_options(phone-video-source PRIVATE -fobjc-arc)
target_link_libraries(phone-video-source PRIVATE "-framework ScreenCaptureKit" "-framework ApplicationServices"
  "-framework Foundation" "-framework VideoToolbox" "-framework CoreVideo" "-framework CoreMedia")
set_target_properties(phone-video-source PROPERTIES PREFIX "" SUFFIX ".dylib")
