"""Recompute summary.csv from the paired games in matches.zip (standard library only)."""
import csv
import io
import math
from pathlib import Path
from statistics import mean, stdev
import zipfile

HERE = Path(__file__).resolve().parent
SCORES = {"胜": 1, "和": 0.5, "负": 0}
BUDGETS = {"20 毫秒": "20ms", "8000 节点": "8000nodes"}


def games(archive, group, budget):
    name = f"{group}-{BUDGETS[budget]}.csv"
    results = {}
    with archive.open(name) as stream:
        for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig")):
            key = (int(row["开局种子"]), row["新引擎执方"])
            if key in results:
                raise ValueError(f"{name}: duplicate game {key}")
            results[key] = row
    return results


def paired_scores(rows):
    seeds = {seed for seed, _ in rows}
    if len(rows) != len(seeds) * 2:
        raise ValueError("Incomplete opening pairs")
    return {seed: mean(SCORES[rows[seed, side]["新引擎结果"]] for side in ("红", "黑"))
            for seed in seeds}


def interval(samples):
    score = mean(samples)
    margin = 1.96 * stdev(samples) / math.sqrt(len(samples))
    return score, score - margin, score + margin


def report(rows, control=None):
    pairs = paired_scores(rows)
    results = [SCORES[row["新引擎结果"]] for row in rows.values()]
    fields = [len(pairs), len(rows), results.count(1), results.count(0.5), results.count(0)]
    rates = list(interval(pairs.values()))
    for color in ("红", "黑"):
        rates.append(mean(SCORES[row["新引擎结果"]] for (_, side), row in rows.items() if side == color))
    fields.extend(f"{x:.4%}" for x in rates)
    for side in ("新引擎", "原版"):
        ms = sum(float(row[side + "累计毫秒"]) for row in rows.values())
        moves = sum(int(row[side + "着数"]) for row in rows.values())
        fields.append(f"{ms / moves:.4f}")
    if control is None:
        fields.extend([""] * 3)
    else:
        if rows.keys() != control.keys():
            raise ValueError("Mismatched control openings")
        reference = paired_scores(control)
        diff = [pairs[k] - reference[k] for k in pairs]
        fields.extend(f"{100*x:.4f}" for x in interval(diff))
    return list(map(str, fields))


def main():
    with (HERE / "summary.csv").open(encoding="utf-8-sig") as stream:
        reader = csv.reader(stream)
        next(reader)
        expected = {(group, budget): fields for group, budget, *fields in reader}

    with zipfile.ZipFile(HERE / "matches.zip") as archive:
        for budget in BUDGETS:
            batches = {group: games(archive, group, budget)
                       for group in ("r13-trial", "r13-release", "r13-control", "pretrained-128", "pretrained-256")}
            release = batches["r13-release"] | batches["r13-control"]
            combined = release | batches["r13-trial"]
            if len(combined) != sum(len(batches[k]) for k in ("r13-release", "r13-control", "r13-trial")):
                raise ValueError("Overlapping cohorts")
            batches.update({"r13-binary-total": release, "r13-total": combined})
            for group, rows in batches.items():
                control = batches["r13-control"] if group.startswith("pretrained-") else None
                if report(rows, control) != expected.pop((group, budget)):
                    raise ValueError(f"Mismatch for {group}, {budget}")
    if expected:
        raise ValueError(f"Unexpected groups: {list(expected)}")
    print("Verified paired scores, confidence intervals, time per move and matched differences.")


if __name__ == "__main__":
    main()
