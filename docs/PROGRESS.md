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

## 2026-12-14：自反馈从记录扩展为执行闭环

用户要求必须看到实际效果。本轮新增任务attempt_id及独立任务/预期快照；反馈有feedback_id、动作状态和后续任务关联；调度成功才进入awaiting_review，补查后再次反馈才算落实。待办阻止直接报告；已有证据充分或无法验证/受限可说明理由关闭，不强制额外调用。补查自动携带前次预期、实际回执和反思摘要。超时/取消仍持久化已发生的反馈与任务。收敛时保留已有观测读取及反馈关闭工具，不扩展调度。

实现位于feedback/controller、orchestration/master/scheduler/service，未修改评测/Skill进化。新测试验证快照、陈旧/重复反馈、待办与未复核任务阻止报告、调度拒绝不伪装执行、充分证据无需追加任务、超时轨迹不丢失。首轮142项通过，随后新增超时持久化专项通过，最终全量结果待记录。

真实对照已启动results/feedback-effect-20261214T122841Z，固定原30例名单前两例（codedefect/7、scheduling/150），两组顺序交替，共4次；共用同一源码快照、同一配置，仅切dynamic/feedback。仍总600/子90秒、4Agent/并发2、不限制Token/调用/轮数。所有运行结束后才读取答案，不替换失败、不覆盖旧基线。当前尚未结束，不宣称准确率改善。设计与局限见docs/FEEDBACK_EXECUTION_LOOP.md。

补充验证：143项全量测试通过，Ruff与git diff --check通过。真实对照前两次（codedefect/7关闭/开启）均完成报告，开启组有1次已复核的关联补查，两组同报app/checkoutservice + code_busy_loop；此时尚不读取参考答案。两次Harness六类执行审查全0。正在继续第二例的开启/关闭运行；发现模型仍可能把含局部反驳的复合预期整体标成SUPPORTED，记录为语义反馈质量问题，不能仅凭SUPPORTED次数声称效果。

### 首轮真实检查中止并修复重复检索

scheduling/150开启组确认大量参数完全相同的read_observation请求，手动SIGINT停止（非收紧预算）。会话取消状态、反馈和任务已持久化，已知866299Token/80模型请求/328.85秒、usage不完整；旧批次2完成/1取消/1未运行，interruption.json保存。不能报告该批完整正确率或当自反馈成功。

补充已读索引持久注入Master工作状态、重复请求拒绝并指向已有摘录；不同查询/页码仍开放，未设调用数上限。新增回归后144 passed、Ruff通过。新批results/feedback-effect-20261214T123949Z仅同一scheduling案例两组、同一新源码，未覆盖旧结果；启动时未读取此次答案，结束后才核对。

### 第二轮未通过，修正收尾阶段工具权限

123949Z批次仍持续wait/原文搜索：feedback实际先以llm_request_failed结束，safe分类provider_http_error，363.15秒/109请求/已知1093367Token、usage不完整；准备手动停止时dynamic刚启动即取消（0.54秒/1请求/已知0Token），不是完成的对照。interruption.json与审查文件已保存，不将失败丢弃。

定位到本轮新增的收敛期read开放也扩大了循环空间。恢复收敛期隐藏read_observation，保留submit_feedback/close_feedback/finish；已收集完的一轮隐藏wait，下一次真实派发后重新开放wait。该改变以生命周期状态控制可用动作，没有加调用数上限。新回归确保收敛时有反馈关闭路径而无继续等待/翻阅/扩展路径；145 passed、Ruff通过。最终小样本批results/feedback-effect-20261214T124656Z，同一scheduling案例开启/关闭新源码各一次，结束后报告实际结果，不将前两轮失败混成成功样本。

### 第三轮仍有绕过复核的循环，改为严格反馈阶段

124656Z反馈组因持续list/read、未复核已返回的补查而手动取消，213.61秒/55请求/已知524583Token、usage不完整，另一组未运行；interruption.json记录。没有强行把有补查当成功。

最终改为显式阶段工具权限：一轮收集完先review（只可submit_feedback，所有本轮回执需逐项复核）；有待办则action（补派/复用或close_feedback，仍受原Scheduler策略约束）；全部关闭则report（finish_diagnosis）。新任务执行后重新进入review。feedback_phase/review_required保留在结构状态，不靠聊天记忆驱动。Mock按system角色识别Master，避免把工具集合缩小误认为子Agent；旧对照Mock行为保持。

146项自动化通过，随后清理一处测试未用局部变量并Ruff通过。新小样本results/feedback-effect-20261214T125203Z，源代码冻结，同一scheduling案例两组各一次，仍无费用/Token/次数上限，600/90秒；结束后再核对答案。前面调试批次均保留，不能合并成提升准确率的证据。

## 2026-12-14：用户明确暂停，明天再继续（恢复入口）

已按用户要求停止所有本轮check_feedback_effect进程，当前无该真实测试进程；不自动恢复、不安排定时运行。代码未提交、未推送，原始调试失败与取消记录全部保留。

最新实现：任务attempt快照、反馈动作关联、execution/review/action/report工具阶段、未复核/未关闭项阻止报告、已读索引与相同请求拒绝、超时/取消持久化。最后补充：失败任务由程序归一为EXECUTION_FAILED，另存requested_status保留Master原判断；不把执行失败当成支持/反驳环境假设。反馈校验错误以feedback_transition_rejected及固定原因返回，避免只有tool_execution_failed导致模型无法纠正。新增失败补查可复核并明确受阻关闭的回归。最后一次全量147 passed，Ruff通过；随后仅记录暂停，没有新功能修改。

真实验证尚未达标，不能说准确率提升已证明。完整同源码小对照125203Z：scheduling/150的feedback无结构化报告（0/1），dynamic报告不匹配（0/1）。开启组补查模型调用失败后，Master用INCONCLUSIVE反馈被旧控制器笼统拒绝，重复3次后给纯文本，故missing_structured_report；据此修复执行失败状态归一与可恢复错误提示。该修复尚未完成真实验证。

最新复测125659Z由用户暂停取消：feedback会话d106f8bd69ac4e579db28d1865ea8bd6，34.96秒、16模型请求、已知88994Token、usage_complete=false，另一组未运行。interruption.json明确记录用户暂停，不能计作完成样本。之前122841Z/123949Z/124656Z各批次的中止/失败详情在各自interruption.json；不是可合并的同源码对照，也不能删掉失败只保留成功。

明天用户明确继续后：先git status，阅读本段与docs/FEEDBACK_EXECUTION_LOOP.md及各批次真实记录；核对最新代码，不直接启动全量付费实验。优先检查状态归一后的异常恢复与阶段控制是否能稳定产出报告，再小样本成对验证。语义质量仍有缺陷：复合预期含局部反驳却整体SUPPORTED；程序状态闭环不等于诊断答案改善。保留所有历史基线，评测/Skill进化未改，不用标准答案调整运行中的推理。

## 2026-12-15：恢复后小样本成对复测完成

恢复时保留全部未提交修改，未新增核心代码；147项测试与Ruff通过。修正文档编号与阶段说明。在新目录results/feedback-effect-20261214T231740Z对scheduling/150开启/关闭各运行一次；同源码、deepseek-flash、SDK retries=0、总600/子90秒、4Agent/并发2、累计Token/调用/轮数不限，未启用Skill进化。结束后才读取参考答案，源码hash一致，两组usage完整。

两组均完成报告，类型taint_toleration_mismatch正确，但均报node/worker-01，参考组件app/checkoutservice，故两组组件与联合均0/1，没有证明准确率提升。开启组3反馈（2反驳、1支持），1次关联补查复核、未决0；24模型调用/206328Token/64.35秒。关闭组27调用/226045Token/83.03秒。仅单次差异，不能断言稳定节省。六类Harness审查两组全0。

此次阶段控制正常完成，昨天失败反馈死锁未重现；本次没有自然触发EXECUTION_FAILED，不能说真实异常恢复分支已覆盖（该分支有Mock回归）。报告及限制见docs/FEEDBACK_RESUME_CHECK.md和批次RESULT.md；未改评测、未宽松匹配、未覆盖旧记录。当前无本轮真实测试进程。下一步先核对组件字段语义与复合预期判定质量，再决定扩展成对样本；不因单例类型正确就称自反馈提高正确率。

## 2026-12-15：用户授权扩大范围，以实际提升为验收目标

固定原30例名单第3～14项12个积累集案例，各跑dynamic/feedback，交替顺序，共24次，不按历史得分选案例、不替换失败。新批results/feedback-effect-20261214T232411Z，plan.protocol在执行前记录样本、主要指标、阈值与停止规则；analysis_at_execution.py保存分析脚本。无核心代码变更；同模型/配置/共享源码，600/90秒、不限累计Token/调用/轮数。

两项预先指定验收：联合准确率（单侧精确McNemar），或Token减少（配对log比例符号置换检验，且所有报告完成/usage完整、观察到的联合正确数不降低、总Token下降）。两项Bonferroni阈值各p<.025；耗时和调用次数只描述，不看完结果后改验收指标。不做统计非劣效或最终测试集泛化宣称；此为积累集小样本，需要独立确认。原始失败/超时计入，缺失运行不能通过；不因中间结果好看提前停止，不自动重试。

新增scripts/expanded_feedback_check.py及两项分析回归：149 passed。测试导入排序单项Ruff提示已修正，随后复查；该改动不影响运行源码/分析。当前正在顺序运行，结束前不宣称有效；完整summary与VERDICT.json由同一进程自动生成，不要把plan/部分progress当结果。

## 2026-12-15：按用户要求只读复核EvoAgent跨任务进化

用户先暂缓自反馈讨论，要求既有批次跑完后观察，同时先看EvoAgent。实际阅读EvoAgent的skill_evolution、evolution/evolution_v2、skills、runtime、agentic_core、memory、service、store、API调用处和Skill专项测试，未修改/执行该项目，未消耗其API。已整理docs/EVOAGENT_EVOLUTION_REVIEW.md。

关键区别：MemoryManager召回历史记忆；SkillEvolutionEngine.auto_propose按确认漏报新增Markdown指导、按误报删除已学习块（主要确定性模板）；另有LLM生成提示词/结构化策略候选路径，自动生成走shadow门禁，不直接上线。Skill新旧版本四组validation/holdout回放，通过提升与非回退门禁才激活，历史版本保留，正常回滚API只接受已有激活记录版本；激活Skill按需进入后续任务上下文。Fake专项测试不当作真实模型进化效果。当前仅分析，不实现新的进化代码，不再追加付费批次。

## 2026-12-15：12例/24次对照已完成，验收未通过

批次results/feedback-effect-20261214T232411Z已24/24结束，summary.json、VERDICT.json齐全，源码摘要一致；不再有该批运行进程。dynamic报告12/12、联合8/12（66.67%）、437请求、已知4706316Token；feedback报告9/12、联合6/12（50%）、361请求、已知3672525Token。两组都有usage不完整，已知Token不是完整总量。配对胜0/负2，准确率/资源验收均false，accepted=false；不得把少请求或少已知Token包装为提升。

失败全部保留：feedback trainticket/runtime/76及boutique/startup/54模型请求超时，前者还重复出现失败任务不允许evidence_sufficient关闭的校验错误；trainticket/performance/42为finish_reason=length，8192输出Token触顶、无报告工具调用。后者不是超时。单次请求配置60秒与600秒全任务限制独立；当前不修改或重跑。详情批次RESULT.md；24会话只读审查harness_audit.json，六类Harness无源/重复执行指标合计全0（仅记录范围，不排除模型语义重复）。

用户最新要求等既有批次跑完后观察、先看EvoAgent；因此未启动任何新付费批次，也未实现或激活新的Skill演化。只读源码结论已写docs/EVOAGENT_EVOLUTION_REVIEW.md，修改仅实验/设计说明文档；EvoAgent项目未修改、其测试未执行。

## 2026-12-15：用户授权实现Skill进化并验证效果

借鉴EvoAgent，完善EvolutionEngine候选输入（真实诊断观测、任务回执、当前Skill），submit_candidate作为终止工具；新增可信replay门禁，支持逐例质量不退步时以模型请求数降低>=5%作为激活依据，验证和独立确认两部分都需有收益。保存实际磁盘基线正文，避免空模板伪基线；支持回滚到已有基线或撤销首个激活指针恢复磁盘Skill，历史内容不删除。RunConfig新增explicit_feedback可独立控制，技能实验两组都mode=evolved且explicit_feedback=false，只改变Skill内容。默认诊断的600秒、无限累计Token/调用/Agent步数不改。

新增测试覆盖资源门禁不能接受失败/质量回退、实际磁盘基线、确认门禁、回滚和技能模式关闭显式自反馈。初版152 passed。

首个候选results/skill-evolution-20261215T025628Z虽生成成功，却含“子任务查询轮次上限”，与用户无限模式冲突，已人工中止并标记候选rejected，PRECHECK_REJECTED.json保留全部记录：生成1请求/30077Token；首个baseline已完成30请求/291388Token；候选仅启动1个未完成请求（无工具/报告，usage不完整）后取消，没有候选评分。没有根据验证成绩改写候选。预检应在任何付费回放前完成，本次改为生成/预检与回放分两阶段。

已把禁止新增固定次数/轮数/Token限额写入Evolution提示及提交口的可恢复策略校验；保存策略拒绝记录，不允许用新增限额制造资源提升。此校验为保守关键词规则，并非完整语义安全证明。153 passed、Ruff通过。

重新生成候选目录results/skill-evolution-20261215T030010Z；只使用相同6条积累轨迹，不输入中止批次的验证成绩或答案。预定8个既有validation案例分4验证+4确认，最终test集未使用。生成成本独立记录；两组同模型、请求超时120/子任务180/总600秒、SDK retries=0、无SDK显式输出cap（提供方仍可有自身默认限制），都关闭任务内显式反馈。新候选先生成READY，再人工阅读及策略校验后运行scripts/replay_skill_candidate.py，不因验证成绩重新生成或替换案例。结束前不能宣称提升。

### Skill回放遇到连接故障，保留拒绝记录后做传输隔离重测

合法候选030010Z完成16次回放但均失败：第一基线31模型请求/已知294366Token后connection_error，后续15次首请求connection_error、无诊断工具；两组门禁均incomplete_report，候选rejected。不可作资源效果结论。公开HTTP与SDK模型元数据随后成功，最小生成探针也成功（45Token，network_probe.json单列）；未识别故障根因，不声称余额问题。

