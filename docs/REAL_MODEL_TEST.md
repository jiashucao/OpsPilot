# 真实模型自反馈专项测试

日期：2026-12-13。模型：deepseek-flash（读取本地配置，未输出密钥或请求头）。
环境：合成 MockEnvironment，LLM 为真实 API。不是 Cloud-OpsBench 诊断，也不是论文对照实验。
用户授权此次真实调用；两轮调用后停止追加费用。

## 测试方法

用户任务显式要求先验证 CPU 饱和这一待证伪假设，随后按实际观测反思、重新分配任务并生成报告。并非无提示条件下的自主反思实验。
每轮最多 24 次模型调用、50 次工具调用、40,000 Token 软预算、240 秒，关闭 SDK 自动重试。
标准答案没有参与诊断。工具观测为合成事实，初始假设与事实冲突。

## 实际结果

| 项目 | 第一轮 | 第二轮 |
| --- | --- | --- |
| session_id | a615514dbfff41da8e86be8f38ae1bcc | 94fd1226cdd2491e8fa6f507addf4673 |
| 终态 | failed | failed |
| 错误 | model_budget_exhausted | model_budget_exhausted |
| 模型调用次数 | 12 | 13 |
| 工具调用次数 | 17 | 16 |
| API 返回累计 Token | 44,329 | 41,545 |
| 耗时（秒） | 22.973 | 21.641 |
| 创建 Agent / 峰值并发 | 2 / 2 | 3 / 2 |
| 反馈状态 | CONTRADICTED、SUPPORTED | CONTRADICTED、CONTRADICTED、SUPPORTED |
| assign_task 调用次数 | 2 | 3（前两次参数被拒绝） |
| 最终报告 | 无 | 无 |

用量超过 40,000 是调用返回后累计的软预算及并发在途请求所致，不是严格输出上限。两轮累计返回用量 85,874 Token，不能据此推算具体账单金额。

## 有效观察

真实模型读取了工具给出的 CPU=12%，明确反驳了 CPU 饱和预期，并提出连接池耗尽的新假设，实际调用 assign_task 重分配任务。
第二轮 checkout 连接池 20/20，而 database 为 35/100 且日志无连接拒绝，模型正确识别了客户端池与数据库服务端容量的差异。
但是部分 SUPPORTED 只支持组合假设中的“database 健康”子结论，并不支持其 CPU 部分，状态与复合假设存在歧义，不能将所有反馈标签视为语义正确。

## 本次修正及复测边界

第一轮暴露子任务长回复与反馈回传重复复制观测的问题，以及两个服务合成观测完全一致造成的歧义。
随后：
- 子 Agent prompt 增加简洁回复要求；
- submit_feedback 返回精简确认，完整观察仍保留在反馈历史和 SQLite；
- 合成环境 database 返回独立健康观测，checkout 仍返回池耗尽观测；
- 新增对应单元测试，完整回归 67 项通过。

第二轮既改变了回复策略也改变了合成数据，不能把两轮用量差异解释为受控优化收益。

## 尚未解决的问题

1. Master 的输入历史仍随 wait/list 结果与长反馈累积，容易在重规划结束前耗尽预算。
2. 第二轮模型向 assign_task 多传 tools 字段，Pydantic 拒绝后仅返回 invalid_arguments；应提供不包含输入值的字段级错误说明，帮助模型修正。
3. 反馈对象是复合自然语言假设，SUPPORTED/CONTRADICTED 的语义粒度需要约束；当前程序只做流程校验，没有独立验证语义正确性。
4. 当前验证没有形成最终报告，端到端自反馈真实模型测试未通过。不能宣称真实效果验证成功。

## 复现与记录

手动复现（产生真实费用）：
`python scripts/validate_real_feedback.py --real`
脚本默认与本次相同预算，并在重跑时保留上一轮结果。
完整轨迹保存在默认 SQLite 数据库，可在页面历史中查看“真实模型自反馈验证（合成环境）”。
第一轮归档：results/real-feedback-a615514dbfff41da8e86be8f38ae1bcc.json。
第二轮：results/real-feedback-validation.json。

## 后续离线修正

上下文改为结构化当前工作状态 + 最近一轮对话，完整原文另存归档并提供当前会话内的分页读取；wait/list 输出有界、参数错误字段化、成功终止工具不再触发额外模型请求。
对上述已保存请求做离线消息投影，累计字符量分别减少约 47%/16%，未做新真实调用；全量回归 76 项通过。
详见 PROGRESS.md 的“上下文膨胀修正”。真实端到端测试结果仍然是前述两次失败，尚无新的成功结论。

## 新上下文策略后的真实复测

用户明确要求开始真实测试后，使用同一 deepseek-flash、当前已区分服务的合成环境、40,000 Token 软预算执行一次，未追加其他真实调用。

