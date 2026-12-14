# 批量诊断采集

用户要求运行数据集、保存诊断情况，并筛选积累集中的偏差案例用于后续调整。当前遵循2026-12-14最新指令：**不设置人民币费用限制**。

## 当前执行规则

- 不按费用金额准入或停止模型调用，不预留人民币额度；CLI已移除`--max-cost-cny`和25元校验，不绑定特定提供方价格。
- 累计Token软停止线可选（省略--total-token-limit表示不限）；RunConfig.max_tokens与worker_max_tokens可设null禁用对应累计预算。模型/工具调用次数、子任务及Master轮数默认不限（null），需要对照实验时可显式配置；保留超时、并发与Agent创建数量限制。
- 仍逐请求记录已知Token、调用次数和usage是否完整。接口失败或缺失usage会记录unknown_usage=true，进度显示usage_complete=false；该标志不再因费用未知阻止其他请求。失败调用仍按原Runtime异常处理结束对应任务，不自动付费重试。
- 模型返回后累计Token，且存在并发，因此Token线仍是软限；用量不完整时只报告已知值，不能当作实际完整消耗。
- 核心、技能和runner源码摘要固定；同一批次不混合代码版本。源码变更后需要新计划与新目录，不覆写历史结果或旧账本。
- 积累集、验证集、最终测试集隔离；只对积累集生成供调整使用的审查排序，不根据最终测试结果调优。

## 准备与执行

以下为命令示例，不代表当前已启动真实调用。先建立新目录计划，再显式启动：

```bash
python -m scripts.full_benchmark prepare \
  --root /Users/jiashucao/code/Cloud-OpsBench \
  --output results/full-benchmark-v2

python -m scripts.full_benchmark run --real \
  --directory results/full-benchmark-v2 \
  --total-token-limit 1000000
```

prepare记录完整案例清单与分组、配置、源码/技能摘要；run采用案例边界恢复，已完成/失败案例不自动重跑，中断案例保留原轨迹并标记interrupted。文件锁阻止同一目录重复执行。

## 输出

- plan.json：冻结案例、划分、运行配置和源码摘要。
- progress.json：已尝试数、当前案例、累计已知Token、请求数、用量完整性、停止原因。
- usage.json：请求账本，含已知tokens、requests、in_flight、unknown_usage。重启时未结算的本地请求标记为unresolved_requests，不伪造用量。
- runs.sqlite3：Agent与工具完整事件、会话、报告、反馈、评分。
- accumulation/、validation/、test/：逐例记录，含假设、预期、观测引用、报告、错误及执行后评分。
- review_candidates.jsonl / review_ranked.json：只含积累集规则初筛，review_priority是人工审查优先级，不是语义距离或自反馈效果。

## 历史记录

2026-12-13全量准备754例、积累448/验证145/最终测试161，旧目录为results/full-benchmark-20261213-v1。之后实际仅尝试4例并按用户指令暂停。

2026-12-14另选10例真实检查，旧费用预留影响9例。历史8元/5.5元/25元停止线、估算费用、未结算请求与原始分数只保留作实验记录；不再作为当前运行限制。详情见docs/DIAGNOSIS_SAMPLE_20261214.md。当前修改没有追写或重跑这些案例。
