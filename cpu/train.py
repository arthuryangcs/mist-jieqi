"""Standalone CPU training. Uses AB-JChess 2.1's GPL trainer and self-play."""
import argparse
import ctypes as ct
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if not __debug__:
    raise SystemExit("Do not use python -O. Validation checks must stay enabled.")
BASE = Path(__file__).resolve().parent
RT = BASE / ".runtime"
SOURCE = RT / "ab/abjchess-nnue-pytorch"
WEIGHT = RT / "abjchess-20261215.nnue"
REVISION = "a231caae033a26ebc4a493f3a6e604bc105761f0"
if not (RT / "features.so").is_file():
    raise SystemExit("Run bash cpu/setup.sh first.")
sys.path.insert(0, str(SOURCE))
import numpy as np
import torch
import train_hnn as h

SPECS = {"mist-19m": (768, 16, 128, 18726000), "mist-65m": (1024, 32, 608, 65220176)}
LIB = ct.CDLL(str(RT / "features.so"))
LIB.extract.argtypes = [ct.c_int] + [ct.c_void_p] * 5
assert LIB.setup() == 91521


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def save(p, obj):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n")
    os.replace(tmp, p)


def read(p):
    return json.loads(p.read_text())


def generate(folder, name, games, nodes, threads, seed, limit):
    path = folder / (name + ".bin")
    meta = path.with_suffix(".json")
    if meta.exists():
        info = read(meta)
        assert info["seed"] == seed and info["nodes"] == nodes and info["games"] == games
        assert digest(path) == info["sha256"] and path.stat().st_size == 112 * info["kept"]
        assert info["kept"] == min(limit, info["eligible"])
        return info
    raw = folder / (name + ".raw")
    raw.unlink(missing_ok=True)
    # AB's command parser splits on spaces. Use a relative output filename.
    cmd = [RT / "ab-cpu", "selfplay", "games", str(games), "nodes", str(nodes),
           "threads", str(min(threads, games)), "seed", str(seed), "random", "8",
           "evalfile", WEIGHT.name, "out", raw.name]
    log = path.with_suffix(".log")
    with log.open("w") as out:
        subprocess.run(cmd, cwd=folder, stdout=out, stderr=subprocess.STDOUT, check=True)
    text = log.read_text()
    match = re.search(r"selfplay done (\d+) games, (\d+) records", text)
    assert "selfplay: loaded " + WEIGHT.name in text and "apply failed" not in text
    assert match and int(match[1]) == games and raw.stat().st_size == 112 * int(match[2])
    a = np.fromfile(raw, dtype="u1").reshape(-1, 112)
    good = a[h.T.keep_mask(a)]
    assert len(good) and np.isin(good[:, 105], [0, 1, 255]).all()
    assert all(((good[:, :90] == king).sum(1) == 1).all() for king in (1, 17))
    assert (np.abs(good[:, 103:105].copy().view("<i2").astype("i4")) < 20000).all()
    take = good[:limit]
    tmp = path.with_suffix(".partial")
    take.tofile(tmp)
    os.replace(tmp, path)
    info = dict(file=path.name, seed=seed, games=games, nodes=nodes,
                raw=len(a), eligible=len(good), kept=len(take), sha256=digest(path))
    save(meta, info)
    raw.unlink()
    return info


def corpus(folder, cfg, threads):
    total = cfg["target"]
    count = 0
    files = []
    while count < total:
        index = len(files)
        assert index < 1000000
        games = min(5000, max(80, math.ceil((total - count) / 50)))
        info = generate(folder, f"{index:06d}", games, cfg["nodes"], threads,
                        cfg["seed"] + index, total - count)
        count += info["kept"]
        files.append(info)
        print("selfplay", len(files), count, "/", total, flush=True)
    assert count == total
    hold = generate(folder, "validation", 40 if cfg["smoke"] else 600,
                    256 if cfg["smoke"] else 8000, threads, cfg["seed"] + 1000000,
                    512 if cfg["smoke"] else 16384)
    manifest = folder / "data.json"
    obj = dict(samples=count, files=files, validation=hold)
    if manifest.exists():
        assert read(manifest) == obj
    else:
        save(manifest, obj)
    return files, hold, digest(manifest)


