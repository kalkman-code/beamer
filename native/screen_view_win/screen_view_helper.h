#pragma once

#include <cstddef>
#include <cstdint>
#if defined(BSV_ACCEPTANCE_BUILD) || defined(BSV_ACCEPTANCE_CLIENT)
#include "attended_observation.h"
#endif

#if defined(_WIN32)
#if defined(BSV_ACCEPTANCE_CLIENT)
#define BSV_API __declspec(dllimport)
#else
#define BSV_API __declspec(dllexport)
#endif
#else
#define BSV_API
#endif

using BSVFrameCallback = void(__stdcall*)(void*, uint8_t const*, size_t, int32_t,
                                          uint64_t, uint64_t);
using BSVUnsafeCallback = void(__stdcall*)(void*, int32_t);

struct BSVAttendedDisplayGeometryV1 {
    uint32_t size;
    uint32_t version;
    int32_t left;
    int32_t top;
    int32_t right;
    int32_t bottom;
    uint32_t colour;
    uint32_t reserved;
};

extern "C" {
BSV_API void* BSVCreate(uint32_t api_version) noexcept;
BSV_API int32_t BSVIsQualified(void* source) noexcept;
BSV_API int32_t BSVObserveSafety(void* source, uint64_t generation) noexcept;
BSV_API void* BSVSelectPrimaryDisplay(void* source) noexcept;
BSV_API wchar_t const* BSVSelectionDisplayId(void* selection) noexcept;
BSV_API void BSVSelectionDestroy(void* selection) noexcept;
BSV_API uint64_t BSVBeginLocalDecision(void* source, uint64_t generation) noexcept;
BSV_API int32_t BSVBindLocalDecision(void* source, uint64_t token, uint64_t generation,
                                     void* prompt, void* affirmative) noexcept;
BSV_API int32_t BSVConsumeLocalDecision(void* source, uint64_t token,
                                        uint64_t generation) noexcept;
BSV_API void BSVCancelLocalDecision(void* source, uint64_t token,
                                    uint64_t generation) noexcept;
BSV_API int32_t BSVStart(void* source, void* selection, uint64_t generation,
                         uint32_t profile, BSVFrameCallback on_frame,
                         BSVUnsafeCallback on_unsafe, void* context) noexcept;
BSV_API void BSVStop(void* source) noexcept;
BSV_API int32_t BSVRequestKeyframe(void* source) noexcept;
BSV_API void BSVDestroy(void* source) noexcept;

#if defined(BSV_ACCEPTANCE_BUILD) || defined(BSV_ACCEPTANCE_CLIENT)
BSV_API void* BSVAttendedSelectPrimaryDisplay(void* source) noexcept;
BSV_API uint32_t BSVAttendedSelectionColour(void* selection) noexcept;
BSV_API int32_t BSVAttendedSelectionGeometry(void* selection,
                                             BSVAttendedDisplayGeometryV1* geometry) noexcept;
BSV_API uint64_t BSVAttendedArmPrompt(void* source, void* selection,
                                      uint64_t generation, uint32_t profile,
                                      wchar_t const* recipient, void* prompt,
                                      void* affirmative, void* indicator) noexcept;
BSV_API int32_t BSVAttendedConfirmAndStart(void* source, uint64_t token,
                                          uint64_t generation,
                                          BSVFrameCallback on_frame,
                                          BSVUnsafeCallback on_unsafe,
                                          void* context) noexcept;
BSV_API int32_t BSVAttendedSetFixturePlan(void* source,
    beamer::video_win::AttendedFixturePlanV1 const* plan, uint64_t* native_plan_id) noexcept;
BSV_API int32_t BSVAttendedTakeSourceObservation(void* source, uint64_t generation,
    uint64_t captured_100ns,
    beamer::video_win::AttendedSourceObservationV1* observation) noexcept;
BSV_API int32_t BSVAttendedConfirmDecodedObservation(void* source, uint64_t native_plan_id,
    uint64_t generation, uint64_t captured_100ns) noexcept;
BSV_API void BSVAttendedStop(void* source) noexcept;
#endif
}