新批skill-replay-20261215T031633Z保持候选正文/摘要、6条训练来源与8案例完全不变，没有重新生成候选或喂验证成绩。新数据库只读复制来源，保留旧批全部失败；每次诊断独立SDK客户端、零隐式重试，若connection_error导致诊断失败则中止后续，避免16次连错。候选仍未激活，需两部分门禁通过。当前正在运行，不宣称收益。

实现/数据/成本/故障记录说明docs/SKILL_EVOLUTION_V1.md。未修改EvoAgent源码；首次153测试与Ruff通过。未改默认诊断的超时或资源偏好，实验配置单独记录。临时caffeinate只在本批进程期间防止自动闲置睡眠，进程结束释放。

### Skill恢复批完成记录，但额度耗尽，未证明提升

skill-replay-20261215T031633Z全16次记录齐全，只有5份报告：前两对均正确（runtime/77旧41请求/新43，runtime/6旧17/新37），候选在这两例合计80请求、旧58，尚未显示节省；第3例旧39请求正确，候选10请求后失败。后续首请求失败。

只读事件核查：13个provider_http_error HTTP402，另有1个522与2个timeout，不能全部混为一个错误。DeepSeek官方 https://api-docs.deepseek.com/quick_start/error_codes/ 已核对402为Insufficient Balance（余额不足）；当前阻塞是额度，不是401密钥错误。没有再做真实请求探针或追加批次，进程与临时caffeinate已结束。

两组门禁均incomplete_report，accepted=false；实验数据库候选rejected、未激活。合法候选生成1请求/26855Token，单列学习成本。全部历史候选与故障保存；REPORT.md和harness_audit.json已生成，执行审查六类指标合计全0（范围受已记录事件限制）。不能把失败后低用量当成收益。

新增确认集退化必须拒绝的集成测试，最后全量154 passed、Ruff/diff通过。真实失败后进一步完善回放脚本：连接错误或HTTP401/402/403/429导致诊断失败时立即中止后续，避免再发一串无效请求；该修改只作静态检查，未再次真实执行。

恢复入口：需要用户恢复API额度。沿用030010Z生成的相同候选，不依据验证成绩重生成。保留031633Z已完成的两对不利请求结果并纳入后续汇总，不重跑挑最好；未完成配对需新评测记录，不能修改旧rejected历史来假装通过。默认生产数据库未激活该候选。实现文档docs/SKILL_EVOLUTION_V1.md；当前状态是实现与Mock门禁验证完成、真实提升未证明且实验受额度阻塞。

## 2026-12-15：按用户要求改为EvoAgent式局部更新

用户明确改为局部更新。本轮仅实现/验证本地流程，未调用真实模型、未追加付费实验。旧版本、旧整篇候选和实验记录全部保留，原skills目录文件未改。

新增evolution/patches.py：LocalCandidate只接受已存在Skill名、基线SHA256和最多3项add/remove，不再接收整篇Markdown。add以rule_id及实际积累会话单行观测原文作为来源，附适用条件/操作经验/验证条件，程序渲染标记经验块；原正文与frontmatter保持原样。重复ID不追加；remove需evaluation.feedback中对应rule_id的明确false_positive记录，只能删标记块，不把低分或任务内反驳当成规则误报。移除可恢复原字节内容。生成结果保留原基线正文/摘要、父版本、变更、来源及diff。

EvolutionEngine改用结构化局部变更工具，程序验证引用原文确实存在于本批实际诊断观测，候选仍不激活；验证开始及提交激活前都检查基线摘要，拒绝覆盖用户中途新修改。MockModel协议同步，旧的独立验证/确认、激活/回滚路径保持。SkillStore低层仍保存完整渲染结果以支持版本回放；不代表模型仍能重写全篇。

全量163 passed（真实执行），Ruff与git diff --check通过。新增回归覆盖原文/元数据保留、精确追加与移除、防重、伪造/跨批次引用、整篇替换/标记注入/固定次数限制拒绝、误报确认路径、无确认不删除、基线变化不付费回放及评测期间漂移不激活。

纯Mock可审阅结果results/local-skill-update-mock-20261215T034734Z：BASELINE_SKILL.md、CANDIDATE_SKILL.md、changes.diff、provenance.json；base_preserved=true，候选status=candidate、active=0，不是性能提升证据。当前说明在docs/SKILL_EVOLUTION_V1.md顶部，历史全篇试点明确标为历史。真实模型仍受既有402余额问题阻塞，没有再次探测或扣费。

## 2026-12-15：用户暂停——漏检驱动改造尚未验收（最新恢复入口）

按用户“先暂停”停止本轮开发，不自动恢复、不启动新测试或真实API。本轮全部为本地修改/Mock，未消耗真实API；旧实验、原Skill与其他用户修改保留，未提交/推送。

当前在做的目标是“上次漏检 → 确认原因与可获取证据 → 针对性局部规则 → 不同案例同类故障旧未发现/新发现”，不是追加通用指导或仅减少请求。新增evolution/learning.py：人工/可信评测确认的missed_issue需给问题族、漏检类型/原因、补查动作、单行实际观测原文；可引用同一个积累案例的复核会话，拒绝验证/测试来源、执行失败、不可获取/伪造证据。反馈单独追加learning_feedback表，不覆盖原始会话/评分。CLI新增learning-feedback SESSION --file JSON（不调用模型）。

EvolutionEngine已改为无确认漏检/可处理误报则不调用模型；新增规则要求feedback_id绑定确认漏检，保留局部add/remove；新候选update_mode=missed_issue_patch_v2、objective=missed_issue_transfer，保存原因/问题族/反馈映射。已激活反馈不重复学习。移除误报块维护路径仍保留。Mock来源改为真正输出unknown的合成旧版，再显式确认其漏检，不把正确任务伪装成漏检。

replay.py新增transfer_gate：新补漏候选不能仅靠请求减少激活；验证和独立确认各需同一学习问题族的旧0/新1案例，并不允许其他案例退步。问题族由可信评测提供，不能由Evolution模型随意声称。legacy历史候选原门禁保留。旧标量validate对v2拒绝，CLI validate-skill新增v2回放分支/confirmation-ids，评测评分仍按原component/fault_type精确比较，不放宽匹配。脚本回放记录补problem_family；旧全量自动选例脚本缺少确认反馈时不调用模型，并复制已有人工反馈表。

注意：本轮改造还没有完成验收。最近专项测试为21 passed / 1 failed：tests/test_missed_issue_learning.py缺少DatasetSplits导入，导致test_learning_feedback_must_be_bound_and_learned_once_only_after_activation出现NameError。已知但用户暂停后未继续修复或运行测试。前一版本163项全量通过不等于当前新改造通过；当前不能声称已验证进化效果。

恢复时：先git status，补上述缺失导入，重新运行新增学习信号/既有局部更新专项与全量测试，检查CLI/schema兼容。还需完成“Skill确实改变新任务取证行为”的合成Runtime迁移测试：不同服务/端口的同类探针故障，旧版未定位，新版按新增规则取证定位，正常协议反例不误报；要明确这是Mock接线验证，不是真实模型性能证据。此前已写的静态门禁测试不能替代该运行时行为验证。

本轮说明文档尚未整体更新到v2语义，README/docs/SKILL_EVOLUTION_V1.md顶部仍主要描述v1局部更新；完成测试后需要补漏检反馈JSON示例、CLI入口与新发现门禁。真实验证仍受既有DeepSeek402余额不足阻塞，用户恢复额度前不探测/不重跑，旧失败和不利配对不得删除或替换。


## 2026-12-15：恢复并完成漏检闭环；用户指定无Skill新建、相关Skill追加

用户继续后修复上一节缺失DatasetSplits导入。新增learning/patch/replay专项、合成Runtime迁移、Skill新建回归验收已完成。本轮没有真实API请求，没有修改/删除旧实验或内置Skill，未提交/推送。

最新行为：Evolution根据当前Skill目录和正文判断相关性；相关则局部追加，缺少则提交新skill_name、kind、description与base_digest=null。LocalCandidate禁止更新已有Skill元数据；新建也必须有已确认漏检ID、同批次实际观测证据、适用条件/检查/判定依据。程序渲染SKILL.md候选，只有独立验证和确认通过才激活。来源信号单独存储，生成及回放都核对可信记录；无信号不调用Evolution模型。基线漂移/新名称被占用在付费回放前拒绝；首次新建可回滚至不存在该Skill。

合成Runtime演示同时验证两条路径：results/mock-skill-transfer-20261215T043427Z（追加）、results/mock-skill-transfer-20261215T043439136099Z（新建）。旧任务仅读运行状态而漏检，同积累案例人工复核通过工具取得HTTP探针指向gRPC监听的证据，形成针对性补查规则；不同服务/端口的两例同类故障旧版unknown、新版取证识别；两例正常协议未误判，激活后后续任务加载生效。诊断和进化模型均为显式脚本模型，仅证明Runtime取证链/版本门禁接通，不是真实模型或Benchmark效果。演示默认时间戳已细化至微秒，避免同秒新建目录冲突；冲突时拒绝覆盖原目录。

新增tests/test_skill_creation.py、tests/test_skill_transfer_runtime.py；本轮全量实际182 passed（2.11s），Ruff check全部通过，78个Python文件format检查通过，git diff --check通过。覆盖新建/追加、元数据与原文保留、假反馈/观测拒绝、未完成报告拒绝、独立迁移/反例/确认集门禁、反馈去重、基线漂移和新建回滚。测试临时路径显式放results/test-tmp。

文档更新README、docs/SKILL_EVOLUTION_V1.md；新增configs/missed-issue.example.json。学习反馈CLI先录入可信漏检，再evolve（同案例复核存在时传入两个会话），validate-skill执行独立验证/确认。新补漏候选仅节省请求不能过门禁，需要同族旧未发现/新发现；历史候选规则保留。

用户要求今天看到进化效果。已通过异步问题请求确认是否恢复DeepSeek额度并授权小批真实对照，目前未收到答复；AGENTS.md默认Mock且不擅自付费。此前真实HTTP402阻塞仍以历史记录为依据，本轮没有重探测。只读核对历史积累集中确有节点丢包、Pod网络延迟、命名空间配额、网关误路由漏检，但尚未据此宣称新Skill有真实收益。下一步在额度及授权确认后：只用积累任务真实可得观测确认原因→生成新建/追加候选→冻结独立同族案例及反例→同配置前后对照，完整保留失败/不利结果及生成成本；不能把本轮合成成功或旧失败后低请求数算作真实提升。


## 2026-12-15：用户恢复API额度并明确授权真实Skill前后对照（进行中）

用户明确回复额度已恢复，要求先跑一些真实数据、凝练/更新Skill后再跑同批数据，对比时间/正确率/Token，并将每版持久化。因此本批已获真实付费运行授权，无需再次确认。新增scripts/skill_learning_trial.py，命令python -u -m scripts.skill_learning_trial；默认仅固定3例，不全量运行。独立会话73581，结果results/skill-learning-20261215T044123505897Z。

固定历史积累案例：boutique/admission/54、trainticket/service/17、trainticket/performance/42；根据此前暴露缺陷选取的专项子集，不是代表性随机抽样。两组evolved模式、explicit_feedback=false，总600s/worker180s，请求120s、SDK零重试，max_agents4/concurrency2；Token/调用/轮数不限。只隔离Skill变化。先三例基线；对完成但错判的任务做一次离线复核，复核模型只见旧报告及实际诊断观测，不见标准答案，可使用官方只读工具补查。同族匹配由可信评测模块在复核结束后检查，观测原文在真实source/review事件中校验，通过才写学习反馈。

随后统一Runtime的EvolutionEngine生成新建/追加候选；候选正文不带实例原文/答案、保留局部diff。对同一积累案例显式override回放；同案例复测不是独立迁移验证，本批候选保持candidate、不自动激活。versions/v0保存原技能，versions/vN保存每版SKILL.md、version.json（来源/hash/diff等）、changes.diff；SQLite逐事件落盘。plan.json/source.zip冻结配置与核心源码，environment_manifest.json记录三例tool_cache摘要。学习复核和生成成本单列；原实验不覆盖。

每例run-N.json、progress.json及时保存；结束RESULT.json包含前后正确率、时间/Token/模型/工具总量、节省比例、完成情况及学习会话。401/402/403/429或连接失败记录后中止，不隐式重试。还没有本批完整结论，不能把运行中状态说成改善。首例baseline报告完成但joint0，103.75s/242475Token/31模型请求，结果已落盘。


### 本批中断恢复与用户对纠错监督的澄清

第二例诊断已completed，但官方process-label/trainticket/service/17/milestone.json中里程碑缺description，官方schema.from_dict触发KeyError，原进程73581已退出。原始第二例报告118.30s/444773Token/38调用完整在SQLite，无需付费重跑。专项脚本新增score_run：优先原官方评测，若过程标注缺字段，则明确process=null/process_evaluation_error，组件/类型/联合分仍按原reference严格exact-match，不改正确率判定。没有修改官方仓库或核心诊断代码。

用户提醒EvoAgent反馈驱动并要求以效果为目标。实际再读EvoAgent service.py:record_feedback、evolution_v2.py:RootCauseEvolutionGenerator.generate、skill_evolution.py:auto_propose：存finding/note；LLM分析反馈；Skill自动路径是missed_issue加块/false_positive删块，不是固定自动传整份旧答案和标准答案。OpsPilot按用户当前意图补充积累纠错监督：离线复核输入旧报告+可信评测正确component/fault_type+实际观测，标答案不当观测证据，仍需真实原文支撑；积累集允许该纠错，不向正式诊断/验证/最终测试提示注入答案。

新增--resume仅恢复学习开始前中断：校验核心source_hash未变，加载已有run记录、从SQLite恢复完成但没汇总的第二例，跳过已付费基线，不重新执行。保留原plan.json/source.zip/INTERRUPTED.json，追加resume-时间.json和resume-source-时间.zip说明过程评分容错及离线纠错提示的变更；诊断核心与配置不变。新进程19207已启动，RECOVERED_WITHOUT_MODEL_CALL trainticket/service/17，继续第三例。学习提示调整发生在任何进化/候选产生之前，不是根据候选对照结果调参。当前两例基线均joint0。


### 真实发现：候选未被选择，停止无效对照并修复真实加载链

