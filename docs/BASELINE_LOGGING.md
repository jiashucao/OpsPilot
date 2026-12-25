# 基线记录与离线导出

当前协议 `baseline-trace-v1`。新诊断默认写入所选SQLite库的既有 `agent_events` 和 `sessions`，不新建训练服务或迁移历史记录。此次只实现记录与Mock验收，不授权或启动真实基线、训练和旧批次续跑。

## 保存哪些数据

| 记录 | 内容 |
| --- | --- |
| baseline_episode_started | episode/session ID、公开问题、案例/划分元数据、RunConfig、模型名、安全模型参数、代码指纹、依赖版本、Skill摘要、专家池与评分版本、环境输入指纹 |
| baseline_decision_started | decision ID、决策前状态、六类动作的结构可用性及屏蔽原因、可见控制工具、实际模型请求事件ID、概率不可得标记 |
| baseline_action_requested/result | 实际控制调用及接受/拒绝，原始参数所在事件ID、专家投影、attempt ID；保留wait、反馈、读证据等控制操作 |
| baseline_task_linked | 调度decision/call、子任务attempt与实际worker run的关联，支持复用和并发 |
| baseline_decision_closed | 下一次决策边界的状态、成本增量、下一次实际输入引用；或episode结束边界 |
| baseline_model_cost | 每次返回/失败的模型请求用量、耗时、执行/摘要/回执修复phase、run/expert/decision关联；错误仅保存脱敏类别与HTTP状态 |
| baseline_handler_started | 真正进入诊断工具处理器的尝试，与工具参数校验拒绝、缓存命中分开 |
| baseline_episode_finished | 完成/失败/截断原因、累计与各run/phase成本、账本核对、待返回请求、终止和截断标记 |

原有llm_requested/llm_responded、tool_requested/tool_finished、TaskResponse、反馈和run_started继续保存。llm_requested新增实际传入的完整工具Schema及supplied_tool_names，关闭工具的修复/收敛阶段明确记空；原始消息不重复塞入每份状态。AgentSpec和已加载Skill正文继续由原始运行事件保存。

CLI run默认监听已提交的执行事件显示实时阶段进度，结束后分块显示诊断/评分/消耗/会话摘要，完整记录不依赖终端输出。进度监听在事件提交后执行，显示异常会禁用监听但不阻断诊断；20秒无新输出时显示仍在执行的专家。进度不产生模型/工具调用，不作为策略输入，不假设固定流程或完成百分比。evaluation_started/evaluation_finished在诊断终态之后记录评分阶段与保存状态，不将标准答案送回Agent。工具等第三方stdout在CLI进程入口统一收集，并于结束/取消时关联会话保存为cli_console事件；不在并发工具线程内分别重定向输出，不修改官方仓库或API/库调用的stdout行为。--json关闭进度并输出完整会话对象；opspilot events SESSION_ID可查看包括cli_console在内的完整事件。摘要裁剪不改变存储或模型输入，终端控制字符会过滤。错误仍按原诊断状态返回非零退出码，评分不可用/未保存与用量未知会明确显示。

会话摘要在 `session.baseline_trace`，当前版本在 `session.baseline_trace_version`。元数据代码哈希不是源码归档的替代品；真正启动实验前仍需冻结计划并保存源码快照。

## 决策和并发的含义

一个decision是一次Master模型请求，不强制等于一次专家执行。同次模型输出可能包含多个操作，先创建的Worker可能在后续Master决策时仍在运行；这些都按实际顺序记录。

六类投影为五类专家及STOP，但原始动作仍包含spawn/assign/wait/submit_feedback/read_observation/cancel等。`action_options.mask_scope`为结构准入：检查专家工具能力、控制阶段、轮次策略、实例上限、同专业复用、在途任务和报告/反馈条件；任务参数、名称、Skill、反馈ID仍须实际校验。动作请求与实际接受结果都保存，不能把结构可用理解为所有参数都会被接受。

`state`是当时工作状态的结构快照，可能大于上下文实际渲染的摘录；精确LLM输入以 `model_input_event_id` 指向的llm_requested.messages/tool_schemas为准。日志采集不会把额外字段注入模型，也不额外调用LLM生成摘要。

`training_transition_ready=false`表示这不是可直接投入六动作串行算法的训练集。后续选择串行、整轮动作集合或异步调度协议后，再定义相应转换，不能把等待和并发结果硬归给最后一个专家。

## 成本、未知值与奖励

成本包括Master、专家、自反馈、回执修复和汇总。输入/输出Token、已知总Token、模型请求事件、实际准入模型调用、控制工具请求、诊断工具请求、处理器尝试及缓存命中分别记录。