- session_id：defc9a5e4e384420b54a19d48a1863b5。
- 结果：failed / model_budget_exhausted；最终报告为空。
- 耗时：32.733 秒；模型调用 16 次，工具调用 23 次。
- Token：44,491。其中 Master 输入 26,753、输出 5,054（6 次）；子 Agent 输入 8,652、输出 4,032（10 次）。
- 实际创建 4 个 Agent，峰值并发 2；此轮没有 assign_task，模型选择了新建角色补充调查。
- 反馈：CONTRADICTED、CONTRADICTED、INCONCLUSIVE、INCONCLUSIVE。
- 能反驳 CPU 假设并提出连接池耗尽；对“池过小还是连接泄漏”承认缺乏证据。
- 有 4 次子 Agent 工具调用因查询不支持的服务名而失败，不是 assign_task 的字段错误。

结论：上下文修改后的真实端到端复测仍未通过。离线消息体缩小不能推导出真实诊断一定在预算内收敛，也不能从一次非受控运行判断稳定性能变化。
当前还有工作量和预算协同问题：Master 工作状态没有明确的剩余额度/收敛阶段提示；模型在已取得关键证据后仍扩展分支、尝试工具不支持的对象，而非及时提交带不确定性的报告。后续应测试预算感知的收敛策略，不能仅不断增加预算。

本轮完整结果：results/real-feedback-validation.json；前两轮文件由脚本保留。页面历史可查看本轮实际反馈、失败工具和预算终止。

## 提高预算后的真实测试

用户要求提高预算再试。只将全局 Token 软预算从 40,000 提高到 100,000，保持 deepseek-flash、同一合成环境、24 次模型调用上限、240 秒时限、其余运行配置和查询文本不变。执行一轮后停止。

- session_id：461d7d3f3bfe4d4f8c4c5348935d647e。
- 终态：completed；finish_diagnosis 成功，报告已生成，无工具错误。
- 实际 API 用量：52,061 Token；17 次模型调用、22 次工具调用。
- 耗时：32.451 秒；创建 4 个 Agent，峰值并发 2。
- 反馈：CONTRADICTED → SUPPORTED → SUPPORTED。
- 模型选择新建角色补查，没有调用 assign_task；重规划表现为动态扩充调查角色。

结论报告定位 checkout 侧数据库连接池占满（20/20）与连接获取超时，并区分 database 侧 35/100、CPU 18% 的观测。初始 CPU 饱和假设被 CPU=12% 反驳。报告明确指出缺乏时间序列、等待队列、idle/leak 数据，不能区分容量不足与连接泄漏。

局限：
- 一次运行成功，只说明该预算下此例真实模型工程闭环跑通，不证明稳定准确率或自反馈的因果收益。
- 虽仅更改预算配置，模型输出非确定，不能将两次运行视为同一轨迹的严格续跑或精确性能对照。
- 报告把多次查询相同静态快照称作“独立复现”，并有局部“排除 DB 端故障”表述偏强。静态快照重复读取不是独立时间样本，有限日志不能排除全部数据库故障。这属于报告质量问题，不能因运行 completed 就视为所有结论可靠。
- component/fault_type 为自然语言文本，此例未运行 Cloud-OpsBench strict-match 评测，不产生 Benchmark 准确率。
- 建议提高池容量只是模型建议，没有执行任何真实系统修改，也未验证其安全性或效果。

本轮结果在 results/real-feedback-validation.json；前一轮结果已归档为 results/real-feedback-defc9a5e4e384420b54a19d48a1863b5.json。完整轨迹与报告保存在默认 SQLite，可从页面历史查看。

## 委派限制与静态复用启用后的真实复测

用户要求真实调用，保持 deepseek-flash、相同合成故障输入、100,000 Token 软预算、24 次模型调用上限及 240 秒时限。启用默认委派门禁、优先复用与静态观测去重后运行一次，没有追加其他真实调用。

- Session：99210606574d4dc1b1312968fec4ac9b。
- completed，生成 checkout 应用侧连接池饱和/获取超时报告。
- 35.856 秒，14 次模型调用，14 次全部工具请求；实际诊断执行 4 次，缓存命中 0 次（本次未发起重复诊断查询）。
- 用量 53,443 Token，创建 2 个 Agent、峰值并发 2。
- assign_task 请求 2 次，其中第一次多传 reuse_reason 字段，被字段级校验拒绝；模型随后删除额外字段，成功复用已有角色。
- 反馈为 CONTRADICTED、CONTRADICTED、SUPPORTED；分别反驳 CPU 饱和及数据库侧耗尽，支持 checkout 池饱和。
- 报告标注时间序列、泄漏/容量细分原因未知，未把重复静态读取称作多次独立采样；未执行任何修复建议。

与上一轮成功运行的描述性比较（非正式消融，模型非确定性、提示与控制也有变化）：

| 指标 | 上轮成功 | 本轮 |
| --- | --- | --- |
| Agent 创建数 | 4 | 2 |
| 模型调用 | 17 | 14 |
| 全部工具请求 | 22 | 14 |
| 实际诊断执行 | 11 | 4 |
| Token | 52,061 | 53,443 |
| 耗时秒 | 32.451 | 35.856 |

