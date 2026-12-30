#pragma once
#include "trace.h"
#include <stdexcept>
#include <cmath>
#include <fstream>
namespace jq::trace {
struct Net {
    float w1[96][D * 3], b1[96];
    float w2[48][96], b2[48];
    float out[48], bias;
};
inline Net net;
inline void loadNet(const char* path) {
    std::ifstream f(path, std::ios::binary);
    if (!f.read(reinterpret_cast<char*>(&net), sizeof(net)) || f.peek() != EOF)
        throw std::runtime_error("Missing or invalid mist-rank.bin");
}
template <int N> inline float layer(const float* __restrict__ a, const float* __restrict__ b, float bias) {
    float accum[8] = {};
    static_assert(N % 8 == 0);
    for (int i = 0; i < N; i += 8) {
        for (int j = 0; j < 8; ++j)
            accum[j] += a[i + j] * b[i + j];
    }
    for (float x : accum)
        bias += x;
    return bias;
}
inline float predict(const float* data) {
    alignas(64) float h[96], z[48];
    for (int j = 0; j < 96; ++j)
        h[j] = std::max(0.f, layer<D * 3>(data, net.w1[j], net.b1[j]));
    for (int j = 0; j < 48; ++j)
        z[j] = std::max(0.f, layer<96>(h, net.w2[j], net.b2[j]));
    return layer<48>(z, net.out, net.bias);
}
// Score every move against the same incumbent and the same mean shortlist features.
inline std::array<float, K> scores(const Candidates& candidates) {
    alignas(64) float features[3 * D]{};
    for (int j = 0; j < D; ++j) {
        features[D + j] = candidates.data[0].x[j] / 16.f;
        int total = 0;
        for (int k = 0; k < candidates.count; ++k)
            total += candidates.data[k].x[j];
        features[2 * D + j] = float(total) / (16 * candidates.count);
    }
    std::array<float, K> result{};
    for (int k = 0; k < candidates.count; ++k) {
        for (int j = 0; j < D; ++j)
            features[j] = candidates.data[k].x[j] / 16.f;
        result[k] = predict(features);
    }
    return result;
}
inline Move select(const Candidates& candidates, Move fallback, int threshold) {
    if (candidates.count < 2 || candidates.move[0] != base_move(fallback))
        return fallback;
    auto logits = scores(candidates);
    logits[0] += (threshold - 100) * .01f;
    auto best = std::max_element(logits.begin(), logits.begin() + candidates.count);
    return candidates.move[best - logits.begin()];
}
} // namespace jq::trace