原批V1生成成功（diagnostic-evidence，追加网关路由/延迟判别/服务配额三块，原正文未改，版本1 candidate），已保存versions/v1。首个候选回放boutique/admission/54仍joint0，54.89s/177190Token/24模型请求；查真实spawn_agent参数发现两个Worker均没有skills，实际完全未读候选正文。不能把这次耗时/Token下降算成Skill收益。第二个候选案例运行中，已对确切本批PID57670发SIGINT停止；CancelledError和实际用量在原SQLite保留。原第三例基线完成joint0，161.49s/539312Token/39模型请求；原三例总383.54s/1226560Token/108请求/joint0。原失效实验及所有花费不删除、不伪装成功。

修复Master创建协议：有诊断Skill目录时spawn schema显式要求skills；空列表须写skill_skip_reason，否则程序拒绝无意识遗漏。由Master按任务选择，不固定专业角色、不自动塞全部Skill。加载正文注入Worker system prompt，追加skills_loaded事件（名称/SHA256/跳过理由/是否实际注入），可验证新版本是否进入真实模型上下文。无Skill目录仍可无技能运行。Mock与相关fixture协议同步，新增test_skill_dispatch.py验证遗漏拒绝、正文真实注入和版本摘要落盘。实际189 passed；并非只验证目录存在。

不能修复Harness后把旧Harness跑的V0作为对照。新增scripts/compare_skill_versions.py：冻结原同一V1（没有重新生成挑更好答案），新目录results/skill-verified-20261215T045756244376Z；新旧两组都用同一修复后Harness和原config，在同三例积累案例逐例交替前后顺序共6次，显式覆盖完整V0/V1技能集合并检查expected_digest实际注入；未用到目标版本就停止且不归因。新进程84958运行中。新库保留V0/V1，source.zip/plan冻结，prior_trial_cost.json保留原批全部会话成本（含中断和失败），原一次性学习成本单列引用，不再生成/复核。

新增scripts/report_skill_trial.py只读JSON生成中文REPORT.md；结束后输出时间、组件/类型/联合正确率、Token、调用、逐例结论和学习开销。当前尚无最终效果结论。正式激活仍需独立验证，三例积累复测不能算泛化证据。


### 有效注入对照首对改善；连接故障保留失败、不替换

skill-verified-20261215T045756244376Z首个完整配对boutique/admission/54：旧版joint0、115.915s/330119Token/37请求，V1 joint1、37.364s/121164Token/16请求；分别有3/2个Worker实际注入对应SHA256正文。V1补查resourcequota并定位namespace/boutique的namespace_service_quota_exceeded，首次真实单例改善已观察到，但不能据单例声称总体或泛化显著提升。

第二例V1发生单个llm_failed connection_error（非HTTP402），161.43s/645966已知Token/43请求，status=failed、usage_complete=false。原脚本按约定中断84958。未重跑失败候选；compare_skill_versions.py新增--resume，只跳过已落盘arms（包括失败），继续原顺序中尚未执行的旧版第二例和第三例两组。原plan/源码快照/INTERRUPTED保留，新建resume说明与源码快照。进程75888运行中，启动明确打印3个SKIP_PERSISTED_ARM，无候选重生成、无失败替换、无核心源码修改。整体资源对比将标明用量不完整；不能把失败后的低消耗视为收益。

补充测试：纠错监督在validation/test上调用前就拒绝读取参考答案和调用模型，专项9项通过；目前全量最后189通过，加上新2项待最终全量确认。Ruff全部通过、83文件格式检查通过。学习/候选/旧失效实验花费均保存在两个批次中，最终报告应分开有效完整配对和全体（含失败）描述。


## 2026-12-15：真实Skill前后复测结束（当前最新状态）

已完成用户授权的小批真实测试并持久化版本，当前无本轮运行进程，无自动重试/后续付费任务。最终有效对照目录results/skill-verified-20261215T045756244376Z（来源学习/失效原型目录results/skill-learning-20261215T044123505897Z仍完整保留）。同一V1没有重新生成，不用旧Harness基线作对照；新旧均在修复后的相同Harness运行，实际Skill注入摘要已记录。3例均原积累案例，未使用最终测试集，属于同例复测，不是独立泛化结论。

最终指标（失败按0计）：V0组件1/3、类型0/3、联合0/3，报告3/3；V1组件2/3、类型1/3、联合1/3，报告2/3。配额案例旧错新对，网关案例旧错/新连接失败（原失败保留，未重跑），网络延迟案例两版均错判为code_artificial_delay。

配额完整且用量齐全的配对：V0 115.915秒/330119Token/37模型调用/65工具调用；V1 37.364秒/121164Token/16模型调用/35工具调用。V1读到ResourceQuota services 11/11，从app/shippingservice服务DNS症状追到namespace/boutique的namespace_service_quota_exceeded根因。该单例观察到准确性及资源开销改善，不能据此称总体显著收益。

全三例描述性总量：V0 905.495秒/1854486已知Token/168模型调用/305工具调用；V1 411.394秒/1335104已知Token/101模型调用/205工具调用。但V1网关任务连接失败、V0网络延迟子请求用量不完整，双方usage_complete=false，不能据原汇总的28%Token下降/54.6%时间下降宣称整体资源节省。第三例V1反而212.599秒/42模型调用，旧202.727秒/36调用，无改善。

一次性学习（3次纠错复核+1次Evolution）另计：72.703秒/321844Token/15模型调用/27工具调用。原型调试、复核/生成、正式对照共15个不同会话，已知Token下界5176904；存在取消/连接错误/未返回用量，不假称完整账单。旧失效原型与取消请求费用也保留，不隐藏。

持久化：versions/v0保存原技能+METRICS.json；versions/v1保存完整SKILL.md、version.json、provenance.json、changes.diff、METRICS.json；SQLite保存全部版本、会话及事件。最终REPORT.md（中文）、RESULT.json（全体含失败）、COMPLETE_PAIRS.json（完整配对补充，明确排除原因）、metrics.csv、ALL_COSTS.json、prior_trial_cost.json、source/resume源码快照全部已生成。V1 status=candidate，未激活；生产内置skills文件没有被改写。后续激活必须另走独立验证和确认门禁。

最后实际全量191 passed（2.29s），Ruff检查通过，83个Python文件格式检查通过，git diff --check通过。核心修复为显式Skill选择及注入审计，已补新回归；离线纠错模型只在accumulation获得正确标签，validation/test在读答案或调用模型前拒绝，已补隔离测试。未提交或推送。

当前缺陷与下一步：网络延迟案例即使加载V1仍将Pod Ready/探针健康间接当成排除网络延迟的理由，并把p50约8秒解释为固定sleep；报告自己承认缺RTT等决定性观测。新增宽尾/网络判别经验未稳定改变最终判断，不能直接把正确标签写成无条件规则。下一阶段可基于该真实失败局部改进验证条件，并对Master重复read_observation/list_agents的无新增信息行为凝练协作经验；仍需保留所有版本和失败，冻结独立验证案例，不用最终测试调规则。当前任务仅已证明三例积累复测中一例起效，不宣称其他两例已解决或系统已普遍提升。


## 2026-12-15：导师进展汇报PPT

用户晚19点汇报，要求简单PPT。已制作6页中文可编辑演示稿，包含封面、系统流程、任务内自反馈与跨任务进化、自反馈12例负结果、Skill三例复测（1例改善/1例连接失败/1例仍错）、下一步。来源与口头讲稿写入每页原生备注。在线幻灯片服务准备失败，按技能流程改用随附Artifact Tool本地生成，不安装替代依赖。文件results/advisor-deck-20261215/output/OpsPilot-progress-20261215.pptx；私有构建/渲染/验证在同目录build。6页结构、可编辑表格、中文字体、备注和布局检查通过；逐页预览检查，未声称已在PowerPoint应用中打开。未增加真实模型调用，无提交/推送。

## 2026-12-15：前端完整调试入口与诊断评分

用户要求所有功能均能在网页展示和调试。本次补齐诊断结果卡（组件、原因中英文编码、参考答案、组件/类型/联合匹配、官方过程评测）、历史任务免费补评分与重新评分、调度/权限/工具/提示词/上下文压缩/Skill加载/预算/原始数据调试面板。评分单独追加持久化，不覆盖原始诊断和历史实验结果，过程标注缺字段不再丢失最终答案分数。

新增网页工作流：积累任务漏检复核、人工纠错反馈、局部候选生成、独立验证及核心门禁激活、版本正文/diff/来源/下载/回滚、五模式批量实验、只读本地历史实验档案及原始轨迹、独立验证副本调试、MCP连接配置与只读工具发现。运行配置/数据用途/显式反馈开关及模型请求参数均可网页设置；工作流进度、失败、用量、取消、续跑和导出均持久化。续跑跳过所有已执行步骤（含失败/取消），校验核心代码/实际Skill/模型一致，不隐式重试付费步骤。更多说明见 docs/WEB_CONSOLE.md。

核心调用链：React页面 → /api/sessions 或 /api/jobs → DiagnosisService / review_diagnosis / EvolutionEngine / validate_candidate → 原有 Runtime/Scheduler/ToolRegistry → Sessions/EventStore/JobStore。正式诊断终止后 CloudOpsEvaluator 读取标准答案，EvaluationStore 保存并返回 UI；不向正式 Master/Worker 注入答案。历史档案以 SQLite mode=ro 读取，验证只写新副本。

实际验证：Python全量202 passed（2.67秒）；前端TypeScript/Vite构建通过；Chrome Playwright 4 passed、2 skipped（两条历史固定会话在当前工作库不存在，未付费创建替代）；新增2条浏览器测试重跑通过。浏览器实际确认原 boutique/admission/2 组件app/cartservice、类型missing_service_account均匹配，里程碑3/3；并完成两案例×两模式Mock批量实验、逐例调试及历史版本库轨迹打开。取消/续跑回归确认a完成、b取消后只执行c，a/b不重跑；历史库评分测试确认读取前后原SQLite文件SHA256不变；MCP只读标记测试查出SDK序列化别名差异，已修复并通过。

部署：原8082无活动诊断，备份results/manual-use.sqlite3到results/console-update-20261215T145039/manual-use-before.sqlite3后平滑更新，沿用原库和原模型配置。原始真实任务未重跑，未新增付费API调用。浏览器验收产生的Mock任务明确标为无标准评分。新截图位于results/console-update-20261215T145039；首次截图路径误设为项目同级results，已修正并重跑，误输出文件未删除。

本次新增主要文件：opspilot/api/workflows.py、api/mcp_config.py、evolution/review.py、persistence/evaluations.py、persistence/jobs.py；前端DiagnosisResult/SessionDebug/WorkflowPanel/ModelControls/MCPPanel；tests/test_console_evaluation.py与frontend/tests/debug-workflows.spec.ts。AGENTS.md已记录前端验收原则。无提交/推送。

## 2026-12-15：汇报专项真实扩展实验（运行中）

用户明确要求“多跑点数据用于汇报，主要自反馈和自进化”，本批真实API已授权。新增scripts/report_experiments.py，准备与付费执行分离；批次results/report-experiments-20261215T070946Z，48个预声明诊断步骤（自反馈12案例×2组；冻结Skill V1的12个独立案例×2版本）。模型deepseek-flash；总600秒/Worker180秒/请求120秒/SDK零重试；Token、轮数、模型/工具调用不限；单个诊断任务依次运行，避免并行负载混淆。

来源固定为results/full-benchmark-20261213-v1/plan.json已有448/145/161划分。排除本地历史库中所有已执行case ID后，按公开system/category分层及固定SHA256顺序选择，未使用根因标签或结果挑样本。自反馈每个公开分层1例共12例；Skill取admission/performance/service及trainticket runtime等6层各2例，共12例验证并按层拆6例discovery/6例confirmation。最终测试集不使用。具体ID、顺序、源代码和运行器摘要、快照cache摘要、候选digest与配置均在plan.json运行前冻结。

Skill沿用已由3例积累纠错生成的同一个V1 diagnostic-evidence（0f44b5ed...），没有重生成或根据新增验证结果改写。源库只读复制到新库，原始学习/失败记录保留但不计入本批诊断量；V0完整集合和V1候选正文/diff另存versions。两组记录实际目标Skill注入Worker计数；未注入的案例不得归因于Skill效果。候选不自动激活；验证门禁仅用于报告。

逐步保存run-NNN.json、RESULT.json、REPORT.md、metrics.csv、progress.json与SQLite，保留失败/取消及不完整用量。计算完整资源配对子集，不能用失败的低消耗宣称节省。401/402/403/429和连接失败停止后续付费步骤，不自动重试。恢复会跳过已归档步骤；发现未归档active会话则拒绝调用，要求先从SQLite恢复，避免重复付费。

前端历史实验库新增plan/progress/RESULT/REPORT展示和刷新按钮，浏览器已实际打开本批汇报，未启动额外模型POST。新实验脚本3项Mock回归验证选择、失败不能伪装节省、完整执行与重复启动跳过；全量205 passed（2.54秒），Ruff与91个Python文件格式检查通过。当前真实实验运行中，不能提前声称提升。

### 本批21步后的连接中断与续跑

已保存21/48条真实诊断时，boutique/scheduling/95开启反馈组的一个子Agent出现connection_error；Master仍completed且joint=1，但usage_complete=false。runner按协议停止后续调用。已检查事件、确认源码和运行器摘要及模型未变，并通过无鉴权GET模型服务/models获取HTTP401，证实HTTP连通（未发模型请求）。保存resume-20261215T*.json说明后，手动恢复剩余未执行步骤；启动日志明确21个SKIP，原成功/失败/不完整用量均未重跑、未替换。续跑PID见本批resume-process.json（10096），原进程已退出。计划48次不变。

目前还存在一条600秒超时（boutique/performance/19关闭反馈组），也保留在统计中。阶段性观察：独立Skill案例boutique/admission/48旧版停在Service/DNS症状，V1实际补查ResourceQuota services 11/11并正确定位namespace_service_quota_exceeded，两个Worker实际注入V1摘要。自反馈codedefect/97两组均正确，开启组Token467834→384119、时间135.26→101.18秒；实际源码工具事件1982证实30000次写循环。也有不利例performance/8两组都对但V1耗时84.12→395.17秒，出现11次重复观测读取拒绝。正反案例均写CASE_STUDIES.md，运行中小样本不能提前下总提升结论。

新增只读报告辅助：scripts/audit_report_experiments.py（协议失败、重复读取、压缩、学习成本）；scripts/plot_report_experiments.py（Matplotlib图，使用已有base Python，缓存写results）。它们不参与诊断源摘要、不改变冻结候选；原runner和opspilot源码没有中途修改。


## 2026-12-15 最新权威状态：用户暂停，前36次固定汇总

