# OpsPilot

基于自反馈与自进化机制的多智能体微服务故障排查系统。Python 轻量 Agent Harness、asyncio 动态 Star 调度、SQLite 轨迹、FastAPI/SSE、React/TypeScript/React Flow。

当前工程 V1 支持单 Agent、固定多 Agent、动态多 Agent、自反馈与 Skill 演化五种配置，默认使用合成环境和 Mock 模型。**Mock 只验证工程流程，不代表真实模型推理或 Benchmark 性能。** 已运行真实 Cloud-OpsBench 小批对照；自反馈尚未证明提升，Skill 三例积累复测中一例改善，尚未证明独立泛化。详见 [开发进度](docs/PROGRESS.md)。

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
默认服务只绑定本机且禁止真实模型。页面支持诊断/取消、结果评分、任务编排及上下文调试、Skill 复核/生成/独立验证/回滚、五模式批量实验、历史实验库查看、MCP连接配置。详见 [网页使用与调试](docs/WEB_CONSOLE.md)。无登录、多租户或公网部署能力。

## CLI

```bash
opspilot run --mode feedback
opspilot sessions
opspilot events SESSION_ID
opspilot skills
```

模式：`single`、`fixed`、`dynamic`、`feedback`、`evolved`。共用 Runtime、工具环境和默认全局预算。Mock 演示会动态创建指标/日志角色，收集两类证据并提交显式反馈，最终生成连接池耗尽的合成报告。
SQLite 默认路径 `results/opspilot.sqlite3`，可以用全局参数 `opspilot --db results/experiment.sqlite3 ...` 隔离实验。不能同时启动两个服务进程共享同一数据库，会话恢复逻辑按单进程设计。

## 真实模型（手动启用）

将 `.env.example` 复制到 `.env`，填写 LLM_API_KEY、LLM_MODEL，以及可选 LLM_BASE_URL、LLM_TIMEOUT、LLM_MAX_RETRIES。`.env` 已忽略，SecretStr 不等于加密存储，不应手动打印配置。

```bash
opspilot run --real --mode feedback
opspilot serve --allow-real --benchmark-root /Users/jiashucao/code/Cloud-OpsBench
```

这两种启用方式会允许产生真实费用；自动化测试不使用真实凭据。SDK 客户端在任务结束关闭。

## Cloud-OpsBench 与批量实验

参考仓库需本地解压/准备，不能只安装本项目就获得数据。先阅读 [接口核对](docs/REFERENCE_REVIEW.md)。环境适配只读取官方诊断工具的快照，不向 Agent 提供 metadata.result、过程标注或专家轨迹。

```bash
opspilot run --real --mode feedback \
  --benchmark-root /Users/jiashucao/code/Cloud-OpsBench \
  --case-id boutique/admission/1 --query 'Partial Service Unreachability.'

opspilot benchmark --real \
  --benchmark-root /Users/jiashucao/code/Cloud-OpsBench \
  --splits configs/splits.example.json --split test
```

`configs/splits.example.json` 仅三个样本用于说明格式，不是论文正式划分。实验前应固定更大的积累/验证/测试清单及模型设置。批量输出逐例结果、组件/类型/联合 exact-match 准确率、官方里程碑覆盖率、资源指标汇总；结果也保存在 SQLite 会话中。模型字段 component 应输出与 fault_object 一致的资源标识，fault_type 对应 root_cause。
不同集合严格互斥，清单注册后同一实验数据库禁止将已有 case_id 改到其他集合。验证/测试轨迹不允许进入 Evolution 的积累输入。

## Skill 演化与回滚

