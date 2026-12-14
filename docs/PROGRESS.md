# OpsPilot 开发进度与交接

更新时间：2026-12-13。用户已明确授权直接完成既定 V1，普通实现无需逐阶段确认。
工作目录 `/Users/jiashucao/code/OpsPilot`，conda `opspilot`，Python 3.11.18。保留原未提交内容；未提交、未推送、未调用真实模型 API。

## 当前交付范围

工程 V1 的诊断、调度、反馈、演化门禁、持久化、CLI 与本地展示链路已实现。真实模型在 Cloud-OpsBench 上的诊断效果、Skill 性能提升和论文实验尚未验证，不以合成演示代替这些结果。

| 模块 | 实现与验收 |
| --- | --- |
| LLM Client | 异步 Chat Completions、Function Calling、Usage、超时重试、连接关闭、配置/密钥保护；Mock 测试 |
| 通用 Runtime | 配置/任务分离、工具闭环、权限/参数/超时、任务隔离、每 Agent 轮数/Token 软限制、完整工具块裁剪 |
| 动态调度 | Master 的 spawn/assign/list/wait/cancel/terminate/finish 工具；asyncio 信号量、创建限制、任务复用、超时、取消与回收 |
| 共享状态 | Scheduler 收集子 Agent 观测与结果，仅向 Master 暴露；子 Agent 不持有调度工具 |
| 自反馈 | 显式假设/预期→执行结果→四态反馈/反思/重规划；可独立关闭；不读取评测答案 |
| Budget | 全局模型/工具调用准入计数、返回后 Token 统计及未知用量标记、每 Agent 与诊断总时限 |
| SQLite | 逐事件提交、完整模型请求/回复与工具观测、会话/报告/指标、查询历史、SSE 游标、进程重启中断标记 |
| 技能 | Diagnostic/Collaboration SKILL.md、目录发现/按需正文加载、候选版本不可变、当前版本、评测门禁及回滚 |
| 演化 | 统一 Runtime 分析积累集轨迹/评测反馈，仅提交 Markdown；独立验证新旧版本，逐例非回退且总分严格提升才能激活 |
| 数据隔离 | 三集合清单互斥；同一实验数据库的案例归属不可改；验证/最终测试轨迹禁止参与候选生成 |
| 环境 | 合成环境；官方 Cloud-OpsBench 工具工厂适配；stdio/HTTP MCP 客户端 |
| 评测 | evaluation 独占答案/标注读取，官方过程评测、严格组件/类型/联合匹配及资源汇总；五模式统一配置 |
| CLI | run/sessions/events/skills/evolve/validate-skill/rollback/benchmark/serve |
| API/前端 | FastAPI、SSE、React/TS、React Flow、取消/历史/报告/反馈/轨迹/版本与回滚；默认禁用真实 API |

## 本次新增调用链

`CLI/API → DiagnosisService → 配置模式 → BudgetedModel → Master/AgentRuntime → Tool Registry/Scheduler → 环境观测 → Feedback → 结构化报告 → SQLite → SSE/React`

`积累集会话 → Evolution Runtime → 提交候选 → 验证集基线/候选重跑 → 激活或拒绝 → 历史回滚`

## 实际验证记录

- 后端 55 项测试通过（其中本地官方数据存在才执行的测试在本机实际执行，未跳过）。
- 五种模式均运行过 Mock 闭环并持久化报告；Mock 的 Token 数是预设值，不是模型计费数据。
- 调度测试实际达到峰值并发 2，验证忙碌拒绝、Agent 复用、取消与回收。
- 反馈前置条件、预算/超时、SQLite 重开恢复、数据集不可重标记、版本激活/拒绝/回滚均有自动化测试。
- 本地官方 `boutique/admission/1` 的 GetResources 工具成功返回观测。
- 官方空轨迹评测及专家 path1 轨迹映射到官方里程碑评测器，测试通过；不代表本系统生成了专家轨迹。
- 实际启动官方 HTTP MCP，注册 12 个工具并成功调用 GetResources。SDK 2.3 使用 input_schema/is_error 字段，已按本地实际接口适配。
- 前端 TypeScript 检查和 Vite 生产构建通过。
- Playwright 使用本机 Google Chrome，验证 Mock 诊断、报告/反馈/轨迹、刷新历史恢复、移动端无横向溢出；浏览器无 pageerror。截图保存项目 results 下。
- Ruff 及最终完整回归结果见本文件末尾。

## 参考阅读

已实际阅读 EvoAgent runtime.py、agentic_core.py、skills.py、skill_evolution.py 中运行时、技能与版本激活/回滚路径；以及官方 Cloud-OpsBench 工具、快照、MCP 与过程评测代码。详见 REFERENCE_REVIEW.md。

Cloud-OpsBench 归档已在前一阶段由用户授权解压到 `/Users/jiashucao/code/Cloud-OpsBench`。读取参考项目时禁用 Python 字节码写入，不修改外部项目。

## 运行方式

见根目录 README。推荐先执行 `opspilot run --mode feedback`，再 `opspilot serve` 打开本地控制台。独立实验使用 `--db results/experiment.sqlite3`。前端需先构建，dev 模式用 Vite 代理。

## 明确限制与后续实证工作

