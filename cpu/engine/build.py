"""Build and verify a standalone CPU engine without a training environment."""
import argparse
import fcntl
import hashlib
import json
import lzma
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
CPU = HERE.parent
RUNTIME = CPU / ".runtime"
TEACHER = "abjchess-20261215.nnue"
# SHA-256 of each expanded model. All reranking profiles share the original 128-channel policy.
WEIGHTS = {
    "mist-policy-128": "fabab1f606336d78173be4a8833d8338202765c37771780987885ec18adeb782",
    "mist-policy-256": "43657d7169cee06997a69ab2f83e8f2771b2773b1c7cd461d617152f560bdae1",
    "mist-rank-rapid": "cf7c69c53282488a855dcb97731ba16f1f496eea3297606b6171fb0f1ccda97e",
    "mist-rank-fast": "756cfa6a97bdd0d0cff5e8079806a1ce771a84046b90bc7c87bdbe8278189a53",
    "mist-rank-plus": "cdf67c25f0a07c0860af46e2b3df53cf4536803f50e78fe9800334326e138b27",
    "mist-plus-conv": "da8483d1791eb20a53d3294ad33ad65e287c3d3fe7613dd785c3d7a766058edc",
    "mist-plus-fused": "e738c37bf5d387af77e4ea0772cc75a419ccda44f93013d29f7a684274e08f5e",
}
# Best move, depth, score and node count on the same 512 public positions.
CHECKS = {
    "128": "d3d46cd90846d35bbef92cdc5dc49ea13343d00c9e045a2045d9501b1283e2ce",
    "256": "601044a57b88c84aedd2fe29ec400cdf54ed1f6de7307f2c13b1c2290423f858",
    "rapid": "a5e67e2ec20674d36bccba635f900f0a3a8c3d7d9f4734a9ff5704f981367039",
    "rapid-strict": "41e740748c50da9ad84ce8fa37a07df38215dc3a258f04b8d49976257f8ac99d",
    "fast": "94ce6f284377af3e19d9ebba541e5d4e26fbe08323877830f273e2617784e84f",
    "plus": "4fd44e2bd0d43a30c29ee3a6cd57e717771ccb0c7c76d5f76aa353e3bc3324ed",
    "plus-strict": "bc5dc1d23459cd5554e8e67a6106f785f353b044421b0dbb8c41c5d83d02b89c",
}


def unpack(model, target):
    path = CPU.parent / "models" / "cpu" / f"{model}.bin.xz"
    with lzma.open(path, "rb") as src, target.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    if hashlib.sha256(target.read_bytes()).hexdigest() != WEIGHTS[model]:
        raise RuntimeError(f"Incorrect model checksum for {path}")


def verify(executable, expected, *, fast=False, strict=False):
    def send(command):
        engine.stdin.write(command + "\n")
        engine.stdin.flush()

    def wait_for(prefix):
        info = None
        visits = None
        for line in engine.stdout:
            if line.startswith(("info string ERROR", "info string bad ", "info string invalid")):
                raise RuntimeError(line.rstrip())
            if line.startswith("info depth "):
                info = line.split()
            if line.startswith("info string visitcount "):
                visits = int(line.split()[-1])
            if line.startswith(prefix):
                if strict and prefix == "bestmove " and (visits is None or not 0 < visits <= 8000):
                    raise RuntimeError(f"Invalid single-thread node count: {visits}")
                return line.split(), info
        raise RuntimeError(f"Engine stopped before {prefix}")

    positions = (HERE / "positions.fen").read_text().splitlines()
    results = []
    engine = subprocess.Popen([executable], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        send("uci")
        wait_for("uciok")
        send("setoption name Threads value 1")
        send("setoption name Hash value 16")
        if fast:
            send("setoption name DrawPrice value 145")
            send("setoption name Rerank value 115")
        send("isready")
        wait_for("readyok")
        for fen in positions:
            send("ucinewgame")
            send("isready")
            wait_for("readyok")
            send("position fen " + fen)
            send("go nodes 8000")
            move, info = wait_for("bestmove ")
            if not info:
                raise RuntimeError(f"Missing search result for {fen}")
            score = info.index("score")
            results.append([move[1], info[2], info[score + 1], info[score + 2],
                            info[info.index("nodes") + 1]])
        send("quit")
        if engine.wait(timeout=10):
            raise RuntimeError("Engine exited with an error")
    finally:
        if engine.poll() is None:
            engine.kill()
            engine.wait()

    digest = hashlib.sha256(json.dumps(results, separators=(",", ":")).encode()).hexdigest()
    if len(results) != 512 or digest != expected:
        raise RuntimeError(f"Search mismatch on {len(results)} positions, SHA-256 {digest}")
    print(f"Verified 512 positions at 8000 nodes, SHA-256 {digest}")


def build(profile, strict=False):
    variant = profile + ("-strict" if strict else "")
    expected = CHECKS[variant]
    width = "256" if profile == "256" else "128"
    destination = RUNTIME / f"mist-{variant}"
    models = {"mist-policy.bin": f"mist-policy-{width}"}
    patches = ["ab-jchess.patch"]
    headers = ["policy.h", "tactics.h"]
    if profile in ("rapid", "fast", "plus"):
        models["mist-rank.bin"] = f"mist-rank-{profile}"
        headers.extend(["trace.h", "rerank.h"])
        patches.append("rerank.patch")
    if profile == "plus":
        models.update({"conv.bin": "mist-plus-conv", "fused.bin": "mist-plus-fused"})
        headers.extend(["rootcnn.h", "fused.h"])
    if strict:
        patches.append("node-limit.patch")

    with tempfile.TemporaryDirectory(dir=RUNTIME) as temp:
        stage = Path(temp)
        for name, model in models.items():
            unpack(model, stage / name)
        subprocess.run(["bash", CPU / "setup.sh", "--sources-only"], check=True)
        shutil.copyfile(RUNTIME / TEACHER, stage / TEACHER)
        source = stage / "src"
        shutil.copytree(RUNTIME / "ab" / "abjchess" / "src", source)
        for patch in patches:
            subprocess.run(["git", "apply", HERE / patch], cwd=source, check=True)
        for header in headers:
            shutil.copyfile(HERE / header, source / header)
        subprocess.run(["bash", CPU / "build.sh", "--policy", stage, width, profile], check=True)
        verify(stage / "mist-cpu", expected, fast=profile == "fast", strict=strict)

        # Publish the executable last, after validating the entire set of weights.
        destination.mkdir(exist_ok=True)
        for name in (TEACHER, *models, "mist-cpu"):
            os.replace(stage / name, destination / name)
    print(destination / "mist-cpu")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="?", choices=("128", "256", "rapid", "fast", "plus"), default="128")
    parser.add_argument("--strict", action="store_true", help="Stop on the last permitted single-thread node")
    args = parser.parse_args()
    if args.strict and args.profile not in ("rapid", "plus"):
        parser.error("--strict requires the rapid or plus profile")
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / "policy-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        build(args.profile, args.strict)
