# OpsPilot 设计基线

本文整理用户交接方案，描述目标设计；已实现范围以 PROGRESS.md 为准。

## 背景与目标
硕士课题：《基于自反馈与自进化机制的多智能体微服务故障排查系统设计与实现》。
项目用于论文工程验证及 Agent 岗位展示。仓库：https://github.com/jiashucao/OpsPilot 。
用户输入故障描述，系统规划、动态创建专业子 Agent、调用诊断工具收集证据、根据反馈调整策略，输出根因诊断报告，并从历史轨迹及评测反馈积累 Skill。
以工程实现为主，不进行模型参数训练，暂不引入强化学习或联邦学习。

## 动态创建与调度
采用 Star 星状拓扑，由 Master 统一规划和调度。所有 Agent 复用统一 Runtime，不预设 Metric/Log 等固定专业类。
Master 在运行时配置 Role/Name、System Prompt、Task、Tools、Skills、Context、Execution Budget。
AgentSpec 与 AgentTask 分离，已创建 Agent 可接收新任务。
调度 Function Calling 包括 spawn_agent、assign_task、list_agents、wait_agents、cancel_task、terminate_agent、finish_diagnosis；这些是目标接口，尚非已实现 API。
Master 做智能决策，Scheduler 通过 asyncio 实现确定性执行、并发、生命周期、超时、取消、任务复用及回收。
子 Agent 通过 Master 和 Shared State 共享证据，不直接通信；第一版不引入复杂 DAG 引擎。

## 任务内自反馈
参考 MARBLE 的 Cognitive Self-Evolving Planning。
流程为 Hypothesis → Expectation → Execution → Observation → Feedback → Reflection → Replanning。
Master 分配任务时给出假设、预期观测及进展，执行后将实际观测和证据与预期对比，再调整假设、计划、Agent 数量与协作方式。
状态为 SUPPORTED、CONTRADICTED、INCONCLUSIVE、EXECUTION_FAILED。
Feedback Controller 组织上下文、状态与流程，Master 完成语义分析，不设独立 Feedback Agent。
机制须能单独关闭以做消融；仅使用实际环境观测，严禁引入 Benchmark 标准答案。

## 跨任务 Skill 自进化
实现前必须阅读本地 `/Users/jiashucao/code/EvoAgent` 的 Runtime、Skill 管理、演化、版本评测、激活及回滚源码；当前阶段尚未开展这项阅读。
Diagnostic Skill 记录具体场景诊断方法、工具经验和证据验证条件。
Collaboration Skill 记录分工、角色创建、并发调度和协同经验。
以 SKILL.md 为载体并渐进加载。
流程：收集历史轨迹 → 获取结果/过程评测反馈 → 分析成功与失败 → 提取复用经验 → 生成或修改候选 → 独立验证集比较新旧版 → 激活合格版本、拒绝不合格版本 → 保留历史及回滚。
Evolution Agent 只能提交候选，不能直接激活。V1 批量进化与手动触发结合，仅允许演化 Markdown 内容，不能修改源码及工具实现。

## 轻量 Harness
自行实现，不依赖重型 Agent 框架。Master、Sub、Evolution 复用通用 ReAct Loop。

| 模块 | 职责 |
| --- | --- |
| LLM Client | 异步调用、Function Calling、Token Usage、超时与重试 |
| Runtime / AgentSpec / AgentTask / AgentState | 执行循环、配置、任务上下文和运行状态 |
| Tool Registry / MCP Client | 本地与 MCP 工具注册、权限检查、执行与外部接入 |
| Context Manager / Skill Loader | 上下文构建隔离压缩、技能发现与按需加载 |
| Session Manager / Event Recorder | 会话与完整结构化轨迹 |
| Budget Manager | 全局与单 Agent 预算 |

核心不依赖 Web，支持独立 CLI 和批量实验。早期事件记录为可视化、评测及演化提供基础。