- 未做真实模型请求、Cloud-OpsBench 批量诊断或论文对照实验；尚无准确率、真实 Token 成本或 Skill 性能提升结论。
- 默认 Mock 是确定性脚本，不理解任意故障输入。真实调用必须由用户显式启用。
- Token 是返回后软预算；并发在途请求可能超限。模型/工具次数严格准入；SQLite 仍为同步短事务。
- 上下文采用字符阈值与完整工具块裁剪，不是模型摘要。单条最新观测过大时终止而非破坏工具配对。
- 核心返回类型仍部分依赖 OpenAI SDK。当前版本范围针对本机实际 SDK，未验证所有兼容提供方。
- 组件/类型 exact-match 不做语义同义匹配；过程评分使用官方实现。
- 当前版本门禁保守、样本清单仅演示格式；论文实验需要更大的独立划分、重复试验和随机种子策略。
- 事件不是可执行检查点；重启标记 interrupted，无断点恢复。单机单服务进程，不用于共享数据库多服务部署。
- 工具白名单不是 OS 沙箱；本地工具、官方源码和 MCP 服务配置必须可信。外部观测如含敏感信息需脱敏。
- 没有认证/多租户/公网发布，不增加 Redis、Kafka、Celery 等中间件。

## 最终回归（2026-12-13）

- `pytest -q`：55 passed，包含 Boutique 12 工具 / Train-Ticket 10 工具的本地适配验证。
- `ruff check .`、`ruff format --check opspilot tests scripts`：通过（35 个文件）。
- `pip check`：No broken requirements found。
- `npm run build --prefix frontend`：TypeScript 与 Vite 生产构建通过。
- Playwright：1 个端到端测试通过，覆盖报告/反馈/轨迹/历史恢复和移动端，未发生浏览器 pageerror。
- 独立 CLI 数据库下五模式全部 completed；固定/动态/反馈/演化模式均实际创建 2 个 Agent、Mock 峰值并发 2；演化模式持久化 48 条事件。
- CLI 积累集轨迹 → evolve 成功提交候选 v1，未验证时激活数保持 0。
- Evolution 输入有界：最近 6 条积累轨迹、每条最多 8 个观测摘要，摘要明确为截取；完整事件仍留在 SQLite。

所有调用模型的验证均使用 Mock，未调用真实 API、未生成真实 Benchmark 成绩。默认本地服务只允许 Mock。

## 自反馈专项验收（2026-12-13）

用户要求专项测试自反馈；本次未调用真实 API，未修改生产逻辑。
新增 tests/test_feedback.py：10 项专项检查通过，全量回归 65 项通过，Ruff 检查通过。
覆盖四种反馈状态、失败执行不能冒充支持/反驳/不确定的观测、禁用反馈、无反馈禁止提前结束、反证后复用 Agent 重分配、两次反馈快照独立持久化及消融时不暴露反馈工具。

实际重规划流程：CPU 饱和假设（期望 >90%）→ 合成工具观测 CPU=12%、连接满载 → CONTRADICTED → 复用 investigator 检查连接日志 → 观测 connection pool exhausted → SUPPORTED → 报告。
Master 的语义判断由专项脚本预设，子 Agent 查询真实执行 Mock Tool；该验证证明控制链路与数据传递，不证明真实 LLM 自主反思能力。

已将一份专项演示写入默认会话数据库，ID：ed0bf44e287043588da1de8a39919aff。页面刷新历史后可查看“自反馈专项演示”任务。完整专项输出位于 results/feedback-validation.json（Git 忽略）。

## 真实模型自反馈测试（2026-12-13）

在用户明确授权后实际调用 deepseek-flash，使用合成观测进行两轮有界测试；不是 Cloud-OpsBench 实验。
两轮均出现反证、反思和实际重分配，但最终因 model_budget_exhausted 失败，无最终报告。累计 API 返回用量 85,874 Token。
第一轮后减少反馈回传的重复观测、要求子 Agent 简短回复，并修正合成 database 与 checkout 观测无差异的问题；新增测试后 67 项回归通过。
第二轮还发现 assign_task 的 tools 额外字段被正确拒绝，但错误反馈过于笼统；上下文膨胀和复合假设的状态歧义仍需修正。已停止追加真实调用。
详情见 REAL_MODEL_TEST.md。此前“未调用真实 API”是历史阶段描述；当前已做上述真实测试，但尚无端到端通过或真实 Benchmark 性能结论。

## 上下文膨胀修正（2026-12-13）

针对真实测试失败，用户要求修正上下文管理。本轮没有调用真实 API。
原实现仅在 80,000 字符阈值裁剪完整旧轮次，无法控制 wait/list/反馈带来的重复内容与累计用量。
现在 Master 使用结构化工作状态（Agent 状态、当前假设/预期、有界证据、最近反馈及假设结局索引）+ 最近一轮完整 assistant/tool 对话。旧对话不再累积发送，原始响应与工具结果仍在内存结果和 SQLite 归档。
wait_agents 只返回有界答案摘录，list_agents 不再返回完整配置/任务/所有观测。Master 的工具目录仅含名称/简短描述，诊断工具的完整参数 Schema 仍由子 Agent 获得。read_observation 只允许按当前诊断 run_id 分页读取完整观测，不能读取其他会话或任意路径。
参数错误现在返回字段名、错误类型及允许字段，不回显输入值、异常正文或凭据。finish_diagnosis 成功后 Runtime 直接结束，避免为结束语再调用一次模型；失败则允许继续修正。
提示词要求单命题假设，避免以“子命题成立”误用整体 SUPPORTED；该约束仍不是程序对语义正确性的独立证明。

新增 tests/test_context_management.py，包含完整工具配对、归档保留、状态保留、字段级错误、终止工具、分页权限及已存真实轨迹重放。全量 76 项通过；Ruff 与格式检查通过。
离线投影重放（只使用各请求当时已经产生的信息）：
- 第一轮实际历史请求消息体累计 76,791 字符 → 40,799 字符，下降约 47%。
- 第二轮 69,918 → 58,830，下降约 16%。
- 两组均无工作上下文溢出。
这些是 JSON 消息体字符量，不包含 tools 参数 Schema，不是新 API Token 统计或真实效果验证。
复现：`python scripts/replay_context.py SESSION_ID`；结果位于 results/context-replay.json。
真实模型预算内收敛、报告生成和反馈语义仍待再次实测，不能将本次离线通过写成真实端到端通过。