def encode(a):
    a = np.ascontiguousarray(a, dtype="u1")
    n = len(a)
    f = np.empty((n, 2, 66), "i4")
    t = np.empty((n * 2, 192), "i4")
    b = np.empty(n, "i4")
    post = np.empty(n, "f4")
    assert 0 <= LIB.extract(n, *(x.ctypes.data for x in (a, f, t, b, post))) <= 192
    threats = []
    for side in (0, 1):
        idx = t[side::2]
        mask = idx >= 0
        lengths = mask.sum(1)
        threats.extend([torch.from_numpy(idx[mask].astype("i8")),
                        torch.from_numpy(lengths.cumsum() - lengths)])
    inputs = (torch.from_numpy(f.astype("i8")), torch.from_numpy(b.astype("i8")),
              torch.from_numpy(post), threats)
    score = torch.from_numpy(a[:, 103:105].copy().view("<i2").ravel().astype("f4"))
    result = torch.from_numpy(a[:, 105].view("i1").astype("f4"))
    return inputs, .7 * torch.sigmoid(score / 430.) + .15 * (result + 1.)


def check_features(a):
    args, y = encode(a)
    ft = h.HFeaturizer("cpu", 3)
    raw = torch.from_numpy(a)
    ref = ft(raw)
    for x, z in zip(args[:3], ref):
        torch.testing.assert_close(x, z, check_dtype=False)
    truth = h.JT.ThreatFeaturizer("cpu")(raw[:, :90], *ft.pm)
    for k in (0, 2):
        ids, start = args[3][k:k+2]
        refids, offsets = truth[k:k+2]
        assert torch.equal(start, offsets) and len(ids) == len(refids)
        for i, j in zip(start, [*start[1:], len(ids)]):
            assert torch.equal(ids[i:j].sort().values, refids[i:j].sort().values)
    _, _, _, s, r, _ = h.T.fields(raw)
    torch.testing.assert_close(y, .7 * torch.sigmoid(s.float()/430) + .15 * (r.float()+1))


def schedule(n, batch, small):
    # Shuffling bounded groups keeps the 11.2 GB dataset on disk.
    for epoch in range(1, 5):
        block = 1024 if small else (1048576 if epoch == 1 else 131072)
        blocks = [(i, min(block, n-i)) for i in range(0, n, block)]
        if epoch > 1:
            np.random.default_rng(3298146 + epoch).shuffle(blocks)
        group = 1 if small or epoch == 1 else 16
        for i in range(0, len(blocks), group):
            parts = blocks[i:i+group]
            size = sum(x[1] for x in parts)
            yield epoch, parts, math.ceil(size / batch), i+group >= len(blocks)


def gather(folder, files, parts):
    a = np.empty((sum(n for _, n in parts), 112), dtype="u1")
    off = 0
    for start, size in parts:
        i = 0
        for info in files:
            stop = i + info["kept"]
            lo, hi = max(i, start), min(stop, start + size)
            if lo < hi:
                with (folder / info["file"]).open("rb") as fp:
                    fp.seek(112 * (lo-i))
                    assert fp.readinto(a[off:off+hi-lo]) == (hi-lo)*112
                off += hi-lo
            i = stop
            if i >= start + size:
                break
    assert off == len(a)
    return a


@torch.no_grad()
def evaluate(m, val):
    m.eval()
    m.qat = True
    loss = 0.
    for j in range(0, len(val), 1024):
        inputs, y = encode(val[j:j+1024])
        loss += (torch.sigmoid(m(*inputs)/430.) - y).square().sum().item()
    m.train()
    assert math.isfinite(loss)
    return loss / len(val)


