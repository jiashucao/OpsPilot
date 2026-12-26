# OpsPilot

基于自反馈的多智能体微服务故障排查系统。LangChain + LangGraph 通用执行器、asyncio 动态 Star 调度、SQLite 轨迹、FastAPI/SSE、React/TypeScript/React Flow。

当前工程支持单 Agent、固定多 Agent、动态多 Agent、动态多 Agent + 自反馈四种模式，保留静态 Markdown Skill 的按需加载。默认使用合成环境和 Mock 模型。**Mock 只验证工程流程，不代表真实模型推理或 Benchmark 性能。**
2026-12-21 已移除 Skill 自动进化、漏检学习、版本验证/激活/回滚及 `evolved` 模式。历史实验、候选版本、数据库与报告保留，只读浏览；旧进化/混合实验入口不能再启动或续跑。真实实验继续保持暂停。详见 [开发进度](docs/PROGRESS.md)。

## 安装与启动

在本仓库根目录：

```bash
conda activate opspilot
python -m pip install -e '.[dev,web,mcp]'
npm --prefix frontend ci
npm --prefix frontend run build
opspilot serve
```

访问 http://127.0.0.1:8000 。开发前端可另开终端运行 `npm --prefix frontend run dev`，Vite 自动代理 `/api` 到 8000。
默认服务只绑定本机且禁止真实模型。页面支持诊断/取消、结果评分、任务编排及上下文调试、静态 Skill 查看、四模式批量实验、历史实验库查看、MCP连接配置。详见 [网页使用与调试](docs/WEB_CONSOLE.md)。无登录、多租户或公网部署能力。

## CLI

```bash
opspilot run --mode feedback
opspilot run --mode feedback --json  # 可选：输出完整会话JSON
opspilot sessions
opspilot events SESSION_ID
opspilot skills
```

指定数据集案例时，日常只需要案例 ID 和故障描述：

```bash
opspilot run --case-id boutique/admission/1 --query 'Partial Service Unreachability.'
```

指定案例即使用真实模型（产生 API 费用）。默认使用项目同级的 `Cloud-OpsBench`、`dynamic` 模式（默认关闭显式自反馈）、不限总超时，记录写入 `results/opspilot.sqlite3`；高级参数仍可覆盖。不传案例的 `opspilot run` 保持 Mock 演示。

模式：`single`、`fixed`、`dynamic`、`feedback`。共用 Runtime、工具环境和默认全局预算。多 Agent 使用固定五类专家模板，Master 动态选择任务、顺序、并发和复用，不自定义专业提示词或工具权限。Mock 环境只提供指标和日志工具，因此演示仅调度工作负载与配置、应用日志两类专家；这不代表完整五类专家的诊断效果。
SQLite 默认路径 `results/opspilot.sqlite3`，可以用全局参数 `opspilot --db results/experiment.sqlite3 ...` 隔离实验。不能同时启动两个服务进程共享同一数据库，会话恢复逻辑按单进程设计。

## 真实模型（手动启用）

将 `.env.example` 复制到 `.env`，填写 LLM_API_KEY、LLM_MODEL，以及可选 LLM_BASE_URL、LLM_TIMEOUT、LLM_MAX_RETRIES。`.env` 已忽略，SecretStr 不等于加密存储，不应手动打印配置。

```bash
opspilot run --real --mode feedback
opspilot serve --allow-real --benchmark-root /Users/jiashucao/code/Cloud-OpsBench
```

指定数据集案例的 CLI 命令同样会启用真实模型，无需重复添加 `--real`；以上方式会允许产生真实费用。自动化测试不使用真实凭据。SDK 客户端在任务结束关闭。

## Cloud-OpsBench 与批量实验

参考仓库需本地解压/准备，不能只安装本项目就获得数据。默认查找本项目同级的 `Cloud-OpsBench`；其他位置用 `--benchmark-root` 覆盖。先阅读 [接口核对](docs/REFERENCE_REVIEW.md)。环境适配只读取官方诊断工具的快照，不向 Agent 提供 metadata.result、过程标注或专家轨迹。

```bash
opspilot run --case-id boutique/admission/1 --query 'Partial Service Unreachability.'

opspilot benchmark --real \
  --benchmark-root /Users/jiashucao/code/Cloud-OpsBench \
  --splits configs/splits.example.json --split test
```

