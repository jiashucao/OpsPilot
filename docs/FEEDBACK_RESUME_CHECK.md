# 自反馈真实小样本复测（2026-12-15）

仅1个固定案例boutique/scheduling/150，各模式1次，同源码、同模型和配置。不是统计显著性实验；历史失败和取消不覆盖。

|模式|报告|组件|类型|联合正确|模型调用|Token|秒|
|---|---|---|---|---|---:|---:|---:|
|feedback|completed|node/worker-01|taint_toleration_mismatch|0|24|206328|64.35|
|dynamic|completed|node/worker-01|taint_toleration_mismatch|0|27|226045|83.03|

两组均识别taint_toleration_mismatch，但组件均报node/worker-01，标准组件为app/checkoutservice，因此组件与联合评分均0，不能宣称准确率提升。未修改评测或做跨资源名称匹配。

开启组3条反馈：2次CONTRADICTED、1次SUPPORTED，1次关联补查已复核，未决0；反驳原容器故障/节点运行故障方向，改查taint+nodeSelector组合并复用角色检查节点组件。节点正常不能证明taint创建原因，模型将创建者/时间保留未知。

本次开启组24调用/206328Token/64.35秒，关闭组27调用/226045Token/83.03秒；仅为单次观测差异，不能归因成稳定节省。两组usage完整，源码hash一致，六类Harness执行审查均0。审查不证明无所有语义重复。

当前结论：执行闭环及报告交付本次通过，准确率改善未证明。下一步应核对组件字段语义（调度阻塞来源与受影响工作负载），并处理复合假设状态标记；不能把node与app直接当别名放宽评分。

完整记录：results/feedback-effect-20261214T231740Z/summary.json；原始事件：sessions.sqlite3。
