# 独立世界动态队列（非默认候选）

基于58fe0f7的实际all-compatible-v2，只将每根的固定取模世界车道改为原子领取世界下标。每个世界仍有私有棋盘/TT/历史，结果按固定世界下标汇总；不拆递归子树、不共享窗口、不减样本、不改评估、根覆盖或规则。生产默认、8766和用户棋局不动。

`source.mjs`固定基线SHA，提供原版、动态队列、仅诊断插桩和串行参考四种明确配置；串行参考不与profile/dynamic叠加。插桩记录任务忙/闲墙钟，不是CPU利用率。正式性能使用未插桩二进制；1世界仍1工作者。构建时有界检测SDK/编译器，失败记录status/signal/error而不抹除原因。

在独立工作目录复现，勿覆盖活跃服务或旧实验文件：

```sh
node native/experiments/default-all/build.mjs
node native/experiments/world-queue/build.mjs --dynamic
node native/experiments/world-queue/build.mjs --serial
node native/experiments/world-queue/check.mjs
node native/experiments/world-queue/build.mjs --dynamic --sanitize
node native/experiments/world-queue/check.mjs --sanitize
node native/experiments/world-queue/build.mjs --dynamic --tsan
node native/experiments/world-queue/check.mjs --tsan
node native/experiments/world-queue/integration.mjs
node native/experiments/world-queue/matches.mjs replay
node native/experiments/world-queue/audit.mjs benchmarks/world-queue-2026-12-03/matches.json /tmp/world-queue-audit.json
```

计时使用`timing.mjs`及`--holdout`，输出已存在则拒绝覆盖。原机phase/freeze/run还要求新鲜实际额度>=40%、无自身/登记运行锁；若额度不可读，不能沿用旧值。`recover.mjs`仅针对本轮明确父子PID和完整输出核查，二者非ESRCH则不清锁；原phase退出码保留未知，归档旧锁并另记独立验证，不伪填成功。旧qcheck暂停赛程不恢复。

Release/ASan/UBSan/TSan、项目269项及真实HTTP/NativeWorker已过；两新布局8局完成：对默认3胜1负、对Pika0胜4负，473半回合独立回放通过；小样本不改默认。引擎只接收合法观察，不含对手标签/裁判种子；分析者知道匹配，不声称严格分析者双盲。真实HTTP测试不等于浏览器视觉验收。暂不启用默认。

[报告](../../../docs/experiments/world-queue.md) · [合成复现数据](../../../benchmarks/world-queue-2026-12-03/)
