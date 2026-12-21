# OpsPilot 设计基线

2026-12-21 更新。用户已明确授权采用 LangChain + LangGraph，替代原先“不使用 Agent 框架”的约束；已移除 Skill 自动进化。当前功能与验收记录以 PROGRESS.md 最新条目为准。

## 目标与边界

OpsPilot 是多 Agent 微服务故障诊断系统，支持 CLI、本地网页和批量评测。当前保留动态创建 Agent、Star 协作、任务内自反馈和静态 Skill。RL 调度仍属于后续研究，本次不实现或训练。

默认 Mock，真实 API 必须显式启用。历史实验继续暂停；不迁移、覆盖或删除既有数据库、候选版本、快照、轨迹及报告。新核心代码不能混入旧配对实验。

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

图未配置节点重试、Checkpoint 或持久化恢复。默认不使用 LangGraph 的25次图步限制；显式设置的业务限额、600秒总超时、独立 Worker 超时和手动取消仍生效。服务重启不自动重新调用模型。

## LangChain 接口与本地轨迹

LLMClient 使用 ChatOpenAI.bind_tools / ainvoke，LangChain 消息在适配边界转换为原有本地 LLMResponse，保留现有 Mock、用量统计和历史 JSON 事件协议。兼容服务沿用 Chat Completions；输出限制仍通过实际 HTTP body 的 max_tokens 传递。缺失用量标记不完整，无效工具参数保留供工具层反馈；适配层不叠加自动重试。

工具以 StructuredTool 暴露 schema 并异步调用，业务白名单、Pydantic/JSON Schema校验、超时、ToolRejected和静态快照缓存继续由 ToolRegistry 管理。MCP 的诊断工具经同一入口执行。

所有执行显式关闭 LangSmith 云追踪，事件写入本地 SQLite。run_started 保存运行引擎与图节点；事件新增 graph_node，不改写历史轨迹。前端“诊断调试面板 → 运行图”显示本次实际节点及结果；旧轨迹没有节点信息时明确提示缺失。

## 动态多 Agent 与自反馈

采用 Star 拓扑。Master 动态选择角色名称、Prompt、任务、工具及相关 Skill，不写固定专业 Agent 类。已创建 Agent 可通过 assign_task 复用；子 Agent 不持有调度工具、不直接通信。

Scheduler 保留确定性的准入策略、并发、生命周期、超时、取消及回收。它不替代模型决定根因；每个实际任务交给通用 LangGraph 执行。静态缓存以校验后的工具名/参数为键，只在单次诊断内复用明确静态的成功观测，并标记来源，避免伪装为独立证据。

任务内自反馈流程为 Hypothesis → Expectation → Execution → Observation → Reflection → Replanning。状态为 SUPPORTED、CONTRADICTED、INCONCLUSIVE、EXECUTION_FAILED。Master 完成语义分析，FeedbackController 管理阶段和缺口闭合；反馈可独立开关，仅依据实际环境观测。

## 静态 Skill

skills/<name>/SKILL.md 包含 name、description、kind frontmatter。diagnostic Skill 向 Master 展示目录，按任务选定后注入 Worker 正文；collaboration Skill 为 Master 提供协作经验。skills_loaded 记录实际注入名称和摘要。

诊断不生成、不改写 Skill，不读取 active_skills，不创建新的进化版本表。旧进化/版本对照脚本仅保留拒绝执行入口和必要的历史统计函数。历史版本通过实验档案以 SQLite mode=ro 浏览。

## 模式、环境与评分

| 模式 | 行为 |
| --- | --- |
| single | 单 Agent 使用诊断工具 |
| fixed | 两个固定角色执行，再汇总 |
| dynamic | Master 动态创建/分配 Agent，默认不启用显式反馈 |
| feedback | 动态多 Agent，默认启用显式反馈 |

四种模式复用模型、工具、环境与图执行器。Cloud-OpsBench 通过 Environment Adapter 接入本地只读工具快照，也支持可信本机 MCP；默认合成环境只验证工程流程。环境上下文不包含标准根因、过程标注或专家轨迹。

标准答案仅由诊断结束后的评测读取，不能进入 Master/Worker。completed 仅表示结构化报告完成，不等于正确；Mock和无独立答案环境标记未评分。积累/验证/最终测试集合保持隔离，最终测试集不得用于专家归纳或调参。

## 单机工程约束与验证

Python 3.11、LangChain、LangGraph、Pydantic、asyncio、FastAPI/SSE、React/TypeScript/React Flow、SQLite。核心不依赖 Web，无 Redis/Kafka/Celery 等新增中间件。

验收必须覆盖四模式 Mock、动态角色与静态 Skill 实际注入、自反馈开关、工具权限/缓存、取消/超时、回执修复、用量完整性、长循环与并发隔离，以及网页调试。实际模型效果和训练收益需要单独获得授权后评测，不能由 Mock 结果推断。

参考接口：[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)、[LangChain 模型](https://docs.langchain.com/oss/python/langchain/models)、[LangChain 工具](https://docs.langchain.com/oss/python/langchain/tools)。
