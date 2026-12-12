#include "../annexb.hpp"

#include <cstdio>
#include <vector>

int main() {
    for (const std::vector<uint8_t> empty : {std::vector<uint8_t>{}, {0}, {0, 0, 1},
            {7, 8, 9, 10}, {0, 0, 0, 1, 0, 0, 0, 1}}) {
        if (!headless_viewer::parseAnnexB(empty.data(), empty.size()).empty()) return 1;
    }
    const std::vector<uint8_t> finalDelimiter = {0, 0, 1, 0x65, 0, 0, 1};
    const auto finalNAL = headless_viewer::parseAnnexB(finalDelimiter.data(), finalDelimiter.size());
    if (finalNAL.size() != 1 || finalNAL[0].length != 1 || finalNAL[0].bytes[0] != 0x65) {
        std::fputs("empty final start code leaked into preceding NAL payload\n", stderr);
        return 1;
    }
    for (const std::vector<uint8_t> bytes : {std::vector<uint8_t>{0, 0, 1, 0x65},
            {0, 0, 1, 0x65, 0}, {0, 0, 1, 0x65, 0, 0},
            {0, 0, 1, 0x65, 0, 0, 0, 1}}) {
        const auto parsed = headless_viewer::parseAnnexB(bytes.data(), bytes.size());
        if (parsed.size() != 1 || parsed[0].length != 1 || parsed[0].bytes[0] != 0x65) return 1;
    }
    const std::vector<uint8_t> bytes = {
        0, 0, 0, 1, 0x40, 0x11,
        0, 0, 1, 0x42, 0x22,
        0, 0, 0, 1, 0x44, 0x33, 0, 0,
    };
    const auto nals = headless_viewer::parseAnnexB(bytes.data(), bytes.size());
    if (nals.size() != 3) {
        std::fprintf(stderr, "expected 3 NAL units, got %zu\n", nals.size());
        return 1;
    }
    const uint8_t expected[][2] = {{0x40, 0x11}, {0x42, 0x22}, {0x44, 0x33}};
    for (size_t i = 0; i < nals.size(); ++i) {
        if (nals[i].length != 2 || nals[i].bytes[0] != expected[i][0]
                || nals[i].bytes[1] != expected[i][1]) {
            std::fprintf(stderr, "NAL %zu includes a start-code or trailing byte\n", i);
            return 1;
        }
    }
    return 0;
}
