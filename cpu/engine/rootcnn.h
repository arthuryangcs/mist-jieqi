#pragma once
#include "tactics.h"
#include <algorithm>
#include <cmath>
#include <fstream>
#include <stdexcept>
#include <cstdint>
#include <cstring>
#if defined(__AVX512VNNI__)
#include <immintrin.h>
#elif defined(__ARM_FEATURE_DOTPROD)
#include <arm_neon.h>
#endif

namespace jq::conv {
template <int In, int Out, int K> struct Layer {
    static_assert((K == 3 || K == 1) && In % 4 == 0 && Out % 64 == 0);
    // The export packs four adjacent channels per dot-product lane.
    alignas(64) int8_t weights[K * K * In / 4][Out][4];
    float scale[Out], bias[Out], skip;
#if defined(__ARM_FEATURE_DOTPROD)
    int32_t shift[Out];
#endif
    void load(std::ifstream& file) {
        file.read(reinterpret_cast<char*>(weights), sizeof(weights));
        file.read(reinterpret_cast<char*>(scale), sizeof(scale));
        file.read(reinterpret_cast<char*>(bias), sizeof(bias));
        file.read(reinterpret_cast<char*>(&skip), sizeof(skip));
#if defined(__ARM_FEATURE_DOTPROD)
        // Convert unsigned activations into signed bytes and restore their zero point in the sum.
        for (int o = 0; o < Out; ++o) {
            int sum = 0;
            for (int i = 0; i < width; ++i)
                for (int b = 0; b < 4; ++b)
                    sum += weights[i][o][b];
            shift[o] = 128 * sum;
        }
#endif
    }
    static constexpr int width = K * K * In / 4;
    template <class T> void apply(const uint8_t* x, T* out, const uint8_t* residual = nullptr) const {
        // Flatten each zero-padded receptive field once for the dot products.
        alignas(64) int32_t flat[90][width];
        if constexpr (K == 3) {
            for (int i = 0; i < 90; ++i) {
                auto* dst = reinterpret_cast<uint8_t*>(flat[i]);
                for (int dr = -1; dr <= 1; ++dr) {
                    const int row = i / 9 + dr, col = i % 9;
                    if (row < 0 || row >= 10)
                        std::memset(dst, 0, 3 * In);
                    else if (col == 0) {
                        std::memset(dst, 0, In);
                        std::memcpy(dst + In, x + (row * 9) * In, 2 * In);
                    } else if (col == 8) {
                        std::memcpy(dst, x + (row * 9 + 7) * In, 2 * In);
                        std::memset(dst + 2 * In, 0, In);
                    } else
                        std::memcpy(dst, x + (row * 9 + col - 1) * In, 3 * In);
                    dst += 3 * In;
                }
            }
        } else
            std::memcpy(flat, x, sizeof(flat));
#if defined(__AVX512VNNI__)
        for (int l = 0; l < Out; l += 64) {
            for (int off = 0; off < 90; off += 5) {
                __m512i acc[5][4] = {};
                for (int i = 0; i < width; ++i) {
                    __m512i kernel[4];
                    for (int o = 0; o < 4; ++o)
                        kernel[o] = _mm512_load_si512(weights[i][l + o * 16]);
                    for (int k = 0; k < 5; ++k) {
                        const auto vec = _mm512_set1_epi32(flat[off + k][i]);
                        for (int o = 0; o < 4; ++o)
                            acc[k][o] = _mm512_dpbusd_epi32(acc[k][o], vec, kernel[o]);
                    }
                }
                for (int k = 0; k < 5; ++k) {
                    for (int o = 0; o < 4; ++o) {
                        const int idx = l + 16 * o;
                        const int j = (off + k) * Out + idx;
                        auto y = _mm512_add_ps(
                            _mm512_mul_ps(_mm512_cvtepi32_ps(acc[k][o]), _mm512_loadu_ps(scale + idx)),
                            _mm512_loadu_ps(bias + idx));
                        if constexpr (K == 3) {
                            if (residual) {
                                const auto r = _mm512_cvtepu8_epi32(
                                    _mm_loadu_si128(reinterpret_cast<const __m128i*>(residual + j)));
                                y = _mm512_add_ps(y,
                                                  _mm512_mul_ps(_mm512_cvtepi32_ps(r), _mm512_set1_ps(skip)));
                            }
                            auto v = _mm512_cvtps_epi32(_mm512_max_ps(_mm512_setzero_ps(), y));
                            _mm_storeu_si128(reinterpret_cast<__m128i*>(out + j), _mm512_cvtusepi32_epi8(v));
                        } else
                            _mm512_storeu_ps(out + j, y);
                    }
                }
            }
        }
#elif defined(__ARM_FEATURE_DOTPROD)
        for (int o = 0; o < Out; o += 16) {
            for (int k = 0; k < 90; k += 5) {
                int32x4_t accum[5][4];
                for (int j = 0; j < 5; ++j)
                    for (int t = 0; t < 4; ++t)
                        accum[j][t] = vld1q_s32(shift + o + 4 * t);
                for (int i = 0; i < width; ++i) {
                    int8x16_t kernel[4];
                    for (int t = 0; t < 4; ++t)
                        kernel[t] = vld1q_s8(weights[i][o + 4 * t]);
                    for (int j = 0; j < 5; ++j) {
                        const uint32_t input = uint32_t(flat[k + j][i]) ^ 0x80808080u;
                        const auto word = vreinterpretq_s8_u32(vdupq_n_u32(input));
                        for (int t = 0; t < 4; ++t)
                            accum[j][t] = vdotq_s32(accum[j][t], word, kernel[t]);
                    }
                }
                for (int j = 0; j < 5; ++j) {
                    const int first = (k + j) * Out + o;
                    uint16x8_t group[2];
                    for (int t = 0; t < 4; ++t) {
                        int lane = o + 4 * t;
                        auto y = vaddq_f32(vmulq_f32(vcvtq_f32_s32(accum[j][t]), vld1q_f32(scale + lane)),
                                           vld1q_f32(bias + lane));
                        if constexpr (K == 3) {
                            if (residual) {
                                uint32_t word;
                                std::memcpy(&word, residual + first + 4 * t, sizeof(word));
                                auto bytes = vreinterpret_u8_u32(vdup_n_u32(word));
                                auto r = vmovl_u16(vget_low_u16(vmovl_u8(bytes)));
                                y = vaddq_f32(y, vmulq_n_f32(vcvtq_f32_u32(r), skip));
                            }
                            auto val = vqmovun_s32(vcvtnq_s32_f32(y));
                            if (t % 2 == 0)
                                group[t / 2] = vcombine_u16(val, val);
                            else
                                group[t / 2] = vcombine_u16(vget_low_u16(group[t / 2]), val);
                        } else
                            vst1q_f32(out + first + 4 * t, y);
                    }
                    if constexpr (K == 3)
                        vst1q_u8(out + first, vcombine_u8(vqmovn_u16(group[0]), vqmovn_u16(group[1])));
                }
            }
        }
#else
        for (int k = 0; k < 90; ++k) {
            int acc[Out] = {};
            for (int i = 0; i < width; ++i) {
                auto* f = reinterpret_cast<const uint8_t*>(&flat[k][i]);
                for (int o = 0; o < Out; ++o)
                    for (int j = 0; j < 4; ++j)
                        acc[o] += int(f[j]) * weights[i][o][j];
            }
            for (int o = 0; o < Out; ++o) {
                const int at = k * Out + o;
                float y = float(acc[o]) * scale[o] + bias[o];
                if constexpr (K == 3) {
                    if (residual)
                        y += residual[at] * skip;
                    out[at] = uint8_t(std::clamp(int(std::nearbyint(y)), 0, 255));
                } else
                    out[at] = y;
            }
        }
#endif
    }
};

struct Model {
    Layer<32, 64, 3> stem;
    Layer<64, 64, 3> body[10];
    Layer<64, 128, 1> head;
    float tactical[65536];
    void load(const char* path) {
        std::ifstream file(path, std::ios::binary);
        stem.load(file);
        for (auto& block : body)
            block.load(file);
        head.load(file);
        file.read(reinterpret_cast<char*>(tactical), sizeof(tactical));
        if (!file || file.peek() != EOF)
            throw std::runtime_error("Missing or invalid conv.bin");
    }
};
inline Model model;
inline int direction(int from, int to) {
    int dy = to / 9 - from / 9, dx = to % 9 - from % 9;
    if (dx == 0)
        return dy + 9 - (dy > 0);
    if (dy == 0)
        return dx + 8 - (dx > 0) + 18;
    return std::clamp((dy + 2 - (dy > 0)) * 4 + (dx + 2 - (dx > 0)) + 34, 0, 49);
}
struct State {
    alignas(64) float output[90][128];
    policy::Influence influence;
    void init(const Position& p) {
        // Input planes: 16 piece classes, 4 attack/support flags and 12 visible pool counts.
        uint16_t values[policy::Slots];
        influence.init(p);
        int count = influence.inputs(p, values);
        alignas(64) uint8_t features[90 * 32] = {};
        uint8_t pool[12] = {};
        for (int j = 0; j < count; ++j) {
            int value = values[j];
            if (value >= policy::Features) {
                int code = value - policy::Features;
                int slot = code / 90;
                auto row = features + 32 * (code % 90);
                row[slot % 16] = 255;
                int owner = (slot % 16) / 8;
                if (slot & 16)
                    row[16 + owner * 2] = 255;
                if (slot & 32)
                    row[17 + owner * 2] = 255;
            } else {
                int idx = (value - 1441) / 6;
                int n = (value - 1441) % 6;
                pool[idx] = uint8_t(std::nearbyint(255. * n / (idx % 6 == 5 ? 5 : 2)));
            }
        }
        for (int j = 0; j < 90; ++j)
            std::memcpy(features + 32 * j + 20, pool, sizeof(pool));
        alignas(64) uint8_t stem[90 * 64], tmp[90 * 64];
        model.stem.apply(features, stem);
        for (int j = 0; j < 10; j += 2) {
            model.body[j].apply(stem, tmp);
            model.body[j + 1].apply(tmp, stem, stem);
        }
        model.head.apply(stem, &output[0][0]);
    }
    float score(const Position& p, Move m) const {
        int from = policy::square(p.stm, from_sq(m)), to = policy::square(p.stm, to_sq(m));
        const float* src = output[from];
        const float* dst = output[to];
        int id = influence.code(p, m);
        // Read the query-key interaction, displacement, square biases and ten tactical flags.
        float dot = 0.f;
        for (int i = 0; i < 32; ++i)
            dot += src[i] * dst[32 + i];
        float base =
            dot * .176776695f + src[64 + direction(from, to)] + src[116] + dst[117] + model.tactical[id];
        for (int i = 0; i < 10; ++i)
            if (id & (1 << i))
                base += .5f * src[118 + i];
        return base;
    }
};
} // namespace jq::conv