def train(folder, files, hold, fingerprint, cfg, stop):
    val = np.fromfile(folder / hold["file"], dtype="u1").reshape(-1, 112)
    check_features(val[:128].copy())
    batch = cfg["batch"]
    plan = list(schedule(cfg["target"], batch, cfg["smoke"]))
    steps = sum(row[2] for row in plan)
    assert steps == 4 * math.ceil(cfg["target"] / batch)
    for ep in range(1, 5):
        cursor = 0
        for start, length in sorted(part for e, parts, _, _ in plan if e == ep for part in parts):
            assert start == cursor and length > 0
            cursor += length
        assert cursor == cfg["target"]
    models, opts, rates = {}, {}, {}
    for i, (name, (width, hidden, threat, count)) in enumerate(SPECS.items()):
        torch.manual_seed(6731201+i)
        m = h.HNN(width, 3, False, hidden, 32).add_threats(threat)
        assert sum(p.numel() for p in m.parameters()) == count
        models[name] = m
        opt = opts[name] = torch.optim.Adam(m.parameters(), lr=.0005, foreach=False)
        rates[name] = torch.optim.lr_scheduler.OneCycleLR(
            opt, max_lr=.0005, total_steps=steps, pct_start=.05,
            anneal_strategy="cos", div_factor=10, final_div_factor=100)
    ck = folder / "paired.pt"
    step = seen = 0
    history = []
    if ck.exists():
        state = torch.load(ck, weights_only=True, map_location="cpu")
        assert state["data"] == fingerprint and state["config"] == cfg
        history, step, seen = state["history"], state["step"], state["seen"]
        for name in models:
            models[name].load_state_dict(state["models"][name])
            opts[name].load_state_dict(state["optimizers"][name])
            rates[name].load_state_dict(state["schedulers"][name])
            assert rates[name].last_epoch == step
        del state
        assert step == sum(g[2] for g in plan[:len(history)])
        assert seen == sum(n for _, parts, _, _ in plan[:len(history)] for _, n in parts)
        print("resuming", step, seen, flush=True)
    for ix in range(len(history), len(plan)):
        epoch, parts, updates, last = plan[ix]
        start = time.monotonic()
        a = gather(folder, files, parts)
        rng = np.random.default_rng(3298147 + 104729*(ix+1))
        order = rng.permutation(len(a))
        flip = rng.random(len(a)) < .5
        sums = dict.fromkeys(models, 0.)
        for m in models.values():
            m.qat = epoch == 4
        before = step
        for j in range(0, len(a), batch):
            x = a[order[j:j+batch]]
            mask = flip[j:j+batch]
            x[mask, :90] = x[mask, :90].reshape(-1, 10, 9)[:, :, ::-1].reshape(-1, 90)
            inputs, y = encode(x)
            for name, m in models.items():
                opt = opts[name]
                opt.zero_grad(set_to_none=True)
                loss = (torch.sigmoid(m(*inputs) / 430.) - y).square().mean()
                if not math.isfinite(loss.item()):
                    raise RuntimeError("Nonfinite loss")
                loss.backward()
                opt.step()
                rates[name].step()
                m.clamp_()
                sums[name] += loss.item() * len(x)
            step += 1
            seen += len(x)
            if step % 16 == 0:
                print(f"epoch {epoch}/4  updates {step}/{steps}  seen {seen} per model", flush=True)
        assert step - before == updates
        rec = dict(epoch=epoch, step=step, seen=seen, seconds=time.monotonic()-start,
                   trainMSE={k:v/len(a) for k,v in sums.items()})
        if last:
            assert seen == epoch * cfg["target"]
            rec["validationMSE"] = {k:evaluate(m, val) for k,m in models.items()}
        history.append(rec)
        print(json.dumps(rec), flush=True)
        save(folder / "history.json", history)
        if last or ix == 0 or (ix+1) % 4 == 0 or step >= stop:
            tmp = ck.with_suffix(".partial")
            torch.save(dict(config=cfg, data=fingerprint, step=step, seen=seen, history=history,
                            models={k:m.state_dict() for k,m in models.items()},
                            optimizers={k:o.state_dict() for k,o in opts.items()},
                            schedulers={k:s.state_dict() for k,s in rates.items()}), tmp)
            os.replace(tmp, ck)
        if step >= stop and step < steps:
            print("Stopped at requested checkpoint", step)
            return
    assert seen == 4 * cfg["target"] and step == steps
    dest = folder / "models"
    dest.mkdir(exist_ok=True)
    info = dict(config=cfg, dataSHA256=fingerprint, stepsPerModel=step,
                seenPerModel=seen, validationMSE=history[-1]["validationMSE"], models={})
    for name, m in models.items():
        f = dest / (name + ".hnn")
        tmp = f.with_suffix(".partial")
        m.export(tmp)
        assert tmp.stat().st_size == (25804928 if name == "mist-19m" else 74519664)
        # Load the actual file into the independent C++ engine and search.
        p = subprocess.run([RT / "ab-cpu"], cwd=folder, text=True, check=True, capture_output=True,
                           input=f"uci\nsetoption name EvalFile value models/{tmp.name}\nisready\nposition startpos\nhnneval\ngo depth 2\nquit\n")
        (dest / (name + ".log")).write_text(p.stdout + p.stderr)
        assert "EvalFile loaded models/" + tmp.name in p.stdout and "ERROR" not in p.stdout
        assert "hnn psqt " in p.stdout and re.search(r"bestmove [a-i][0-9][a-i][0-9]", p.stdout), p.stdout[-600:]
        os.replace(tmp, f)
        info["models"][name] = dict(file=f.name, sha256=digest(f), bytes=f.stat().st_size,
                                    parameters=SPECS[name][-1])
    save(dest / "manifest.json", info)
    print("Finished", dest, flush=True)


