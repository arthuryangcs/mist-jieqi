#pragma once
#include "position.h"
#include <cstdint>
#include "bitboard.h"

namespace jq::policy {

// At most 32 occupied squares and one feature per side and hidden piece type.
constexpr int Slots = 32 + 2 * NUM_SLOTS;
constexpr int Features = 1441 + 2 * NUM_SLOTS * 6;
constexpr int Actions = 8 * NUM_SQ * NUM_SQ;

// Orient both colours as Red so the two players share action weights.
inline int square(Color view, int sq) {
    return view == RED ? sq : make_sq(file_of(sq), 9 - rank_of(sq));
}
inline int index(const Position& pos, Move move) {
    const auto from = from_sq(move), to = to_sq(move);
    const int piece = int(type_of(pos.board[from])) - 1;
    return (piece * 90 + square(pos.stm, from)) * 90 + square(pos.stm, to);
}

// Every piece-square input gets two additional bits for attack and support.
constexpr int Extra = 16 * NUM_SQ * 4;
constexpr int TacticalFeatures = Features + Extra;
constexpr int Bins = 1024;
inline Bitboard control(PieceType role, int sq, Color c, Bitboard occ) {
    switch (role) {
    case ROOK:
        return BB::rook_attacks(sq, occ);
    case CANNON: {
        Bitboard attacks = 0;
        for (int i = 0; i < 4; ++i) {
            int a, b;
            BB::blockers(sq, i, occ, a, b);
            if (a >= 0)
                attacks |= b < 0 ? BB::Ray[a][i] : BB::Ray[a][i] & ~BB::Ray[b][i];
        }
        return attacks;
    }
    case KING:
        return BB::KingTo[sq];
    case ADVISOR:
        return BB::AdvTo[sq];
    case HORSE:
        return BB::horse_attacks(sq, occ);
    case ELEPHANT:
        return BB::elephant_attacks(sq, occ);
    case SOLDIER:
        return BB::SoldierTo[c][sq];
    default:
        return 0;
    }
}
struct Influence {
    Bitboard attack[2]{};
    Bitboard twice[2]{};
    Bitboard light[2]{};
    Bitboard major;
    Bitboard exposed;
    void init(const Position& pos) {
        for (int c = 0; c < 2; ++c) {
            for (int i = 0; i < pos.pcount[c]; ++i) {
                int s = pos.plist[c][i];
                PieceType t = pos.role(s);
                const auto a = control(t, s, Color(c), pos.occBB);
                twice[c] |= attack[c] & a;
                attack[c] |= a;
                if (t == SOLDIER || t == ADVISOR || t == ELEPHANT)
                    light[c] |= a;
            }
        }
        major = (pos.byRoleBB[ROOK] | pos.byRoleBB[CANNON] | pos.byRoleBB[HORSE]) & pos.byColorBB[~pos.stm] &
                ~pos.darkBB;
        exposed = pos.byColorBB[pos.stm] & attack[~pos.stm] & ~attack[pos.stm];
    }
    int inputs(const Position& pos, uint16_t* row) const {
        int n = 0;
        for (int r = 0; r < 2; ++r) {
            int c = r ^ int(pos.stm);
            for (int i = 0; i < pos.pcount[c]; ++i) {
                int s = pos.plist[c][i];
                int pc = int(type_of(pos.board[s])) - 1;
                int feat = (r * 8 + pc) * 90 + square(pos.stm, s);
                int state = test(attack[c ^ 1], s) + 2 * test(attack[c], s);
                row[n++] = uint16_t(Features + state * 1440 + feat);
            }
            for (int j = 0; j < NUM_SLOTS; ++j)
                row[n++] = uint16_t(1441 + 6 * (r * 6 + j) + pos.urn[c][j]);
        }
        return n;
    }
    // Pack mover, victim and the ten tactical flags in the same order as the exporter.
    int code(const Position& pos, Move m) const {
        int a = from_sq(m), b = to_sq(m);
        Color c = pos.stm;
        const auto t = type_of(pos.board[a]);
        const bool cannon = pos.role(a) == CANNON;
        const bool support = test(cannon && !pos.board[b] ? attack[c] : twice[c], b);
        int code = test(attack[~c], a) + 2 * test(attack[c], a) + 4 * test(light[~c], a) +
                   8 * test(attack[~c], b) + 16 * support + 32 * test(light[~c], b);
        if (t != DARK) {
            const auto after = (pos.occBB ^ sq_bb(a)) | sq_bb(b);
            const auto targets = control(t, b, c, after);
            code += 64 * test(targets, pos.kingSq[~c]) + 128 * bool(targets & major) +
                    256 * bool(targets & pos.darkBB & pos.byColorBB[~c]) + 512 * bool(targets & exposed);
        }
        const int victim = pos.board[b] ? int(type_of(pos.board[b])) - 1 : 0;
        return (victim * 8 + int(t) - 1) * Bins + code;
    }
};

} // namespace jq::policy