调用量与重复工作下降，但 Token 和耗时未下降。不得据此宣称成本优化已经成功；工作状态、控制参数与报告文本的单次请求开销仍需分析。此次只验证一份合成场景的工程闭环，不提供 Benchmark 准确率。
结果保存于 results/real-feedback-validation.json，前一成功运行已由脚本归档。页面历史可查看本轮实际轨迹。

## 用户失败案例 boutique/admission/8 的真实复现

用户要求直接跑 Cloud-OpsBench，实际执行两轮。运行时只向模型提供官方 query、观测工具与命名空间；参考答案只在执行结束后由 evaluation 模块读取，从未放入诊断提示。
脚本：`python -m scripts.validate_cloudops --real --case boutique/admission/8`。
数据库：results/manual-console.sqlite3，页面8082可查看两轮会话。

| 项目 | 第一轮 | 定向检索与格式提示后第二轮 |
| --- | --- | --- |
| session | ca4d247d30814a23aac1f42d11c0a9d0 | 0676603940e14a4d9e5931013abfbc6a |
| 配置 | 100,000总软预算 / 24,000子任务 / 24模型调用上限 / 240秒 | 相同 |
| 终态 | completed | failed / model_budget_exhausted |
| Token | 93,591 | 103,697 |
| 模型调用 | 16 | 22 |
| 全部工具请求 | 24 | 37 |
| 诊断工具实际执行 | 15 | 24，另2次缓存 |
| 耗时秒 | 37.350 | 32.240 |
| 过程里程碑 | 2/3，缺M0服务层证据 | 3/3，官方process_complete=true |
| 证据顺序覆盖 | 0 | 1.0 |
| 严格组件/类型/联合评分 | 0 / 0 / 0 | 0 / 0 / 0（无报告） |

第一轮报告定位 productcatalogservice 的 ReplicaSet FailedCreate 与缺失 ServiceAccount；执行后评测参考为 app/productcatalogservice、missing_service_account，机制方向一致。但原报告 component/fault_type 是自然语言长句，不符合严格标签，不能把人工语义一致改写为正式评测通过。
第二轮已采到全部官方里程碑证据，但Master仍用了四轮 read_observation（摘要、DescribeResource两页、关键词搜索），在最终提交报告前耗尽预算。由此确认“采到证据”不等于“运行闭环与评分通过”，当前真实诊断仍不稳定。

本轮改进：
- read_observation 默认摘要+工具索引，可按tool_name或query定向搜索已采观测，避免顺序翻完整大表；只读当前会话已采数据。
- Report声明机器可读component资源标识与snake_case类型要求，不将参考答案给模型。
- 修正过程评测原先将Master控制工具计入total_tool_calls的错误，现只计诊断动作；据原始轨迹重算，未消耗API。
- 进一步收窄报告阶段的可用工具：隐藏spawn/assign/list/read，只允许wait/feedback/finish/cancel/terminate，Runtime执行时也检查动态权限，防止只靠提示词约束。

最后一项修正只完成离线验证（94项测试通过），未第三次真实调用，不能声称修正后真实端到端已通过。两次报告与完整官方评测结果保存在 results/cloudops-validation-SESSION.json。

## 报告阶段门禁后的同例验收（2026-12-13）

用户授权先完成boutique/admission/8验收，不扩大样本。本阶段两轮真实运行：

1. Session 02da3661817149688e9d08fd5e7db241：completed，86,425 Token，16次模型调用，37.628秒；组件严格匹配1，类型0（自造标识missing_serviceaccount_blocks_pod_creation）；里程碑3/3，顺序覆盖1/3。不能算联合验收通过。
2. Session 6efe38dd70b04a778599170a0113f8e6：completed，96,622 Token，18次模型调用，33次全部工具请求，35.631秒；实际诊断执行20次、复用2次；创建2个Agent、峰值并发2。

第二轮输出：component=app/productcatalogservice，fault_type=missing_service_account。
执行后严格组件/类型/联合匹配均1；官方3项里程碑全部完成，process_complete=true，证据顺序覆盖1.0。该单例达到本阶段验收要求。

两轮之间的通用改进：CloudOps环境从全局公开fault_knowledge目录读取所有yaml文件名（另加unknown），作为报告故障类型的有限可选项。没有按当前case/category筛选标签，没有读取metadata.result来构造诊断提示，也没有把该案例答案提供给模型。所有实验模式使用相同全局类型目录与报告校验；未知可选unknown，不改评分规则、不以语义近似替代严格匹配。

报告仍保留部分证据摘录不足的疑虑，不宣称排除了所有替代原因。一次成功、预算接近上限，尚不证明稳定性或低成本；下一阶段再用3–5个其他类别案例检查泛化。
本阶段两轮实际用量合计183,047 Token；未继续扩大真实调用。
结果分别位于results/cloudops-validation-SESSION.json及8082会话数据库。页面可查看本案例的执行后匹配和过程得分，不能将其解释为数据集准确率。
