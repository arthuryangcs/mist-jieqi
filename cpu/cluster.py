"""CPU cluster training for Mist. Run only on an isolated, trusted network."""
import argparse
from datetime import timedelta
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time

import numpy as np
import torch
import torch.distributed as dist

# AB imports its own module named train. Load the standalone adapter under an alias.
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("mist_cpu", HERE / "train.py")
cpu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cpu)
rank = int(os.environ.get("RANK", "0"))
world = int(os.environ.get("WORLD_SIZE", "1"))
CHUNK = 8 * 1024**2
NAMES = tuple(cpu.SPECS)


def log(*args):
    print(f"[{rank}/{world}]", *args, flush=True)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for buf in iter(lambda: f.read(CHUNK), b""):
            h.update(buf)
    return h.hexdigest()


def send_json(value, leader, group=None):
    # Do not unpickle network messages. Metadata is bounded UTF-8 JSON.
    raw = json.dumps(value, allow_nan=False).encode() if rank == leader else b""
    size = torch.tensor([len(raw)], dtype=torch.long)
    dist.broadcast(size, src=leader, group=group)
    n = int(size.item())
    assert 0 < n <= 8 * 1024**2
    buf = torch.frombuffer(bytearray(raw), dtype=torch.uint8) if raw else torch.empty(n, dtype=torch.uint8)
    dist.broadcast(buf, src=leader, group=group)
    return json.loads(buf.numpy().tobytes())


def agree(value, label, group=None):
    data = json.dumps(value, sort_keys=True, allow_nan=False).encode()
    t = torch.tensor(list(hashlib.sha256(data).digest()), dtype=torch.uint8)
    hashes = [torch.empty_like(t) for _ in range(dist.get_world_size(group))]
    dist.all_gather(hashes, t, group=group)
    if any(not torch.equal(h, t) for h in hashes):
        raise RuntimeError("Nodes disagree on " + label)


def replica(path, leader, size, digest, group=None):
    """Broadcast a verified file in chunks only if a replica is missing."""
    have = path.exists() and path.stat().st_size == size and sha(path) == digest
    if rank == leader and not have:
        raise ValueError(f"Source file missing or damaged: {path}")
    missing = torch.tensor([int(not have)], dtype=torch.long)
    dist.all_reduce(missing, group=group)
    if not missing.item():
        return
    tmp = path.with_suffix(path.suffix + ".incoming")
    buf = torch.empty(min(size, CHUNK), dtype=torch.uint8)
    fp = path.open("rb") if rank == leader else (tmp.open("wb") if not have else None)
    try:
        for offset in range(0, size, CHUNK):
            block = buf[:min(size-offset, CHUNK)]
            if rank == leader:
                assert fp.readinto(block.numpy()) == len(block)
            dist.broadcast(block, src=leader, group=group)
            if not have:
                assert fp.write(block.numpy()) == len(block)
    finally:
        if fp:
            fp.close()
    if not have:
        assert sha(tmp) == digest
        os.replace(tmp, path)


def pin(path, obj):
    if path.exists():
        if cpu.read(path) != obj:
            raise RuntimeError(f"Run identity changed: {path}. Restore it or choose a fresh --out.")
    else:
        cpu.save(path, obj)


def split(n, i, k):
    """Half-open partition, including uneven or shorter-than-world batches."""
    return n*i//k, n*(i+1)//k


