# OpsPilot 设计基线

2026-12-24 更新。核心使用 LangChain + LangGraph，固定五类专家模板并保留动态调度、自反馈和静态 Skill；已移除 Skill 自动进化。当前功能与验收记录以 PROGRESS.md 最新条目为准。

## 目标与边界

OpsPilot 是多 Agent 微服务故障诊断系统，支持 CLI、本地网页和批量评测。当前保留动态创建 Agent、Star 协作、任务内自反馈和静态 Skill。RL 调度仍属于后续研究，本次不实现或训练。

网页和不带案例的 CLI 默认 Mock。CLI 显式指定数据集案例及故障描述时自动选择真实模型（产生费用），默认数据集路径为项目同级 Cloud-OpsBench，模式为 feedback；合成环境的真实模型及 MCP 仍需 --real。历史实验继续暂停；不迁移、覆盖或删除既有数据库、候选版本、快照、轨迹及报告。新核心代码不能混入旧配对实验。

## 调用链与源码阅读顺序

```text
CLI / FastAPI
    → DiagnosisService：会话、运行配置、资源统计
    → Master：动态规划及反馈决策
    → Scheduler：创建/复用/等待 Worker，控制并发、超时与取消
    → AgentRuntime：执行 LangGraph
    → LangChain 模型 / 工具 → Environment Adapter
```

| 文件 | 阅读重点 |
| --- | --- |
| opspilot/cli.py | 命令行参数、Mock/真实模型选择、环境配置 |
| opspilot/orchestration/service.py | 四种模式、会话生命周期、统一用量统计 |
| opspilot/orchestration/master.py | 动态角色、工具权限、反馈阶段与最终报告 |
| opspilot/orchestration/experts.py | 五类专家职责、固定提示词、工具白名单与能力可用性 |
| opspilot/orchestration/scheduler.py | asyncio 并发、任务复用、取消与回执收集 |
| opspilot/harness/runtime.py | 图的节点/边和一次调用的入口 |
| opspilot/harness/execution.py | 四个图节点的具体工作 |
| opspilot/harness/receipts.py | JSON 回执修复与有效证据锁定 |
| opspilot/harness/llm/client.py | LangChain 模型、消息转换及提供方兼容 |
| opspilot/harness/tools.py | StructuredTool、白名单、校验、超时及静态缓存 |

## LangGraph 执行流程

Master 与每个 Worker 复用同一张已编译图，每次调用拥有独立 AgentExecution 上下文；AgentSpec 与 AgentTask 分离。RunState 保存消息、响应、当前可用工具和下一跳结果，图负责推进循环。

```mermaid
flowchart TD
    S([开始]) --> P[prepare：检查限额与可用工具]
    P --> M[model：构建上下文并调用模型]
    P --> E([结束])
    M --> T[tools：执行允许的工具]
    M --> R[receipt：校验最终文本或任务回执]
    M --> P
    M --> E
    T --> P
    T --> E
    R --> P
    R --> E
```

- prepare：检查可选步数/Token限制和收敛条件，不能扩大 Agent 工具权限。
- model：压缩完整消息轮次、注入 Master 工作状态、调用模型并累计用量；修复/收敛阶段关闭工具。
- tools：按请求顺序执行白名单工具，追加观测；成功终结工具可以结束任务。
- receipt：校验子任务结构化回执；无效回执回到模型修复，修复不重跑诊断工具，已有效字段及证据保持不变。

图未配置节点重试、Checkpoint 或持久化恢复。默认不使用 LangGraph 的25次图步限制；显式设置的业务限额、可选总超时/独立 Worker 超时和手动取消仍生效；2026-12-26用户取消默认时间上限，新运行默认不限时。服务重启不自动重新调用模型。

## LangChain 接口与本地轨迹

LLMClient 使用 ChatOpenAI.bind_tools / ainvoke，LangChain 消息在适配边界转换为原有本地 LLMResponse，保留现有 Mock、用量统计和历史 JSON 事件协议。兼容服务沿用 Chat Completions；输出限制仍通过实际 HTTP body 的 max_tokens 传递。缺失用量标记不完整，无效工具参数保留供工具层反馈；适配层不叠加自动重试。