用户要求“先暂停，就跑36个，已经跑的记录，下次不要重复”。对确切runner PID10096发SIGINT，进程已退出，实验库running/queued为0，无新的付费调用。收到指令时37条已归档，第38条trainticket/runtime/9关闭组在运行；38已取消，实际400.81秒/78模型请求/925512已知Token（usage_complete=false），从SQLite免费恢复为run-038.json。第37条开启组completed但joint0。两条额外记录单独EXTRA_RUNS.json，不纳入用户要求的36次效果统计，实际费用全部保留。

主报告REPORT.md、SNAPSHOT-036.md/json/csv固定前36次，即自反馈9个配对+Skill9个配对。自反馈组件6/9→6/9、类型/联合6/9→5/9，报告8/9→8/9；完整资源配对子集6例Token2397383→1490175（减少37.8%），时间813.30→544.59秒（减少33.0%），模型请求231→159（减少31.2%）。整体正确率下降，不能只凭子集省资源称整体提升。

Skill V0组件8/9、类型/联合7/9；V1组件/类型/联合6/9，报告两组9/9。1例改善、2例退步；Token4196743→4197291近乎持平（+0.013%），耗时1521.45→1733.55秒（+13.9%），模型请求391→373（-4.6%）。V1保持候选、未激活。这批尚未证明整体效果提升，不能继续使用前24次V1=100%的阶段结果替代36次汇总。

全部38条的RESULT.json/metrics.csv、ALL_COSTS.json保留完整实际尝试；主comparisons明确first36_only。SKIP_MANIFEST.json列38条需跳过（含失败/超时/取消）和原计划剩余10条，STOP阻止启动新调用，USER_PAUSE.json明确restart_authorized=false。下一次用户明确继续才恢复，不默认重跑原案例。若核心代码/模型/Skill改过，须新批次且不能混接旧配对；历史36/24快照不可覆盖。

新增配额专项scripts/quota_skill_trial.py与test_quota_skill_trial.py（Mock闭环1 passed，无API费用）仍未付费执行。prepare核对发现固定验证集该类只有admission/49和48，48已经执行，无法满足两个从未执行新例；程序在创建批次/模型调用前拒绝。未放宽划分、未挪用最终测试，用户暂停后不继续此准备。

后续交接先看本段与AGENTS.md暂停状态，不要根据旧“运行中”段落重启。网页8082仍可读本批报告与轨迹，服务本身保留，不自动发模型调用。


## 2026-12-15：桌面汇报PPT已按前36次数据更新

用户明确要求编辑桌面既有OpsPilot-progress-20261215.pptx。该文件与原输出SHA256一致，未发现用户额外保存修改。按演示文稿技能本地导入后定点编辑，保留6页、封面/流程/机制前三页视觉完全一致；第4页更新为自反馈6完整配对子集Token/耗时/模型请求分别减少37.8%/33.0%/31.2%，同时显示全9例联合66.7%对55.6%；第5页展示独立配额案例旧错新对，同时显示整批7/9对6/9和1改善2退步、V1未激活；第6页更新报告协议、Skill适用范围及不重复续跑计划。原生表格、字体、布局、页码保留，讲稿和来源写入原生备注。

工作与备份均在results/advisor-update-20261215T171329，原版original-desktop.pptx；最终项目副本output/OpsPilot-progress-20261215-updated.pptx，验证后复制回用户指定桌面原路径。6页文件结构、原生表格、字体和备注检查通过，重新导入最终文件逐页渲染与已检查预览一致。未声称在PowerPoint原生应用打开。最终桌面SHA256见delivery.json。编辑未恢复任何真实模型实验，STOP与暂停状态继续有效。


## 2026-12-21：移除 Skill 进化，保留静态 Skill 与任务内自反馈

用户确认删除先前逐路径列明的五个进化源码：opspilot/evolution/engine.py、learning.py、patches.py、replay.py、review.py。skills.py 保留静态 Markdown 发现、frontmatter 校验和按需正文加载，移除 SQLite SkillStore、候选版本覆盖及历史激活版本加载；沿用模块路径，避免额外迁移。通用 Runtime、Master/Scheduler、自反馈、静态 Skill 注入及摘要审计保留。

CLI 移除 learning-feedback/evolve/validate-skill/rollback；skills 改为静态目录。模式仅 single/fixed/dynamic/feedback，旧 evolved 配置在新任务准入时拒绝。API 移除漏检反馈、导出候选及回滚路由，工作流只接受 benchmark；旧进化/验证作业与旧格式批量作业不能续跑，但记录可读。未知 API 在静态前端挂载前明确返回404。前端改为“静态 Skill”目录及正文查看，清除进化操作和第五模式；四模式批量、取消/跳过已执行步骤、历史档案与诊断调试继续可用。

历史进化/版本对照脚本保留原路径，改为明确拒绝执行的退役入口；report_experiments 的旧混合批次准备/续跑也关闭，保留只读的选样和比较统计函数。skill_learning_trial 保留历史统计与本地评分辅助。未改写任何历史批次、数据库、候选版本或实验报告，不迁移、不删除历史表；原 STOP、USER_PAUSE 与 SKIP_MANIFEST 状态不变，未恢复真实调用。历史档案仍使用 SQLite mode=ro。补回归确认历史候选正文可读取，浏览前后原库 SHA256 一致；诊断会忽略 legacy active_skills 内容，也不创建新的演化版本表。

验收：使用 conda opspilot 的 Python 3.11 执行全量离线测试，184 passed（1.95秒）；模型均为 Mock/脚本替身，包含本地快照工具与评分检查，不是重新运行真实实验。原进化测试改为静态加载、正文不被自动改写、历史版本隔离、旧入口拒绝与静态注入回归，未通过跳过旧测试掩盖导入失败。Ruff check 与91个Python文件格式检查通过；TypeScript/Vite 构建通过；git diff --check通过。

Chrome Playwright 定向验收1 passed（3.2秒）：静态 Skill 页面、移除进化按钮、两案例×dynamic/feedback Mock批量、结果和提示词调试。验收服务独立使用 results/skill-removal-checks-20261221/browser.sqlite3，禁止真实模型，8137端口的临时服务验收后已关闭。首次受沙箱限制无法绑定端口/启动Chrome，获得工具执行权限后完成验收，未重启原有服务。测试临时数据及浏览器输出仅写入本次新建 results/skill-removal-checks-20261221，不覆盖历史测试截图或实验数据。

README、WEB_CONSOLE 与 DESIGN 顶部当前状态同步更新；DESIGN 下文及既有进化研究文档保留为历史设计，不代表当前能力。未训练RL、未发起付费API请求、未提交或推送。


## 2026-12-21：LangChain + LangGraph 重构（用户已确认替代旧框架约束）

用户明确确认用 LangChain/LangGraph 重构，并保留动态多Agent、自反馈、静态Skill与历史数据，只运行Mock验证。AGENTS.md同步记录该授权，原“不用LangChain/LangGraph作为核心运行时”的约束已替代；先前移除Skill进化的改动保留，没有恢复进化、旧实验或RL训练。

运行结构：harness/runtime.py由原手写循环改为约97行的图定义和入口；prepare → model → tools/receipt由LangGraph StateGraph推进。harness/execution.py实现四节点的上下文、调用、观测与结果处理，receipts.py独立处理回执JSON修复及有效证据锁定。Master与每个Worker共用编译图，每次调用的AgentExecution独立；Scheduler继续负责Star结构的确定性权限、创建/复用/等待、并发、超时和取消，Master继续决定诊断与反馈动作。没有保留旧执行循环作为备用，也没有将整段旧循环包装成单一图节点。

模型改用LangChain ChatOpenAI.bind_tools/ainvoke与标准消息；工具以StructuredTool注册schema并异步调用，ToolRegistry保留白名单、Pydantic/JSON Schema校验、ToolRejected、超时及静态观测复用。LLMClient在适配边界转换回既有LLMResponse/JSON轨迹协议，使现有Mock、用量记录、API/SSE和历史记录继续可用。补齐旧assistant消息省略content的转换，以及LangChain invalid_tool_calls的原始无效参数反馈，避免无效调用被静默吞掉或导致下一轮消息转换失败。有效工具JSON参数可能由框架重新格式化，语义不变。

保持OpenAI兼容服务的Chat Completions接口，显式输出上限经HTTP extra_body传递max_tokens，避免框架改写为max_completion_tokens后影响既有兼容服务。SDK重试仍由原配置控制、默认0；无额外图节点重试。默认不使用LangGraph的25次图步限制，使用独立超时/取消及明确配置的可选业务限额。没有引入Checkpoint、重启恢复、云服务或额外中间件；LangSmith追踪在图、模型和工具入口明确关闭，记录仍写本地SQLite。

新会话及run_started标记langchain-langgraph，事件增加graph_node，run_finished保存实际graph_path；原事件种类、会话/工具标识及用量口径保留。网页新增“诊断调试面板 → 运行图”，展示本次引擎、Agent节点、实际路径和事件；旧轨迹没有图信息时明确提示，不用当前图补造历史执行。README、DESIGN、WEB_CONSOLE同步更新；DESIGN现在按当前源码描述调用链、图、静态Skill、评分隔离与阅读顺序。

依赖已安装到指定conda opspilot（Python3.11）：langchain 1.7.1、langgraph 1.3.5、langchain-openai 1.8.11、langchain-core 1.9.6；pyproject.toml登记所需依赖。pip check通过。依赖下载缓存和本次临时数据均在新建results/langgraph-refactor-checks内，没有改动既有实验数据库、Skill版本、统计报告、STOP或USER_PAUSE文件。

验收实际结果：全量离线测试188 passed（2.77秒）；最后仅调整测试with格式后模型适配专项10 passed（0.35秒）。94个Python文件Ruff格式检查与Ruff check通过，git diff --check通过，TypeScript/Vite构建通过。原四模式、动态创建与Skill注入、自反馈开关、权限/缓存、取消/超时、回执修复及历史数据库只读回归全部通过。新增图回归覆盖35次工具取证/36次模型调用超过默认图限制、同一编译图的并发运行隔离，以及通过真实LangChain消息/工具绑定与底层SDK Mock传输完成动态自反馈诊断，核对实际Token和模型请求数。另用httpx.MockTransport验证实际HTTP body的max_tokens与无效工具参数往返；这些均未访问真实模型。

Chrome Playwright最终定向验收1 passed（2.9秒）：静态Skill、两案例×dynamic/feedback的Mock批量、结构化报告/提示词调试及实际prepare → model图路径。服务使用独立results/langgraph-refactor-checks/browser-final.sqlite3、仅本机8138端口、真实模型关闭；验收后已关闭本次临时进程，没有重启用户原有服务。第一次运行图验收记录保留在browser-tests，最终记录保留在browser-final-tests，未覆盖历史截图或实验数据。

未训练RL、未调用真实模型、未重新运行既有实验；未提交或推送。当前只证明框架迁移后的工程行为通过Mock/离线验证，不声称诊断效果提升或已验证所有真实模型提供方。


## 2026-12-24：CLI 案例诊断默认参数简化

用户要求除了数据集案例和故障描述，日常参数均提供默认值。现在可使用 `opspilot run --case-id boutique/admission/1 --query 'Partial Service Unreachability.'`。CLI在创建服务/模型前统一补齐运行输入：指定非mock案例即选择真实模型，无需重复--real；默认数据集为项目同级Cloud-OpsBench，模式feedback、总超时600秒、数据库results/opspilot.sqlite3及其他RunConfig默认值沿用。高级参数（含旧--real、--benchmark-root、--db、--mode、--timeout）保留覆盖能力。

无案例run仍默认Mock与合成描述；显式--real且无案例仍可调用真实模型诊断合成环境。数据集案例缺少描述、目录缺少案例ID，以及混用MCP/数据集输入，在读取凭据、创建数据库或调用模型前拒绝。MCP仍要求显式--real。帮助、README、DESIGN和AGENTS.md注明指定数据集案例会产生真实API费用；此简化不授权Agent自动发起真实诊断，不恢复暂停实验。

新增tests/test_cli_defaults.py，模型/环境选择使用Mock替身验证：两参数入口、默认路径/模式/超时、旧--real兼容、自定义覆盖、无案例仍Mock、不完整或冲突输入提前拒绝。本次未读取.env内容，未发起真实API调用，未修改历史实验库或静态Skill；仅测试临时数据写入新目录results/cli-defaults-checks-20261224。

实际验收：专项23 passed（0.76秒），全量197 passed（3.10秒）；Ruff check、95个Python文件格式检查、git diff --check通过。只执行了CLI --help和Mock/离线测试，没有替用户启动真实诊断。未提交或推送。

## 2026-12-24：30例基线的专家池离线分析与可视化

用户要求根据既有30例动态基线日志提出固定子Agent职责和工具方案，并补充占比图/热力图，不重新跑实验。只读分析 results/dynamic-baseline30-20261214-v1：78个角色实例、68种角色名、32次复用，共110次子任务；1449次Worker诊断工具请求含335次本地缓存，1114次进入处理器。按实际工具能力统计，资源状态覆盖30例、YAML24例、日志27例、拓扑/连通性30例、基础设施12例、源码4例；能力标签重叠，不能直接当作固定专家调度次数。

提出V0五类模板：工作负载与配置、应用日志与依赖错误、服务链路与网络、节点与基础设施、源码与代码机制。51/52个YAML任务同时读资源状态，支持先合并资源与配置；低频基础设施及源码存在直接独有证据，建议保留。列出配额漏查、网关路径遗漏、TCP成功不能排除延迟、源码机制不等于正确故障分类等案例依据，明确目前不能证明五类优于六类。方案未实现或激活，不修改生产角色/Skill/源码，不训练RL。

产物 results/expert-pool-analysis-20261224T103845Z/REPORT.md、TASK_INDEX.md、TASKS.json、STATISTICS.json、POOL_PROPOSAL.json、工具CSV及MANIFEST；逐任务保留原库派发、工具和验收事件ID。按冻结Runtime字段锁定语义还原回执，109份与Master等待摘要核对，T028仅有验收事件；修正最后修复候选不等于真实验收回执的T088/T108。工具外层成功不代表取证成功：51次显式错误正文、40次含糊Connection failed单列。

