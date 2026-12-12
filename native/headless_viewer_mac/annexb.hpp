#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace headless_viewer {

struct NALUnit {
    const uint8_t *bytes;
    size_t length;
};

inline std::vector<NALUnit> parseAnnexB(const uint8_t *bytes, size_t length) {
    struct Prefix {
        size_t delimiter;
        size_t payload;
    };
    std::vector<Prefix> prefixes;
    for (size_t i = 0; i + 3 <= length;) {
        size_t prefix = 0;
        if (i + 4 <= length && bytes[i] == 0 && bytes[i + 1] == 0
                 && bytes[i + 2] == 0 && bytes[i + 3] == 1) prefix = 4;
        else if (bytes[i] == 0 && bytes[i + 1] == 0 && bytes[i + 2] == 1) prefix = 3;
        if (prefix) {
            prefixes.push_back({i, i + prefix});
            i += prefix;
        } else {
            ++i;
        }
    }
    std::vector<NALUnit> result;
    for (size_t i = 0; i < prefixes.size(); ++i) {
        size_t begin = prefixes[i].payload;
        size_t end = i + 1 < prefixes.size() ? prefixes[i + 1].delimiter : length;
        while (end > begin && bytes[end - 1] == 0) --end;
        if (end > begin) result.push_back({bytes + begin, end - begin});
    }
    return result;
}

}