`configs/splits.example.json` 仅三个样本用于说明格式，不是论文正式划分。实验前应固定更大的积累/验证/测试清单及模型设置。批量输出逐例结果、组件/类型/联合 exact-match 准确率、官方里程碑覆盖率、资源指标汇总；结果也保存在 SQLite 会话中。模型字段 component 应输出与 fault_object 一致的资源标识，fault_type 对应 root_cause。
不同集合严格互斥，清单注册后同一实验数据库禁止将已有 case_id 改到其他集合；最终测试集不得用于专家归纳或调参。

报告同时保留原始输出与规范化结果。组件和类型从公开全局目录选择；唯一裸名称、大小写、空白及约定分隔符等格式差异不会直接当作诊断错误。新评测主分数采用规范化后精确匹配，另存原始严格分数和转换记录（diagnosis-format-v1）。不模糊合并不同资源/故障机制，不根据标准答案猜组件。历史实验分数不覆盖，新旧评分口径需分别报告。

CLI单例 `opspilot run` 在Cloud-OpsBench诊断结束、终态落盘后自动执行本地评分。终端默认实时显示带耗时的阶段进度：Master规划、专家取证、回执收集、自反馈、补查与报告生成、本地评分；专家取证仅显示职责、短任务和节流后的工具计数，等待超过20秒会提示仍在进行。结束后分块显示诊断结论/简短说明、评分/标准答案、资源消耗和会话ID；长说明仅裁剪展示，完整报告、自反馈、子任务和基线轨迹继续入库。工具查询的stdout打印也归档到数据库的cli_console事件，不再刷屏。需要完整会话JSON时加 `--json`（关闭实时进度），其中 `evaluation` 包含组件/类型/联合正确性、严格分、规范化审计及可用过程分数，同时保存到会话和追加评分表。sessions/events/skills等其他命令保持JSON输出。

评分不调用模型，不增加诊断Token；过程标注缺失保留最终答案分数，整体评分异常单列unavailable，不改诊断状态或丢弃报告。Mock和无参考答案MCP保存not_applicable，不生成虚假准确率。评分写入失败时摘要明确显示“评分保存：失败”，JSON同时标记persistence_status=failed，已落盘诊断保留。用量不完整时终端明确标记“仅已知部分”。

新诊断自动记录 `baseline-trace-v1`：决策前后状态、动作结构可用性与实际接受/拒绝、并发任务关联、模型/工具成本和终止原因均持久化到SQLite。可用 `scripts/export_baseline.py` 只读导出JSONL。动作概率和未确定奖励留空，不将编排日志冒充串行RL转移；完整字段与用法见 [基线记录协议](docs/BASELINE_LOGGING.md)。

## 源码入口与运行图

`opspilot` → `cli.main()` → `DiagnosisService.run()` → `Master/Scheduler` → `AgentRuntime.run()`。
Master 和 Worker 共用 LangGraph：准备上下文 → 调用模型 → 执行工具 / 校验回执 → 继续或结束。先读 `opspilot/harness/runtime.py` 的图定义，再读 `execution.py` 的节点实现和 `receipts.py` 的回执修复。

模型使用 LangChain ChatOpenAI，工具使用 StructuredTool；现有白名单、超时、取消、静态缓存和资源统计继续生效。默认不限图循环步数，未开启节点重试或检查点恢复。执行轨迹只存本地 SQLite，关闭 LangSmith 云追踪。网页“诊断调试面板 → 运行图”可看每个 Agent 的实际节点记录，旧轨迹不补造节点。

详细流程和源码阅读顺序见 [设计基线](docs/DESIGN.md)。

## 静态 Skill

Skill 保存在项目 `skills/<名称>/SKILL.md`，frontmatter 包含 name、description、kind（diagnostic 或 collaboration）。动态模式发现时向 Master 提供目录，Master 按需选择 diagnostic Skill 并将正文注入 Worker；collaboration Skill 提供给 Master。注入名称和正文摘要通过 `skills_loaded` 事件记录。

`opspilot skills` 查看静态目录，网页“静态 Skill”查看完整正文。诊断不生成、不改写、不激活 Skill，也不读取历史数据库的 active_skills 表。旧版进化研究记录保留作历史资料，不代表当前功能。

## MCP

支持可信本地配置的 stdio 客户端与 Streamable HTTP 客户端。官方 Cloud-OpsBench 服务是 HTTP，先按其 README 启动并选择快照，日志路径应放本项目 results 下。

```bash
opspilot run --real --mcp-url http://127.0.0.1:8001/mcp \
  --query 'Partial Service Unreachability.' --mode feedback
```