绘制实际工具请求互斥归组的环形占比图和30案例热力图，附PNG/SVG、CHART_DATA.csv、CHART_GROUPS.json与plot.py。五组800/322/263/39/25次，图明确包含缓存、不是专家调度或Token占比，未把零调用解释为零需求。使用现有Anaconda Matplotlib，仅绘图，无新依赖安装。只读审计实际通过，来源数据库SHA256分析前后相同；原实验、暂停文件与既有代码修改保留。未运行诊断或Mock实验，本次校验为离线数据关联审计和图表检查。

## 2026-12-24：固定五类专家模板，保留动态调度与自反馈

用户确认按五类专家池实现，只跑Mock、不启动真实实验；随后明确“网页端先不管”，本次网页源码与API保持原样，不做浏览器验收。开始前检查Git状态，保留既有CLI默认参数简化、文档及测试修改。

新增opspilot/orchestration/experts.py：用同一种不可变配置描述工作负载与配置、应用日志与依赖错误、服务链路与网络、节点与基础设施、源码与代码机制，固定职责/边界/提示词/工具白名单，统一复用AgentSpec和通用LangGraph Runtime，没有建立五个专门Agent类。模板版本five-experts-v1。spawn_agent改为必选expert_id，拒绝未知专业与自定义system_prompt/tools；任务、假设、预期、上下文、实例名、相关静态Skill与派发顺序仍由Master动态决定。

工具权限为模板和当前环境注册工具交集，支持官方名称及mcp_前缀；未知工具不自动授权。源码专家必须有ListCodeFiles和GetSourceCode，不根据故障目录或答案开关；目标服务缺源码仍需记录缺口。补齐只读MCP已知工具中的GetSourceCode。合成环境query_metrics/query_logs分别映射资源配置/应用日志，其他三类明确不可用，未伪造Benchmark能力。回执提示明确区分实际观测、推断、工具错误和时间窗缺口，TCP结果/Connection failed与快照缺项不能混作决定性证据。

Scheduler复用判断同时检查专业类型与工具权限，避免因工具交集相同而把跨专业任务强塞给已有角色；同专业仍支持assign_task多次执行，保留并发、Agent规模、超时、取消与原委派策略。动态/反馈模式使用同一专家池，自反馈开关及反馈→补查→再复核关联继续有效；fixed静态对照改为可用模板各执行一次再汇总，single保持原行为。没有新增默认Token、调用或步数限额，也没有实现RL策略。

新会话持久化池版本、职责、实际可用工具与可用性，AgentSpec、执行事件和每次task_attempt保存expert_id。Master每轮状态只放精简能力信息，完整职责留在初始系统提示词，避免重复复制。兼容旧记录缺少expert_id；离线上下文投影脚本从原始运行配置读取新权限，旧轨迹不补入当前专家池或伪造专业归属。README、DESIGN、AGENTS同步当前约束，静态Skill正文未修改。

实际验收：全量Mock/离线测试209 passed（最终3.26秒），含新增12项专家池测试：拒绝改写专业/提示词/权限、不可用专家准入、实际工具越权拦截、MCP名称映射与源码能力掩码、同专业复用和跨专业补查、五模板在fixed/dynamic/feedback的合成替身执行、反馈关联与持久化、旧/新上下文投影。全量首轮发现状态重复正文、历史缺字段和固定模式缓存口径问题后修复，保留原有上下文有界断言，最终全部通过。Ruff check、97个Python文件格式检查、git diff --check通过。

CLI独立Mock验收：opspilot --db results/five-experts-checks-20261224/cli-mock.sqlite3 run --mode feedback，completed；实际创建资源配置和日志两类专家，2条显式反馈、10次Mock模型请求、2次合成诊断工具执行。记录cli-feedback.json和VALIDATION.json。本次临时数据只写新目录results/five-experts-checks-20261224。30例来源库只读审计再次通过、SHA256不变；历史批次/答案/暂停文件未覆盖，没有真实模型请求、真实实验或RL训练，未提交推送。网页试改已完整撤回，并从恢复后的源码重新生成本地构建缓存，不交付网页新功能或声称网页验收。

## 2026-12-24：避免报告格式差异造成评分误判

用户要求先解决“答案正确但格式不匹配判错”，本次实现报告约束与确定性规范化，不运行真实基线或训练RL。网页继续不改；仅评分缓存的后端版本键更新，避免混用旧口径。

组件目录来自官方全局runtime/contracts.py的SYSTEM_VALID_SERVICES、VALID_NODES、SYSTEM_VALID_NAMESPACES，不读取当前案例metadata来决定候选。CloudOpsEnvironment暴露完整公开目录，finish_diagnosis同时给出component/fault_type枚举。新增normalize_component处理外围空白/引号/反引号、大小写和冒号/斜线书写差异；仅在完整公共目录中裸名称唯一时补app/node/namespace。歧义名称、未知名称不能借助标准答案猜归属；不同kind/资源、Pod后缀、长句或多候选不做模糊匹配。类型沿用固定全标识及已有别名规则，不合并不同故障机制。参数不合法时报告工具拒绝提交，允许模型下一轮修正，不自动改成正确答案。

新会话保存report_original、规范report与report_normalization_version。发现LangChain工具二次校验会使handler收到规范值，因此从被接受的原始工具请求恢复原始提交，不用规范值冒充原始拼写。单Agent/静态汇总提供公共组件目录，并支持仅剥离完整JSON代码围栏；不从说明段落中猜测JSON。原模型事件不改，格式规范化本身不增加模型请求。

评分版本diagnosis-format-v1，主component_accuracy/fault_type_accuracy/joint_accuracy改为规范化后精确匹配；strict保留原始严格分数，normalized保留规范分数，normalization记录预测/参考规范值、字段变化、目录与原始提交来源、format_only_match。参考答案只在诊断结束后的评分读取，分别使用相同固定规则处理预测与参考，不能拿参考来做候选消歧。旧评分缓存通过版本键隔离，新评分追加；历史报告/批次原始结果和统计文件不重写，新旧分数不能直接宣称效果提升。

实际验证：新增27项离线测试，覆盖等价格式、公共目录不读取答案、相同预测在不同标准答案下规范值不变、跨层级/不同服务/不同故障不误合并、歧义拒绝、非法字段不崩溃、工具字段枚举与重提交、完整Mock诊断原始/规范双存、围栏JSON、旧评分追加保留及缓存版本切换。全量236 passed（3.94秒）；Ruff check、99个Python文件格式检查及git diff --check通过。本次测试临时数据写results/answer-format-checks-20261224；没有真实API请求、真实实验、历史库改写或RL训练，未提交推送。

## 2026-12-24：为后续RL与基线增加结构化持久化记录

用户要求先持久化基线需要的数据，未授权启动真实实验。沿用既有SQLite agent_events/sessions，不引入训练服务、消息队列或新历史表迁移。新增persistence/baseline.py，以baseline-trace-v1包装会话事件，旁路采集，不改变Master提示词、调度策略或模型调用次数。用户此前明确网页暂不处理，本次未修改前端或做浏览器验收。

新日志包含episode配置与安全来源元数据、代码/Skill/依赖指纹、专家池与评分版本，Cloud-OpsBench只对指定观测文件和公开工具源码做哈希，不读取当前案例metadata答案。LLMClient仅提供模型名、endpoint host、超时、重试、输出上限等白名单信息，不记录密钥/Settings/headers或完整URL。

每次Master模型请求生成decision_id，保存当时工作状态、结构可用动作与屏蔽原因、准确模型请求事件引用；llm_requested增存实际工具Schema及supplied_tool_names。未提供的动作概率/log_prob记null。保存实际spawn/assign/wait/反馈/读证据/finish等操作、接受与拒绝、原始参数引用，关联dispatch call、attempt与worker run。每次下一Master请求或episode结束保存next_state、区间成本和终止边界。同一轮多操作、同名重复创建被拒绝、复用和并发均保留真实顺序，不伪造六动作串行RL转移。

成本分输入/输出/已知总Token、模型请求事件、实际预算准入模型调用、模型失败、控制工具/诊断请求、实际处理器尝试与缓存命中，保留每次模型耗时、run/expert/phase归属及run耗时。模型请求事件可能早于预算准入拒绝，单列未准入数量；取消中的请求保留未知用量，不能填零冒充完整费用。区间费用是全系统边界间增量，异步Worker费用可跨区间，不将其自动归功于最后一个动作。记录成本与会话账本核对、terminated/truncated、超时/取消/失败原因；reward和reward_version暂不计算。

新增scripts/export_baseline.py：SQLite mode=ro导出episode/decision/outcome JSONL，默认源事件引用，可选include-model-inputs复制准确消息和工具Schema；目标文件必须不存在。评分兼容会话evaluation及当前报告/版本对应的追加评分表，只放在outcome，不回填策略状态；未评分Mock奖励分量为空。案例路径/类别/划分仅作episode元数据，training_split_allowed只表示积累集划分允许，不表示已可训练。旧轨迹没有快照时拒绝补造；缺结束事件保留未闭合状态。README、DESIGN及docs/BASELINE_LOGGING.md说明协议与边界。

实际验收：新增13项日志专项，覆盖四模式对账、状态连续与准确输入引用、动作掩码、并发任务/反馈关联、多操作中的重复拒绝、预算准入与实际请求区分、取消/未知费用、答案隔离、白名单来源、缺库/旧记录拒绝及只读/不覆盖导出。最终全量249 passed（5.00秒），Ruff check、102个Python文件格式检查及git diff --check通过。原30例库只读审计再次通过，SHA256未变。

CLI Mock样例保存于results/baseline-logging-checks-20261224/mock-demo.sqlite3，session 487109ca0dea455b9ccb267b441d5a9c；completed、6次Master决策、10次Mock模型调用、150个合成Token、2次处理器尝试、2个Agent/峰值并发2，各成本核对一致。mock-session.json和包含准确输入的mock-baseline.jsonl（8条episode/decision/outcome）可直接检查，VALIDATION.json保存验收结果。所有测试数据写本次新目录，没有真实模型请求、真实基线、RL训练、历史批次覆盖或Git提交推送。

## 2026-12-24：CLI单例完成后自动评分并保存

用户要求单例跑完自动评分、评分一起入库，只跑Mock验证，真实基线由用户自己启动。新增evaluation/session.py的evaluate_run；cli.execute在service.run返回、诊断终态已经落盘后，Cloud-OpsBench使用既有评分器，MCP/Mock无参考则记录not_applicable。四种模式均覆盖。不新增参数、不调用模型、不改诊断成本或自反馈，不将评分/标准答案回填Master状态。

新评分返回在CLI JSON的evaluation字段，包含规范化主分数、strict、normalization、过程评分状态、评分版本、evaluated_at、diagnosis_status及独立评分耗时。过程标注异常继续保留最终答案分；评分整体异常安全地记录unavailable及固定错误码，不把它当0分，也不覆盖诊断status/error/report。诊断失败无报告仍保存失败与既有用量，参考可用时准确率为0，不从分母删除。

EvaluationStore.append新增可选attach_to_session，同一事务追加session_evaluations和更新会话evaluation；使用与现有API/导出一致的报告/状态/案例/评分版本摘要，确认当前记录已结束且报告未变。报告已变化时事务回滚，旧诊断及旧评分不覆盖；评分存储失败明确返回persistence_status=failed/persistence_error，已落盘诊断保留，不假称评分已经保存。原API的追加行为保持不变，无前端改动。基线JSONL导出直接取得评分，未评分Mock的奖励分量为空。

实际验收：新增10项Mock/离线测试，覆盖四模式CLI自动评分、严格/规范化双分、终态后评分与答案隔离、两处数据库持久化和导出、过程评分不可用、整体评分失败、无参考未评分、诊断失败保留、存储故障及报告变更的原子回滚、运行中禁止评分。全量259 passed（5.63秒）；Ruff check、104个Python文件格式检查及git diff --check通过。

独立CLI Mock验收保存results/cli-auto-score-checks-20261224/mock-cli.sqlite3、mock-cli.json及mock-cli.jsonl：诊断completed，evaluation=not_applicable，10次Mock模型调用；会话evaluation与追加评分一致，评分表1条，导出成功。VALIDATION.json记录验收信息。未使用真实凭据或真实模型，未启动真实基线/训练或改写历史实验，未提交推送。README、DESIGN及BASELINE_LOGGING同步当前行为，用户原单例命令保持可用。

## 2026-12-24：简化单例终端输出，完整记录保留数据库

用户贴出约110KB实际输出，要求默认仅显示诊断结论、评分、消耗和会话ID。cli.run_summary现在展示短摘要：组件/类型、最多160字符说明、规范化评分与标准答案、用量/调用/耗时/并发；失败、评分不可用/未保存及用量不完整仍明确显示。只裁剪展示，不改report、反馈、任务或基线日志。run --json可选输出完整会话JSON；sessions/events/skills/benchmark的原JSON接口保持不变。

CLI进程边界统一接管run期间的stdout，官方工具的查询打印不再混入摘要/JSON，完整打印关联到当次新session保存为cli_console事件。预先生成会话ID传入既有service.run，取消时也能保留已捕获输出并恢复stdout。没有在并发工具线程中分别切换全局输出，不修改Cloud-OpsBench、API或Agent Runtime的推理行为；stderr错误仍可见。完整模型消息、Schema、工具参数/返回、反馈、子任务和费用继续按原协议入库。诊断策略、提示词、Skill、评分和资源配置未调整，已跑真实案例未重跑或改写。

新增10项Mock/离线测试，覆盖默认摘要、线程打印归档、--json可解析及完整记录不丢、规范分/答案显示、失败非零退出、评分异常/未保存提示、取消后的stdout恢复与归档、控制字符过滤和其他命令JSON兼容。初次全量发现已有50ms超时测试会在补查派发前随机超时；仅将测试余量改为500ms，补查阻塞并显式验证已进入补查后才触发超时，未改变生产超时。最终全量269 passed（6.24秒），Ruff check、105个Python文件格式检查与git diff --check通过。

独立CLI Mock验收保存results/cli-summary-checks-20261224/mock-summary.txt、mock-summary.sqlite3、mock-full.json和mock-json.sqlite3：默认输出201字符的短摘要，--json保存完整记录，模型调用仍为10次。previous-run-preview.txt仅将用户既有粘贴文本离线格式化为392字符的新摘要，没有请求模型、查询工具或重新评分。VALIDATION.json记录验证信息。未启动真实实验/RL/网页工作，不改历史批次，未提交推送。


## 2026-12-24：CLI实时阶段进度与分块结果