def corpus(root, cfg, workers):
    start, end = split(cfg["target"], rank, world)
    quota = end - start
    mine, seen = [], 0
    while seen < quota:
        index = len(mine)*world + rank
        assert index < 1000000
        count = min(5000, max(80, math.ceil((quota-seen)/50)))
        info = cpu.generate(root, f"part-{index:06d}", count, cfg["nodes"], workers,
                            cfg["seed"] + index, quota-seen)
        mine.append(info)
        seen += info["kept"]
        cpu.save(root / "generation.json", dict(rows=seen, quota=quota, shards=len(mine)))
        log("generated", seen, "/", quota)
    hold = None
    if rank == 0:
        small = cfg["smoke"]
        hold = cpu.generate(root, "validation", 40 if small else 600, 256 if small else 8000,
                            workers, cfg["seed"] + 1000000, 512 if small else 16384)
    files = []
    for owner in range(world):
        rows = send_json(mine, owner)
        lo, hi = split(cfg["target"], owner, world)
        assert sum(x["kept"] for x in rows) == hi-lo
        for j, info in enumerate(rows):
            idx = j*world + owner
            assert info["file"] == f"part-{idx:06d}.bin"
            assert info["seed"] == cfg["seed"]+idx and info["nodes"] == cfg["nodes"]
            assert 0 < info["kept"] <= info["eligible"] <= info["raw"]
            replica(root/info["file"], owner, info["kept"]*112, info["sha256"])
            files.append(info)
    hold = send_json(hold, 0)
    assert hold["file"] == "validation.bin" and hold["seed"] == cfg["seed"]+1000000
    replica(root/hold["file"], 0, hold["kept"]*112, hold["sha256"])
    files.sort(key=lambda x: x["seed"])
    assert len({x["seed"] for x in files}) == len(files)
    assert sum(x["kept"] for x in files) == cfg["target"]
    manifest = root / "data.json"
    pin(manifest, dict(samples=cfg["target"], files=files, validation=hold))
    fingerprint = sha(manifest)
    agree(fingerprint, "dataset")
    val = np.fromfile(root/hold["file"], dtype="u1").reshape(-1, 112)
    cpu.check_features(val[:128].copy())
    log("verified", cfg["target"], "records", fingerprint)
    return files, val, fingerprint


def reduce_gradients(net, group):
    # Each rank already divided its local SSE by the GLOBAL sample count.
    # SUM, not an unweighted average of local means, handles partial batches.
    if dist.get_world_size(group) == 1:
        return
    for p in net.parameters():
        if p.grad is None:
            p.grad = torch.zeros_like(p)
        dist.all_reduce(p.grad, op=dist.ReduceOp.SUM, group=group)


def weights_hash(net):
    h = hashlib.sha256()
    for p in net.parameters():
        h.update(p.detach().contiguous().numpy())
    return h.hexdigest()


@torch.no_grad()
def export(root, name, net):
    dest = root / "models"
    tmp = dest / (name + ".partial")
    final = dest / (name + ".hnn")
    net.export(tmp)
    assert tmp.stat().st_size == (25804928 if name == NAMES[0] else 74519664)
    cmd = (f"uci\nsetoption name EvalFile value models/{tmp.name}\nisready\n"
           "position startpos\nhnneval\ngo depth 2\nquit\n")
    r = subprocess.run([cpu.RT/"ab-cpu"], cwd=root, text=True, check=True,
                       input=cmd, capture_output=True, timeout=180)
    (dest/(name+".log")).write_text(r.stdout+r.stderr)
    assert "EvalFile loaded models/"+tmp.name in r.stdout and "ERROR" not in r.stdout
    assert "hnn psqt " in r.stdout and re.search(r"bestmove [a-i][0-9][a-i][0-9]", r.stdout)
    os.replace(tmp, final)
    return dict(file=final.name, bytes=final.stat().st_size, sha256=sha(final),
                parameters=cpu.SPECS[name][-1])


