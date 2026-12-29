"""Build and verify the two released CPU move policies, without a training environment."""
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
# SHA-256 of the expanded policy and of the 512 reference search results.
CHECKS = {
    "128": (
        "fabab1f606336d78173be4a8833d8338202765c37771780987885ec18adeb782",
        "d3d46cd90846d35bbef92cdc5dc49ea13343d00c9e045a2045d9501b1283e2ce",
    ),
    "256": (
        "43657d7169cee06997a69ab2f83e8f2771b2773b1c7cd461d617152f560bdae1",
        "601044a57b88c84aedd2fe29ec400cdf54ed1f6de7307f2c13b1c2290423f858",
    ),
}


def verify(executable, expected):
    def send(command):
        engine.stdin.write(command + "\n")
        engine.stdin.flush()

    def wait_for(prefix):
        info = None
        for line in engine.stdout:
            if line.startswith(("info string ERROR", "info string bad ", "info string invalid")):
                raise RuntimeError(line.rstrip())
            if line.startswith("info depth "):
                info = line.split()
            if line.startswith(prefix):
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


def build(width):
    policy_hash, search_hash = CHECKS[width]
    model = CPU.parent / "models" / "cpu" / f"mist-policy-{width}.bin.xz"
    destination = RUNTIME / f"mist-{width}"
    with tempfile.TemporaryDirectory(dir=RUNTIME) as temp:
        stage = Path(temp)
        policy = stage / "mist-policy.bin"
        with lzma.open(model) as src, policy.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        if hashlib.sha256(policy.read_bytes()).hexdigest() != policy_hash:
            raise RuntimeError(f"Incorrect model checksum for {model}")

        subprocess.run(["bash", CPU / "setup.sh", "--sources-only"], check=True)
        shutil.copyfile(RUNTIME / TEACHER, stage / TEACHER)
        source = stage / "src"
        shutil.copytree(RUNTIME / "ab" / "abjchess" / "src", source)
        subprocess.run(["git", "apply", HERE / "ab-jchess.patch"], cwd=source, check=True)
        for header in ("policy.h", "tactics.h"):
            shutil.copyfile(HERE / header, source / header)
        subprocess.run(["bash", CPU / "build.sh", "--policy", stage, width], check=True)
        verify(stage / "mist-cpu", search_hash)

        # Keep the previous executable available until the new build passes verification.
        destination.mkdir(exist_ok=True)
        for name in (TEACHER, policy.name, "mist-cpu"):
            os.replace(stage / name, destination / name)
    print(destination / "mist-cpu")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("width", nargs="?", choices=CHECKS, default="128")
    args = parser.parse_args()
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / "policy-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        build(args.width)
