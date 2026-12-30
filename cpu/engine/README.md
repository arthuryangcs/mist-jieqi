# Mist CPU 对弈引擎

推荐使用 **Plus**。它沿用 AB-JChess 2.1 的 19M 局面评估网络，以 128 通道模型排序走法，在单线程搜索结束时根据棋盘和搜索轨迹比较首选走法与一个备选。对客户端而言，最终选择以 `bestmove` 为准。

## 构建并运行 Plus

在仓库根目录执行。需要 Git、curl、Bash、Python 3.9+（含 `lzma`）和 C++20 编译器。支持 macOS 或 Linux 的 arm64 和 x86-64，构建和对局只需 CPU。

```bash
python3 cpu/engine/build.py plus --strict
./cpu/.runtime/mist-plus-strict/mist-cpu
```

首次构建会联网获取[固定版本的 AB-JChess](https://github.com/lxsgx23/AB-JChess/tree/a231caae033a26ebc4a493f3a6e604bc105761f0) 和[评估权重](https://github.com/lxsgx23/AB-JChess/releases/tag/AB-JChess-20261215)。脚本校验版本与权重摘要，在临时源码副本中应用补丁，按本机指令集编译，再用 512 条公开局面记录核对每手 8,000 节点时的首选走法、深度、分数和节点数。成功时会显示 `Verified 512 positions` 和可执行文件路径。

在支持揭棋的 UCI 客户端中选择生成的 `mist-cpu`。也可以在终端逐行输入下面的命令。收到 `uciok` 后设置参数，收到 `readyok` 后开始对局，等 `bestmove` 后输入 `quit`。

```text
uci
setoption name Threads value 1
setoption name Hash value 16
isready
ucinewgame
position startpos
go nodes 4000
```

`--strict` 在单线程搜索时逐节点检查上限，输出 `info string visitcount` 供裁判核对。复现 4,000 节点对照时，双方都使用相同的[限额补丁](node-limit.patch)。两批独立开局合计 128,000 盘，Plus 赢 77,408 盘，胜率 60.48%，配对 95% 置信区间为 60.24%–60.71%。

使用每手限时的标准版时，运行下面的命令，把上面的 `go nodes 4000` 换成例如 `go movetime 1000`，即每手 1 秒。各档胜率、得分率和实耗见[对弈结果](../../benchmarks/cpu-2026-12-30/README.md)。

```bash
python3 cpu/engine/build.py plus
./cpu/.runtime/mist-plus/mist-cpu
```

## 选择其他版本

| 构建参数 | 适用场景 | 生成的引擎 |
| --- | --- | --- |
| `rapid` | 只用搜索轨迹重排，支持 `--strict` | `cpu/.runtime/mist-rapid/mist-cpu` |
| `fast` | 使用适配短搜索的 Rapid 重排权重 | `cpu/.runtime/mist-fast/mist-cpu` |
| `128` | 第 13 轮走法排序，也是省略版本参数时的默认值 | `cpu/.runtime/mist-128/mist-cpu` |
| `256` | 对照用的宽走法排序模型 | `cpu/.runtime/mist-256/mist-cpu` |

例如，运行 `python3 cpu/engine/build.py rapid --strict` 后，严格版位于 `cpu/.runtime/mist-rapid-strict/mist-cpu`。使用 Fast 复验 1,000 节点时，设置 `DrawPrice=145` 和 `Rerank=115`。Plus 和 Rapid 的 1,000 节点对照只设置 `DrawPrice=145`。其他预算使用默认值 300 和 130。下列对照按每个版本单独编译。

```bash
python3 cpu/engine/build.py 128
python3 cpu/engine/build.py 256
```

## 模型文件

迁移引擎时复制整个版本目录。构建脚本会从[模型目录](../../models/cpu/)解压权重，并核验每个文件的 SHA-256。Plus、Rapid 和 Fast 共用 128 通道走法排序模型，各有一份 `mist-rank.bin`。

| 运行文件 | 来源或用途 |
| --- | --- |
| `abjchess-20261215.nnue` | 构建时从上游获取的 19M 局面评估权重 |
| `mist-policy.bin` | `mist-policy-128.bin.xz` 或 `mist-policy-256.bin.xz`，用于搜索中的走法排序 |
| `mist-rank.bin` | 对应版本的 `mist-rank-*.bin.xz`，从最多六个候选中选出备选走法 |
| `conv.bin` | Plus 专用，`mist-plus-conv.bin.xz`，量化棋盘卷积网络 |
| `fused.bin` | Plus 专用，`mist-plus-fused.bin.xz`，判断是否改走备选棋 |

Plus 的重排样本选自 504 万条搜索轨迹，标签来自每手 96,000 节点的自对弈。比较模型使用 1,716,208 对候选走法训练，各候选分别用 120,000 节点复搜。实际对局采用客户端指定的预算。单线程下，指定 `searchmoves` 时只在允许的走法中搜索。多线程按搜索结果和 `SmpVote` 设置选招。

## 原 128 和 256 通道版的得分率

对手为原版 AB-JChess 2.1，双方各用一个搜索线程和 16 MiB 置换表。同一暗子布局和随机开局换先各下一盘，胜记 1 分、和记 0.5 分、负记 0 分。各组按开局对计算 95% 置信区间。

| 版本与批次 | 每种预算的盘数 | 每手 20 毫秒 | 每手 8,000 节点 |
| --- | ---: | ---: | ---: |
| 128 通道，选定配置的独立对局 | 24,000 | 55.74% | 56.89% |
| 128 通道，交付程序两批复验 | 44,000 | 55.25% | 56.54% |
| 128 通道，以上三批合计 | 68,000 | 55.42% | 56.66% |
| 128 通道，同期开局 | 12,000 | 55.28% | 56.55% |
| 256 通道，同期开局 | 12,000 | 55.29% | 57.61% |

128 通道的同期开局已计入 44,000 盘复验。两版在同一批 6,000 个开局上的得分差，按 256 通道减 128 通道计算。限时对照为 +0.004 个百分点（95% 区间 −0.95 至 +0.95），固定节点为 +1.06 个百分点（+0.14 至 +1.98）。限时结果受 CPU 和系统负载影响。

[汇总表](../../benchmarks/cpu-policy-2026-12-29/summary.csv) 和[逐盘记录](../../benchmarks/cpu-policy-2026-12-29/matches.zip) 还包括一份使用 1 亿条局面预训练的 128 通道对照。表中 `r13-trial`、`r13-release`、`r13-control` 分别对应选定配置、交付程序独立复验和同期对照。使用以下命令复算得分率、配对区间、执色得分和每手耗时。

```bash
python3 benchmarks/cpu-policy-2026-12-29/check.py
```

## 原排序模型的训练方式

128 通道版使用每手 32,000 和 48,000 节点的自对弈选招训练。256 通道版先复用 1 亿条每手 4,000 节点的有效局面做预训练，再用两批深搜数据微调。排序特征包含行棋方可见的棋盘、暗子库存、受攻和保护关系。256 通道版还根据局面调整战术特征的分值。

搜索优先尝试置换表记录的走法，按需计算普通走法的排序分和威胁特征。排序分会影响后续走法的搜索深度。根节点还调整了翻子奖励、候选复搜和搜索中止时的选招。

两份[通道排序模型](../../models/cpu/) 均为量化权重，构建时解压并校验。局面估值模型的训练入口见[单机训练](../README.md)和[多机训练](../CLUSTER.md)。源码及第三方组件的来源见[第三方声明](../../THIRD_PARTY_NOTICES.md)。
