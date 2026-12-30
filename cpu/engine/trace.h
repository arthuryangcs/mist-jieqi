#pragma once
#include "policy.h"
#include "eval.h"
#include "search.h"
#include "nnue.h"
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <cmath>

#include <array>
#include <cstdlib>
namespace jq::trace {
// The exported MLP scores up to six root moves. Plus adds 16 public successor features.
#ifdef MIST_PLUS
constexpr bool isPlus = true;
#else
constexpr bool isPlus = false;
#endif
constexpr int K = 6;
constexpr int D = isPlus ? 96 : 80;

struct Row {
    int8_t x[D];
};
struct Candidates {
    Row data[K];
    Move move[K];
    uint8_t count;
};

// Each worker records its own root visits, including the interrupted final iteration.
struct Stats {
    int depth, completed, top, visits, lastScore, alphaRaises, cutoffs, wins, order;
    uint64_t effort;
    struct Event {
        int depth, score, alpha, beta, moveNumber, pv, unfinished, attempt;
        uint64_t work;
    };
    Event events[5];
};
struct Record {
    Stats stats[MAX_MOVES];
    Move moves[MAX_MOVES];
    int count = 0;
    int index[1 << 14];
    int lastWinner = 0;
    int changes = 0;
    void reset(const Move* list, int total) {
        std::fill_n(index, 1 << 14, -1);
        if (total < 0 || total > MAX_MOVES)
            std::abort();
        count = total;
        std::memset(stats, 0, sizeof(Stats) * count);
        for (int i = 0; i < total; ++i) {
            moves[i] = base_move(list[i]);
            index[moves[i]] = i;
        }
        lastWinner = changes = 0;
    }
    // Root LMR keeps moves that already raised alpha or have had enough work.
    bool focused(Move m, int threshold) const {
        const int i = index[base_move(m)];
        return threshold && i >= 0 && (stats[i].alphaRaises || stats[i].effort >= uint64_t(threshold) * 10);
    }
    void pv(Move m) {
        int i = index[base_move(m)];
        if (i < 0)
            return;
        if (lastWinner && lastWinner != int(m))
            ++changes;
        lastWinner = int(m);
        ++stats[i].wins;
        stats[i].top = stats[i].depth;
    }
    void observe(Move m, int depth, int value, int alpha, int beta, int order, uint64_t work, bool stopped) {
        int i = index[base_move(m)];
        if (i < 0)
            return;
        Stats& a = stats[i];
        a.effort += work;
        a.depth = depth;
        ++a.visits;
        if (!stopped) {
            a.lastScore = value;
            a.completed = depth;
            if (value > alpha) {
                ++a.alphaRaises;
                a.order = order;
            }
            if (value >= beta)
                ++a.cutoffs;
        }
        auto& e = a.events[depth % 5];
        if (e.depth != depth)
            e = Stats::Event{};
        if (!stopped || !e.depth) {
            e.alpha = alpha;
            e.beta = beta;
            e.moveNumber = order;
            e.score = stopped ? 0 : value;
            e.depth = depth;
        }
        e.work += work;
        e.pv += !stopped && value > alpha;
        e.unfinished = stopped;
        ++e.attempt;
    }
    Candidates finish(const Position& p, Move selected, int depth, int score, int base, int64_t nodes) const {
        Candidates candidates{};
        const int baseline = index[base_move(selected)];
        if (baseline < 0 || !count)
            return candidates;
        policy::State state;
        state.init(p);
        int policy[MAX_MOVES], order[MAX_MOVES];
        int best = -100000000;
        uint64_t highest = 0;
        for (int i = 0; i < count; ++i) {
            policy[i] = state.score(p, moves[i]);
            best = std::max(best, policy[i]);
            order[i] = i;
            highest = std::max(highest, stats[i].effort);
        }
        // Keep the current choice in slot zero and shortlist challengers using effort and prior scores.
        auto priority = [&](int i) {
            const Stats& a = stats[i];
            if (i == baseline)
                return 1.e9;
            const double wins = std::max(0, 4 + a.top - depth);
            const double quality = std::clamp((policy[i] - best) / 16384., -8., 0.);
            return (a.top ? wins * 2.5 : 0.) + 1.45 * std::log1p(double(a.effort)) + quality;
        };
        double ranks[MAX_MOVES];
        for (int j = 0; j < count; ++j)
            ranks[j] = priority(j);
        candidates.count = uint8_t(std::min(K, count));
        for (int k = 0; k < candidates.count; ++k) {
            int pos = k;
            for (int j = k + 1; j < count; ++j)
                if (ranks[order[j]] > ranks[order[pos]])
                    pos = j;
            std::swap(order[k], order[pos]);
            int i = order[k];
            const Stats& a = stats[i];
            Move m = moves[i];
            candidates.move[k] = m;
            auto* x = candidates.data[k].x;
            // Preserve the training feature order and quantization (16 integer units per feature unit).
            int z = 0;
            auto push = [&](double f) {
                if (z >= D)
                    std::abort();
                x[z++] = int8_t(std::clamp(int(std::round(f * 16.)), -127, 127));
            };
            const int from = from_sq(m), to = to_sq(m);
            int source = int(type_of(p.board[from])), target = int(type_of(p.board[to]));
            push(i == baseline);
            push(m == unsigned(lastWinner));
            push(depth / 4.);
            push(std::clamp(score, -4000, 4000) / 400.);
            push((base - score) / 240.);
            push(count / 20.);
            push((p.darkCount[0] + p.darkCount[1]) / 10.);
            push((p.pcount[0] + p.pcount[1]) / 10.);
            push(p.noCapture / 40.);
            push(changes);
            push(a.effort / double(std::max<int64_t>(nodes, 1)) * 4.);
            push(std::log1p(double(a.effort)) / 2.);
            push(a.effort == highest);
            push(a.visits - depth);
            push(a.wins);
            push(a.alphaRaises);
            push(a.cutoffs);
            push(a.depth - depth);
            push(a.completed - depth);
            push(a.top ? a.top - depth : -7.);
            push((a.lastScore - score) / 80.);
            push(a.order * .25);
            push((policy[i] - best) / 16384.);
            push(policy[i] / 32768.);
            push(policy[i] == best);
            push((policy[i] - policy[baseline]) / 16384.);
            int rank = 1;
            for (int j = 0; j < count; ++j)
                if (policy[j] > policy[i])
                    ++rank;
            push(std::log(double(rank) + 1.));
            push(source == DARK);
            push(target == DARK);
            push(target != NO_TYPE);
            push(source != DARK && p.gives_check(m));
            push(to_sq(selected) == to);
            push(from_sq(selected) == from);
            push(int(p.stm == RED ? rank_of(from) : 9 - rank_of(from)) * .25);
            push(int(p.stm == RED ? rank_of(to) : 9 - rank_of(to)) * .25);
            push(std::abs(file_of(to) - 4) * .5);
            for (int j = 1; j <= 7; ++j)
                push(source == j);
            const int code = state.influence.code(p, m);
            for (int j = 0; j < 7; ++j)
                push(bool(code & (1 << j)));
            // Read the three iterations centered on the last completed depth.
            for (int off = 1; off >= -1; --off) {
                int iteration = std::max(0, depth + off);
                const auto& e = a.events[iteration % 5];
                bool hit = e.depth == iteration && iteration > 0;
                push(hit);
                push(hit ? std::log1p(double(e.work)) / 2. : 0);
                push(hit ? (e.score - score) / 80. : 0);
                push(hit ? (e.score - e.alpha) / 80. : 0);
                push(hit ? (e.alpha - score) / 80. : 0);
                push(hit && e.score >= e.beta);
                push(hit ? e.moveNumber * .2 : 0);
                push(hit ? e.pv : 0);
                push(hit && e.unfinished);
                push(hit ? e.attempt : 0);
            }
#ifdef MIST_PLUS
            // Marginalize over the mover's visible pool. No concealed identity is read.
            push(search::see_value(p, m) / 180.);
            push((p.board[to] ? target == DARK ? p.urnMean[~p.stm] : PieceValue[target] : 0) / 180.);
            push(p.urnMean[p.stm] / 140.);
            push((p.urnTotal[p.stm] - p.darkCount[p.stm]) * .5);
            Position after = p;
            nnue::Accumulator child;
            auto staticAfter = [&](Move action) {
                StateInfo st;
                after.do_move(action, st);
                nnue::refresh(after, child);
                double value = -nnue::evaluate(child, after.stm);
                after.undo_move(action, st);
                return value;
            };
            double mean = 0., mean2 = 0., checks = 0., lo = 1.e6, hi = -1.e6;
            if (source != DARK) {
                mean = lo = hi = staticAfter(m);
                mean2 = mean * mean;
                checks = p.gives_check(m);
                for (int j = 0; j < 6; ++j)
                    push(0);
            } else {
                for (int j = 0; j < 6; ++j) {
                    if (!p.urn[p.stm][j]) {
                        push(0);
                        continue;
                    }
                    auto role = slot_type(j);
                    double prob = double(p.urn[p.stm][j]) / p.urnTotal[p.stm];
                    double value = staticAfter(make_move(from, to, role));
                    mean += prob * value;
                    mean2 += prob * value * value;
                    lo = std::min(lo, value);
                    hi = std::max(hi, value);
                    checks += prob * p.reveal_gives_check(from, to, role);
                    push((value - score) / 160.);
                }
            }
            push((mean - score) / 120.);
            push((mean - base) / 120.);
            push(std::sqrt(std::max(0., mean2 - mean * mean)) / 120.);
            push((lo - score) / 160.);
            push((hi - score) / 160.);
            push(checks * 3.);
#endif
            if (z != D)
                std::abort();
        }
        return candidates;
    }
};
} // namespace jq::trace
