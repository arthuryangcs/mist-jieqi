#pragma once
#include "tactics.h"
#include <cstdio>
#include <cstdlib>
#include <algorithm>
#include <cstdint>
#if defined(__AVX512VNNI__)
#include <immintrin.h>
#elif defined(__ARM_FEATURE_DOTPROD)
#include <arm_neon.h>
#endif

namespace jq::policy {

constexpr int Width = MIST_POLICY_WIDTH;
static_assert(Width == 128 || Width == 256);

// Raw little-endian tables in the order emitted by the two policy exporters.
// The wide model also conditions its action score on the tactical category.
struct alignas(64) Network {
    int16_t ft[TacticalFeatures][Width];
    int16_t bias[Width];
    int8_t weights[Actions][Width];
    int32_t offsets[Actions];
    int32_t tactical[64 * Bins];
#if MIST_POLICY_WIDTH == 256
    int8_t context[64 * Bins][Width];
#endif
};
static_assert(sizeof(Network) == (Width == 128 ? 10677888 : 37611648));
inline Network network;

inline void load(const char* name) {
    FILE* f = std::fopen(name, "rb");
    if (!f || std::fread(&network, sizeof(network), 1, f) != 1 || std::fgetc(f) != EOF) {
        std::fprintf(stderr, "policy file mismatch: %s\n", name);
        std::exit(2);
    }
    std::fclose(f);
#if defined(__ARM_FEATURE_DOTPROD)
    // Signed dot product uses activations shifted by -128.
    for (int a = 0; a < Actions; ++a)
        for (auto w : network.weights[a])
            network.offsets[a] += 128 * int(w);
#if MIST_POLICY_WIDTH == 256
    for (int a = 0; a < 64 * Bins; ++a)
        for (auto w : network.context[a])
            network.tactical[a] += 128 * int(w);
#endif
#endif
}

struct alignas(64) State {
    uint8_t value[Width];
    Influence influence;
    void init(const Position& pos) {
        uint16_t pieces[Slots];
        influence.init(pos);
        int count = influence.inputs(pos, pieces);
#ifdef __AVX512VNNI__
        __m512i a[Width / 32];
        for (int j = 0; j < Width / 32; ++j)
            a[j] = _mm512_load_si512(network.bias + 32 * j);
        for (int i = 0; i < count; ++i) {
            const auto* row = network.ft[pieces[i]];
            for (int j = 0; j < Width / 32; ++j)
                a[j] = _mm512_add_epi16(a[j], _mm512_load_si512(row + 32 * j));
        }
        for (int j = 0; j < Width / 32; ++j) {
            const auto act = _mm512_cvtusepi16_epi8(_mm512_max_epi16(a[j], _mm512_setzero_si512()));
            _mm256_store_si256(reinterpret_cast<__m256i*>(value + 32 * j), act);
        }
#elif defined(__ARM_FEATURE_DOTPROD)
        int16x8_t a[Width / 8];
        for (int j = 0; j < Width / 8; ++j)
            a[j] = vld1q_s16(network.bias + 8 * j);
        for (int i = 0; i < count; ++i) {
            const auto* row = network.ft[pieces[i]];
            for (int j = 0; j < Width / 8; ++j)
                a[j] = vaddq_s16(a[j], vld1q_s16(row + 8 * j));
        }
        for (int j = 0; j < Width / 16; ++j) {
            const auto act = vcombine_u8(vqmovun_s16(a[j * 2]), vqmovun_s16(a[j * 2 + 1]));
            vst1q_u8(value + 16 * j, veorq_u8(act, vdupq_n_u8(128)));
        }
#else
        for (int j = 0; j < Width; ++j) {
            int total = network.bias[j];
            for (int i = 0; i < count; ++i)
                total += network.ft[pieces[i]][j];
            value[j] = static_cast<uint8_t>(std::clamp(total, 0, 255));
        }
#endif
    }

    int score(const Position& pos, Move move) const {
        const int action = index(pos, move);
        const int key = influence.code(pos, move);
        const int8_t* weights = network.weights[action];
        int total = network.tactical[key] + network.offsets[action];
#if MIST_POLICY_WIDTH == 256
        const int8_t* context = network.context[key];
#endif
#if defined(__AVX512VNNI__)
        auto sum = _mm512_setzero_si512();
        for (int i = 0; i < Width; i += 64) {
            const auto x = _mm512_load_si512(value + i);
            sum = _mm512_dpbusd_epi32(sum, x, _mm512_load_si512(weights + i));
#if MIST_POLICY_WIDTH == 256
            sum = _mm512_dpbusd_epi32(sum, x, _mm512_load_si512(context + i));
#endif
        }
        return total + _mm512_reduce_add_epi32(sum);
#elif defined(__ARM_FEATURE_DOTPROD)
        int32x4_t sum = vdupq_n_s32(0);
        for (int i = 0; i < Width; i += 16) {
            const auto x = vreinterpretq_s8_u8(vld1q_u8(value + i));
            sum = vdotq_s32(sum, x, vld1q_s8(weights + i));
#if MIST_POLICY_WIDTH == 256
            sum = vdotq_s32(sum, x, vld1q_s8(context + i));
#endif
        }
        return total + vaddvq_s32(sum);
#else
        for (int i = 0; i < Width; ++i) {
            total += value[i] * weights[i];
#if MIST_POLICY_WIDTH == 256
            total += value[i] * context[i];
#endif
        }
        return total;
#endif
    }
};

} // namespace jq::policy
