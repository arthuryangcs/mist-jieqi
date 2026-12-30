#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.runtime"
s=$PWD/ab/abjchess/src
engine=ab-cpu
flags=(-std=c++20 -O3 -DNDEBUG -pthread -ffp-contract=off)
if [[ ${1:-} == --policy ]]; then
  s=$2/src
  engine=$2/mist-cpu
  flags+=("-DMIST_POLICY_WIDTH=$3")
  if [[ ${4:-} == plus ]]; then flags+=(-DMIST_PLUS); fi
fi
flags+=(-I"$s")
shared=(-shared -fPIC)
case "$(uname -m)" in
  arm64|aarch64) flags+=(-mcpu=native -include "$s/nobmi.h");;
  x86_64) flags+=(-march=native)
    if ! "${CXX:-c++}" -march=native -dM -E -x c++ /dev/null | grep '__BMI2__' >/dev/null; then
      flags+=(-include "$s/nobmi.h")
    fi;;
  *) echo 'Requires x86_64 or arm64' >&2; exit 2;;
esac
if [[ $(uname) == Darwin ]]; then shared=(-dynamiclib); fi
"${CXX:-c++}" "${flags[@]}" "$s"/{tables,position,eval,nnue_small,hnnue,threats,search,uci,selfplay,bitboard,position_ref,main}.cpp -o "$engine"
if [[ ${1:-} == --policy ]]; then exit 0; fi
"${CXX:-c++}" "${flags[@]}" "${shared[@]}" ../features.cpp "$s"/{threats,bitboard,tables}.cpp -o features.so
printf 'uci\nisready\nquit\n' | ./ab-cpu > build-check.log
grep 'AB JChess 2.1' build-check.log
grep 'CRC-32 ok' build-check.log