工具以 StructuredTool 暴露 schema 并异步调用，业务白名单、Pydantic/JSON Schema校验、超时、ToolRejected和静态快照缓存继续由 ToolRegistry 管理。MCP 的诊断工具经同一入口执行。

所有执行显式关闭 LangSmith 云追踪，事件写入本地 SQLite。run_started 保存运行引擎与图节点；事件新增 graph_node，不改写历史轨迹。前端“诊断调试面板 → 运行图”显示本次实际节点及结果；旧轨迹没有节点信息时明确提示缺失。

基线观测使用persistence/baseline.py包装SessionEvents，旁路记录Master模型轮次、前后工作状态、结构准入快照、原始动作接受/拒绝及Worker关联；不改变模型输入和调度。成本从实际模型事件、预算准入账本及诊断处理器入口记录，并发区间费用与按run归属区分。来源/Skill/依赖/环境观测指纹、安全模型设置和评分版本持久化。scripts/export_baseline.py只读导出，标准答案和评分仅在独立结果区；动作概率、未定奖励和训练可用性不编造。见[基线记录协议](BASELINE_LOGGING.md)。

## 动态多 Agent 与自反馈

采用 Star 拓扑。Master 从固定五类模板选择 expert_id，动态指定实例名、任务、假设、预期、上下文和相关静态 Skill；程序构建提示词与工具白名单。spawn_agent 不接受自定义 system_prompt/tools，未知类型和额外字段在准入时拒绝。已创建实例通过 assign_task 复用，专业类型与权限不改变；子 Agent 不持有调度工具、不直接通信。所有专家复用同一通用Runtime，不建立专门Python类。

| 专家ID | 职责 | 模板工具 |
| --- | --- | --- |
| workload_config | 资源状态/事件与YAML交叉核对；启动、探针、调度、资源与配额 | GetAlerts、GetResources、DescribeResource、GetAppYAML |
| application_logs | 异常链、调用关系、错误语义与时间窗 | GetErrorLogs、GetRecentLogs、GetServiceDependencies、GetResources |
| service_network | DNS、Service/Endpoints、端口映射、网关路由和影响范围 | GetServiceDependencies、CheckServiceConnectivity、GetResources、DescribeResource、GetAppYAML、GetAlerts |
| node_infrastructure | 节点条件、容量、污点与控制平面/节点组件 | GetClusterConfiguration、CheckNodeServiceStatus、GetResources、DescribeResource、GetAlerts |
| source_code | 具体文件/函数/语句与观测症状的机制关联 | ListCodeFiles、GetSourceCode、GetRecentLogs、GetErrorLogs、GetAppYAML |

可用权限是模板工具与环境注册工具的交集，支持官方名称及mcp_前缀；源码专家须同时有文件列表与源码读取能力。目标服务无源码时仍应返回缺口，不根据案例目录或标准标签决定可用性。未映射的其他场景工具不自动授权。Mock指标/日志分别绑定前两类，其他三类标记工具不可用。模板职责固定，工具支持范围不足不等于专家能完成所有任务。

investigate/verify通过具体任务表达，不新增验证专家；自反馈和最终汇总由Master负责。FINISH仍是现有finish_diagnosis，无RL策略实现。模板版本、实际环境可用工具、逐任务expert_id和实际执行配置写入新会话/事件，旧记录不补造专家归属。用户明确网页端暂不处理，此次只交付核心调度与Mock验证。工作状态只重复精简可用性，完整职责放在初始系统提示词，避免每轮复制整池正文。

Scheduler 保留确定性的准入策略、并发、生命周期、超时、取消及回收。它不替代模型决定根因；每个实际任务交给通用 LangGraph 执行。静态缓存以校验后的工具名/参数为键，只在单次诊断内复用明确静态的成功观测，并标记来源，避免伪装为独立证据。

任务内自反馈流程为 Hypothesis → Expectation → Execution → Observation → Reflection → Replanning。状态为 SUPPORTED、CONTRADICTED、INCONCLUSIVE、EXECUTION_FAILED。Master 完成语义分析，FeedbackController 管理阶段和缺口闭合；反馈可独立开关，仅依据实际环境观测。

## 静态 Skill