## 新上下文策略的真实复测（2026-12-13）

用户授权后调用 deepseek-flash 一轮，保持 40,000 Token 软预算。
Session defc9a5e4e384420b54a19d48a1863b5：16 次模型调用、23 次工具调用、44,491 Token、32.733 秒；创建 4 个 Agent，峰值并发 2。
模型反驳 CPU 假设，并新建角色检查连接池，反馈为 2 个 CONTRADICTED、2 个 INCONCLUSIVE。出现 4 次不支持服务名查询。最终仍是 model_budget_exhausted，无报告，未通过真实端到端验证；停止追加费用。
Master 与子 Agent 的输入 Token 分别 26,753 与 8,652，输出分别 5,054 与 4,032。需要进一步处理剩余预算告知、调查分支准入与报告收敛，不能将离线上下文缩小等同于真实成功。详见 REAL_MODEL_TEST.md。

## 提高预算真实复测通过（2026-12-13）

用户要求仅提高预算再次测试：全局软预算由 40,000 改为 100,000 Token，其他配置不变。
Session 461d7d3f3bfe4d4f8c4c5348935d647e 实际 completed，生成 checkout 连接池耗尽报告；用量 52,061 Token、17 次模型调用、22 次工具调用、32.451 秒；创建 4 个 Agent、峰值并发 2，无工具错误。
反馈为 CONTRADICTED→SUPPORTED→SUPPORTED，重规划通过新建角色而非 assign_task 完成。模型反驳 CPU 假设，区分客户端池饱和与数据库侧有容量，并声明泄漏/配置根因未定。
运行成功不等于全部语义正确：报告仍把静态重复查询称为独立复现，局部排除性措辞过强。尚无真实 Benchmark 成绩或稳定性/消融实验结论。详见 REAL_MODEL_TEST.md。

## 动态委派与重复观测限制（2026-12-13）

用户授权实现此前建议，本轮未调用真实 API。
新增 orchestration/policy.py 与 configs/delegation.json，RunConfig 支持可关闭的 DelegationPolicy 和独立 reuse_static_observations 开关；CLI run 可用 --policy-file、--no-static-cache 配置。

确定性门禁：初始最多 2 个任务，后续每轮追加最多 1 个；完成 wait 后进入下一轮，最多 2 轮重规划。追加必须声明 evidence_gap，新建还需 reuse_reason；存在工具权限覆盖的空闲 Agent 时拒绝新建，返回可复用 ID。无新增观测内容、达到重规划上限、或 Token 剩余比例低于等于 25% 时拒绝继续 spawn/assign。Master 状态含预算余量、调度阶段、阈值与收敛原因。程序校验理由存在，不声称能判断理由语义是否合理。

静态观测复用：明确静态环境的同工具+校验后参数结果在一次诊断内缓存，并发同请求合并；失败、未知实时环境不缓存，不跨会话。权限检查先于缓存；等待缓存的任务取消不影响原执行者。结果包含原始 run_id/call_id、observation_id 和复用标记，不把缓存当独立采样。Master 共享视图也按观测去重；完整事件仍保留。

新增 diagnostic_executed_calls / diagnostic_cache_hits 指标，保留 tool_calls 的请求计数语义。五模式默认共享相同缓存设置，不给某个模式单独额外工具能力。
验证：全量 86 项测试通过，Ruff/格式检查通过；固定流程 Mock 中 6 次工具请求，实际执行 2 次、复用 4 次。CLI 加载策略文件运行 completed。Mock 日志角色的脚本修正为只查询一次（避免测试模型自己重复请求），不把其轮数变化当作真实模型优化收益。
新增 tests/test_delegation_policy.py 覆盖上述门禁、关闭开关、缓存来源与数据隔离、失败不缓存、实时执行、并发等待取消、Master 证据去重。
真实模型的调用数、Token 与报告质量是否改善尚未复测；没有新的准确率或成本结论。

## 委派限制真实复测通过（2026-12-13）

用户授权后真实调用一轮，Session 99210606574d4dc1b1312968fec4ac9b：completed，53,443 Token、14 次模型调用、14 次工具请求、35.856 秒。创建 2 个 Agent、峰值并发 2，实际诊断执行 4 次且无重复查询（缓存命中 0）。
assign_task 首次多传 reuse_reason，字段级错误提示后模型成功修正并复用旧角色。反馈 CONTRADICTED→CONTRADICTED→SUPPORTED，最终定位 checkout 连接池饱和，时间序列/泄漏原因仍保留未知。
对比前次成功运行：Agent 4→2、模型调用17→14、诊断执行11→4；但 Token 52,061→53,443、耗时32.451→35.856。门禁和复用行为已实证生效，尚未证明 Token/费用/耗时改善。只有单例描述性比较，不作为论文消融实验或准确率证据。

## 8082 环境展示与案例浏览（2026-12-13）

用户要求页面明确环境并展示更多数据集案例。新增：
- evaluation/catalog.py 只投影 case_id/system/category/namespace/query/difficulty；标准 result、根因、目标组件、过程标注不返回浏览器或诊断 Agent。
- GET /api/cases 支持系统/类别/关键词、分页及总数；本机加载 754 案例（Boutique 与 Train-Ticket）。
- GET /api/environment 显示当前绑定的合成或离线快照、命名空间、实际可用工具、已有观测文件名。Cloud-OpsBench 工具通过现有官方本地适配枚举，未声称该页面走 MCP。
- React EnvironmentPanel 显示当前环境，12 案例一页；选择案例自动填描述与 case_id。Mock 模式可以免费浏览，但不能发起 Cloud-OpsBench 诊断，需用户手动选择真实模型。
- 案例浏览不触发 LLM 请求；没有展示标准根因答案或通过 HTTP 提供 metadata 原文。

