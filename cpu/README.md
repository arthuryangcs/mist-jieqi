# 单机 CPU 训练 Mist 19M 和 65M

[直接运行训练好的 CPU 对弈引擎](engine/README.md) · 构建 Plus、Rapid、Fast 或原有的 128、256 通道版。Plus 和 Rapid 支持单线程逐节点限额。

[多机 CPU 分布式训练](CLUSTER.md) · 自对弈分片、双模型并行、组内梯度同步及断点恢复。

服务器自己生成局面、筛选、训练、保存断点和导出权重。首次运行从 GitHub 和 Python 软件源下载依赖，准备好后可断网运行。无需 GPU、Mac、共享存储或协调服务器，不会回传数据。默认从头训练。

## 在 Linux 服务器上运行

建议使用 Ubuntu 22.04 或 24.04、Python 3.10 至 3.12、支持 C++20 的编译器，预留 32 GB 内存和 30 GB 可用磁盘。128 个逻辑 CPU 可以从下方设置开始。若是 Windows 主机，可在 WSL2 的 Ubuntu 文件系统内运行。请使用普通用户执行训练。

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates g++ python3 python3-venv
git clone https://github.com/arthuryangcs/mist-jieqi.git
cd mist-jieqi
bash cpu/run.sh --smoke --workers 8 --threads 4
```

首次调用自动创建独立虚拟环境、下载固定版本的 AB-JChess 源码及教师权重、校验摘要并在本机编译。小规模检查用 2,048 条训练记录和两套实际大小的网络，跑完四遍并用 C++ 引擎重新加载两份导出文件。看到 `Finished` 后启动正式训练。已有仓库可在干净的 main 分支上运行 `git pull --ff-only` 更新。

```bash
nohup bash cpu/run.sh --workers 128 --threads 32 > cpu-full.log 2>&1 < /dev/null &
tail -f cpu-full.log
```

按 Ctrl+C 退出日志查看。默认会先完成全部数据生成，再开始双模型训练。生成阶段每批结束时更新总数，当前批的逐百盘进度在 `cpu/runs/full/000000.log` 等文件里。训练阶段每 16 步输出更新进度，每个分组记录训练误差，每遍结束时记录验证误差。程序不在后台安装任何服务。

- `--workers` 控制同时自对弈的盘数。默认按进程可用的逻辑 CPU 数量设置，上限 128。每盘双方各使用单线程搜索和 16 MiB 置换表。128 路仅置换表就占用约 4 GiB。
- `--threads` 控制训练阶段 PyTorch 的 CPU 线程数，默认最多 32。多路服务器可以试 16、32、64，吞吐量受内存带宽和 CPU 拓扑影响。
- `--samples` 默认为 100000000。`--nodes` 默认为 4000。`--seed` 默认为 853100000。不同独立实验可另设种子和 `--out` 目录。小规模检查另用种子和目录。
- 中断后再次运行相同命令即可。程序会验证已完成文件，重做未完成的生成批次，从最近的双模型断点继续。首组后、每四组和每遍结束时原子替换断点。可用 `--stop-after 1` 在首个完整分组后保存并停止，续跑时去掉该参数。
- 每个目录只允许一个进程持锁。恢复时允许调整线程数，请保留原始代码、环境、二进制、训练配置和数据。不要在长跑期间重新安装或更新代码。程序检测到版本不匹配时会拒绝混用，可以另设 `--out`。
- 若要在隔离网络中训练，先在同一台服务器联网运行 `bash cpu/setup.sh` 和小规模检查。编译使用本机指令集，不要把编译产物直接拷贝到其他 CPU。

## 数据和训练方法

使用 [AB-JChess 2.1](https://github.com/lxsgx23/AB-JChess/tree/a231caae033a26ebc4a493f3a6e604bc105761f0) 和 [发布权重](https://github.com/lxsgx23/AB-JChess/releases/tag/AB-JChess-20261215)。每局随机走 0 至 8 个半回合，再按指定节点上限搜索。按官方 `keep_mask` 排除被将、选择吃子、已知胜负的大分和非法编码，再校验将帅与结果。自然重复保留，不以镜像或训练遍数凑足总量。原始临时批次在筛选写盘后移除，最终数据每条 112 字节，合计 11.2 GB。独立种子另生成 600 盘、每手 8,000 节点作为开发验证，最多取 16,384 条，可能与训练集有共同开局。开发误差仅供诊断。

每个批次都给两个独立初始化的模型各更新一次。训练目标使用 70% 的搜索分数经尺度 430 的 sigmoid 转换，另加 30% 的行棋方终局得分。批量 16,384，Adam 和 OneCycleLR，峰值学习率 0.0005。第一遍块内打乱，其后三遍重排数据块，每条记录每遍随机左右镜像一次的概率为 50%。第四遍使用量化感知训练。默认每个模型学习 4 亿条次，更新 24,416 次。并发对局的写入顺序与浮点运算会影响复现，不保证跨机器逐字节相同。

| 文件或目录 | 内容 |
| --- | --- |
| `cpu/runs/full/data.json` | 训练文件列表、样本数、种子和摘要 |
| `cpu/runs/full/history.json` | 已完成分组的误差、用时和更新总数 |
| `cpu/runs/full/paired.pt` | 两套模型、Adam、学习率和进度的联合断点 |
| `cpu/runs/full/models/mist-19m.hnn` | 18,726,000 参数，25,804,928 字节 |
| `cpu/runs/full/models/mist-65m.hnn` | 65,220,176 参数，74,519,664 字节 |
| `cpu/runs/full/models/manifest.json` | 两份导出都通过引擎加载及走子检查后写入的结果清单 |

小规模检查保存在 `cpu/runs/smoke`。`cpu/run.sh` 负责训练和导出核验。网络格式为 JQHNNUE1 加 JQT1THR1，需要支持相应宽度的加载器。

训练入口调用上游的筛选、HNN、量化和序列化代码，特征适配器链接上游 C++ 攻防关系提取器。上游源码、发布包、本次训练生成的数据和 HNN 模型均留在本地。请遵循仓库的 [GPL 许可](../LICENSE) 和上游的[第三方说明](https://github.com/lxsgx23/AB-JChess/blob/a231caae033a26ebc4a493f3a6e604bc105761f0/THIRD_PARTY_NOTICES.md)。