模型无法选择服务器命令或任意地址；MCP 工具也经过白名单、JSON Schema 校验和超时。服务端采样/提权不提供。已实际验证官方 HTTP 服务；stdio 生命周期有实现，尚未对所有第三方服务验证兼容性。

## 测试

```bash
mkdir -p results/test-tmp
TMPDIR="$PWD/results/test-tmp" python -m pytest -q
ruff check .
ruff format --check opspilot tests scripts
npm --prefix frontend run build
# 先启动 opspilot serve；需本机 Google Chrome
npm exec --prefix frontend -- playwright test --config frontend/playwright.config.ts
```

本地 Benchmark 源码存在时，测试还会检查官方工具和官方里程碑评测器；缺失时跳过，不自动下载。测试输出均放在项目 results 内。详见 [开发进度](docs/PROGRESS.md)。

## 目录与边界

- harness：LangGraph Runtime/节点、LangChain 模型/工具适配、回执修复、预算、上下文裁剪与 MCP。
- orchestration / feedback：Master 调度工具、Scheduler、共享观测及显式反馈。
- evolution/skills.py：静态技能发现、格式校验与正文加载（沿用原模块路径）。
- environments / evaluation：观测环境与只供评测使用的答案/标注。
- persistence：事件、会话和数据集归属；api / frontend：本地展示。

默认不限制模型/工具调用次数、Token 与 Agent 步数；显式配置限额时，模型和工具调用次数严格准入，Token 为调用返回后的软预算，并发中的请求可能超限，用量缺失标记为不完整。上下文字符裁剪与独立子任务超时仍生效，子 Agent 历史按完整工具轮次裁剪；Master 使用有界工作状态与最近一轮对话，并可按 run_id 分页读取当前诊断的完整观测。以上不是模型生成的语义摘要。全局任务时限和子任务时限可配置。
SQLite 使用同步短事务，会短暂占用事件循环，适合当前单机小规模 V1；尚无异步落盘队列。进程重启会把未完成任务标为 interrupted，不支持断点续跑。工具基于可信进程内代码，白名单不是操作系统沙箱；外部观测包含敏感字段时需要接入方脱敏。

完整设计见 [DESIGN.md](docs/DESIGN.md)，阶段交付与限制见 [PROGRESS.md](docs/PROGRESS.md)。

## 委派与收敛限制

默认策略示例在 `configs/delegation.json`：不设初始/单轮任务数及补查总轮数上限，按空闲并发槽位派发（默认最多同时3个）；独立问题可以并行，已覆盖的活动查询不能重复派发。补查前收集结果；显式启用自反馈时再完成必要复核；一轮没有新增只提示检查重复计划，不阻止未查方向。原数值上限仍可显式设置用于对照实验。
后续任务必须填写 evidence_gap，新角色还要填写 reuse_reason；已有空闲的同类型专家且工具权限满足需求时，Scheduler 返回 reuse_available_agent，要求使用 assign_task。跨专业缺口需选择相应专家，不扩大原专家权限。
已消耗 Token 达到 75% 时拒绝 spawn/assign，保留剩余额度用于等待在途任务、反馈与报告。该比例仍基于软预算，不保证在途请求或报告一定不超限。

```bash
opspilot run --policy-file configs/delegation.json
# 对照实验关闭静态复用：
opspilot run --no-static-cache
```

API 的 RunConfig.delegation_policy 可配置相同阈值；enabled=false 可关闭委派门禁。静态复用由 reuse_static_observations 独立控制。默认所有实验模式使用相同静态复用设置，避免把不同工具执行策略误当作协作机制收益。
仅明确声明 is_static 的合成环境和 Cloud-OpsBench 本地快照可复用；未知/实时/MCP 环境默认不缓存。相同工具与校验后的参数在一次诊断内合并并发请求、复用成功结果，失败不缓存。复用结果标记原始 run_id/call_id 与 observation_id，不是独立采样。权限/参数检查先于缓存；不跨会话复用。
metrics 中 tool_calls 仍统计所有工具请求（含调度与缓存请求），diagnostic_executed_calls 统计实际诊断执行尝试，diagnostic_cache_hits 统计复用次数。缓存不会自动省去发起请求的模型轮次，模型轮次的减少还依赖调度与收敛策略。

## 页面环境与案例库