验证：88 项后端测试通过；前端 TypeScript/Vite 构建通过；在 http://127.0.0.1:8082 上 2 项 Playwright 测试通过，覆盖筛选/翻页/选择/环境详情/自动填写/按钮保护/移动端溢出、既有 Mock 诊断与历史恢复。案例浏览测试确认没有发出创建诊断请求，未消耗真实 API。
8082 使用 results/manual-console.sqlite3 独立数据库，更新前确认无进行中会话，再重启原服务。截图位于 results/case-browser-desktop.png 和 case-browser-mobile.png。

## 用户 Cloud-OpsBench 页面失败排查与轨迹可读性（2026-12-13）

用户在8082手动运行的三个会话：boutique/admission/7、8、10 均因 model_budget_exhausted 失败，分别消耗43,543/44,424/47,937 Token。网页未显式提交预算，沿用后端40,000默认，而此前成功合成验证使用100,000；子Agent默认为12,000，多个子任务在汇报前耗尽。不是API连接失败，不能把未完成判为根因答案错误。

修正：
- 页面新增总/子任务Token软预算输入，默认100,000/24,000，明确费用与旧任务配置不变；后端RunConfig新增worker_max_tokens，上限由Master控制。
- spawned worker在75%局部软预算或最后一轮前尝试无工具收敛汇总；如仍请求工具则停止。受全局预算约束，不保证一定有额度汇总；局部额度是一轮返回后统计的软限制。
- 耗尽子任务保留有界partial_evidence给Master，不再仅暴露answer=null；wait保留真实null，不转换成字符串“null”。
- 原始事件仍完整保存，UI默认中文协作主线，工具请求/返回合为一条，支持子任务观测/全部操作/原始开发事件切换。83条原始事件不等于83轮分析。
- 失败历史显示中文原因、原预算和用量。旧失败状态不修改，不自动重试。

验证：90项后端测试通过，TypeScript/Vite构建通过，8082上3项浏览器测试通过（包含已保存失败真实会话的错误解释、预算输入、默认隐藏原始事件与手动展开）。未新增真实API调用；尚未验证三个真实案例在新配置下的诊断完成率或准确率。

## Cloud-OpsBench 真实案例复现与报告阶段门禁（2026-12-13）

用户再次反馈失败，检查发现最新手动配置是100,000全局/7,000子任务；执行同一boutique/admission/8验证，使用100,000/24,000与24次模型调用上限，未换简单案例。
第一轮 completed，93,591 Token，16模型调用，定位productcatalogservice缺失ServiceAccount机制；但自然语言字段导致严格组件/类型评分0，过程里程碑2/3。
第二轮加入通用机器字段要求与按关键词/工具检索观测，取得全部3/3官方里程碑及完整证据顺序，但Master连续读原文后在103,697 Token耗尽，无报告，仍未通过。
执行后才由评测模块读取参考答案，未泄露给诊断Agent。细节见REAL_MODEL_TEST.md，轨迹在8082独立数据库。
修正官方过程统计误计Master控制工具的问题，并真正实施报告阶段动态工具可见性与执行权限：只允许收集/反馈/提交/取消，不再读原文或追加调查。新增测试后94项通过；未继续真实调用，不宣称真实稳定性或准确率验证完成。
新增脚本scripts/validate_cloudops.py可复现并保留执行后评分。

## 同一真实案例验收通过（2026-12-13）

用户同意先完成第1步。保持100,000总软预算、24,000子任务、24次模型调用/240秒。
首轮02da3661817149688e9d08fd5e7db241报告提交成功但类型标识不规范，严格联合0；随后添加全局公开类型目录约束（不使用当前case答案，所有模式一致，允许unknown）。95项离线测试通过。
复测6efe38dd70b04a778599170a0113f8e6严格组件/类型/联合均1，官方里程碑3/3及顺序覆盖1.0，completed。用量96,622 Token，18次模型调用、35.631秒，2个Agent，实际诊断工具20次、缓存2次。
该阶段2轮用量合计183,047 Token。停止扩大调用，不宣称整体准确率或稳定性已通过。
前端新增对有evaluation的报告显示“当前案例执行后评测”，不展示标准答案，不把该单例分数当总体准确率。
下一阶段待开展：3–5个不同类别小样本，按失败类型统计并修复，不直接大规模跑全库。

本阶段最终交付检查：前端构建与4项浏览器测试通过（新增已保存真实案例的匹配结果与3/3里程碑显示），Ruff和git diff --check通过。真实验证脚本现在仅在completed、严格联合匹配1及process_complete同时满足时退出0，不再把“仅生成报告”当作验收通过。8082已在确认无进行中任务后更新并重启。

## 显式自反馈效果对照（2026-12-13）

用户授权后按预先固定3案例×2组完成6次真实诊断，模型deepseek-flash，统一100,000总软预算/24,000子任务/24次模型调用/240秒/并发2。只切换dynamic与feedback，交替顺序，未中途修改核心代码或替换失败案例，关闭演化。配置与原始结果在results/feedback-ablation-20261213T144123Z。
两组均3/3生成报告、3/3组件正确、1/3严格类型/联合正确；过程完整为关闭3/3、开启2/3。平均Token92,742→100,438（+8.3%），平均耗时36.84→44.04秒（+19.5%）。6次总用量579,541 Token。
尚未观察到显式反馈准确率收益，不得声称机制已有效。startup/1两组都把DNS失败判为镜像引用错误；service/1两组诊断机制相同但addr/address词表不一致导致严格匹配失败，原始分数保留，不事后改规则提高本轮分数。
报告docs/FEEDBACK_ABLATION.md记录样本、局限、逐例与资源指标。admission/8是开发用例，不将本轮当作最终测试集或统计显著实验。
新增可复现scripts/feedback_ablation.py及离线配对/失败计数测试。实际执行runner已归档，随后只修正runner的Mode序列化警告，不改变已执行的核心系统或结果。
下一步应先修复全局类型目录一致性和反馈命题/反证质量，再预先固定新样本与重复次数重做对照，不继续追加本轮真实调用。

