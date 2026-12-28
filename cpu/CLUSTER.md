# Mist 多机 CPU 训练

多台机器共同完成一份训练任务。使用 PyTorch Gloo，每台机器启动一个进程，机内用多线程。自对弈、数据传输、两套模型的四遍训练、断点恢复、引擎加载检查和最终文件同步都由同一个入口完成。现有[单机版](README.md)仍可独立运行，输出目录互相隔离。

## 选择模式

| 参数 | 节点如何分工 | 适用场景 |
| --- | --- | --- |
| 默认 `--strategy hybrid` | 同时训练两个模型。两台时，0 号训练 19M，1 号训练 65M。更多节点按组分配，组内同步梯度 | 两台 CPU 机器、普通局域网 |
| `--strategy data` | 全部节点分摊每个批次，先共同训练 19M，再共同训练 65M | 高带宽内网，或需要所有机器一起训练单个模型 |

混合模式默认给 19M 分配 `max(1, NODES // 3)` 个节点，编号从 0 开始，其余训练 65M。可用 `--small-ranks 2` 等参数调整。两台机器时，建议让算力更强的一台担任 1 号。各节点可单独选择 `--workers` 和 `--threads`。同一模型的参与节点应使用相同架构、相同 CPU 指令能力和兼容的软件环境，每遍都核对模型参数摘要。跨架构优先用两台机器的混合模式。

每步需要同步的 FP32 梯度约为 19M 的 75 MB 或 65M 的 261 MB，实际网络流量取决于节点数和算法。两节点混合模式每个模型独占一台机器，省去逐步梯度通信。数据并行增加机器后可能因网络或最慢节点拖累而变慢。

## 两台 Linux 服务器

只在互相信任的隔离内网或 VPN 内运行。Gloo 通道没有应用层身份验证和加密。不要把端口开放给公网。节点间需双向可达，除会合端口外 Gloo 还会使用动态 TCP 端口。多网卡机器请分别设置本机的 `GLOO_SOCKET_IFNAME`，例如 `export GLOO_SOCKET_IFNAME=eno1`。请用当前机器的实际网卡名称。

每台建议预留 32 GB 内存和 30 GB 磁盘空间。安装步骤与[单机版](README.md)相同。两端都执行以下命令。已克隆时可在干净的 main 分支上用 `git pull --ff-only`。已有可用的单机训练环境可跳过安装。运行中不要切换源码、重编译或重新安装依赖。

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates g++ python3 python3-venv
git clone https://github.com/arthuryangcs/mist-jieqi.git
cd mist-jieqi
git rev-parse HEAD
bash cpu/setup.sh
```

核对两端提交号相同。在两台机器上分别设置下列变量。把示例地址换成 0 号机器的内网地址。每次打开新终端都需重新设置。

```bash
export MASTER_ADDR=192.168.1.10 MASTER_PORT=29500 NODES=2
```

0 号机器单独执行 `export NODE_RANK=0`，1 号机器单独执行 `export NODE_RANK=1`。

```bash
echo "本机编号 $NODE_RANK，主节点 $MASTER_ADDR"
```

先在 0 号上启动，再于 10 分钟内启动 1 号。两台都执行以下小规模检查。

```bash
bash cpu/cluster.sh --smoke --workers 4 --threads 2
python3 cpu/cluster_status.py --verify cpu/runs/cluster/smoke-hybrid-2/rank-$NODE_RANK
```

双方都显示 `Finished`，且最终清单的 SHA-256 一致后，可在两端分别启动正式训练。下方示例按 128 逻辑 CPU 设置，较小的机器应降低并发，或省略并发参数使用自动值。

```bash
nohup bash cpu/cluster.sh --workers 128 --threads 32 > cluster-$NODE_RANK.log 2>&1 < /dev/null &
tail -f cluster-$NODE_RANK.log
```

使用其他节点数时，所有主机设置相同的 `NODES`，每台设置唯一的 `NODE_RANK`，从 0 连续编号。若使用数据并行，在所有主机命令后增加 `--strategy data`。在一台机器上模拟两个节点可用以下命令，无需配置网络变量。模拟时每个进程有一份完整训练数据副本。

```bash
bash cpu/cluster.sh --local 2 --smoke --workers 2 --threads 2
python3 cpu/cluster_status.py --verify cpu/runs/cluster/smoke-hybrid-2/rank-*
cpu/.runtime/venv/bin/python -B cpu/test_cluster.py
```

## 进度、校验和恢复

默认输出路径为 `cpu/runs/cluster/full-hybrid-2/rank-0` 等，随检查模式、训练模式、节点数量和编号变化。指定 `--out /data/mist/run01` 时仍会追加 `rank-编号`。请为不同实验选择独立目录。各节点使用自己的本地磁盘，不依赖共享文件系统。

```bash
d=cpu/runs/cluster/full-hybrid-2/rank-$NODE_RANK
python3 cpu/cluster_status.py "$d"
# 完成后核对本机所有数据与导出文件
python3 cpu/cluster_status.py --verify "$d"
```

- 每台机器按配额用不同种子独立自对弈，每手默认 4,000 节点。总计 1 亿条有效记录，按所有机器合计。独立开发验证集由 0 号生成。训练前各节点分块交换并校验文件，每台都保存完整的 11.2 GB 有效数据。恢复时相同文件跳过传输。
- 两个模型使用一致的打乱顺序和镜像。组内按实际批量切片，同步各分片对全局均方误差的梯度贡献，处理尾批和空分片。全局批量 16,384，每模型 24,416 步，第四遍启用量化感知训练。
- 每组首节点保存该模型的权重、Adam 状态、学习率和分组进度。首组、每四组和每遍结束时原子替换断点。进行中每组的训练日志在该组首节点，其他节点可查看自己的生成进度。两套模型都完成后全部节点收到最终记录与两份权重。
- 中断时停止本次任务的其余进程，保留原目录，在相同机器上以相同编号和配置重新运行。不要清除各组首节点的断点。恢复时组内从首节点同步断点。可在所有节点加 `--stop-after 1` 测试分组边界保存，然后去掉该选项继续。不支持运行中动态增减机器、自动替换故障主机或在线迁移单机断点。
- 训练完成后查看 `models/mist-19m.hnn`、`models/mist-65m.hnn` 和 `models/manifest.json`。只有完成引擎加载、局面评分、走子及各副本摘要核验后才发布清单。不会自动修改默认引擎、向 GitHub 上传数据或启动正式比赛。