配置 `--benchmark-root` 后，页面“选择诊断环境”区域提供本地数据集案例卡片、系统/类别/关键词筛选与分页。选择案例自动绑定快照并填写官方故障描述，显示该案例实际可用工具与观测文件；不会展示标准答案。
浏览无需真实 API，只有显式切换真实模型并点击开始才运行诊断。合成环境是固定的 checkout/database 数据，修改描述不会改变环境。

```bash
opspilot --db results/manual-console.sqlite3 serve --port 8082 --allow-real \
  --benchmark-root /Users/jiashucao/code/Cloud-OpsBench
```

访问 http://127.0.0.1:8082 。不同服务进程应使用独立数据库。

页面提供可选的总 Token 和子任务 Token 预算输入；页面、CLI 与后端默认不限，只影响之后创建的新任务。总超时、子任务和工具超时默认不限，可显式配置。
轨迹默认显示中文协作主线，可切换子任务工具观测、全部工具操作或原始开发事件；一条操作合并请求与返回，原始事件数量不是分析轮数。
失败历史展示当时预算及原因，修改预算不会自动重试。子任务接近局部软限时会先尝试汇总，已采集证据即使任务耗尽仍保留，不承诺所有Benchmark案例一定完成。


关键证据保护：专家可用critical_findings记录机制、原文依据、支持/反驳及不确定性；Master上下文中的关键证据台账不会被二次字符串裁剪，旧回执完整保留摘要。复用专家也保留前轮反证。软窗口不足会明确记录超出，不静默丢证据。报告同时依据官方全局Requires Target校验APP/NODE/NAMESPACE归属；不匹配时拒绝提交，程序不猜正确组件或改评分。上述结构修复已做Mock和已有日志的离线回归，真实效果尚待独立评测。


补查以证据请求驱动：Master说明缺哪项证据、任务对象和交给哪类专家；工具步骤与参数由专家在固定权限内选择。evidence_request/checks可选且仅作建议，不要求预先填写未知路径；程序在实际调用时校验工具权限与参数。显式启用自反馈时执行结果需再复核；所有模式都不能把计划中的预期当作事实。CLI命令和默认参数不变，补查阶段会显示简短的“证据补查”进度。


自反馈现在核对实际执行记录和原文引用：每项补查要说明已回答、仍不确定、无法取证或未执行；引文必须对应本次会话的真实返回。前轮未决项默认继承，解决时要明确引用证据。无法验证的事项会附入最终报告的evidence_limits，终端显示简短“证据边界”。程序验证来源与执行覆盖，因果判断仍由Master负责，不把反馈完成当作诊断正确。


原30例积累集新基线可由用户手动一条命令启动：

```bash
python scripts/run_baseline_v2.py --real
```

结果默认写results/baseline-v2.sqlite3，原计划只读；Ctrl+C后同一命令续跑，跳过所有已记录/已尝试案例（包括失败、取消），不替换分数。支持--dry-run只看清单、--mock写独立合成测试库。版本冻结和中断后缺会话尝试的处理见[批量运行说明](docs/BASELINE_V2.md)。


2026-12-25：原baseline-v2真实运行已暂停，6条历史记录保留。当前修复保证最近工具轮次送达，并将读取改为幂等缓存、复核改为引用式提交；已做失败轨迹离线回归与Mock。代码版本已变化，不应继续向原v2库拼接新实验；真实实验尚未恢复。详细原因见docs/DESIGN.md与docs/PROGRESS.md。


### 修复后的10例积累集验证

在项目目录执行（真实调用会产生费用）：

```bash
conda run --no-capture-output -n opspilot python -m scripts.run_pilot10 --real
```

默认结果库 `results/baseline-v3-pilot10.sqlite3`。固定从原30例积累集中取10例：前次失败/取消的6例，加准入、运行时、基础设施和另一系统性能案例；不使用验证/最终测试集，不代表随机抽样准确率。串行运行，保留当前单例参数和自动评分。Ctrl+C 后执行同一命令续跑，已记录或已尝试的案例（包括失败、超时、取消、仅预留）不会自动重跑；未生成会话的预留也会单列保留。源码、依赖、Skill、启动器或所记录模型配置变化时拒绝拼接批次，须指定新 `--db`。新启动器拒绝接管历史库。

`--dry-run` 只显示清单；`--mock` 使用独立合成库；`--summary` 只读汇总（可用 `--db` 指定本批次库）。结束后也自动打印报告、评分、Token与协议计数；未运行、无会话、未评分分别列出。完整诊断与工具日志仍在SQLite内，不用终端摘要替代原始记录。