## 全量采集准备（2026-12-13）

用户要求全部数据跑一遍、记录情况、筛选预期与观测偏差再调整。
准备全量754例feedback单模式的冻结计划，目录results/full-benchmark-20261213-v1；448积累/145验证/161测试，已开发案例归积累，最终测试不参与后续调整筛选。支持独立SQLite、逐例JSON、实时用量账本、累计Token停止、案例级恢复、代码变化停止和积累集审查排序。
每例100,000软预算的名义全量75,400,000 Token，规模显著高于既往小样本。已向用户询问累计停止线（先1000万保留进度，或允许全量），仍待答复，未启动本批付费运行。详见FULL_BENCHMARK.md。
只用Mock验证准备/停止/恢复/失败计数/测试集隔离，不宣称已经跑完整个数据集。


## 2026-12-13：25元真实批次授权
用户确认最多25元。新增逐请求人民币保守核算、并发费用预留、未知用量停止；单次输出8192，禁止SDK重试。按官方高峰未缓存价格估算，账单以提供方为准；预算不足保存已有结果，不承诺完成全部754例。启动前重新封存尚未执行的计划。

真实批次已启动：results/full-benchmark-20261213-v1，后台PID见runner.pid，日志runner.log。首次检查已完成2/754例，190,896 Token，保守费用0.483528元（不是提供方实际账单），仍在运行。107项pytest通过，Ruff通过。批次到费用准入边界自动停止并生成review_ranked.json。

## 2026-12-13：改为部分运行与缺陷审查

用户要求先跑部分发现缺陷，已SIGINT停止PID 24099并确认退出，不再追加真实调用。共尝试4例：completed=2、failed=1（预算耗尽）、cancelled=1（人为中止，不算诊断失败）。已知341,403 Token、58次请求、保守估算0.898170元；另有1请求用量未知，保留unknown_usage，不自动恢复。

取消路径未更新批次状态，停止后据SQLite回填state/progress，导出取消例；没有修改原完成例。生成partial_audit.json与积累集review_ranked.json。详细结论见docs/PARTIAL_BATCH_REVIEW.md：关键验证与报告预算不足、反馈未绑定执行、症状与根因类型混淆、收尾不能读取已有观测、取消时汇总指标/反馈丢失。只检查积累集诊断内容，未据最终测试答案调整系统。本阶段未改诊断代码、技能或原评分，未增加付费实验。

## 2026-12-13：上下文开销离线分析

新增scripts/context_audit.py与tests/test_context_audit.py：只读已有SQLite，不调用模型、不读取答案、不输出原始内容；逐轮区分真实usage、消息字符、固定前缀/历史/状态、精确重复、工具错误及控制动作。只分析积累集两份完整报告，生成各自__context_audit.json。

结论见docs/CONTEXT_COST_AUDIT.md：每次输入1,494～7,737 Token，约46%的消息字符为跨请求完全重复，其中约18%～19%为固定提示任务，约27%～28%为历史交互。不能将字符占比当Token/费用占比，也不能把重复全算浪费；工具精确重复为1/19与3/19。未修改运行核心、技能、原始评测或预算状态，未追加付费测试。

本次验证：pytest 109 passed，Ruff通过，git diff --check通过；实际运行只读审计CLI并核对原批次source_hash仍一致、状态仍为paused_by_user。


## 2026-12-14：10例真实根因检查
用户要求多跑案例检查最终根因，不分析过程评分。预先固定10个未运行积累集案例，覆盖boutique八类与trainticket两类，未改源码/提示/技能。10例均已尝试：4份报告、6例未报告；组件2/10、类型0/10、联合0/10。9例受新增费用保护的并发预留直接拒绝影响；部分标准类型不在允许目录，故不能将本轮成绩解释为正常条件下模型能力。

已知842,355 Token、147请求、保守估算2.292474元，另1请求未知账单。首例未知用量保留原账本，剩余9例用独立续跑账本5.5元上限，不重跑/替换首例，合并保留未知费用预留仍低于本轮8元授权（计入原25元总授权）。进程均结束。详见docs/DIAGNOSIS_SAMPLE_20261214.md，结果results/diagnosis-sample-20261214-v1/combined_summary.json。下一步先修费用准入排队与全局类型目录，不追加真实调用，不事后改分。

## 2026-12-14：按用户要求移除费用限制

用户明确要求“不要对费用进行限制”，取代此前人民币停止线。scripts/full_benchmark.py移除金额准入、并发费用预留、硬编码价格/提供方限制及--max-cost-cny参数；不再因unknown_usage费用未知阻止后续调用。仍保存用量不完整标志，异常/取消时清理本地in_flight计数；保留Token软限、调用次数、超时、并发与Agent轮数。没有重置或修改历史账本、结果和标准答案，没有启动新的真实调用。

回归覆盖三请求并发不受费用限制、高历史费用不影响准入、缺失usage或一次异常后可继续其他请求、批量恢复仍受Token停止线约束。docs/FULL_BENCHMARK.md已更新为当前命令。旧计划源码摘要不再匹配，后续真实复测应另建目录，不混合版本。

验证：pytest 109 passed（全Mock自动化），Ruff通过，git diff --check通过；CLI帮助已确认不再提供费用上限参数。故障类型目录问题本次尚未修改，真实根因效果尚未重新验证。

