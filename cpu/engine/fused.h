#pragma once
#include "rerank.h"
#include "rootcnn.h"
namespace jq::trace {
struct MarginModel {
    float first[144][816], a[144];
    float second[80][144], b[80];
    float third[32][80], c[32];
    float output[4][32], d[4];
};
inline MarginModel margin;
inline void loadMargin(const char* file) {
    std::ifstream f(file, std::ios::binary);
    if (!f.read(reinterpret_cast<char*>(&margin), sizeof(margin)) || f.peek() != EOF)
        throw std::runtime_error("Missing or invalid fused.bin");
}
inline float measure(const float* features, int head, float gap) {
    float n1[144], n2[80], n3[32], y[4];
    for (int i = 0; i < 144; ++i)
        n1[i] = std::max(0.f, layer<816>(features, margin.first[i], margin.a[i]));
    for (int i = 0; i < 80; ++i)
        n2[i] = std::max(0.f, layer<144>(n1, margin.second[i], margin.b[i]));
    for (int i = 0; i < 32; ++i)
        n3[i] = std::max(0.f, layer<80>(n2, margin.third[i], margin.c[i]));
    for (int i = 0; i < 4; ++i)
        y[i] = layer<32>(n3, margin.output[i], margin.d[i]);
    if (head <= 4)
        return y[head - 1];
    // Output heads model gain, preference, large mistakes and agreement with the deep search.
    const float mixed = .55f * y[0] + .15f * y[1] + .2f * y[2] + .10f * y[3];
    if (head == 6)
        return mixed + .25f * gap;
    if (head == 7)
        return y[0] + .30f * y[1];
    return mixed;
}
inline Move compare_moves(const Candidates& candidates, Move fallback, int head, int threshold, int reference,
                          int minimumGap, int forceGap, const Position& pos) {
    if (candidates.count < 2 || candidates.move[0] != base_move(fallback))
        return fallback;
    static_assert(D == 96);
    alignas(64) float features[816] = {};
    const auto logits = scores(candidates);
    const float base = logits[0];
    const int other =
        int(std::max_element(logits.begin() + 1, logits.begin() + candidates.count) - logits.begin());
    const float best = logits[other];
    float third = -1.e5f;
    for (int k = 1; k < candidates.count; ++k) {
        if (k != other)
            third = std::max(third, logits[k]);
    }
    const float gap = best - base;
    if (gap < minimumGap * .01f)
        return fallback;
    if (forceGap && gap > forceGap * .01f)
        return candidates.move[other];
    for (int j = 0; j < D; ++j) {
        int total = 0;
        for (int k = 0; k < candidates.count; ++k)
            total += candidates.data[k].x[j];
        features[2 * D + j] = float(total) / (16 * candidates.count);
        features[j] = candidates.data[0].x[j] / 16.f;
        features[D + j] = candidates.data[other].x[j] / 16.f;
    }
    // 288 search features, 8 rank statistics, 8 policy statistics, 4 square embeddings.
    features[288] = base * .25f;
    features[289] = best * .25f;
    features[290] = gap;
    features[291] = std::clamp(best - third, 0.f, 6.f);
    features[292] = std::clamp(base - third, -6.f, 6.f);
    features[293] = other * .5f;
    features[294] = candidates.count * .25f;
    features[295] = float(candidates.count == 2);
    conv::State cnn;
    cnn.init(pos);
    Move moves[MAX_MOVES];
    const int count = pos.gen_legal(moves);
    float highest = -1.e5f, runnerUp = -1.e5f, incumbent = -1.e5f, challenger = -1.e5f;
    float values[MAX_MOVES];
    for (int k = 0; k < count; ++k) {
        float z = cnn.score(pos, moves[k]);
        if (moves[k] == candidates.move[0])
            incumbent = z;
        if (moves[k] == candidates.move[other])
            challenger = z;
        values[k] = z;
        if (z > highest) {
            runnerUp = highest;
            highest = z;
        } else
            runnerUp = std::max(runnerUp, z);
    }
    if (incumbent < -1.e4f || challenger < -1.e4f || count < 2)
        return fallback;
    float meanGap = 0, mass = 0;
    for (int k = 0; k < count; ++k) {
        meanGap += std::min(9.f, highest - values[k]);
        mass += std::exp(values[k] - highest);
    }
    features[296] = std::max(incumbent - highest, -9.f);
    features[297] = std::max(challenger - highest, -9.f);
    features[298] = std::clamp(challenger - incumbent, -9.f, 9.f);
    features[299] = incumbent == highest;
    features[300] = challenger == highest;
    features[301] = std::min(highest - runnerUp, 9.f);
    features[302] = meanGap / count;
    features[303] = std::log(mass);
    int j = 304;
    for (Move m : {Move(candidates.move[0]), Move(candidates.move[other])}) {
        for (int sq : {from_sq(m), to_sq(m)}) {
            for (float z : cnn.output[policy::square(pos.stm, sq)])
                features[j++] = .25f * z;
        }
    }
    const float value = measure(features, head, gap) + gap * reference * .01f;
    return value > threshold * .01f ? candidates.move[other] : fallback;
}
} // namespace jq::trace
