# EvoAgent 自进化源码复核（2026-12-15）

本轮实际只读检查 `/Users/jiashucao/code/EvoAgent` 源码、调用处和测试内容；未修改该项目，未运行其测试、服务或真实模型。以下是实现事实，不是性能验证结果。OpsPilot 正在运行的24次实验未因此改代码或配置。

## 三条不同链路

### 1. 历史记忆召回：下次能想起

`service.py:record_feedback` 接收已完成审查任务的 `false_positive/missed_issue/bad_fix/accepted` 反馈，写入 failure_cases，同时调用 `memory.remember_feedback` 保存语义记忆。`memory.py:consolidate_task` 还会把任务摘要存为 episodic 记忆。

`agentic_core.py:_review_with_context` 为新任务构造 memory_query，调用 MemoryManager.recall，再把 recalled_memory 放入 Lead/worker 上下文。召回按租户和仓库隔离，使用关键词覆盖、特异度、重要性和顺序项排序，默认最多6条。这里没有向量训练，也没有先做Skill版本回放门禁。持久化与召回本身不等于经验正确或已泛化。

### 2. SKILL.md 版本进化：确认的反馈变成技能

主调用链：

`API /v1/skill-evolution/auto → SkillEvolutionEngine.auto_propose → propose/_propose → AgentSkillReplayReviewer → RegressionEvaluator → save_skill_artifact → reload_skills → _active_agent_skills`

- auto_propose读取最多100条未解决反馈，基于当前激活artifact（没有则使用默认Skill）构造候选。
- missed_issue：提取rule_id、严重级别和具体证据；证据缺失时按原任务diff的path/line定位新增行。仅接受非空、单行、最多240字符的证据；在SKILL.md末尾添加带 `evoagent:learned:<rule_id>:start/end` 标记的指导块，同rule_id不重复添加。
- false_positive：删除该rule_id已存在的learned块；若误报来自原有正文而没有learned块，该自动路径不会自行重写正文。
- accepted和bad_fix不会在此Skill自动生成路径直接转为新的指导。没有可用修改信号则deferred。
- 这条自动Skill路径主要是确定性的Markdown模板增删，不是通用LLM自主总结所有轨迹。人工/外部生成的完整Skill候选可走 `/v1/skill-evolution/propose`，同样必须过门禁。

例如测试中的真实代码路径示例：漏掉 `dangerous_call(data)` → 反馈含rule_id和新增行证据 → 候选新增“遇到等价新增行为时核对仓库上下文、引用变更行、说明影响并给修复/回归测试”的指导块 → 回放 → 通过后激活 → 下一任务选中该Skill才使用。此示例来自Fake客户端测试，不能当成真实模型准确率提升证据。

### 3. LLM分析失败并提出提示词候选

`service.py` 分别构造 EvolutionEngine 和 SkillEvolutionEngine。前者的 `auto_propose` 调用 `RootCauseEvolutionGenerator.generate`（evolution_v2.py），让LLM聚类失败、分析原因、提出prompt_additions、few-shot、委派规则、工具选择策略和预算参数；禁止候选修改生产源码。

生成器把prompt_additions拼入candidate_prompt，并保存完整结构化候选。正常生成路径以activation_policy=shadow进入评测；通过后是shadow_ready，而非直接activated。后续激活的结构化配置由service加载，注入AgenticReviewer的Structured runtime policy；budget_parameters另有按角色读取与范围约束。不能把“生成了候选”当成“已上线”。

## 新旧版本怎样比较

Skill `_propose` 在相同validation和holdout案例上分别运行基线artifact与候选artifact，共四组回放。AgentSkillReplayReviewer使用产品的AgenticReviewer Lead/worker流程，注入待评估Skill，不只是搜索Markdown关键词。评测统计precision、recall、F1、严重性、高严重问题召回、干净案例准确率与执行成功率。

默认至少3条validation、2条holdout，validation复合score至少提升0.01，受保护指标默认不允许回退，四组回放不能有执行错误；门禁全部通过才activated。数据/模型不足则deferred，评分不满足则rejected；候选依然保存供审计。Skill和Prompt进化的激活政策不同，不能混淆。

这些是源码默认值，并不证明样本量足够或提升有统计显著性。反复使用holdout作版本选择也不等于从未参与选择的最终测试集；OpsPilot不能把最终测试集拿来作每次激活门禁。

## 保存、加载与回滚

- store.py:save_skill_artifact保存完整artifact JSON、版本号、父激活版本、SHA256、得分与active标志；旧版本内容保留，切换激活指针。
- SkillEvolutionEngine.rollback调用activate_skill_artifact；正常API回滚路径只允许当前激活或有历史activated评测记录的版本，拒绝直接激活未通过候选。
- `_active_agent_skills`先加载磁盘Skill，再由本租户数据库激活版本覆盖同名条目。
- Lead先看到catalog_entry（名称和描述），按任务选择；worker只得到选中Skill的runtime_entry正文；附属资源经read_skill_resource按需读取，且仅能读取本次选择的Skill资源。allowed-tools只缩小角色已有工具权限。
- 源码底层store存在activate参数供可信内部代码使用，不能把正常API路径门禁描述成数据库层不可绕过的绝对保证。

## Runtime 与测试边界

runtime.py:AgentRuntime是有步骤/超时、取消、重试、checkpoint与事件的节点图执行器；agentic_core.py编排Lead、worker、critic及Skill注入。它有固定角色和线程池等设计，OpsPilot采用动态角色与asyncio，应借鉴分层而不是照搬。

已阅读test_skill_evolution.py中候选回放激活、反馈生成SKILL.md、租户隔离、覆盖磁盘与Skill注入的测试；其中SkillAwareClient为Fake。没有在本轮运行这些测试，也不据其断言真实进化有效。

## OpsPilot可借鉴的部分

1. 将历史轨迹/原始反馈与经验证的Skill分开；记忆召回和技能进化分别控制。
2. 将候选生成与评测激活分离，保存版本、父版本、内容摘要、差异与回放结果。EvoAgent在没有数据库激活版本时使用empty_artifact作为评测基线；若要覆盖已有同名磁盘Skill，需要额外保证比较的是实际运行的旧版本，不能把空模板误当成现有技能。
3. Diagnostic Skill提炼故障判别条件；Collaboration Skill提炼分工、权限和补查策略。泛化程度必须靠独立案例验证，不能只记住某个case答案。
4. 保留渐进加载；候选生成者没有直接激活能力；OpsPilot V1仅允许Markdown，不照搬任意附属文本配置或预算演化。
5. 积累集提供经验，Skill验证集负责选择，最终测试集不参与候选生成、调参或每轮激活。

主要源码入口：service.py:record_feedback/_active_agent_skills，memory.py:remember_feedback/recall，skill_evolution.py:auto_propose/_propose/rollback，evolution_v2.py:generate，store.py:save_skill_artifact/activate_skill_artifact，agentic_core.py:_review_with_context/_register_skill_resource_tool。