## 2026-12-14：类型扩充、子任务回执与无Token上限试验

用户授权扩充类型、正则名称匹配、取消Token预算试跑，并改进子任务应答与根因归属提示。新增公开taxonomy规范化（62选项，来自官方全局contracts和知识文件名），Report提交前规范化、评测追加normalized指标且保留精确指标。子任务接收实际hypothesis/expectation，返回经验证task_response；Master提示避免将调用方报错直接归因调用方。新增安全llm_failed类别与HTTP状态，绝不记录异常原文。

RunConfig、AgentSpec、Budget和批次Token线支持None；子任务上限None时不再被Master参数加回上限。取消Token限额时百分比预算收敛关闭，调用次数/轮数/超时/上下文长度仍保留。本轮真实固定复测startup/5、runtime/21、infrastructure/16（均积累集，已开发用过），目录results/unlimited-token-check-20261214-v1。每例40模型调用、240秒、无金额/累计或子任务Token限额；单次生成8192与已有字符限制保留。尚在运行，结束后再记录真实结果。

自动化115 passed、Ruff通过；详细实现与试验配置见docs/UNLIMITED_TOKEN_CHECK.md。


### 无Token上限复测结束
3例总700,887 Token、93次模型调用；startup/5生成报告，组件正确但类型不符（235,184 Token/34调用）；runtime/21组件与liveness_probe_incorrect_timing均正确（234,165/32）；infrastructure/16因Master 24,000字符上下文限制无报告（231,538/27）。输入633,659、输出67,228；没有Token/金额停止，usage完整。不能将多项同时改动后的开发样本表现当作Token上限单因素实验。结果summary.json及各例context_audit均在results/unlimited-token-check-20261214-v1。

真实运行结束后修复回执Markdown/结构化比较解析，并用有界回执摘要减少重复传回Master；11/11原回答离线重放通过，原记录/评分未改，运行时3个旧源码文件已归档。116项pytest、Ruff、diff检查通过。格式兼容/有界摘要尚未新增真实验证，节点上下文限制问题仍需单独验证；没有继续付费调用。

## 2026-12-14：只接受JSON回执，结构化状态优先

用户明确要求只返回JSON。Master创建的子Agent启用output_format=task_json；TaskResponse只接受完整JSON，移除Markdown/长说明兼容提取并拒绝额外字段。合法回执以task_response单份保存，answer为空；非法回执标failed/invalid_task_response，原始回答和已有工具观测仍归档。wait与working_state不再重复携带文本摘录。Mock模型与反馈测试fixture改为遵守JSON契约，普通text Runtime及历史记录保留。

compact在存在结构化状态时允许归档最后一整轮大历史，优先保留系统、任务、结构化状态；无快照子任务仍保留最近一轮。新增格式拒绝、有效回执单份回传、原始事件留存、结构状态优先测试。118项pytest通过，Ruff、diff检查通过。没有新增真实API请求；详见docs/AGENT_OUTPUT_CONTRACT.md。

## 2026-12-14：JSON契约真实复测完成

用户要求再测试是否有问题。自动化118 passed、Ruff及diff通过。固定两例积累集真实复测，目录results/json-contract-check-20261214-v1，源代码/技能/runner快照已ZIP归档，全程source_hash一致，无金额或累计Token上限。runtime/21与infrastructure/16均生成组件和类型正确的报告：317,913/528,314 Token，各40模型调用；共846,227 Token、80调用、usage完整。

共8个子Agent终止回答，7份合法JSON，1份末尾gaps数组缺少]的JSON被拒绝为invalid_task_response；Master显式assign_task补派后恢复，无隐式重试或绕过校验。wait与工作状态均无原始answer重复回传。第一例2次使用结构状态保留并归档过大最近交互；Master消息最大23,491/23,388字符，未再context_limit_reached。

仍有生成非法JSON、调用数顶到40、资源开销较高问题；两例是开发样本单次复测，不能宣称通用准确率或开销下降。源码未改，不继续追加真实测试。详细结果docs/JSON_CONTRACT_CHECK.md及同目录summary.json。


### 回执格式错误原因更正
用户追问后核对原始响应字符，先前“多反斜杠/错误转义”是把日志展示转义误判为真实内容，已明确向用户更正。真实原因是末尾gaps数组漏掉]，JSONDecodeError位于第1行第4154列；仅作离线诊断补]后可通过TaskResponse校验，原始响应/执行轨迹/评分未修改。最新真实批次8份回执中7份合法、1份此语法错误，样本不足推断总体发生率；提示词因果原因未确认。未追加API请求。

## 2026-12-14：默认诊断取消调用次数与轮数上限

用户明确接受几十万Token开销，要求取消调用次数上限，重点排查Harness重复执行等问题。RunConfig/Budget/AgentSpec默认模型调用、工具调用、累计Token、子任务Token及Agent轮数均None；仍可显式配置限额用于实验。Master无限模式忽略模型自加的子任务max_steps，避免间接截断。Runtime无限轮次每轮yield，保证无网络的本地/缓存模型仍可超时/取消。总任务/子任务超时、上下文窗口、并发及委派规模控制仍保留。

CLI、批次prepare、手工真实诊断脚本和页面默认配置已同步，页面空预算发送null；原历史实验及Evolution预算未改。默认SDK重试0，真实.env不读出/不修改。代码/前端已构建，既有运行服务需加载新代码后才对新任务生效。

新增61次模型/120次工具无上限回归（handler仅执行1次、119次静态缓存命中）、重复wait不重启Worker、显式assign才创建新run、无限循环取消与Master不可加回轮数上限等测试。123 passed、Ruff、TypeScript及Vite构建通过，diff检查通过。构建emptyOutDir=false未清空旧产物。未新增真实API请求。详见docs/EXECUTION_LIMITS.md。