用户反馈仅最终摘要看不出当前进展，要求每阶段显示在做什么，减少细节并改善排版。新增cli_display.py，将纯摘要格式化和CliProgress独立于诊断执行；默认显示案例/模式/会话头、带累计耗时的Master规划、各专家职责与短任务、节流后的工具类别/请求数、回执返回、自反馈、补查规划、报告生成与本地评分。自反馈只显示支持/反驳/证据不足/执行受阻等状态，不打印反思原文。回执返回明确待核对，不等同于诊断正确。20秒无新输出时提示当前仍在执行，专家取证每8秒最多更新一次；并发专家分别计数。结果按诊断、评分、资源消耗和会话记录分块，按中文显示宽度换行，终端支持时使用颜色，NO_COLOR可禁用。

DiagnosisService可选注入event_listener，SQLiteEventStore先提交再通知；展示异常禁用监听，不影响事件入库。评分在终态后追加evaluation_started/evaluation_finished事件，记录本地评分/保存状态，未将评分或答案注入运行时。CLI保留进程边界stdout收集归档，阶段输出通过原stdout实时刷新。--json不创建进度/心跳，保持纯JSON；默认/API库行为不额外启动模型或工具请求，取消时恢复stdout。未调整专家/调度/反馈/Skill/评分算法或默认限额。

实际验收：4项新增测试覆盖模型仍等待时已看到进度、并发专家节流/缓存计数/心跳、失败回执与待核对语义、反馈和补查不泄露长详情、提交后通知及监听失败保全事件；更新原CLI摘要/取消测试。全量273 passed（6.52秒），专项33 passed；独立Mock输出见results/cli-progress-checks-20261224/mock-progress.txt，10次Mock调用不变。未运行真实案例、训练RL、修改历史实验、网页或提交推送。


## 2026-12-24：第一步——关键证据保护、压缩优先级与类型目标校验

用户授权只实现第一步，保留动态调度、自反馈和五专家，不运行真实实验、不动历史数据。新增CriticalFinding及可选critical_findings/decision_gaps，限定单项/列表长度，包含机制、来源、原文、支持/反驳/不确定性；ReceiptRepair原有效字段锁定覆盖这些字段。旧回执正常解析，新存储默认增加空数组；仅完整保留原summary，不伪造历史结构化发现。新提示词指导专家填写判别机制与关键限制，未改静态Skill。

新增harness/evidence.py，从已验收的全部任务attempt建立带run/agent/attempt来源的decision_evidence；复用后的旧证据与反证不丢。Master及fixed汇总上下文携带台账。prepare_context优先压缩背景/冗余，顶层台账不被二次裁剪，工具JSON同名键没有保护权限；必要时超软目标并如实记录保护区字符数及soft_target_exceeded，不加资源限额。Master软窗口仍24000。fixed汇总的专家台账不覆盖其自身取证，新增可选context_recent_blocks保持汇总自身完整轮次；默认Master行为不变。

CloudOpsEnvironment仅解析官方全局契约fault_contracts，report_schema暴露公开定义、目标类别和通用机制说明；跨字段拒绝fault_target_scope_mismatch，允许Master纠正重新提交，但不自动选择组件或修改类型。single/fixed最终报告也同一校验；无契约不猜，unknown无类别限制。不使用当前案例metadata、标准答案或注入标签生成规则，评分逻辑/版本未改。

实际验收：新增13项Mock/纯结构测试，覆盖多级/极小软目标下原文与不确定性保留、复用反证、同名工具键无保护权限、字段长度及回执修复不改有效发现、三类目标约束与unknown兼容、公开契约不读metadata、错误终态提交可拒绝后纠正。旧测试仅更新新回执空字段的预期。全量286 passed（7.39秒），Ruff check和111个Python文件格式检查通过。初次测试目录父路径缺失已补建；fixed汇总一度因单轮投影导致旧Mock计数循环，已中断该Mock并通过保留汇总自身轮次修复，未涉及真实调用。

新增只读离线回归脚本scripts/regress_decision_evidence.py。结果results/evidence-contract-checks-20261224/offline-regression-v2.json：旧30例与近期同案3次分列，共33会话、120份已有验收回执的台账在24000字符投影及800字符压力二次投影中完整保留；旧scheduling/150和scheduling/10的NODE而非APP错误被契约拒绝。当前d1dea0忙循环完整旧摘要重新进入保护区，关键纯CPU空转事实保留；未重新请求模型，不宣称类型准确率已改善。1份24000字符投影超出软目标，按设计显式记录；保护区最大8733字符。回归输入DB/摘要/回执索引/公开契约前后SHA256一致。历史回执索引沿用既有审计的冻结字段锁定语义重建，不根据当前答案重写。

独立CLI Mock写本次新目录，session 06ebc17fd1b54b60aa30520a158c5cfe，10次Mock调用，终态completed，评分not_applicable，3次Master请求携带非空保护台账。VALIDATION.json、mock-cli.txt与mock-cli.sqlite3可检查。未运行真实案例/实验、RL或网页工作，未改历史数据库/结果，未提交推送。


## 2026-12-24：第二步——以缺失证据为中心的补查调度

用户授权继续第二步，固定五类专家与自反馈保留，仅Mock/离线回归，历史数据不动。新增EvidenceRequest/Check与evidence-request-v1：缺失证据、至少两个候选、expert_id、真实工具参数、目标/时间窗、每个候选的判别预期及无法验证时处理。首次取证可不填写；收集观测后spawn、所有assign以及反馈关联补查必须填写。仅自由文本evidence_gap不再足够；准入前检查专家一致性、可用工具及参数Schema，失败不创建任务/消耗轮次/改变反馈关联。没有按case_id或答案分配专家，没有新增专门Agent类或修改静态Skill。

Master可按需inspect_diagnostic_tools读取公开参数Schema，不执行诊断工具，不将全量Schema重复塞入系统提示；控制调用按原账本计数。补查任务/attempt/事件携带完整请求和父feedback/run引用，反馈保留任务请求；完成后仍需复核，不能自动关闭父项。CLI显示简短“证据补查”进度。Runtime将专家当前请求作为独立user任务数据保护，并保留专家自身工具轮次；Master侧evidence_requests台账免于二次裁剪。预期与实际严格区分，能力不足仍可明确关闭为无法验证。通用调查指引包含创建配额、HTTP404网关配置、网络性能判别和源码停顿机制；不构造固定必跑流程。

新增14项测试覆盖缺结构拒绝、专家不匹配/工具越权/参数缺失不派发、初始可用与后续复用、父反馈和run绑定、执行后仍awaiting_review、Schema查询只读、工具不可用可无额外派发关闭、候选覆盖/结构完整性、关闭反馈模式也要求补查证据、长上下文保留请求且不丢专家工具轮次、持久化事件/请求/反馈。更新原Mock补查脚本显式提供证据请求；测试Mock不再根据文本出现CPU字样选工具，而依据实际获准工具，避免候选文本干扰测试桩。

全量Mock/离线300 passed（7.08秒），Ruff check、114个Python文件format检查及git diff --check通过。只读scripts/regress_evidence_routing.py覆盖旧30例和近期同案3次，共33会话：旧110个已接受派发中50次补查、近期10个派发中4次补查均没有新结构，保留为旧协议记录，不补造计划。两个审阅探针针对既有Service缺失/HTTP404观测，使用原日志真实记录的工具Schema验证配额查证交workload_config、网关配置交service_network、错误专家拒绝与压缩保留。探针明确为人工离线审阅构造，不声称历史模型曾这样规划，也不证明新模型会自主选对。诊断处理器调用为0，源库SHA256前后一致。

重跑第一步结构回归：33会话/120份已验收回执的关键台账仍保留，2个目标类别错误仍被拒绝。结果见results/evidence-routing-checks-20261224/offline-routing.json及offline-evidence-contract.json。独立脚本化CLI展示Mock session 7b409a540a0042d5a9f8a76796a1a6be，12次Mock模型调用、2个专家、1次有父反馈引用的补查、终态completed/未评分，成本对账一致，输出mock-routing.txt与mock-routing.sqlite3，VALIDATION.json记录验收。未启动真实模型/工具实验、RL或网页工作，未改写历史DB/评分/原始结果，未提交推送。


## 2026-12-24：第三步——自反馈核对执行、原文与未决项，明确补查/收口

用户授权第三步，继续仅Mock/离线，保留五专家、动态调度和自反馈，历史数据不动。新增feedback/review.py及evidence-review-v1；Scheduler从真实Runtime事件关联请求/完成、run/step/call稳定引用、实际参数、质量和缓存来源，取消中的部分返回保留，未返回请求与未发起查询区分。已存原事件不改。

Master.submit_feedback强制结构化review：真实引文、观测/推断、每项补查执行覆盖、候选比较、缺口状态和未决项。程序拒绝伪造/外部引用、错误目标参数、计划检查遗漏、错误/无快照/模糊失败被标已回答、partial/blocked任务标证据足够，以及review与disposition不一致。替代查询允许显式说明并给出真实引文，不把执行某个固定流程当诊断成功。复核阶段可定向read_observation，仍保留原收敛策略；close_feedback的evidence_sufficient也需要引用复核，不允许自由文本绕过。低层Controller继续负责观测/反馈链关联，正式Master入口执行新协议。

工具能力边界在审计索引中明确：TCP可连不代表无延迟/丢包，空日志有采样/过滤范围，Connection failed可能为快照缺项，缓存不是新独立时间样本。程序只确认引用和覆盖，不声称自动证明因果或文本claim。已接受复核引文与推断标签、残余限制进入受保护review_decisions/evidence_limits。前轮未决项默认继承；需要明确resolved_uncertainties与有效引用才解除。未决/无法验证/执行阻断由程序附到最终report.evidence_limits，CLI显示简短证据边界。自反馈关闭时不强制复核字段。未改静态Skill、评分、默认资源限制或Web。

新增18项Mock/纯结构测试覆盖真实引用/伪造引文/跨会话引用、错目标、工具失败/缺快照/模糊失败/不支持、检查覆盖和partial验收、显式替代证据、缓存来源去重及能力边界、未返回请求、拒绝复核不关闭父项、close不能绕过、取消保留已返回数据、最终限制、仅缓存补查触发no_new_evidence且不再扩展、保护复核引文/未决项、前轮缺口继承与引用解决。原脚本Mock增加显式合成review；仅调整上下文测试按运行时实际UTF字符计数，仍保持4000字符阈值。最终全量318 passed（6.51秒），Ruff check和117个Python文件format检查、git diff --check通过。

只读scripts/regress_evidence_review.py核对旧30例与近期同案3次，共33会话；33个程序构造的引用探针均可找到原文，伪造引文与外部引用均拒绝。该探针只检查完整性，不是历史模型产生的review；旧10条自由文本反馈原样保留，不补造新字段。工具返回分类统计为available1200、empty_result266、failed10、ambiguous40、unsupported16、unavailable18、object_absent17，分类是接口返回边界，不是故障正确率。第一步33会话/120份回执的保护回归仍通过，2个目标类别错误仍拒绝；第二步2个审阅路由探针仍通过，54次旧补查缺新结构仍保留历史原样。结果见results/evidence-review-checks-20261224/offline-review-final.json、offline-evidence-final.json、offline-routing-final.json，源库/索引/契约SHA256前后不变。

最终独立脚本化Mock session 71b94549ac274ee887092394939ca474：12次Mock模型调用、2条已引用复核，补查后明确unverifiable收口、类型unknown，自动保留1项证据边界，评分not_applicable；成本对账一致。输出mock-review-final.txt和mock-review-final.sqlite3，验收VALIDATION-final.json。未启动真实API/基线/训练，没有历史评分或原始数据改写，未提交推送。结构与Mock通过不能推断真实正确率提升。


## 2026-12-24：原30例新基线的一条命令启动与中断续跑

用户要求封装批量脚本，真实实验由用户手动启动，结果results/baseline-v2.sqlite3，历史数据不动。新增scripts/run_baseline_v2.py：用户执行python scripts/run_baseline_v2.py --real；读取旧plan.json同一30例及query，保持顺序，当前feedback模式逐例调用当前Python的单例CLI，沿用阶段输出与诊断后评分，未使用旧benchmark汇总入口。未加Token/模型/工具限额。

新库保存baseline_v2_manifest和baseline_v2_attempts；源码/依赖/静态Skill/启动脚本/案例/执行方式冻结，版本变更拒绝拼接。兼容同版本既有单例记录，只读核对原provenance后跳过，不覆盖会话。所有会话状态及启动前预留的尝试都跳过，失败/取消/超时不自动重跑替换分数。预留记录处理进程在API调用后被杀但未落会话的情况；这类尝试在最终attempts_without_session显式列出，不能冒充完成。未生成会话的启动异常停止后续调用。文件锁防止同库重复启动，真实子进程继承锁；Ctrl+C保存中断标志并退出，重启从未尝试项继续。保护旧计划目录和已有五专家库，不删除锁文件或任何历史文件。模型配置沿用CLI，请用户在整批与续跑期间保持一致；不把密钥或完整Settings写批次清单。

提供--dry-run无副作用检查30例，--mock独立合成流程，默认baseline-v2-mock.sqlite3且禁止写默认真实库；Mock用计划case_id作追踪，工具/模型均合成，无标准答案评分，不构造真实效果数据。README和docs/BASELINE_V2.md记录命令、查询、中断/失败/仅预留无会话的语义。

新增10项测试覆盖无副作用dry-run、重复/错误划分清单、实际Mock30例含同版本既有记录接管、30例完成后续跑零调用、取消/失败跳过、中断无会话预留跳过、未生成会话启动失败停止、同库并行锁、版本变化拒绝、历史路径与Mock/真实库隔离、真实命令数组参数及继承锁（真实子进程在测试中拦截）。全量328 passed（12.21秒），专项10 passed（4.22秒），Ruff及119个Python文件格式检查、git diff --check通过。

独立验收读取实际原计划：dry-run与原30例及顺序完全一致；--mock写results/baseline-v2-launcher-checks-20261224/mock-batch.sqlite3，30份completed且evaluation=not_applicable；第二次执行started=0/skipped=30。dry-run.json、mock-run.txt、mock-resume.txt及VALIDATION.json可复核。旧plan.json、旧30例runs.sqlite3与five-experts-baseline.sqlite3前后SHA256一致。真实baseline-v2.sqlite3未创建，无真实模型/API或真实实验启动，未提交推送。


## 2026-12-25：修复真实v2的上下文丢失与协议纠错循环（不恢复真实实验）

