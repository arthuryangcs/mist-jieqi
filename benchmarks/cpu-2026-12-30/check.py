"""Recompute CPU match tables from the paired games using the Python standard library."""
import csv
import itertools
import json
import lzma
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTCOMES = {"胜": 1, "和": 0, "负": -1}


def interval(values):
    mean = statistics.mean(values)
    margin = 1.96 * statistics.stdev(values) / math.sqrt(len(values))
    return mean, mean - margin, mean + margin


def percent(value):
    return f"{100 * value:.2f}%"


def check_table(path, rows):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        expected = list(csv.reader(stream))[1:]
    for line, (want, actual) in enumerate(itertools.zip_longest(expected, rows), 2):
        if actual is None or want != list(map(str, actual)):
            raise ValueError(f"{path.name} row {line}: expected {want}, calculated {actual}")


class Results:
    """The independent observation is one seed, played once per colour."""

    def __init__(self):
        self.wins = {}
        self.scores = {}
        self.counts = Counter()
        self.red = self.black = self.plies = 0
        self.moves = [0, 0]
        self.elapsed = [0., 0.]
        self.nodes = [0, 0]

    def record(self, seed, red, black):
        if seed in self.wins:
            raise ValueError(f"Repeated opening {seed}")
        self.counts.update((red, black))
        self.red += red == 1
        self.black += black == 1
        self.wins[seed] = ((red == 1) + (black == 1)) / 2
        self.scores[seed] = (red + black + 2) / 4

    def add_game(self, row, is_red, limit):
        # The clock archive includes the random prefix explicitly. The other
        # ledgers include enough information to recover it from the move counts.
        if len(row) == 11:
            _, _, prefix, _, outcome, plies, left, ms, right, ref_ms, _ = row
            prefix = int(prefix)
        else:
            _, _, _, _, _, outcome, plies, _, left, ms, right, ref_ms, *_ = row
            prefix = int(plies) - int(left) - int(right)
        if not 0 <= prefix <= 8 or not prefix <= int(plies) <= 600:
            raise ValueError("Invalid game length")
        self.plies += int(plies)
        for i, (n, time) in enumerate(((int(left), float(ms)), (int(right), float(ref_ms)))):
            red = is_red if i == 0 else not is_red
            if n != (int(plies) + red) // 2 - (prefix + red) // 2 or time < 0 or not math.isfinite(time):
                raise ValueError("Move count or elapsed time mismatch")
            self.moves[i] += n
            self.elapsed[i] += time
            if limit:
                visits, peak, hits = map(int, row[12+3*i:15+3*i])
                if not (0 <= hits <= n and hits*limit <= visits <= n*peak and peak <= limit):
                    raise ValueError(f"Node budget exceeded for {row[:5]}")
                self.nodes[i] += visits
        return OUTCOMES[outcome], prefix

    def totals(self):
        return [len(self.wins), 2*len(self.wins), *(self.counts[x] for x in (1, 0, -1))]

    def averages(self, totals):
        return [f"{value/n:.2f}" for value, n in zip(totals, self.moves)]


def difference(first, second):
    if first.keys() != second.keys():
        raise ValueError("Opening sets differ")
    return interval([100*(second[k]-first[k]) for k in first])


def read_pairs(reader, group, starts, openings, curve=None):
    name, command = group["name"], group["command"]
    limit = int(command.split()[-1]) if "limit" in group else None
    result = Results()
    price = None
    for seed in starts:
        outcomes = []
        for side in ("红", "黑"):
            row = next(reader)
            if name == "clock":
                expected = [str(command), str(seed), row[2], side]
            else:
                if price is None:
                    price = row[2]
                expected = [name, command, price, str(seed), side]
            if row[:len(expected)] != expected:
                raise ValueError(f"Expected {expected}, found {row[:len(expected)]}")
            value, prefix = result.add_game(row, side == "红", limit)
            if openings.setdefault(seed, prefix) != prefix:
                raise ValueError(f"Opening length differs for {seed}")
            outcomes.append(value)
        result.record(seed, *outcomes)
        if curve is not None:
            curve.record(seed, *outcomes)
    if curve is not None:
        for i in (0, 1):
            curve.moves[i] += result.moves[i]
            curve.elapsed[i] += result.elapsed[i]
            curve.nodes[i] += result.nodes[i]
    return result, price