## 2026-12-14：新默认5例真实复测启动

用户授权执行此前提出的5例新配置检查。预检123 passed、Ruff通过。固定五个不同类别、此前未运行的积累案例：boutique/admission/53、service/38、scheduling/122、codedefect/13、trainticket/startup/24；选取依据是旧计划哈希顺序，未预读答案。不设金额、Token、模型/工具次数或Agent执行轮数限制，保留240秒/子任务90秒、4Agent、并发2及既有委派策略。源码/技能/runner快照、计划和日志位于results/unlimited-five-check-20261214-v1，运行期间不改代码。结束后分别报告根因与Harness重复调用审查，失败样本不替换。


### 五例无限调用复测结束及校验修复
5例全部尝试：admission/53、service/38、scheduling/122、codedefect/13组件及根因均正确；trainticket/startup/24在240秒超时无报告。模型调用58/41/38/33/72，共242；已知Token495351/349768/380335/369010/733836，总2328300，最后取消请求usage不完整，不能称完整总消耗。没有Token/次数/执行轮数截断。代码缺陷原过程评测报错，最终正确性在执行后通过可信参考字段独立比较，原分数不修改。

只读轨迹审查未发现程序额外工具请求、重复run_started、无派发子任务或同ID成功缓存重执行；模型请求事件242与账本242一致。新增scripts/audit_harness.py与对应2项回归，审查摘要/轨迹与源码快照均在results/unlimited-five-check-20261214-v1。

但确认Harness过严校验问题：19份回执中5份拒绝，其中3份JSON合法且核心字段齐全，仅带额外字段。五例运行结束后才改TaskResponse为核心必需字段严格、扩展字段保留，摘要带额外信息，完整数据归档。原19份离线重放17份通过，2份真实语法错误仍拒绝；没有重跑或追写原结果。126 passed、Ruff/diff通过，未追加真实API请求。详见docs/UNLIMITED_FIVE_CHECK.md。后续重点看train-ticket超时收尾及局部JSON纠正，不因大Token直接认定浪费。

## 2026-12-14：单例延长超时观察启动

用户要求拉长时间观察。新增可配置worker_timeout（默认90秒，受总timeout约束），本轮仅重跑上次240秒超时的trainticket/startup/24，显式总900秒、子任务300秒，其他默认超时不改；无金额/Token/调用次数/执行轮数限制。128 passed、Ruff通过。结果目录results/extended-time-check-20261214-v1，配置/源码快照固定，旧记录不改。此次还包括额外JSON字段兼容修复，不当作单因素时间消融。详见docs/EXTENDED_TIME_CHECK.md。

### 单例延长时间观察结束

trainticket/startup/24在总900/子任务300秒配置下，实际98.09秒查对app/ts-wait-order-service + missing_secret_binding；31模型调用、370,964 Token、usage完整。2Agent/3子任务耗时18.72/32.93/24.36秒，3/3 JSON有效，Harness审查0额外调用/重复启动/成功缓存重执行，全程source_hash一致。原始结果及对照summary在results/extended-time-check-20261214-v1。

本次实际总/子耗时都未超过旧240/90秒，且包含额外字段修复与不同模型路径，不能声称延长超时导致正确。已完成开发样本约98～192秒，暂不改所有任务默认超时，仅开放显式实验参数。128 passed、Ruff/diff通过，未继续追加真实调用。详见docs/EXTENDED_TIME_CHECK.md。

## 2026-12-14：默认总超时统一600秒

按用户要求，RunConfig默认总超时改600秒，CLI与常用真实验证入口同步；batch.prepare继承该默认，不再另设240秒。子任务worker_timeout默认90秒保持可配置；默认不限Token/调用次数/执行轮数不变。旧批次计划、固定feedback_ablation历史协议及原结果不改。默认值与批次配置回归128 passed、Ruff及diff通过，未新增真实API调用。已启动任务不追改，既有服务需加载新代码后新任务生效。

## 2026-12-14：局部JSON修复与三例真实检查启动

用户要求自反馈和评测先不动，只改JSON语法/结构的局部纠正后试跑Cloud-OpsBench。Runtime在同一run内捕获回执校验失败，receipt_repair阶段无任何工具，只用原回复/字段错误/schema纠正，全部请求和usage计数，修复失败/取消保留已取证事件，不重启子任务；不修改反馈或评测模块。131 passed，Ruff通过。

已启动固定3个未运行积累案例startup/33、runtime/2、trainticket/service/7，目录results/receipt-repair-check-20261214-v1。总600秒、子90秒、并发2、最多4Agent，不设金额/Token/调用/执行轮数上限，运行期间固定源码，不替换失败。详见docs/RECEIPT_REPAIR_CHECK.md。

### 局部JSON修复三例检查结束

startup/33、runtime/2均正确，分别41.28秒/187152Token/25调用与43.16秒/153784Token/21调用；trainticket/service/7因context_limit_reached未报告，98.27秒/566258Token/38调用。总907194Token、84调用，usage完整；源代码运行期间固定，失败不替换。

runtime/2实际发生task_completion枚举错误：同run第4轮失败、第5轮无工具修复通过，无重新派任务或重新取证。三例无Harness额外工具请求/重复启动/成功缓存重执行。自反馈与评测源文件与旧归档比对一致。summary及审查文件存于results/receipt-repair-check-20261214-v1。

真实结束后发现修复模型还改写了有效字段表述，补程序锁定：原JSON可解析时只允许修复校验失败的顶层字段，其余合法证据/结论原样保留；纯语法坏JSON仍依靠模型格式修复并完整留痕。新增Mock证明证据替换被忽略，132 passed、Ruff/diff通过，未再次真实调用。上下文超限问题按用户边界未改。详见docs/RECEIPT_REPAIR_CHECK.md。

