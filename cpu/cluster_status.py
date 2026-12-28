"""Read the local progress and optionally verify completed cluster artifacts."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def read(p):
    return json.loads(p.read_text())


def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(8*1024**2), b""):
            h.update(b)
    return h.hexdigest()


def check(ok, label):
    if not ok:
        raise SystemExit("Verification failed: " + str(label))


def inspect(root, verify):
    cfg = read(root/"config.json")
    rank = read(root/"local.json")["rank"]
    target = cfg["target"]
    updates = 4 * math.ceil(target/cfg["batch"])
    print(f'{root}  rank {rank}/{cfg["world"]}  {cfg["strategy"]}')
    if (root/"generation.json").exists():
        s = read(root/"generation.json")
        print(f'Local self-play: {s["rows"]:,}/{s["quota"]:,} samples, {s["shards"]} shards')
    if (root/"data.json").exists():
        print(f'Corpus: {target:,} samples')
    for name, team in zip(("mist-19m", "mist-65m"), cfg["teams"]):
        p = root/(name+".json")
        if p.is_file():
            item = read(p)[-1]
            print(f'{name}  epoch {item["epoch"]}/4  step {item["step"]:,}/{updates:,}'
                  f'  samples {item["seen"]:,}/{4*target:,}  train MSE {item["trainMSE"]:.6f}')
        else:
            print(f'{name}  training log on rank {team[0]}')
    manifest = root/"models/manifest.json"
    if not manifest.exists():
        print("Waiting for final model verification.")
        if verify:
            raise SystemExit(1)
        return
    m = read(manifest)
    if verify:
        check(cfg == m["config"] and m["stepsPerModel"] == updates and
              m["seenPerModel"] == 4*target, "training configuration")
        check(sha(root/"data.json") == m["dataSHA256"], "data manifest")
        data = read(root/"data.json")
        parts = data["files"]
        check(sum(a["kept"] for a in parts) == target == data["samples"], "sample count")
        rows = parts + [data["validation"]]
        check(len({x["seed"] for x in rows}) == len(rows), "duplicate seed")
        for x in rows:
            p = root/x["file"]
            check(p.stat().st_size == x["kept"]*112 and sha(p)==x["sha256"], p)
        check(set(m["models"]) == {"mist-19m","mist-65m"}, "two exports")
        for name, info in m["models"].items():
            p = root/"models"/(name+".hnn")
            check(p.name == info["file"] and p.stat().st_size == info["bytes"]
                  and sha(p) == info["sha256"], p)
            hist = read(root/(name+".json"))
            ends = [(x["epoch"], x["seen"]) for x in hist if x["validationMSE"] is not None]
            check(ends == [(i,i*target) for i in range(1,5)]
                  and hist[-1]["step"] == updates
                  and hist[-1]["validationMSE"] == m["validationMSE"][name], name)
        print("Verified all data files, epoch totals and both model hashes.")
    print("Final manifest SHA256", sha(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="+")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    for folder in args.directory:
        inspect(folder, args.verify)
    if args.verify:
        check(len({sha(p/"models/manifest.json") for p in args.directory})==1,
              "different final manifests across replicas")
