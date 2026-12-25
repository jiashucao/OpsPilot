# 原30例的新基线

在OpsPilot目录，激活conda `opspilot`环境后，由用户手动启动真实实验：

```bash
python scripts/run_baseline_v2.py --real
```

读取旧计划 `results/dynamic-baseline30-20261214-v1/plan.json` 中的同一30个积累集案例及故障描述，保持顺序；每例通过当前单例CLI运行五专家动态调度与自反馈，自动评分并写入 `results/baseline-v2.sqlite3`。不复用旧代码配置，不写旧计划目录，不恢复旧暂停实验。

Ctrl+C后，重复上面的命令即可续跑。所有已记录会话都跳过，包括失败、超时、取消或仍标running的记录；不重跑失败来替换分数。每次启动前在新库的baseline_v2_attempts中预留案例，进程意外退出且没有会话时也不会自动重试；最后的attempts_without_session列出这些需要人工核对的尝试，不能将它们当成已完成诊断。原会话和费用记录保留。

锁文件阻止同一库两个批量脚本并行运行，真实子进程继承锁；进程结束时系统释放锁，无需删除文件。不要同时用另一个单例命令重复启动相同案例。

源码、依赖、静态Skill、启动脚本、案例及执行方式写入新库批次清单；版本变化拒绝续接旧批次。整批及续跑期间请保持模型配置不变；脚本不读取或记录密钥来冻结模型配置，实际模型设置沿用CLI，每例原有日志记录公开字段。另一版本的实验用 `--db results/另一个新库.sqlite3`。

查询结果：

```bash
opspilot --db results/baseline-v2.sqlite3 sessions
opspilot --db results/baseline-v2.sqlite3 events 会话ID
```

无付费调用的清单检查：

```bash
python scripts/run_baseline_v2.py --dry-run
```

独立Mock流程验收：

```bash
python scripts/run_baseline_v2.py --mock
```

Mock默认写 `results/baseline-v2-mock.sqlite3`，只把计划案例ID用于进度和持久化追踪，使用固定合成工具/模型，不读取案例工具或答案，统一未评分，不能据此估计真实准确率。Mock禁止写入默认真实库，两种执行方式不能混库。