def train_one(root, cfg, files, val, fingerprint, name, leader, group, stop):
    local = dist.get_rank(group)
    size = dist.get_world_size(group)
    batch = cfg["batch"]
    plan = list(cpu.schedule(cfg["target"], batch, cfg["smoke"]))
    steps = sum(g[2] for g in plan)
    assert steps == 4*math.ceil(cfg["target"]/batch)
    for ep in range(1, 5):
        cursor = 0
        for off, n in sorted(x for e, parts, _, _ in plan if e == ep for x in parts):
            assert off == cursor
            cursor += n
        assert cursor == cfg["target"]
    w, h, t, count = cpu.SPECS[name]
    torch.manual_seed(6731201 + NAMES.index(name))
    net = cpu.h.HNN(w, 3, False, h, 32).add_threats(t)
    assert sum(p.numel() for p in net.parameters()) == count
    opt = torch.optim.Adam(net.parameters(), lr=.0005, foreach=False)
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=.0005, total_steps=steps, pct_start=.05, anneal_strategy="cos",
        div_factor=10, final_div_factor=100)
    ck = root / (name+".pt")
    stateinfo = None
    if rank == leader and ck.exists():
        stateinfo = [ck.stat().st_size, sha(ck)]
    stateinfo = send_json(stateinfo, leader, group)
    history, seen, step = [], 0, 0
    if stateinfo:
        replica(ck, leader, *stateinfo, group=group)
        state = torch.load(ck, map_location="cpu", weights_only=True)
        assert state["config"] == cfg and state["data"] == fingerprint and state["name"] == name
        net.load_state_dict(state["net"])
        opt.load_state_dict(state["opt"])
        scheduler.load_state_dict(state["scheduler"])
        history, seen, step = state["history"], state["seen"], state["step"]
        assert step == scheduler.last_epoch == sum(g[2] for g in plan[:len(history)])
        assert seen == sum(n for g in plan[:len(history)] for _, n in g[1])
        del state
        log(name, "resuming", step, seen)
    agree([step, seen, weights_hash(net)], "initial or restored weights", group)
    for ix in range(len(history), len(plan)):
        epoch, parts, updates, last = plan[ix]
        start = time.monotonic()
        a = cpu.gather(root, files, parts)
        rng = np.random.default_rng(3298147 + 104729*(ix+1))
        order = rng.permutation(len(a))
        flip = rng.random(len(a)) < .5
        net.qat = epoch == 4
        before = step
        sums = torch.zeros(2, dtype=torch.float64)
        for j in range(0, len(a), batch):
            n = min(batch, len(a)-j)
            lo, hi = split(n, local, size)
            opt.zero_grad(set_to_none=True)
            if hi > lo:
                subset = slice(j+lo, j+hi)
                x = a[order[subset]]
                mask = flip[subset]
                x[mask, :90] = x[mask, :90].reshape(-1,10,9)[:,:,::-1].reshape(-1,90)
                inputs, y = cpu.encode(x)
                loss = (torch.sigmoid(net(*inputs)/430.) - y).square().sum()
                if not math.isfinite(loss.item()):
                    raise RuntimeError("Nonfinite loss")
                (loss/n).backward()
                sums[0] += loss.item()
                sums[1] += hi-lo
            reduce_gradients(net, group)
            opt.step()
            scheduler.step()
            net.clamp_()
            step += 1
            seen += n
            if local == 0 and step % 16 == 0:
                log(name, "epoch", epoch, "step", step, "/", steps, "seen", seen)
        dist.all_reduce(sums, group=group)
        assert int(sums[1]) == len(a) and step-before == updates
        mse = None
        if last:
            assert seen == epoch * cfg["target"]
            agree(weights_hash(net), "epoch weights", group)
            if local == 0:
                mse = cpu.evaluate(net, val)
            mse = send_json(mse, leader, group)
        if local == 0:
            row = dict(epoch=epoch, step=step, seen=seen, trainMSE=float(sums[0]/len(a)),
                       seconds=time.monotonic()-start, validationMSE=mse)
            history.append(row)
            log(name, row)
            if last or ix == 0 or (ix+1)%4 == 0 or step >= stop:
                tmp = ck.with_suffix(".pending")
                torch.save(dict(config=cfg, data=fingerprint, name=name, net=net.state_dict(),
                                opt=opt.state_dict(), scheduler=scheduler.state_dict(),
                                history=history, seen=seen, step=step), tmp)
                os.replace(tmp, ck)
            cpu.save(root/(name+".json"), history)
        if step >= stop and step < steps:
            dist.barrier(group=group)
            return None
    assert seen == cfg["target"]*4 and step == steps
    if local == 0:
        return dict(model=export(root, name, net), history=history, step=step, seen=seen)
    return None