def main():
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--workers", type=int, default=min(128, cores))
    parser.add_argument("--threads", type=int, default=min(32, cores))
    parser.add_argument("--seed", type=int, default=853100000)
    parser.add_argument("--samples", type=int, default=100000000)
    parser.add_argument("--nodes", type=int, default=4000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--stop-after", type=int, default=10**12)
    args = parser.parse_args()
    assert 0 < args.seed < 2000000000 and min(args.workers, args.threads, args.nodes, args.samples) > 0
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    folder = args.out or BASE / "runs" / ("smoke" if args.smoke else "full")
    folder = folder.resolve()
    folder.mkdir(exist_ok=True, parents=True)
    lock = (folder / ".lock").open("a+")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert digest(WEIGHT) == "7a650a6dbc0bc67a96af87b76d4c98046273d3bdd87401823fb5edadc0742ebc"
    assert subprocess.check_output(["git","-C",str(RT/"ab"),"rev-parse","HEAD"], text=True).strip() == REVISION
    cfg = dict(smoke=args.smoke, seed=args.seed + (2000000 if args.smoke else 0), target=2048 if args.smoke else args.samples,
               nodes=256 if args.smoke else args.nodes, batch=1024 if args.smoke else 16384,
               epochs=4, qatEpoch=4, torch=str(torch.__version__), numpy=str(np.__version__),
               ab=REVISION, binary=digest(RT / "ab-cpu"), network=digest(WEIGHT),
               featureSource=digest(BASE/"features.cpp"), trainer=digest(Path(__file__)))
    teacher = folder / WEIGHT.name
    if not teacher.exists():
        tmp = teacher.with_suffix(".part")
        tmp.write_bytes(WEIGHT.read_bytes())
        os.replace(tmp, teacher)
    assert digest(teacher) == cfg["network"]
    config = folder / "config.json"
    if config.exists():
        if read(config) != cfg:
            raise SystemExit("Configuration or binary changed. Restore it or select another --out directory.")
    else:
        save(config, cfg)
    print(folder, "workers", args.workers, "training threads", args.threads, flush=True)
    files, hold, fingerprint = corpus(folder, cfg, args.workers)
    train(folder, files, hold, fingerprint, cfg, args.stop_after)


if __name__ == "__main__":
    main()