def replay_matches(folder, reader, manifest):
    groups = {}
    curve = defaultdict(Results)
    summary = []
    openings = {}
    for g in manifest["groups"]:
        name, command = g["name"], g["command"]
        seeds = range(g["start"], g["start"] + g["pairs"])
        pool = None
        if "limit" in g and name.endswith(" Plus"):
            pool = curve[int(command.split()[-1])]
        r, price = read_pairs(reader, g, seeds, openings, pool)
        groups[name, command] = r
        summary.append([name, command, price, *r.totals(),
                        *map(percent, interval(r.wins.values())),
                        percent(statistics.mean(r.scores.values())), *r.averages(r.elapsed)])
    check_table(folder / "summary.csv", summary)

    comparisons = []
    if folder.name == "plus":
        for (name, command), first in groups.items():
            if not name.endswith(" Rapid"):
                continue
            phase = name.removesuffix(" Rapid")
            second = groups[phase + " Plus", command]
            rates = [percent(statistics.mean(g.wins.values())) for g in (first, second)]
            change = difference(first.wins, second.wins)
            comparisons.append([phase, command, 2*len(first.wins), *rates, *(f"{x:.2f}" for x in change)])
        points = []
        for budget, r in sorted(curve.items()):
            points.append([budget, *r.totals(), *(f"{100*x:.3f}%" for x in interval(r.wins.values())),
                           *r.averages(r.nodes), *r.averages(r.elapsed)])
        check_table(folder / "node-curve.csv", points)
    else:
        for (name, command), first in groups.items():
            if name != "R13 同开局对照":
                continue
            second = groups["发行版复测", command]
            key = command.replace("go nodes ", "n").replace("go movetime ", "ms")
            for field, label in (("scores", "得分率"), ("wins", "胜率")):
                a, b = getattr(first, field), getattr(second, field)
                values = [100*statistics.mean(a.values()), 100*statistics.mean(b.values()), *difference(a, b)]
                comparisons.append([key, label, 2*len(a), *(f"{x:.2f}" for x in values)])
        comparisons.sort()
    check_table(folder / "comparison.csv", comparisons)
    return sum(row[4] for row in summary)


def replay_clock(folder, reader, manifest):
    budgets = manifest["budgets_ms"]
    start = manifest["first_seed"]
    seeds = range(start, start + manifest["opening_pairs"])
    runs = {}
    openings = {}
    summary = []
    for ms in budgets:
        r, _ = read_pairs(reader, {"name": "clock", "command": ms}, seeds, openings)
        runs[ms] = r
        rates = [*interval(r.wins.values()), *interval(r.scores.values()),
                 r.red/len(seeds), r.black/len(seeds)]
        summary.append([ms, *r.totals(), *map(percent, rates),
                        *r.averages(r.elapsed), f"{r.plies/(2*len(seeds)):.2f}"])
    check_table(folder / "summary.csv", summary)
    changes = []
    for a, b in itertools.combinations(budgets, 2):
        values = [*difference(runs[a].wins, runs[b].wins), *difference(runs[a].scores, runs[b].scores)]
        changes.append([a, b, len(seeds), *(f"{v:+.2f}" for v in values)])
    check_table(folder / "paired-changes.csv", changes)
    return sum(row[2] for row in summary)


if __name__ == "__main__":
    for name in ("clock", "plus", "rapid"):
        folder = ROOT / name
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        with lzma.open(folder / "games.csv.xz", "rt", encoding="utf-8-sig", newline="") as file:
            rows = csv.reader(file)
            next(rows)
            verify = replay_clock if name == "clock" else replay_matches
            total = verify(folder, rows, manifest)
            if next(rows, None) is not None:
                raise ValueError(f"Unexpected extra games in {name}")
        print(f"{name}: verified {total:,} games", flush=True)
