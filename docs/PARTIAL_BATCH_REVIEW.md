# 2026-12-13 小样本真实运行审查

用户将“全量采集”改为先跑部分找缺陷。已停止后台真实进程，不再追加付费请求。

## 范围与边界

批次：`results/full-benchmark-20261213-v1`。4例已尝试：2例完成报告，1例自然结束但因预算耗尽失败，1例人为取消。这里只分析经验积累集的2份完整报告及取消流程的工程行为，不打开验证/最终测试标准答案作调整依据。样本集中在boutique，不能推断全数据集准确率，也不能证明自反馈有效性。

累计已知341,403 Token、58次请求，按高峰无缓存价格估算0.898170元；取消时有1个请求未结算，实际账单未知，不能说总费用就是0.90元。unknown_usage=true保留，禁止自动恢复付费。25元只是原授权最大值，本轮已按用户要求暂停。

| 积累案例 | 结果 | 消耗 | 可复核问题 |
| --- | --- | --- | --- |
| boutique/scheduling/111 | app/shippingservice + node_selector_mismatch，严格联合评分1 | 104,561 Token，18次模型调用 | 过程M3未满足；反馈写了追加取证但无后续派发；收尾阶段两次read_observation被拒绝 |
| boutique/scheduling/24 | app/redis-cart正确，insufficient_cpu类型错误；标准类型cpu_capacity_mismatch | 87,076 Token，16次模型调用 | 节点容量复查先因reuse_reason_required、后因report_budget_reserve被拒绝；过程M3未满足 |

原始报告、反馈与评分均未改写。`partial_audit.json`记录审查快照；`review_ranked.json`只含积累集人工审查候选，其分数不是语义偏差值。

## 发现与修复顺序

### P0：预算没有保障关键验证与最终报告

自然失败的另一例因model_budget_exhausted结束，没有结构化报告。调度案例111超过100,000软限至104,561；并发模型请求先准入、返回后才累计Token，软限不保证收尾额度。案例24还剩12,924 Token时，report_reserve_fraction的收尾策略已拒绝创建节点取证任务。

相关：`opspilot/harness/budget.py`、`opspilot/orchestration/scheduler.py:convergence_reason`。需要区分探索、关键验证、最终输出额度，限制首轮任务范围；不能只增加总预算。应在不可验证时明确保留未决项，而非把未验证原因写成确定结论。验收：给定受控Mock用量和并发顺序，探索不能耗掉最终报告预留；关键复查获准或留下明确未决状态。

### P0：反馈记录与下一轮执行没有形成可检查的闭环

111反馈为CONTRADICTED/INCONCLUSIVE，要求核对全部节点标签与Pod配置，随后只有wait_agents和finish_diagnosis，没有assign_task或成功spawn_agent。24提出节点容量验证，实际派发失败后仍直接结束。此处能证明“写下重规划不等于落实”，不能证明正确答案一定依赖再跑一轮：已有证据足够时应允许说明理由后收敛。

`FeedbackController`只记录文本；finish_diagnosis只要求存在至少一条反馈。缺少反馈→验证动作→新观测→重新判断的关联，以及“不执行/已被现有证据覆盖/预算阻断”的明确处置。优先使用待验证命题与引用关系，不增加独立Feedback Agent。验收：反驳或不确定反馈要么关联后续任务和观测，要么明确解释关闭原因，不能默默跳过。

### P1：把症状当根因，并扩大未经验证的结论

24看到“3 Insufficient cpu”和requests.cpu=12，报告选insufficient_cpu；节点allocatable尚未读取，因此没区分请求超出单节点容量与正常请求下的资源占满。报告还写“即使该节点可用也仍无法调度”，但未取证被cordon节点容量，这一推论不能由其他3节点Insufficient cpu直接推出。标准答案cpu_capacity_mismatch仅用于事后评测，不回灌诊断输入。

需要对容易混淆类型明确公开判据，并让最终结论绑定实际字段和证据来源；未验证项保持不确定。不是根据这一例硬编码正确答案。验收：用新合成环境分别设置“请求超容量”和“容量被占满”，要求选不同类型并引用相应证据。

### P1：上下文摘录与收尾工具策略妨碍复核

111第5轮available_tools已不含read_observation，模型仍申请两次该工具，返回tool_not_allowed。权限校验正确工作，但收尾策略同时禁止读取已取得的原始证据，模型只能依赖摘录。working_state的每项观测仅300字符、子任务摘要400字符，原文虽然持久化，获取原文的通道却在预算紧张时关闭。

建议在有界输出和调用额度内保留只读已存观测能力，明确提示收尾状态；避免反复申请被移除工具。验收：低预算仍能定向读取一项已有字段，不触发新环境诊断；不得绕过权限。

### P2：取消路径的汇总状态和最终记录不完整

SIGINT能清理任务并将SQLite会话置cancelled，但runner的progress/state仍显示running，取消例也未导出。已在停止后依据SQLite回填为paused_by_user，保留cancelled与未知用量。另一个真实缺陷是取消会话已有2次submit_feedback工具请求，session payload没有完整反馈；agents_created/peak_concurrency记成0，尽管已创建子任务。原始事件仍在，不能称为全部丢失。

需要案例边界停止开关（先收尾当前例，不再启动下一例）、取消finally导出、Master反馈与调度指标的增量持久化。验收：Mock执行中取消后，无running残留；保留实际Agent数和已接受反馈；未知账单不被清零或自动重跑。

## 本轮处置

只暂停、导出取消会话、整理审查文档；没有按这些结果修改诊断核心、提示词、技能或原评分，没有补跑付费案例。源代码摘要仍保持本批封存版本。下一开发阶段优先P0预算与反馈闭环，先Mock回归，再小批真实验证。真实测试107项是启动前的自动化测试数量，不代表107个真实案例。