用户暂停后授权：保住最近工具返回、上下文去重、简化补查/复核，用现有6条日志离线回归和Mock，历史数据不动。只读审计确认5次diagnosis_timeout（各600秒）、1次cancelled，全部无报告且finish请求0；4例review、1例action、取消例execution。已知Token合计6,036,092，全部usage_complete=false；Master占已知用量88.2%。这不是5份报告分类都错，而是系统没推进到提交报告，失败评分与花费仍保留。

根因：Master有state时允许最近整轮归档，兜底mandatory甚至丢所有assistant/tool；160次成功read后的请求没有tool消息。读取结果被截短状态替代，再读遭already_read拒绝且错误也可能丢失；长候选与outcomes键相等、手抄引文/未决项字面一致产生额外纠错。旧测试曾把删除最近轮次当正常预期，是验收方向错误，不能用过去Mock数量推断真实可运行性。

修复：compact始终保留最新完整assistant/tool轮次，fallback不删除/剪裁该轮原文和错误；后台归档/结构压缩保留关键事实，溢出标记真实记录。不增加Token/调用限制。新增state.project_state纯投影：去掉agents回执副本、审计/原文/读取历史副本，引文在decision_evidence仅一份，其他用引用，读取历史发最近4条元数据。Master指引缩短，减少重复专家/工具描述，终态Schema只在可提交时开放。

read_observation重复调用返回同一完整缓存，不再拒绝；真实工具摘录不再JSON字符串套JSON字符串。evidence-request-v2的outcomes可用短标签/可省略，保持候选去重、专家和工具权限/参数校验。evidence-review-v2可只提交evidence_ref，程序附真实原文；checks可由真实调用派生。假引用/错误目标/无可用返回/partial充分性等核心校验保留，并提供可执行的错误提示。未决项用短ID，无法识别的解除项只留warning并继承原问题，不再卡死反馈也不误清除。未修改Skill、评分、五专家/自反馈或Web。

新增8项针对本次回归的测试：不可压缩背景与状态下保留最新并行工具/错误原文、投影单正文/幂等/原档不变、短标签计划、引用式复核及真实覆盖、原文无多层转义与重复读取幂等、内容驱动Mock在软溢出下读后提交（2次模型调用）、未知旧问题写法保留而不阻断、引文错误的可见提示后改用引用完成报告且无重复read。修正旧测试对丢最近轮次、重复读取必须报错、候选长文本键相等和未就绪报告Schema的错误预期。完整336 passed（10.90秒），专项8 passed（0.54秒），Ruff/check与格式、git diff --check通过。

只读scripts/regress_paused_baseline_context.py：6会话、291次Master输入全部保留最新轮次，原160次成功读取后的返回全部送达；15份旧被拒计划原样结构兼容v2；4次引文错误和2次未决项错误，按已记录ref机械迁移为引用式提交后通过协议检查。探针不构造新模型输出、不重诊断/重评分。使用原系统提示作保守回放并只恢复当时已完成且已知的回执，消息字符11,301,117→9,100,104（-19.48%）；不等同真实Token降幅，更不代表能把旧5次失败改成成功。源库前后SHA256均c9e479822cdfe85c7f8340e921c3a4ebe83e7a35cefa5b23bc5404823b1551a3。

结果results/context-repair-checks-20261225/offline-six-runs-protocol.json、CAUSES.md、VALIDATION.json。独立CLI Mock写新mock-fixed.sqlite3，session 50a528668c7744bdab84b9c841550423，10次Mock调用、completed并调用finish一次、not_applicable；mock-fixed.txt可检查。没有真实API、没有恢复原批次或重跑已尝试案例，没有改旧6条会话/费用/原评分；源码变化后旧v2不可续混，未来真实验证需要新批次与用户授权。未提交推送。


## 2026-12-25：阻止Master普通文字退出、读取去重与专家证据范围

用户授权继续修复最新真实单例暴露的三项问题，只离线/Mock，历史数据不动。原session2383b33182b345d280b775f7b84c368d在197.59秒以missing_structured_report退出：39次read，submit_feedback/finish均0，最后event494是普通文字复核。未自动恢复真实实验。

通用AgentRuntime增加可选terminal_required和continuation_provider，只有Master启用；普通stop输出进入prepare，下一轮提示当前阶段/待审任务/允许动作，成功终态工具才完成。超时、取消和显式限额保留。context保留最近真实工具轮次及其后的普通文字，避免续跑时上一工具被挤掉。子任务/单Agent默认结束语义不变。

新增incremental_read：按同查询交付区间（忽略limit变化）及同run精确原文去重，重复仅返回引用/进度提示；重叠页只发新增后缀，新页不挡。重复末页在review阶段暂时隐藏read，要求先submit_feedback，成功后重开。原文缓存和归档仍在，重复提示不视为新证据；不加累计资源上限。该规则替代上一轮“重复读取整页返回缓存”的行为。

专家取证每轮附缺口、已尝试checks及剩余查询。结构化补查仅允许未尝试check的工具与参数，默认参数经相同Schema归一；查完（含失败）后移除查询Schema并回执，失败不等于充分，需保留partial/blocked。未执行完计划的completed被拒绝，修过格式的回执也能重新回调查。初查保留探索，用service/service_name锁定首个服务及Master描述/假设/预期明确的相关服务；资源表/观测上下文不能授权跨服务扫描，其它范围要交回Master。范围控制不认证首选目标/推断正确，也不解释所有非服务工具参数。五专家和自反馈保留，静态Skill未改。

新增12项专项，最终全量348 passed（12.29秒），专项12 passed（0.44秒），Ruff及157个Python格式、git diff --check通过。全量首次因验收父目录未创建出现fixture错误，创建独立目录后重新完整通过，无业务结果被替换。

scripts/regress_protocol_progress.py只读最新日志：22个Master输入、42条最近工具返回完整；39次读取中26次整段已交付、1次部分重叠，沿旧动作计算excerpt字符52178→19530，仅是交付对照，不是Token节省。event494的新协议结果prepare而非completed。旧初查25次服务扩展要求Master确认，不等于全是无效查询，也不补造旧日志不存在的checks。源单例与baseline-v2 SHA256和上次审计一致。

新验收结果results/protocol-progress-checks-20261225/{offline-single-final.json,VALIDATION.json,SUMMARY.md}。独立mock-verified.sqlite3完成并成功finish一次，10次Mock调用、150合成Token，评分not_applicable，输出mock-verified.txt。无真实API、无新真实评分、无历史费用/会话覆盖；Mock通过不能推断真实收敛和Token降幅，未来真实验证仍须用户启动独立新批次。未提交推送。


## 2026-12-25：成功单例后的状态副本与Schema重复载荷优化（历史记录，现已回退）

用户授权仅优化交付、用最新成功日志离线回归/Mock，历史数据不动，不启动真实实验。源sessionfc63c6c4ad5541569b5d1e216de34603的event371曾同时携带共享状态38534字符、list_agents副本33089和等待回执7623，inspect共10次。

list_agents改为身份/状态/错误及共享证据引用；wait_agents仅移除台账中已有的关键发现/缺口，未在台账的原brief比较/摘要/证据/额外字段仍交付；缺台账时保留brief，失败保留partial。原始回执/诊断返回不删不改。project_state跨来源相同引文保留一份正文，所有来源引用保留。

新增每诊断独立SchemaCatalogue，完整定义SHA256版本化；inspect只给引用，当前规划正文在受保护diagnostic_schemas保留一份。成功派发/收集后归档活跃定义，review/report不发诊断Schema；再规划inspect可恢复，定义变更更新版本，不跨会话共享。schema_index只列缓存名称，避免每轮重复全指纹。实际可执行tools仍每轮完整携带，权限不变；仅去Schema节点展示title，参数名、描述、enum/default字面数据和验证约束不改，长Schema也不压坏。

新增11项专项，最终全量359 passed（16.26秒），Ruff/check及160文件格式、git diff --check通过。专项包括Schema感知Mock查看/重复查看后自反馈提交，以及每轮真实tools载荷仍完整。

scripts/regress_state_delivery.py只读最新日志：25次Master输入，31条最近工具返回按新接口完整交付，原文读取/错误不改；关键证据/计划/复核/限制保留，7组旧计划工具参数通过当时Schema校验。固定原系统提示与决策的消息JSON844306→808855、API Schema191397→167522，合计1035703→976377（-5.73%），单轮正文峰83353→46652（约-44%）；是字符对照，不是Token/费用预测或新诊断评分。

结果results/state-schema-checks-20261225/offline-final-verified.json、SUMMARY.md、VALIDATION.json。独立mock-final.sqlite3会话91647535ab574fd5bd7652af1919d34e完成、finish成功一次、10次Mock调用/150合成Token、not_applicable，输出mock-final.txt。源成功库、前次失败库、baseline-v2 SHA256与审计记录一致。无真实API/实验、无历史会话/评分/费用修改，未提交推送；未来真实验证仍需新批次。


## 2026-12-26：按用户要求回退到状态/Schema优化之前

用户取消后续修复，明确回退到状态副本与工具Schema重复载荷优化之前，即原348测试版本。保留Master普通文字续跑、最近工具轮次保护、增量读取与专家查询范围；撤回SchemaCatalogue/引用式list_agents和wait_agents/Schema标题压缩，以及未完成的超时入账、源码派生读取与补查上限修改。未重置整个Git工作区，保留此前工作。

源码指纹与优化前真实成功会话fc63c6c4ad5541569b5d1e216de34603完全一致：dd080f53b0ca8dbc274343049403a649cb91c10a9658875d50da29a49db5b647。全量348 passed（12.94秒），Ruff/check与格式、git diff --check通过；未运行真实实验。此为用户指定旧版本恢复，不宣称旧版本已修复审计发现的问题。

回退前文件与撤回的新增文件保存在results/rollback-before-state-schema-20261226T075129Z，未删除；具体路径/哈希见MANIFEST.json。历史实验、离线审计报告及费用记录保留，6个来源数据库SHA256前后一致。未提交推送。


## 2026-12-26：修复超时证据、按槽位派发与源码连续取证

用户明确授权实施新方案，仅Mock/离线。以回退348版本为基线，未恢复状态/Schema载荷优化。正常/超时/取消/失败统一record_observation，成功原文/引用/实际参数幂等入账，失败不伪装完成；partial和未读文件进入保护台账，Agent索引去掉新增重复正文。来源描述允许512字符（仍建议160），最新161字符不触发模型格式修复，其它字段/证据校验不放宽。

initial_agents、additions_per_round、max_replanning_rounds默认None，当前configs/delegation.json同步；按空闲并发槽（默认3）准入，独立问题可并行、槽满等待、释放可补派。结构化完全重叠的活动查询拒绝。原数值限制可显式设置，实例规模/600秒总超时/独立90秒子超时不变。无新增只提示进度，不全局封死；静态环境停滞后的全已知查询计划拒绝，新方向及实际列出未读文件可继续。优先复用保留，无可复用专家时不因空reuse_reason拒绝新专业。

SourceReads在通用Runtime中只为source_code按实际ListCodeFiles派生既有GetSourceCode权限，同app/真实相对路径、不跨app/不猜路径、不扩工具白名单；同任务读相关文件，不要求另派任务/全量扫描。来源授权事件可追溯。五专家/自反馈/静态Skill和评测隔离保持。

最终361 passed（13.24秒），新增专项13项；Ruff和160文件格式、git diff --check通过。初次全量发现partial在台账与Agent视图重复使旧4000字符测试超出，修重复而未提高测试阈值；服务级测试曾误期待CLI自动评分字段，改为明确未评分。

离线脚本scripts/regress_scheduling_recovery.py只读6库13会话36子任务，356条成功返回原样保留；最新超时8→11且partial3，4次实际列文件后可继续读，同app/Schema校验保留。rollback源码与网络任务在新默认槽位同时准入，未执行缺失工具或重评分。旧事件/评分/费用及配置不追改，SHA256前后一致。

结果results/scheduling-recovery-checks-20261226/offline-final.json、VALIDATION.json、SUMMARY.md。CLI Mock 1e56b5bc584b4998b39c50a2ff14ca2c报告完成且not_applicable；服务级恢复Mock 523b2ce062444090bcdac19c5992e9f6先超时保留证据、再复用读源码、自反馈后完成报告，未评分。模拟取消请求使usage_complete=false，如实保留。未真实调用/训练/启动批量，无正确率或Token收益推断，未来真实验证用户用新批次启动；未提交推送。


## 2026-12-26：修复源码依赖绑定及复核协议反复退回

用户授权仅Mock/最新日志离线。保留此前修改与五专家/动态调度/自反馈/静态Skill；未恢复已回退的状态/Schema缓存优化。SourceReads将实际列出且有权限的同app文件读取与旧计划中ListCodeFiles依赖路径一对一绑定，执行attempted_checks和复核check_coverage共用规则，source_read_authorized保存bound_check_indices。绑定仅代表执行尝试，不证明target语义或故障因果；其它参数、显式路径、跨app/不安全/未列路径边界保留。新计划引导只列文件后同任务读取，不填虚构路径。

复核升级evidence-review-v3，checks默认可省略，程序补实际执行覆盖/引用；显式逐项引用无需在citations再抄，已执行检查的错配引用可补真实来源。未执行/不可用/任务失败/未知引用等不再整次反复退回，保守降needs_followup并保留具体缺口；未知引用排除，不能当证据；缺失status默认inconclusive，不能升级充分。显式followup不被自动关闭。无效问题解除只警告且继承原问题；伪造原文仍拒绝。Master收到规范化gap_status、warnings、remaining_uncertainties和下一动作提示，原请求事件及规范化反馈均留痕。

全量368 passed（14.10秒）；新增8项专项、更新原拒绝测试以验证缺口/引用仍受保护。独立CLI Mock完成报告，10次Mock模型调用/150合成Token，not_applicable；专项验证源码同任务完成及反馈一次入账后可显式关闭无法验证缺口。Ruff/check与131文件格式、git diff --check通过。

scripts/regress_protocol_binding.py只读会话1a91d816f489452586ac83ff2308dbc7：首次源码任务重放3条已返回工具结果，三个检查均入执行账本，首个格式有效的历史回执可完成，无额外重读；35次反馈按当时独立证据/规划快照回归，原27次失败的新协议快照均可安全入账，证据不足保留待补查，不拼接成新的成功轨迹。另执行引文/来源完整性离线回归。源数据库SHA256前后一致，未重评分/改费用，未调用真实工具/模型或恢复批次。结果results/protocol-binding-checks-20261226/SUMMARY.md、offline-verified.json、integrity-final.json、VALIDATION.json。未宣称Token降幅或真实正确率改善；未提交推送。


