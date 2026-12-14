# 参考源码核对记录

核对日期：2026-12-13。均只读本地目录，未复制业务实现或修改参考仓库。

## EvoAgent

已实际阅读：
- `evoagent/runtime.py`：工具契约、预算异常、确定性运行时与模型行为分离。
- `evoagent/agentic_core.py`：Lead/worker 工具循环、角色授权、上下文与执行账本的使用；该项目有固定评审角色，OpsPilot 不采用固定专业 Agent 类。
- `evoagent/skills.py`：SKILL.md frontmatter、大小与路径约束、目录元数据、runtime_entry、按需资源读取。
- `evoagent/skill_evolution.py`：SkillEvolutionEngine.build_candidate_artifact、propose/_propose、validation/holdout 门禁、版本保存、rollback。

OpsPilot 借鉴：候选与激活分离、Markdown 载体、版本不可变、独立验证、历史回滚、工具与模型决策分离。
差异：诊断场景、asyncio 动态 Star 调度；第一版只演化单个 Markdown，不演化可执行包；验证采用每例联合准确率不回退且均值严格提升的保守门禁。无 holdout 进化反馈路径，最终测试集完全排除。

## Cloud-OpsBench

已核对：
- `agents/cloudops_agent/tools/cloudops.py`：`create_k8s_tools(case_path, system, fault_category)` 返回 SimpleTool，包含 name/description/args_schema/_run；无参数工具的 args_schema 可为 None。
- `agents/cloudops_agent/tools/snapshot.py`：从 tool_cache.json 和 raw_data/logs.json 查询观测；没有读取 metadata.result。
- `cloudopsbench_mcp/server.py`：官方服务是 Streamable HTTP `/mcp`，不是 stdio；boutique 为 12 工具，train-ticket 为 10 工具。支持 CLOUDOPSBENCH_CASE_PATH、FAULT_CATEGORY、TRACE_PATH、MCP_PORT 等配置。
- metadata.json：query 与 result（fault_taxonomy、fault_object、root_cause）。只有 evaluation 模块读取 metadata 并只向诊断侧提供 query。
- process-label 中 milestone.json 和 `evaluation_utils/schema.py`、io.py、evaluator.py：官方里程碑/证据顺序评测。

OpsPilot 环境适配器加载官方工具，不重新发明缓存查询规则；评测复用官方 evaluate_trajectory。
组件与类型采用字符串严格匹配：component 对应 fault_object、fault_type 对应 root_cause。当前没有语义评判或别名归一化，故该分数是保守的 exact-match 指标。

已验证：本地一份快照的 GetResources 调用；空轨迹与官方专家轨迹的评测；启动官方 HTTP MCP 并注册 12 个工具、成功调用 GetResources。上述不包含真实模型诊断。

MARBLE：当前仅使用用户给出的 Hypothesis → Expectation → Observation → Feedback → Reflection → Replanning 设计基线，未声称复现论文实验或直接使用其代码。