## 2026-12-14：上下文超软阈值不再直接终止

按用户要求，Runtime在字符软目标超限后分层归档/摘录：优先结构状态、当前任务、证据引用/未决项，非system内容按字段缩减；JSON先解析再缩减序列化，call_id与工具调用协议不截断，原始messages/state/工具事件保留。必要system/协议超过软目标时继续调用并记录soft_target_exceeded，不再因本地字符阈值返回context_limit_reached。真实提供方上下文窗口仍可能报错，不声称无限容量。

新增context_compacted事件和3项回归，135 passed、Ruff/diff通过；有保存真实较大请求的离线重放，无新增API调用，未改反馈/评测模块，旧失败案例不改分。详见docs/CONTEXT_FALLBACK.md。新逻辑尚未用真实模型重跑原失败案例。

## 2026-12-14：上下文回退真实复测启动

用户授权单独重跑trainticket/service/7，目录results/context-fallback-real-20261214-v1。沿用总600/子90秒、并发2、4Agent，无Token/调用/执行轮数限额。135 passed、Ruff预检通过。源码和技能固定并归档，不改变反馈/评测，原失败不覆盖；重点检查context_compacted后是否实际继续发送及最终根因。运行结束再记录结果，不预先宣称通过。

### 上下文回退真实检查结束

trainticket/service/7此次91.75秒生成app/ts-gateway-service + gateway_misrouted正确报告，33模型调用、394943Token、usage完整，运行source_hash一致。原过程评测报evaluation_failed未改，最终字段在执行后通过可信参考独立核对。自然路径没有触发context_compacted，不能据通过便声称自然裁剪路径已验证。

为验证发送分支额外做一次明确的只发送检查：保存请求在4000字符软目标下摘录，23665→16106字符，超软目标保留必要消息，真实模型成功响应tool_calls，9482Token，未执行任何返回工具，不重跑诊断，不输入标准答案。输入/输出单列compressed_send_check.json，不算新诊断成功样本。全轮共34真实请求、已知404425Token。两种检查范围与局限见docs/CONTEXT_FALLBACK_REAL.md。

Harness重复执行检查全0，一次JSON语法错误同run局部修复；135项自动化及Ruff/diff通过。原历史结果/评分不覆盖，自反馈评测未改，未继续追加真实调用。

## 2026-12-14：30例dynamic基线启动

用户明确先不做自反馈对照，先收集中规模基线。固定30个未运行积累集案例，覆盖12个系统/类别组合各2～3例，源代码/技能/配置/模型SDK信息与名单先归档。运行mode=dynamic（无显式submit_feedback，不启用Skill进化），常规推理/假设/子任务回执保留。总600秒、子90秒、4Agent、并发2，Token/调用/执行轮数不限；案例串行。135 passed、Ruff预检通过。

目录results/dynamic-baseline30-20261214-v1，后续只切feedback模式复用这批名单/配置与源码快照；当前不调模型提示/自反馈或评测模块，失败不替换。详见docs/DYNAMIC_BASELINE_30.md。批次尚未完成，不宣称已有完整基线准确率。

### 基线后台记录与自动汇总

运行目录已配置独立的无模型离线汇总进程：等待runner.lock释放后，读取全部实际记录并生成final_baseline_summary.json、FINAL_BASELINE.md和completion.json；不改原报告/评分，不触发额外API。汇总脚本在批次目录finish_baseline.py，日志summary_worker.log。运行期间baseline_summary.json为临时结果，只有complete=true才是完整30例基线。新增scripts/summarize_baseline.py与分母回归测试，确认未运行不评分、失败保留分母、反馈记录/成功反馈调用可审计。136项自动化及Ruff通过。

当前后台仍在运行，诊断代码/技能source_hash保持冻结；后续恢复上下文先看results/dynamic-baseline30-20261214-v1/progress.json与completion.json，不能据本段临时记录声称已跑完。

### 30例dynamic基线已完整完成并核验

用户提示可能结束后核查：progress=completed，completion.complete=true，30个案例文件、完整汇总齐全。30份报告；组件26/30（86.67%）、类型24/30（80%）、联合22/30（73.33%）。显式反馈历史/成功调用均0，未启用进化；源码摘要与plan一致。

共12393521 Token、1252模型调用、usage完整；平均413117 Token/41.73模型调用/101.80秒，最长185.03秒，逐例时间合计3054.04秒。Harness轨迹六类重复/无源执行检查全0；模型请求事件1252与账本一致。5次上下文裁剪，18次回执校验失败均局部修复成功，无llm_failed。5例原过程评分异常保留，最终字段执行后独立核对，不改原评分。

最终报告results/dynamic-baseline30-20261214-v1/FINAL_BASELINE.md，机器可读final_baseline_summary.json，完成标志completion.json，详细解释docs/DYNAMIC_BASELINE_30.md。8例联合未匹配仅记录不调参；这30例属于积累集，不当最终测试准确率。后续feedback组复用同30例/配置/共享Harness版本，另建目录，本轮不启动自反馈。

## 2026-12-14：按用户要求补充具体案例完整复盘

仅阅读历史trainticket/startup/24（extended-time-check）轨迹，无新增模型调用。整理docs/CASE_TRACE_SECRET_MISMATCH.md：3次真实任务派发原文、授权工具、假设预期及全部70次控制/诊断工具请求与返回摘录；完整参数和未截断结果导出到原运行目录tool_call_walkthrough.json，未改SQLite/原报告。该例为历史feedback模式，不是30例dynamic基线。明确记录补派任务与权限不一致（要求DescribeResource但该Agent未授权、实际partial），以及不支持查询/缺快照的错误返回，不将这些当成功取证；Master最终读取另一个Agent已有事件原文后提交报告。