## 2026-12-26：执行期重复读取与DSML文本调用协议修复

用户授权仅用最新日志离线/Mock，历史数据不动，不真实运行。保留已有修改、五专家、动态调度、自反馈及静态Skill。read_projection在已有观测上对重复分页自动前进至未读页，保留原文/引用及requested/actual offset；无剩余内容时执行/复核阶段均暂停read_observation，同批排队调用也不能绕过。新收集run或反馈成功释放；重复等同一run不算新进度。不新增Token/轮数等资源上限。

新增harness/text_calls.py，Runtime先识别顶层DSML calls/invoke/parameter，恢复原生调用结构后走原权限/计划/参数/超时/缓存/计量。原始llm_responded留存，新增恢复/拒绝事件，实际参数结果走常规工具事件；不解析工具返回/JSON回执/代码围栏引用，不重复恢复已有原生调用。畸形调用要求重发原生tool_calls，不送回执修复；修复阶段工具仍禁止执行；无可用查询提示用实际观测提交JSON，未执行问题保留gaps/partial/blocked。

全量381 passed（14.12秒），新增13项专项；Ruff/check与134文件格式、git diff --check通过。独立CLI Mock会话64cf7c7e9a2a4f1bb379ea5e36973f91完成报告，10次Mock调用/150合成Token，not_applicable。

scripts/regress_execution_protocols.py只读最新会话e8b1ddd76a58431d8312656506f2f14d。固定59次旧读取动作：35次旧重复返回；新交付9次自动向未读页推进，32次旧动作在停读阶段受限（含8次旧轨迹原本会交付新内容，需在收集/反馈后再读取，不能算32次无用调用）。4段DSML（事件79/83/347/991）路由到工具校验而非回执修复；7个请求均按原计划范围拒绝，当时真实available_tools均为空，没有补执行或伪造执行证据。只回放已有响应和公开Schema，不调用模型/诊断处理器，不模拟新决策、不重评分。源库SHA256前后一致，费用和历史记录保留。

验收results/execution-protocol-checks-20261226/{SUMMARY.md,VALIDATION.json,offline-final.json,mock-final.json}。无真实实验/RL/历史批次启动，无实际Token收益或正确率改善声明，未提交推送。


## 2026-12-26：固定10例新批次启动器

用户要求封装扩大验证脚本，真实实验由用户启动。新增scripts/run_pilot10.py，默认真实库results/baseline-v3-pilot10.sqlite3、Mock库独立，显式--real/--mock/--dry-run/--summary四选一。固定原30例积累集中的10例：原失败/取消前6例，加boutique/admission/54、runtime/26、infrastructure/23、trainticket/performance/42，共8目录类别/两个系统；非随机目的抽样，不用于估计全体准确率。读取旧计划核对query/split及不与validation/test重叠，不读取标准答案来选样本。

复用run_baseline_v2.run_batch，仅增加可选子集、批次元数据、指纹提供器和动态进度总数，原30例默认接口保留。串行同解释器子进程，保留当前单例600秒及自动评分；锁/预留先落盘，中断续跑跳过所有已记录或已尝试案例，失败/超时/取消/无会话预留不自动重试。新启动器只接管有本轮batch_id的库，拒绝历史库、真实与Mock混用；源码/依赖/Skill/启动器及白名单模型配置写入manifest并逐例重检，变化要求新库。模型密钥/完整URL/Settings异常值不记录。

结束后自动只读汇总报告数、保存的组件/类型/联合评分、Token完整性、总耗时、读取/DSML/回执修复计数；未运行/无会话/未评分分开，不缩小分母报准确率。--summary可单独查看已有本批次库，不启动诊断。README已补启动与续跑说明。

最终389 passed（15.45秒），新增8项启动器专项，包括10例Mock全部完成与再次启动全跳过、预留中断与失败保留、配置变化拒绝、历史库哈希保全、划分隔离。首次测试发现无agent_events的预留/失败库不能汇总，补齐空表处理后通过。Ruff/check、136文件格式与git diff --check通过。独立10例Mock全部生成报告、共1500合成Token、全部not_applicable；同命令再执行started=0/skipped=10，无重复会话。结果results/pilot10-launcher-checks-20261226/{VALIDATION.json,mock-summary.json,pytest-final.txt,resume-final.txt}。最新真实库c2a125...SHA256未变；未启动真实实验、未训练RL、历史数据/费用/评分未修改，未提交推送。


## 2026-12-26：用户取消默认时间上限

本次明确授权替代旧600秒总超时及独立90秒Worker默认；未改变五专家/动态调度/自反馈/静态Skill。新增harness/timeouts.py统一TimeoutSeconds解析，None/0/none/off表示不限、正有限数表示秒；拒绝负数/NaN/无穷/bool。RunConfig.timeout/worker_timeout/tool_timeout、AgentSpec.tool_timeout、Settings.llm_timeout默认None。总与Worker时限仅对已配置有限值取最小值；Master等待控制工具兼容None，不补回+5或其它隐式值；单/固定/动态/反馈四模式均传递工具时限。API ModelOptions请求超时默认None，显式有限值仍保留。

CLI --timeout改默认不限，新增--worker-timeout/--request-timeout/--tool-timeout；run请求超时以CLI为准，默认显式覆盖旧.env LLM_TIMEOUT=60，避免只取消总时限却继续被SDK60秒截断。未读取或修改实际.env；更新.env.example为0，README/DESIGN记录当前行为。pilot10指纹记录实际CLI请求时限None。SDK/httpx明确None、asyncio.timeout(None)不产生本地deadline；并发权限、手动取消、用量完整性仍在，未添加Token/步数限额。上游服务自行超时/断连仍会作为错误处理。

新增23项专项，最终411 passed（16.58秒），Ruff/check、138文件格式、git diff --check通过。验证所有模式无隐式deadline、SDK实际请求timeout扩展均None、旧配置覆盖、显式有限总超时仍生效、手动取消落库。初测nullable约束顺序不兼容None，已修；旧测试对象替身不支持Settings.model_copy，改为真正离线Settings验证覆盖，不改生产逻辑绕过校验。

独立CLI Mock报告成功，总/Worker/工具时限null，10次Mock调用/150合成Token。results/baseline-v3-pilot10.sqlite3只读核对7条（4次总超时、6次子任务超时、0 running），SHA256前后一致。验收results/unlimited-timeout-checks-20261226/{SUMMARY.md,VALIDATION.json,history-audit.json,mock.json,pytest-final.txt}。未真实运行/恢复批次/训练，历史会话、评分、费用与超时配置未改动。源码/默认配置已变，旧批次按指纹隔离拒绝续接，未自动重跑失败；未提交推送。


## 2026-12-26：复用上批成功案例，初始化当前版本续跑库

用户要求新库保存最近10例中的成功案例并跳过，进一步明确允许复用旧600秒版本的2例，保留旧版本来源，其余8例用最新代码运行。最新不限时库只有1条取消，未当作成功；来源选results/baseline-v3-pilot10.sqlite3中最近每案例状态completed、正式报告存在且已保存联合评分=1的记录。

新增scripts/seed_pilot10.py，必须新建不存在的目标，不覆盖源/目标；源只读且无running，核对同固定10例/模式/划分/描述、执行类型和原始源码provenance。默认拒绝不同版本，只有显式--allow-previous-version才接受。原sessions、agent_events、session_evaluations连同ID/时间/JSON逐行原样复制；单独pilot_reused_successes保留来源库哈希、原版本/配置、原会话ID、same_current_version_and_config=false及not_reexecuted标记。新manifest冻结当前源码/启动器/模型配置，尝试表写reused_success供既有启动器跳过。没有伪造新运行、重评分或改费用。

run_pilot10.summary排除复用行及事件的当前版本报告/评分/Token计数，复用结果和历史Token单列；原默认无导入库行为不变。实际创建results/pilot10-current-with-successes.sqlite3：导入boutique/scheduling/150（0b54e1cbe4384a62bb95f0ab8378661a）、boutique/service/3（53b0d47c1d374d38a359bae0a48c8464），共2会话/1189事件/2评分；其余8例未启动，新发生Token=0。manifest与当前fingerprint、10例清单完全一致，完整性检查ok，源库SHA256不变且三张表逐行相同。

新增6项合成专项：原始行/旧版本/费用统计分离、只跑剩余8例的Mock集成及再次全跳过、跨版本显式同意、拒绝覆盖、拒绝活动源、禁止Mock真实混合。全量417 passed（18.74秒），Ruff/check与140文件格式、git diff --check通过。验证结果results/pilot10-reuse-checks-20261226/{VALIDATION.json,seed-result.json,summary.json,pytest.txt}。未真实运行/训练、未自动续跑，历史数据不动，未提交推送。


## 2026-12-26：默认关闭显式自反馈；只读审计正在运行的长会话

用户要求默认关闭自反馈，期间要求检查半小时未完成的案例。RunConfig/CLI/Master缺省改为dynamic/feedback=False，网页初选、新生成批量计划、30例和10例启动器同步；显式--mode feedback和API explicit_feedback覆盖继续有效。关闭模式不注册反馈工具，不要求反馈复核/关闭阶段；保留固定五专家、并行动态派发、按证据缺口补查、静态Skill、报告校验。重复读取提示与普通文字继续提示按开关分支，避免关闭时指向不存在的反馈工具。未增加时间/Token/轮数上限。

批次模式纳入清单，旧模式/旧指纹拒绝续接，不修改历史manifest。已授权复用的成功行保留原模式与来源；prepare_database仅对pilot_reused_successes中原会话豁免目标模式一致性，案例/划分/环境和批次清单仍校验，费用独立统计。离线上下文回放按历史配置恢复反馈开关，合成worker future按记录完成状态投影；不执行历史工具或写回历史。

只读检查results/pilot10-current-with-successes.sqlite3会话55ec343c3d064a1a9e7fa63bf2afe170（boutique/codedefect/7）：13:41:17启动，末条14:13:45；244次模型请求，已知7,251,453 Token，Master5,795,317，五类专家均参与。close_feedback成功2次、tool_execution_failed31次、evidence_review_required3次；旧补查处awaiting_review，close拒绝却只返回泛化错误，Master重复关闭。同一反馈未完成复核造成协议循环，不能归因为正常深度调查或仅模型接口慢。已建议手动Ctrl+C，未替用户终止进程。最新Master run_finished=cancelled，但sessions仍running、无报告；未修写数据库或伪造终态。关闭默认反馈仅避免新默认会话进入该强制链，未声称修好了显式反馈的旧任务状态问题。

最终423 passed（16.17秒），新增6项默认/覆盖/批次模式隔离专项；原反馈协议专项改为显式开启，保留覆盖。默认动态五专家与旧日志离线投影回归通过。独立CLI Mock：dynamic报告成功、0反馈、8调用/120合成Token；显式feedback报告成功、2反馈、10调用/150合成Token。这是Mock预设用量，不是真实节省比例。Ruff检查/141文件格式、TypeScript --noEmit、git diff --check通过。验收results/feedback-default-off-checks-20261226/{VALIDATION.json,running-case-audit.json,dynamic-mock.json,feedback-mock.json}。未启动真实实验/训练，未改.env、历史会话、评分和费用；未提交推送。


## 2026-12-26：按用户确认放松Master工具脚本绑定，修复源码完成判定与回执

保留本轮之前的未提交修改。用户授权围绕最新15分钟失败日志修复，默认仍dynamic/显式反馈关闭；固定五模板、静态Skill、动态调度与显式反馈选项保留。未使用真实API或重启实验。

证据请求v3：Master只需task/evidence_gap和负责专家，evidence_request与candidates/checks可选；补查缺请求时从已有任务保存目标，缺missing_evidence时沿用task/evidence_gap，不猜专家。checks只作建议，不预验证具体工具参数、不按建议裁掉专家工具、不强制逐项匹配。不存在/越权工具建议、专家不匹配仍拒绝；真实执行仍经ToolRegistry白名单/参数Schema/缓存/取消。QueryFocus覆盖service/service_name/app_name，保留已指定对象与跨对象扩展边界，不把资源列表当扫描授权。显式反馈v3对实际引用和语义缺口复核，不单因建议未覆盖强制补查。

源码实际读取可完成自然语言ListCodeFiles依赖，执行覆盖台账不再充当语义完成凭据；移除attempted_checks数量不足强制重新执行门禁。列出文件只读未读正文、或完全没有成功工具观测时，completed保守降partial/INCONCLUSIVE并记录原因，保留原字段与至多50条原始缺口。已成功且授权的源码（包括Master指定已知路径）在静态缓存下可再次引用，仍校验权限与参数，不产生重复实际读取或新独立证据。

回执新增receipt_json确定性解析：单个JSON对象、围栏、解释前缀、JSON字符串包装、字符串外转义空白；引文内容不改、多个对象不猜、非法枚举仍拒绝。ReceiptRepair复用该解析器，修复锁定有效字段；至少两次修复且同字段/错误类型连续不变，返回receipt_repair_stalled，原工具证据完整保留。修复阶段工具/DSML仍不能执行。没有加回总时限、Token或Agent轮数上限。

新scripts/replay_goal_protocol.py只读回归最新results/no-feedback-single-20261226-223253.sqlite3：90次历史派发，旧拒绝81次中的67次新校验可接受；14次仍存在缺专家/非法顶层字段，拒绝保留。31条回执严格有效9、包装恢复后有效22。源码Runtime使用原日志固定响应/成功工具返回，无环境访问：2次源码成功读取、5条历史响应、1次格式修复、completed，无evidence_task_incomplete。不是新运行或真实Token/准确率预测。源库SHA256前后一致，不改会话/评分/费用。

最终434 passed（13.31秒），新增13项目标/参数执行校验/源码自然语言计划和静态缓存/JSON包装内容保全/多对象拒绝/格式停滞/反馈建议不强制补查/原日志只读Runtime回归；旧固定脚本测试按目标驱动语义更新，仍覆盖越权、跨对象、参数错误、取消、五专家和失败前证据入账。独立CLI dynamic Mock报告成功、0反馈、8调用/120合成Token；显式feedback报告成功、2反馈、10调用/150合成Token。Ruff检查、144文件格式、git diff --check通过。验收results/goal-protocol-checks-20261226/{REPORT.md,VALIDATION.json,offline-replay.json,pytest-final.txt,dynamic-mock.json,feedback-mock.json}。未改.env、未真实运行/训练、未提交推送，历史库/评分/费用不动。