## 环境与评测
主基准 Cloud-OpsBench：
- https://github.com/LLM4Ops/Cloud-OpsBench
- https://huggingface.co/datasets/LLM4Ops/Cloud-OpsBench
- 预期本地路径 `/Users/jiashucao/code/Cloud-OpsBench`，交接时下载未完成。

交接描述的数据包括 metadata.json（描述及答案）、tool_cache.json（缓存结果）、raw_data、process-label、golden-trajectory。以上待接入时核对，不能当作已验证接口。
使用 Environment Adapter 隔离 Benchmark；先用 Mock LLM/Tool 开发，不因下载阻塞，不反复尝试下载大型仓库。
接入前实际核对官方源码、诊断工具接口、MCP 支持和评测格式。RCAEval 可作后续辅助集。

| 模式 | 功能 |
| --- | --- |
| Baseline 1 | 单 Agent |
| Baseline 2 | 固定角色与固定流程多 Agent |
| Baseline 3 | 动态多 Agent，无显式自反馈 |
| Baseline 4 | 动态多 Agent + 任务内自反馈 |
| OpsPilot | 动态多 Agent + 自反馈 + Skill 自进化 |

通过配置切换，复用同一系统。统一模型、工具环境、案例、资源预算。
指标：组件定位、故障类型及联合准确率，诊断里程碑，Token、模型/工具调用、耗时、Agent 创建数与峰值并发，Skill 更新前后性能。
严格区分经验积累集、Skill 验证集及最终测试集。标准答案仅评测模块可访问，积累集评测反馈可用于演化，最终测试集禁止参与演化。

## 技术与目录
Python 3.11、OpenAI Compatible SDK、Pydantic/Settings、asyncio、MCP、FastAPI、React/TypeScript、React Flow、SSE、SQLite、Markdown、Pytest、Ruff。
V1 单机，不引入 Redis/Kafka/Celery/MySQL。
目标后端目录为 opspilot 下 harness、orchestration、state、feedback、evolution、environments、evaluation、persistence、api、prompts，以及 config.py、cli.py。
根目录逐步加入 frontend、skills、configs、tests、scripts、docs、pyproject.toml、.env.example、.gitignore、README.md，不批量生成空模块。

## 阶段计划与验收
目标 2027-01-09 前交付可运行、展示、评测的 V1；大规模论文实验后续继续。
1. 第一周：Harness 与单 Agent 基线。当前子阶段先验收 LLM 普通调用、工具调用及 Usage Mock 测试和配置文档。
2. 第二周：Master、动态子 Agent、异步调度及自反馈。验收并发、复用、超时取消、反馈开关。
3. 第三周：Skill 演化、版本管理及回归评测。验收独立验证门禁、拒绝激活及回滚。
4. 第四周：FastAPI、前端可视化、初步对照实验及交付。验收端到端演示和可复现实验。

参考 MARBLE https://github.com/ulab-uiuc/MARBLE 、本地 EvoAgent、Cloud-OpsBench；学习借鉴，不将开源项目改名作为本项目。

## 当前落地范围（2026-12-11）

LLM Client 和最小单 Agent Runtime 已实现，支持本地异步工具注册、Agent 白名单、参数校验、工具超时、最大模型调用轮数及内存事件记录。
这里只是基础闭环：动态多 Agent、显式自反馈、Skill 演化、完整资源预算、持久化和 Benchmark 评测仍属目标设计，不能视为已有能力。具体结果见 PROGRESS.md。
Cloud-OpsBench 已由用户手动下载并解压到上述本地路径；数据准备不再阻塞，但接口接入仍需源码核对。

## V1 工程落地更新（2026-12-13）

用户已授权完成 V1。当前实现覆盖通用 Runtime、Star 动态调度、自反馈、Markdown 候选演化与独立验证门禁、SQLite 事件/会话、CLI、Cloud-OpsBench 官方工具与过程评测适配、MCP HTTP/stdio、FastAPI/SSE 及 React Flow 本地展示。
这取代前文“尚未实现”的历史阶段描述。当前功能、实测结果与已知限制以 PROGRESS.md 为准。
暂无真实模型效果或论文实验数据；候选版本测试中的合成评分仅验证门禁。