skills/<name>/SKILL.md 包含 name、description、kind frontmatter。diagnostic Skill 向 Master 展示目录，按任务选定后注入 Worker 正文；collaboration Skill 为 Master 提供协作经验。skills_loaded 记录实际注入名称和摘要。

诊断不生成、不改写 Skill，不读取 active_skills，不创建新的进化版本表。旧进化/版本对照脚本仅保留拒绝执行入口和必要的历史统计函数。历史版本通过实验档案以 SQLite mode=ro 浏览。

## 模式、环境与评分

| 模式 | 行为 |
| --- | --- |
| single | 单 Agent 使用诊断工具 |
| fixed | 五类模板中环境可用的专家各执行一次，再汇总；静态调度对照 |
| dynamic | Master 在同一五类池中动态选择/复用，默认关闭显式反馈 |
| feedback | 同一五类池动态调度，默认启用显式反馈 |

四种模式复用模型、工具、环境与图执行器。Cloud-OpsBench 通过 Environment Adapter 接入本地只读工具快照，也支持可信本机 MCP；默认合成环境只验证工程流程。环境上下文不包含标准根因、过程标注或专家轨迹。

标准答案仅由诊断结束后的评测读取，不能进入 Master/Worker。completed 仅表示结构化报告完成，不等于正确；Mock和无独立答案环境标记未评分。积累/验证/最终测试集合保持隔离，最终测试集不得用于专家归纳或调参。

报告格式规范化版本为diagnosis-format-v1。CloudOpsEnvironment从官方全局contracts读取本系统完整的服务/节点/命名空间目录，报告工具同时暴露组件和故障类型枚举，不能用当前案例答案筛选目录。接受大小写、外围空白/引号、app:名称与app/名称等格式差异；裸名称仅在公开目录唯一时补kind。不同kind、不同资源名、Pod后缀、句子、多候选及不同故障机制不做模糊合并。无目录时不推断裸名称的归属。

新会话同时保存规范report与report_original；原始工具请求/模型响应继续留存。单Agent报告仅允许剥离完整JSON的Markdown围栏，不从说明文字中猜测答案。未知或有歧义的组件在有目录的报告工具中拒绝，返回字段错误供模型重新提交。规范化本身不新增模型调用，修正不合法提交的调用仍照常计费记录。

评测主字段component_accuracy/fault_type_accuracy/joint_accuracy采用确定性规范化后的精确匹配，供后续统一奖励协议使用；strict保存原始严格匹配，normalized保留同口径分数，normalization记录前后值、变化、来源及format_only_match。原始拼写从被接受的提交事件提取，避免框架二次校验后丢失。报告和标准答案使用同一固定规则分别规范化；不能根据答案消歧或调整预测。评分缓存含版本，新评分追加而不覆盖旧评分。新旧口径不可直接混成效果提升，旧批次和统计文件本次不重写；RL本身尚未实现。

CLI单例通过evaluation/session.py的evaluate_run在DiagnosisService.run返回后评分，终态已持久化才读取参考。Cloud-OpsBench执行既有评分器，Mock/MCP无参考时明确未评分。评分耗时单独记录，不计作诊断模型Token或修改诊断耗时。EvaluationStore.append的attach_to_session可在同一事务追加评分并更新会话evaluation，检查终态与报告/版本摘要；报告变更则回滚评分写入，保留原诊断。评分计算异常以unavailable保存，不修改诊断status/error/report；存储异常只在命令结果明确告知持久化失败，不假称已入库。基线导出读取同一数据库的评分，不需再次诊断。

## 单机工程约束与验证

Python 3.11、LangChain、LangGraph、Pydantic、asyncio、FastAPI/SSE、React/TypeScript/React Flow、SQLite。核心不依赖 Web，无 Redis/Kafka/Celery 等新增中间件。

验收必须覆盖四模式 Mock、动态角色与静态 Skill 实际注入、自反馈开关、工具权限/缓存、取消/超时、回执修复、用量完整性、长循环与并发隔离，以及网页调试。实际模型效果和训练收益需要单独获得授权后评测，不能由 Mock 结果推断。