def run(args, root):
    assert subprocess.check_output(["git","-C",str(cpu.RT/"ab"),"rev-parse","HEAD"],
                                   text=True).strip() == cpu.REVISION
    network = sha(cpu.WEIGHT)
    assert network == "7a650a6dbc0bc67a96af87b76d4c98046273d3bdd87401823fb5edadc0742ebc"
    small = args.smoke
    k = args.small_ranks or max(1, world//3)
    if args.strategy == "hybrid":
        assert 1 <= k < world
        teams = [list(range(k)), list(range(k, world))]
    else:
        assert args.small_ranks is None
        teams = [list(range(world)) for _ in NAMES]
    cfg = dict(world=world, teams=teams, strategy=args.strategy, smoke=small, epochs=4,
               batch=1024 if small else 16384, seed=args.seed+(2000000 if small else 0),
               target=2048 if small else args.samples, nodes=256 if small else args.nodes,
               torch=str(torch.__version__).split("+")[0], numpy=str(np.__version__),
               ab=cpu.REVISION, network=network, source={p:sha(HERE/p) for p in
                                                      ("cluster.py","train.py","features.cpp")})
    assert cfg["target"] >= world and cfg["nodes"] > 0
    agree([cfg,args.stop_after], "run settings, code or library versions")
    pin(root/"config.json", cfg)
    pin(root/"local.json", dict(rank=rank, binary=sha(cpu.RT/"ab-cpu"), features=sha(cpu.RT/"features.so")))
    teacher = root/cpu.WEIGHT.name
    if not teacher.exists():
        tmp = teacher.with_suffix(".part")
        tmp.write_bytes(cpu.WEIGHT.read_bytes())
        os.replace(tmp, teacher)
    assert sha(teacher) == network
    dest = root/"models"
    dest.mkdir(exist_ok=True)
    log("teams", teams, "path", root)
    files, val, fingerprint = corpus(root, cfg, args.workers)
    groups = [dist.new_group(ranks=members, backend="gloo", timeout=timedelta(hours=48))
              for members in teams]
    results = {}
    for name, members, group in zip(NAMES, teams, groups):
        if rank in members:
            results[name] = train_one(root, cfg, files, val, fingerprint, name, members[0],
                                      group, args.stop_after)
    dist.barrier()
    reports = {name:send_json(results.get(name), members[0]) for name,members in zip(NAMES, teams)}
    if any(v is None for v in reports.values()):
        log("Stopped after checkpoint. Restart without --stop-after.")
        return
    manifest = dict(config=cfg, dataSHA256=fingerprint, stepsPerModel=4*math.ceil(cfg["target"]/cfg["batch"]),
                    seenPerModel=4*cfg["target"], models={}, validationMSE={})
    for name, members in zip(NAMES, teams):
        rec = reports[name]
        assert rec["step"] == manifest["stepsPerModel"] and rec["seen"] == manifest["seenPerModel"]
        model = rec["model"]
        assert model["file"] == name+".hnn"
        replica(dest/model["file"], members[0], model["bytes"], model["sha256"])
        cpu.save(root/(name+".json"), rec["history"])
        manifest["models"][name] = model
        manifest["validationMSE"][name] = rec["history"][-1]["validationMSE"]
    agree(manifest, "final model manifest")
    cpu.save(dest/"manifest.json", manifest)
    dist.barrier()
    log("Finished", dest)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    cores = max(1, cores//int(os.getenv("LOCAL_WORLD_SIZE","1")))
    p.add_argument("--strategy", choices=["hybrid","data"], default="hybrid")
    p.add_argument("--small-ranks", type=int, help="number of hybrid workers assigned to 19M")
    p.add_argument("--workers", type=int, default=min(128,cores))
    p.add_argument("--threads", type=int, default=min(32,cores))
    p.add_argument("--seed", type=int, default=923100000)
    p.add_argument("--samples", type=int, default=100000000)
    p.add_argument("--nodes", type=int, default=4000)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--out", type=Path)
    p.add_argument("--stop-after", type=int, default=10**12)
    args = p.parse_args()
    assert world >= 2 and 0 <= rank < world and 0 < args.seed < 2000000000
    assert min(args.workers,args.threads,args.stop_after) > 0
    if args.small_ranks is not None:
        assert 1 <= args.small_ranks < world
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    name = ("smoke" if args.smoke else "full") + f"-{args.strategy}-{world}"
    root = ((args.out or HERE/"runs"/"cluster"/name)/f"rank-{rank}").resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = (root/".lock").open("a+")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Short rendezvous timeout. Heavy stages use a separate long-lived group.
    if "MIST_LOCAL_STORE" in os.environ:
        store = dist.FileStore(os.environ["MIST_LOCAL_STORE"], world)
    else:
        store = dist.TCPStore(os.environ["MASTER_ADDR"], int(os.environ["MASTER_PORT"]), world,
                              rank==0, timeout=timedelta(minutes=10), wait_for_workers=True)
    dist.init_process_group(backend="gloo", store=store, rank=rank, world_size=world,
                            timeout=timedelta(hours=48))
    try:
        run(args, root)
    finally:
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