Skill 以 SKILL.md 表示，frontmatter 包含 name、description、kind（diagnostic 或 collaboration）。 自动演化采用“无相关Skill则新建，有相关Skill则局部追加”。模型提交结构化元数据/经验块，程序保留已有正文与元数据；新增需已确认漏检和真实积累观测引用，移除需该规则的明确误报反馈，候选不直接激活。详见 [局部更新实现](docs/SKILL_EVOLUTION_V1.md)。发现时给模型目录，分配时加载正文；激活版本优先于内置版本。Evolution 复用通用 Runtime，只有提交候选工具，没有源码修改或激活工具。每批最多使用最近 6 条积累轨迹及有界观测摘要，完整轨迹仍保存在 SQLite。

```bash
# 先运行积累诊断，再按真实观测确认漏检；低分不会自动生成经验
opspilot learning-feedback ACCUMULATION_SESSION_ID --file feedback.json
opspilot evolve ACCUMULATION_SESSION_ID
# 真实候选生成加 --real；此命令默认 Mock，不产生费用
opspilot evolve --real ACCUMULATION_SESSION_ID

opspilot validate-skill VERSION --real \
  --benchmark-root /Users/jiashucao/code/Cloud-OpsBench \
  --splits configs/splits.example.json
opspilot rollback VALIDATED_VERSION
```

验证清单须包含候选来源案例的积累成员，且具有独立验证集；上面的合成来源不能套用真实清单。验证服务以相同配置分别运行基线/候选，新补漏候选须在验证与独立确认两部分均出现同类问题旧未发现/新发现，其他案例不退步才激活。失败拒绝，执行异常不激活；基线发生变化要求重新评测。历史 Markdown 不覆盖，未验证/拒绝版本不可回滚激活。当前三例积累复测中有一例从错判变正确，其他两例未改善；详见[真实结果与范围](docs/SKILL_EVOLUTION_V1.md)，尚未证明独立泛化提升。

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

- harness：LLM、通用 Runtime、工具、预算、上下文裁剪、MCP。
- orchestration / feedback：Master 调度工具、Scheduler、共享观测及显式反馈。
- evolution：技能发现、候选生成、版本门禁与回滚。
- environments / evaluation：观测环境与只供评测使用的答案/标注。
- persistence：事件、会话和数据集归属；api / frontend：本地展示。

模型和工具调用次数严格准入；Token 为调用返回后的软预算，并发中的请求可能超限，用量缺失标记为不完整。单 Agent 另有轮数、用量与上下文字符上限，子 Agent 历史按完整工具轮次裁剪；Master 使用有界工作状态与最近一轮对话，并可按 run_id 分页读取当前诊断的完整观测。以上不是模型生成的语义摘要。全局任务时限和子任务时限可配置。
SQLite 使用同步短事务，会短暂占用事件循环，适合当前单机小规模 V1；尚无异步落盘队列。进程重启会把未完成任务标为 interrupted，不支持断点续跑。工具基于可信进程内代码，白名单不是操作系统沙箱；外部观测包含敏感字段时需要接入方脱敏。

完整设计见 [DESIGN.md](docs/DESIGN.md)，阶段交付与限制见 [PROGRESS.md](docs/PROGRESS.md)。

## 委派与收敛限制

默认策略在 `configs/delegation.json`：初始最多 2 个任务，后续每轮最多追加 1 个任务，最多 2 轮重规划。必须先 wait_agents 收集本轮结果；没有新增内容就停止扩展。
后续任务必须填写 evidence_gap，新角色还要填写 reuse_reason；已有空闲角色工具权限满足需求时，Scheduler 返回 reuse_available_agent，要求使用 assign_task。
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

页面现提供本次总Token预算（默认100,000）与子任务预算（默认24,000）输入，仅影响点击后创建的新任务，预算越高潜在费用越高；CLI/后端RunConfig默认总额仍为40,000，可按实验统一配置。
轨迹默认显示中文协作主线，可切换子任务工具观测、全部工具操作或原始开发事件；一条操作合并请求与返回，原始事件数量不是分析轮数。
失败历史展示当时预算及原因，修改预算不会自动重试。子任务接近局部软限时会先尝试汇总，已采集证据即使任务耗尽仍保留，不承诺所有Benchmark案例一定完成。
