"""Launch a local multi-process test with a private rendezvous file."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

n = int(sys.argv[1])
if n < 2:
    raise SystemExit("Use --local 2 or more")
workers = []
with tempfile.TemporaryDirectory() as tmp:
    try:
        for i in range(n):
            env = dict(os.environ, WORLD_SIZE=str(n), LOCAL_WORLD_SIZE=str(n),
                       RANK=str(i), MIST_LOCAL_STORE=str(Path(tmp)/"store"))
            workers.append(subprocess.Popen([sys.executable, "-Bu", Path(__file__).with_name("cluster.py"),
                                             *sys.argv[2:]], env=env))
        while any(w.poll() is None for w in workers):
            if any(w.returncode not in (None, 0) for w in workers):
                raise SystemExit("A worker failed")
            time.sleep(.25)
        if any(w.returncode for w in workers):
            raise SystemExit("A worker failed")
    finally:
        for w in workers:
            if w.poll() is None:
                w.terminate()
        for w in workers:
            w.wait()