参考接口：[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)、[LangChain 模型](https://docs.langchain.com/oss/python/langchain/models)、[LangChain 工具](https://docs.langchain.com/oss/python/langchain/tools)。


## 关键证据保留与报告目标校验（2026-12-24）

TaskResponse新增可选critical_findings与decision_gaps。每项发现明确mechanism、source、quote、assessment和uncertainty，限定单项和列表长度，不能用完整工具输出占满保护区。引文及专家判断仍是非可信观测，不因保留就获得事实认证；不允许通过回执修复替换已有效的关键发现。旧回执兼容，完整保留其不超过2000字符的summary，不从历史答案或事后人工标签生成新发现。长gaps仍有有界摘录和总数，完整原文按run_id读取。

harness/evidence.py从所有已验收attempt构建decision_evidence，保留agent_id/run_id/attempt_id、支持或反驳、完成度及未决项；Agent复用不会覆盖前一任务的反证。Master在工作状态顶层携带该台账，fixed模式汇总Agent也使用台账；该汇总Agent自己的取证轮次不因仅有专家台账就被提前归档。context.prepare_context只对context_provider提供的顶层decision_evidence豁免二次字符串/列表裁剪，工具返回JSON里的同名键没有此权限；系统提示不升级观测为指令。其余背景、历史轮次与工具全文继续按原有完整轮次和结构化摘录策略处理。

默认Master软窗口仍24000字符。保护区不能放进软目标时保留关键事实并记录protected_evidence_chars、protected_state_keys及soft_target_exceeded，而不是静默删掉关键语句；这不是无限保留工具全文，也不是新增Token/调用限额。极端多任务时保护台账仍可能增加上下文，真实成本按既有事件记账。

CloudOpsEnvironment从官方全局root_cause_list_str解析fault_contracts（目标APP/NODE/NAMESPACE及公开定义），report_schema将规范传给模型，并用跨字段校验拒绝fault_type和component类别不匹配。拒绝码fault_target_scope_mismatch；Master可继续按观测重新提交，不自动把node换成某个app。single/fixed最终JSON也经同一校验，不匹配则不接受为有效报告。无契约环境不猜类别，unknown不绑定目标类别。通用机制说明区分忙等/等待、缺参/错误响应及网络性能观测边界，但不按案例ID自动改类型；评分算法和版本不变。

离线脚本scripts/regress_decision_evidence.py只读历史DB、已有验收回执索引及全局公开契约，投影到当前24000字符软窗口并再次用800字符软目标压力检查；不调用模型或官方工具处理器，不重新诊断/重评分，拒绝覆盖导出。结构回归通过不代表真实准确率提升。


## 围绕缺失证据的补查调度（2026-12-24）

新增orchestration/investigation.py的EvidenceRequest，版本evidence-request-v1。Master补查明确missing_evidence、2–5个仍待区分的候选、负责的固定expert_id、1–4项判别查询（真实工具名、arguments、目标/时间窗、每个候选对应的预期outcomes）及if_unavailable。候选/预期不构成观测，不认证语义判断正确；字段/列表有界。新接口不按案例ID、目录或答案生成计划。

首次调查可不填该结构；收集观测后的新建任务、任何assign_task及关联待补查反馈的派发必须提供。程序在Scheduler启动任务前校验结构、实际专家一致性、工具在该专家当前白名单内、参数满足实际注册Schema；失败不占用调度轮次、不创建任务、不关联反馈。只有旧evidence_gap自由文本不足以准入新补查，调度门禁使用结构中的missing_evidence。原有并发、复用、超时和轮次策略保持不变，底层通用Scheduler仍可用于非Master的初始固定任务。

参数未知时可按需调用Master控制工具inspect_diagnostic_tools读取至多4个诊断工具的公开Schema，不执行诊断处理器；不每轮在system中复制全量参数定义。此控制工具在补查action阶段可用，按既有控制调用/模型用量正常记账，不赋予Master诊断工具执行权限。无可用判别工具时可明确unverifiable/execution_blocked关闭，不强制发起无效任务。

Master任务含evidence_request，worker Runtime将其作为独立user任务数据完整传给模型；压缩为该结构预留空间，仍按完整轮次保留专家自身工具历史，不因补查请求存在而当作已覆盖历史。Master工作状态evidence_requests台账也免于二次字符串/列表裁剪。支持、反驳、工具缺项和时间窗限制仍由专家回执及Master反馈核对；当前仅规范派发，不声称自动验证候选语义或每个检查已真正执行。

每次结构化派发保存evidence_request_dispatched事件及attempt中的原请求，并绑定source_feedback_id/source_run_id；反馈保存本次任务的请求。补查执行完仍是awaiting_review，必须按原反馈协议复核后才能关闭父项。CLI新增简短“证据补查：专家·缺什么”进度，不打印参数或整份计划。完整请求、调用、回执和费用入库，基线日志仍按真实并发/控制流记录，不凭空构造新的RL状态转移。

补查指引覆盖对象缺失追查配额/创建限制、特定404核对网关转发、TCP可达不能排除网络性能、内部停顿按能力核查源码；这些是观察支持时的调查方向，不是固定串行流程或新增专家类。未调整静态Skill、评分和标准答案隔离。


## 自反馈的执行与引用复核（2026-12-24）

新增feedback/review.py，协议evidence-review-v1。Scheduler从本次Runtime的tool_requested/tool_finished构建稳定evidence_ref（run/step/call），保存实际参数、返回质量、来源ID、缓存和已有new_observation标志；取消/超时时已返回的部分工具结果仍可复核，已请求但未返回单列unfinished。完整数据在既有运行事件和当前会话观测中，工作索引仅显示至多8项首尾来源/有限引文，更多内容通过read_observation定向查阅。未显示不表示未执行，不读取其它会话或标准答案。

Master的submit_feedback必须提供EvidenceReview：citations引用当前会话实际evidence_ref/quote/claim，并区分observation与inference；有补查计划时checks逐项覆盖check_index，声明answered、answered_alternative、inconclusive、unavailable或not_performed。answered要求同工具、同目标参数的真实可用返回；改用替代证据必须明确说明并引用实际来源。Quote仅允许原文子串（可忽略空白书写差异），伪造引文、跨会话/未知引用、错目标或不完整覆盖在更新反馈前拒绝。工具失败、快照缺失、模糊Connection failed等不能直接算检查已回答。NotFound仅表示对象未找到，空日志仅表示该视图未检出，都不自动证明根因。

review.gap_status与disposition对应：answered→evidence_sufficient、needs_followup→followup、unverifiable→unverifiable、execution_blocked→execution_blocked。partial/blocked/失败任务不能标证据足够。复核阶段允许按需read_observation读原文；既有收敛门禁和资源配置不变，缓存来源不计新独立样本。close_feedback若要声称evidence_sufficient也必须提交同样的引用复核，不能用自由文本关闭绕过；关闭为无法验证/执行阻断仍可明确结束而不强制重试。

已验证只意味着“来源与执行覆盖可核对”，不是程序证明claim、候选比较或因果推断正确。Master仍负责窗口匹配、机制区分与证据权重。索引显示TCP连通不能排除RTT/丢包/HTTP性能、空视图边界和缓存边界，避免把接口能力误当已验证事实。Mock辅助函数只生成合成协议回执，不冒充真实语义评测。

复核保存evidence_review及feedback_review_validated事件。前轮remaining_uncertainties默认继承为inherited_uncertainties，下一轮要去掉问题必须resolved_uncertainties逐项引用可用证据并说明理由；程序只验证引用/覆盖，不认证理由正确。已接受复核的引文与推断标签通过review_decisions进入保护台账，evidence_limits也免于二次裁剪；仍使用软窗口超出标志如实记账，不增加诊断调用/Token限额。

最终报告由程序附加叶子反馈的evidence_limits（原问题、原因、仍未解决事项），无法验证/阻断不能靠最终模型省略而消失；CLI简要显示“证据边界”。已由后续反馈显式解决的历史父项不重复列为当前限制，原复核历史仍保留。自反馈关闭时不强制此协议，也不注入review_requirements；实际工具审计仍可记录。五专家、动态调度、静态Skill、评分与答案隔离保持不变。


## 2026-12-25：真实v2暂停后的上下文交付修复

新v2运行前5例均600秒超时无报告，第6例取消；6例从未调用finish_diagnosis。4例停在review、1例action、取消例execution。主要控制流回归是context.compact在有state时minimum_blocks=0，加上软目标失败后的mandatory只保留prefix，丢掉刚返回的工具轮次；状态摘要无法替代刚读取的原文。重复读又被already_read拒绝，导致复核和格式纠错空转。旧“保留状态、删除最近轮次”的测试预期本身有误，现已纠正。Mock固定动作脚本通过不能证明真实流程会收敛。

修复后最新assistant及其所有并行tool消息始终逐字保留，连错误反馈也不能剪掉。优先归档旧轮次、压缩背景；系统/关键事实/最新轮次仍大于软目标时如实标soft_target_exceeded，不静默删除结果，不引入调用/Token硬限。opspilot/orchestration/state.py提供纯project_state：回执关键正文保留decision_evidence一份；agents、原文索引、审计预览、读取历史、复核引文均转引用。关键复核引文若已有正文则不重复，否则仅追加一份到canonical台账。读取历史仅发最近4条元数据，完整缓存保留在进程和原日志；前后状态不变，投影幂等。

read_observation幂等地返回已读完整缓存，不再将重复读取当错误。工具原文以原始文本摘录返回，避免将JSON序列化字符串再次嵌到excerpt；原始调用/返回照常完整记录。缓存不计新独立样本。

补查协议evidence-request-v2允许短标签outcomes且可省略，不再要求键与候选长句完全相等；候选去重、专家/工具权限和实际参数校验保留。复核evidence-review-v2允许citations只填evidence_ref，程序附对应原文；手写quote若不匹配仍拒绝，但错误直接提示省略quote而非再去读同一页。checks可省略，程序从真实调用推导覆盖；无匹配调用、无可用来源、partial/blocked不得被算证据足够。程序派生覆盖不认证语义因果，gap_status仍是Master声明。旧未决项可用确定性短ID解除；不认识的长文本解除请求不再阻断反馈，保留原缺口并记warning，不能错误清除。

Master系统指引缩短，专家清单仅保留职责/可用权限，移除重复工具介绍。报告Schema仅在已有证据、任务结束且反馈完成时向模型开放，减少未就绪时发送全量分类目录；直接执行的终态权限校验仍保留。固定五专家、动态调度、自反馈、静态Skill、评测算法、600秒超时与原资源策略不变。

离线脚本regress_paused_baseline_context.py重建暂停6会话的291次Master输入，恢复的回执必须同时在当时已完成且原工作视图可知；不读标准答案入上下文，不引入后续事实，不运行模型/工具。所有最新轮次逐字相同，关键证据保留；消息字符统计不是Token或效果估计。引用式迁移探针仅是历史参数兼容性检查，不能宣称模型自主修复或正确率提升。旧baseline-v2库原样保留，源码变化后不得续混；真实实验仍暂停，新实验需用户授权及新库。


### 2026-12-25 单例复测后的协议推进与取证范围

Master启用通用Runtime的terminal_required，普通stop文字不产生成功结果，按continuation_provider的当前阶段继续；成功终态工具才完成，失败/超时/取消仍明确记录。latest tool轮次及后续普通文字一起保护。读取原文改为增量交付（上一轮整页缓存返回规则被替代）：忽略limit变化识别区间重叠，同run同正文只交付一次，合法新页保留；重复末页触发review先复核、反馈成功再开读取的阶段门禁。

Worker每轮看到缺口/执行进度。结构化checks既是查询计划也是执行边界，匹配Schema默认值，查完后回执，不自主扫描新目标；失败是尝试完成而不是证据充分。未查完不得completed，格式修复后仍可回到工具阶段。初查无checks时只对service/service_name参数设置首个服务+任务明确对象的范围，禁止资源表/观测背景隐式授权扫描；扩展交Master决定。固定五专家/权限/自反馈不变，无新增累计Token/调用限额，不修改静态Skill。

验收仅最新单例离线回放与Mock：348测试通过，22次Master输入/42工具返回完整；39次读取中26次去正文、1次增量，最后普通文字退出改为继续。回放对旧动作的字符差异不是实际Token降幅；范围探针不构造缺失计划，不推断真实正确率。详见results/protocol-progress-checks-20261225/SUMMARY.md。历史库不变，旧基线不可续混。


### 2026-12-26 用户确认的调度与取证恢复方案

成功工具数据的入账不依赖任务最终状态：Scheduler统一终结路径按run/step/call幂等保留原文和引用，超时/取消/格式失败仍暴露partial_tool_evidence与实际发现文件，不将失败标成无观测。来源描述512字符上限避免161字符触发整份模型修复；原文不截改、其它约束仍在。

默认取消总补查轮数/初始及单轮任务名额，按空闲并发槽位（默认3）派发；不要求凑数，结构化活动查询完全重叠时拒绝，部分共享通过静态缓存。显式配置数值限制仍可用于对照，规模8、总600秒和子任务独立90秒超时保持。无新证据是进展信号而非全局停止；停滞后阻止全已知静态查询，允许新目标/参数/工具和已发现未读文件。当前计划与权限仍实际验证，角色掩码只表示结构路径。

源码任务允许结果依赖的GetSourceCode参数后绑定：只读取当前ListCodeFiles实际返回同app文件，在静态白名单内动态开放权限，拒绝越界/跨app/未列出路径。不是要求全量扫描，读取相关语句后回执；Master已明确提供实际文件的检查兼容。其它专业范围不放宽。所有派发/反馈/终态提交仍由Master负责。

仅历史只读回归与Mock验收：361测试、6库13会话356条返回保留，超时8→11；三路并发和超时恢复报告通过。没有执行历史缺失查询/新诊断评分，不能据此宣称真实正确率/成本改善。详见results/scheduling-recovery-checks-20261226/SUMMARY.md。


## 2026-12-26：时间上限可关闭，默认不限

RunConfig.timeout/worker_timeout/tool_timeout、AgentSpec.tool_timeout和Settings.llm_timeout均支持None，0/none/off输入归一化为None；正有限秒数仍可配置。默认不设业务deadline；asyncio.timeout(None)保留取消传播。总时限与Worker时限取已配置有限值的最小值，均空时不自行补回90/600秒；Master收集回执工具也不补回隐式等待时限。工具超时传递到所有模式的实际专家，模型SDK/httpx请求明确使用timeout=None。CLI run的--request-timeout（默认None）覆盖旧LLM_TIMEOUT，避免旧.env值使“总时限取消”实际仍被60秒截断。持久化运行配置/模型provenance记录实际None，原批次不追改，不因取消时限添加Token/轮数上限。


## 2026-12-26 当前默认：动态调度，不启用显式自反馈

用户要求默认关闭自反馈，替代早期CLI默认feedback约定。RunConfig与CLI默认dynamic，Master缺省feedback=False；网页初选、新批量计划和两种批量启动器同步。五专家模板、证据请求、并发/复用、静态Skill和报告证据校验不变；关闭时不注册submit_feedback/close_feedback、不设置反馈阶段门禁，继续支持按缺口补查。反馈模式与explicit_feedback覆盖保留，离线回放按历史配置恢复开关。当前运行任务与历史清单不追改；新模式新建结果库，授权复用的历史成功行保留来源/模式并单独统计。


## 2026-12-26 后续：目标驱动的证据请求v3

用户授权放松Master对工具步骤/参数的预先绑定，修复源码完成判定与回执。evidence_request可选，缺失时补查从完整task/evidence_gap生成短目标台账；expert_id仍由固定五模板决定。candidates/checks可选，checks仅建议，不预校验其参数或缩小工具集合；实际调用仍经ToolRegistry白名单/Schema/超时/缓存，任务对象扩展须Master明确授权。计划中的未知元字段不授予权限，忽略；不存在或越权工具仍拒绝。

移除按attempted_checks数量强制重启执行的门禁；改为实际观测完成边界：无成功返回、源码仅列文件未读正文时保守partial，保留证据及缺口，不驱动固定重读循环。ListCodeFiles自然语言依赖可绑定到实际列出的同app读取；绑定仅作执行审计，不证明所有语义目标已解决。静态缓存内的已读源码可再引用，权限/参数检查依旧执行。显式反馈对v3以真实引用与语义缺口复核，建议checks未覆盖不会单独触发补查；历史v2数据不改写。

回执先确定性恢复一个JSON对象的传输包装；只归一化字符串外转义空白，严格验证业务字段，多个对象拒绝猜选。修复仍不能执行工具，锁定已有效字段；至少两次修复且相同错误字段/类型连续不变时以receipt_repair_stalled结束当前专家并保留原始工具证据，交Master处理缺口。没有新增总Token、Agent轮数或时间限额。