### 取消默认时间上限（2026-12-26）

CLI `run` 与批量脚本新运行默认不设诊断总时限、子任务时限、模型请求时限或诊断工具时限。配置中的 `null`、CLI的 `0` / `none` 表示不限，正数仍表示秒。例如 `--timeout 1800 --worker-timeout 300 --request-timeout 180 --tool-timeout 120` 可显式恢复有限时限；不填就不限。CLI `run` 的请求时限以 `--request-timeout` 为准，默认覆盖旧 `.env` 中的 `LLM_TIMEOUT=60`，不会继续被旧60秒值截断。

Ctrl+C/取消、并发规模、权限与用量记录保留。取消本地时限不能阻止中转站或上游自行返回超时/断连错误。旧数据库的超时结果和费用不改。源码与默认配置已变化，旧批次按版本隔离规则不能直接续接；请给后续新运行指定新数据库，不会自动重跑旧案例。


### 复用此前成功的两例

已初始化 `results/pilot10-current-with-successes.sqlite3`，复用旧批次的 `boutique/scheduling/150`、`boutique/service/3`（原报告、评分、完整事件与旧版本标记保留）。其余8例由当前不限时版本执行：

```bash
conda run --no-capture-output -n opspilot python -m scripts.run_pilot10 --real --db results/pilot10-current-with-successes.sqlite3
```

这两例是历史成功复用，并未在新版本重测。`--summary --db ...` 的新运行报告/评分/Token计数排除复用记录；复用结果与历史Token另列。后续使用同一命令会按已有尝试账本跳过已记录案例。初始化工具 `scripts.seed_pilot10` 只复制已完成且保存联合评分正确的记录，不调用模型，默认拒绝版本不同，需明确 `--allow-previous-version`；目标必须不存在，旧数据库不修改。


### 默认关闭显式自反馈（2026-12-26）

CLI、RunConfig、网页初选和新批量计划默认使用 `dynamic`：保留固定五类专家、动态并行派发、静态 Skill 和按证据缺口补查，不再强制逐条提交反馈及关闭反馈。需要显式自反馈时使用 `--mode feedback`；API 可用 `explicit_feedback` 单独覆盖。旧会话按原配置保存，已运行进程不随源码默认值改变。

`run_baseline_v2.py`、`run_pilot10.py` 和 `seed_pilot10.py` 同样默认 dynamic，支持 `--mode feedback`。模式写入批次清单，旧 feedback 批次不能直接续接 dynamic；请指定新的 `--db`。已授权复用的旧成功案例保留原反馈模式和来源标记，单独统计，不伪装成新模式结果。默认关闭反馈不保证模型不会反复查询或必然诊断正确，真实效果需新批次验证。


### 按证据目标补查与回执恢复（2026-12-26）

证据请求升级为v3：Master可直接用task/evidence_gap表达目标，补查会保存目标台账；candidates、checks和if_unavailable为可选辅助信息。checks不裁掉专家工具、不绑定字面参数，也不作为强制完成清单。专家仍只能使用固定模板权限，并受任务对象范围、真实工具参数和源码文件来源校验约束；同一目标下可继续定向核查，跨对象或专业扩展交回Master。

源码按实际成功读取判断执行进度，不要求一份文件为多个建议项重复读取；不可把文件清单当作源码语句。不可变快照下，同任务已读文件的再次请求使用原缓存，不再被错误判为未授权，也不是新增独立证据。没有成功工具观测或只有源码清单的completed回执降为partial，保留原始内容和缺口；这只验证取证状态，不认证故障原因。

回执允许一个JSON对象的Markdown围栏、解释前缀、JSON字符串包装及字符串外的转义换行；不改引文字节、不补造字段、不接受多个候选对象或非法状态值。仍需修复时锁住已有有效字段；至少两次修复后相同字段/错误类型连续不变，返回receipt_repair_stalled并保留全部原始工具事件，不无限进行同类格式改写。显式自反馈仍核对实际引用；v3建议未逐项执行不单独强制补查。

离线回归脚本：`python -m scripts.replay_goal_protocol --db <历史库> --source-agent <源码专家名>`。仅使用日志中已记录的响应/成功返回，无真实模型或诊断工具调用；输出协议校验和固定响应回放结果，不生成新评分，也不预测真实Token或准确率。历史库只读，源码改变后的真实运行使用新数据库。
