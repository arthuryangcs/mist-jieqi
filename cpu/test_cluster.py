"""Run with cpu/.runtime/venv/bin/python -B cpu/test_cluster.py after setup."""
import os
import platform
from pathlib import Path
import tempfile
import unittest

import torch
import torch.distributed as dist
import torch.multiprocessing as mp
import cluster


def worker(index, store_path):
    cluster.rank = index
    os.environ["GLOO_SOCKET_IFNAME"] = "lo0" if platform.system() == "Darwin" else "lo"
    dist.init_process_group("gloo", store=dist.FileStore(store_path, 2), rank=index, world_size=2)
    try:
        for n in [1, 3, 8, 17]:
            x = torch.arange(n, dtype=torch.float64).reshape(n, 1)
            net = torch.nn.Linear(1, 1, dtype=torch.float64)
            with torch.no_grad():
                net.weight.fill_(0.3)
                net.bias.fill_(-0.2)
            net(x).square().mean().backward()
            reference = [p.grad.clone() for p in net.parameters()]
            net.zero_grad(set_to_none=True)
            i, j = cluster.split(n, index, 2)
            if i < j:
                (net(x[i:j]).square().sum()/n).backward()
            cluster.reduce_gradients(net, dist.group.WORLD)
            for p, expected in zip(net.parameters(), reference):
                torch.testing.assert_close(p.grad, expected)
        # A broken replica must be rebuilt from its owner.
        data = b"abcdefgh" * (1024*1024+5)
        p = Path(store_path).parent / f"payload-{index}"
        p.write_bytes(data if index == 1 else b"x" * len(data))
        cluster.replica(p, 1, len(data), cluster.hashlib.sha256(data).hexdigest())
        assert p.read_bytes() == data
        cluster.replica(p, 1, len(data), cluster.hashlib.sha256(data).hexdigest())
        try:
            cluster.agree(index, "expected mismatch")
        except RuntimeError as err:
            assert "expected mismatch" in str(err)
        else:
            raise AssertionError("Nodes accepted different settings")
    finally:
        dist.destroy_process_group()


class Tests(unittest.TestCase):
    def test_sharding(self):
        for n in [1, 5, 2048, 16384, 100_000_000]:
            for k in [2, 3, 7, 128]:
                ranges = [cluster.split(n, i, k) for i in range(k)]
                self.assertEqual(ranges[0][0], 0)
                self.assertEqual(ranges[-1][1], n)
                self.assertTrue(all(a[1] == b[0] for a,b in zip(ranges, ranges[1:])))
                self.assertTrue(all(0 <= j-i <= (n+k-1)//k for i,j in ranges))

    def test_gloo(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp.spawn(worker, args=(str(Path(tmp)/"store"),), nprocs=2)


if __name__ == "__main__":
    unittest.main()