`cost_delta`按Master决策边界划分全系统成本：可用于对账，但并发Worker的返回可能落入后续区间，不能据此声称最后一个动作造成全部增量。各run与baseline_model_cost保存另一套归属引用，分析时需同时使用。每次模型耗时之和也不等于并发墙钟耗时。

llm_requested可能发生在预算准入拒绝之前，因此model_request_events不一定等于admitted_model_calls；被拒绝的准入不伪装为额外付费请求。HTTP/连接失败和取消中未返回的请求保留用量未知，不填零冒充完整费用。外层工具成功不保证正文是有效诊断证据，原始正文和缓存来源仍以tool_finished为准。

当前LLM行为策略未提供完整动作概率，action_probability/action_log_prob明确为空，不假装均匀分布。日志不计算未确定权重的奖励；reward/reward_version为空。已有诊断结束后的评分可作为reward_components导出，未评分Mock的正确性为空，不当作0分或1分。

## 状态与评分隔离

状态只含公开任务、当时已观测证据/回执/反馈、调度和用量。case_id、数据划分和环境指纹是episode元数据，不能直接作为策略特征，尤其不能编码路径中的故障类别。标准答案和最终评分只能放在独立outcome，不回填state/next_state。

模型元数据使用白名单，仅保留模型、endpoint host、超时、SDK重试、输出上限和可得的模型修订信息，不序列化Settings、API密钥、headers或完整URL。Cloud-OpsBench只哈希公开工具源码及tool_cache、raw_data中的指定观测文件，不读取metadata答案和过程标注来生成指纹。

## 只读导出

在项目根目录、conda opspilot环境中执行：

```bash
python scripts/export_baseline.py \
  --db results/<batch>/runs.sqlite3 \
  --session-id <SESSION_ID> \
  --output results/<batch>/<SESSION_ID>.jsonl \
  --include-model-inputs
```

导出采用SQLite `mode=ro`，目标文件必须不存在，不覆盖旧导出。JSONL分为episode、decision和outcome：decision包含真实动作、执行关联、前后状态和成本，outcome包含终态、原始/规范报告、反馈、task_attempts及可得评分。可选include-model-inputs复制实际输入消息和工具Schema；不选时保留原库事件引用。精确调用耗时、工具正文等完整逐事件数据仍以源SQLite为权威记录。

评分同时支持会话内evaluation及当前报告/评分版本匹配的追加评分表。training_split_allowed仅说明是否为积累集，绝不表示数据已经适合某个RL算法，也不证明自定义模型是真实模型。验证/测试集标记不允许用于训练。

CLI单例现在会在诊断结束后自动评分并保存这两份记录，不需要额外参数或事后重跑。评分与答案只进入outcome：Cloud-OpsBench有参考时计算，Mock/MCP无参考时保存not_applicable，计算异常保存unavailable，未评分的奖励分量仍为空。过程标注缺失不丢弃最终答案匹配分；失败且无报告的诊断保留失败状态，参考可用时计0分。评分存储失败在CLI返回的evaluation.persistence_status明确标记，已完成诊断不被清除。评分不新增模型调用。

老记录缺少决策快照时拒绝导出此协议，不用当前代码补造旧状态。进程中断导致没有结束事件时保留未闭合decision并标记interrupted_without_final_event，不伪造终止或奖励。导出不调用模型、不重新执行工具、不评分或修改数据库。


2026-12-24补充：evidence-request-v1在新补查的tool_requested.arguments、AgentTask和任务attempt中保存完整结构。evidence_request_dispatched绑定attempt_id/agent_id、source_feedback_id/source_run_id，反馈项也保留对应任务请求；Master工作状态evidence_requests提供可追溯计划。计划中的outcomes是预期，不是观测/奖励/标注。inspect_diagnostic_tools是控制调用，不执行诊断处理器；仍记录模型和控制调用成本。旧日志缺该结构不事后补造，不据新协议重新评分历史结果。


evidence-review-v1：新任务观测含evidence_audit，记录稳定引用、实际参数与返回质量；未返回的请求标unfinished。新Master反馈保存evidence_review（原文引用、观测/推断、逐项检查状态、候选比较及后续决定），成功产生feedback_review_validated事件。inherited_uncertainties避免丢掉前轮未决项，resolved_uncertainties仅在明确引用有效证据后解除。review_decisions和evidence_limits进入工作状态及完整持久化报告；不包含评分标签，来源核对通过不等于因果或诊断正确。旧自由文本反馈不按新协议事后补造或重新评分。
