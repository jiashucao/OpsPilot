# 当前实现：缺少则新建，相关则追加（2026-12-15）

本节优先于下面保留的历史实现记录。

真实加载约束：有诊断Skill时，Master创建子Agent必须显式选择相关skills，均不适用则说明skill_skip_reason；选中正文实际注入system prompt，并将名称/SHA256写入skills_loaded事件。只生成候选或列出目录不算使用。

## 从历史问题到下一次诊断

1. 人工或可信评测确认积累任务存在漏检，记录原因、补查动作和真实诊断观测原文。若旧任务没有取得关键观测，可以引用同一积累案例的复核会话。仅有低分或执行失败不自动成为经验。
2. Evolution Agent查看现有Skill目录和正文，按故障机制/协作场景判断相关性：有相关Skill就追加经验块，没有则提交新名称、kind、description和经验块。相关性由模型判断，程序检查名称冲突、基线摘要、来源、证据和字段；目前没有独立语义去重器。
3. 新建时base_digest=null；更新时必须给实际基线摘要，不能改原正文及元数据。两种路径均只接收结构化变更，不接收任意整篇Markdown。生成的SKILL.md保存为SQLite候选版本，不改内置磁盘Skill，不立即激活。
4. 新补漏候选在不同案例上配对回放旧版/新版，模型、工具、配置一致并关闭显式任务内反馈。验证与独立确认两部分均需同一问题族的“旧未发现→新发现”，其他案例不能退步；仅节省请求不能让补漏候选通过。最终测试集不参与学习或门禁。
5. 通过后激活，后续任务通过SkillLoader加载；保留历史版本。首次新建可回滚到“无该Skill”，追加可回滚到原版本/磁盘基线。来源反馈只在激活后视为已学习，避免重复追加。

confirmed_missed_issues供候选生成，validation/confirmation成绩不返回生成者。经验正文只含可迁移的条件、检查和判定依据；实例原文、会话和diff留在provenance。标准答案仍仅由评测模块读取。

## 手动确认及运行入口

先将真实反馈按configs/missed-issue.example.json填写；evidence必须是实际诊断观测中的单行原文，不能填写标准答案。若使用同案例复核，填写observation_session_id，并在evolve中同时传入两个会话。

```bash
opspilot --db results/experiment.sqlite3 learning-feedback SOURCE_SESSION --file feedback.json
opspilot --db results/experiment.sqlite3 evolve --real SOURCE_SESSION REVIEW_SESSION
opspilot --db results/experiment.sqlite3 validate-skill VERSION --real \
  --benchmark-root /Users/jiashucao/code/Cloud-OpsBench \
  --splits configs/experiment-splits.json --confirmation-ids CONFIRM_CASE_1 CONFIRM_CASE_2
```

上面的文件/ID为占位，不可直接运行。evolve默认Mock；--real会付费。真实反馈接入后，应冻结候选和独立案例清单，再运行前后对照；失败不换案例、不隐去不利结果、不反复重生成挑最好版本。

## 真实积累批次的前后对照

用户明确授权后，可运行 `python -u -m scripts.skill_learning_trial`，此专用脚本会实际付费调用模型；默认三个固定积累案例，不是Mock、不自动全量运行。当前批次为 `results/skill-learning-20261215T044123505897Z`，运行期间不要修改核心源码或内置Skill（摘要变化会停止后续诊断）。

流程是原Skill基线→仅复核已完成的错判→从可验证漏检提炼一个候选→候选显式注入后重跑原三例。用户澄清后，离线复核模型接收旧报告、可信评测提供的正确组件/类型、真实观测和环境工具，分析差异；正确标签不算环境证据，仍需实际原文支撑。此纠错监督仅用于积累集，不进入正式诊断、验证或最终测试的模型输入。可信评测随后检查问题族是否匹配。复核成本和Evolution成本单列。没有可靠反馈/候选时如实记录，不强行生成Skill。

每批本地保存 `plan.json`、`source.zip`、`environment_manifest.json`、`sessions.sqlite3`、`run-N.json`、`reviews.json`、`versions/v0`、`versions/vN/SKILL.md`、`version.json`、`changes.diff`，完整结束后生成 `RESULT.json`。v0是实际原技能集合；vN是完整候选版本与provenance。新批目录不覆盖旧批，错误/断开/额度不足均保留，不自动重试。

这项同案例复测用于确认变化和定位机制，属于积累集效果，不能声称独立泛化提升。候选保持candidate，正式激活仍须另走独立验证/确认门禁。比较时间、Token、调用次数时也检查报告是否完成、usage是否完整；失败造成的低用量不能算收益。

## 本次真实结果（2026-12-15，已结束）

有效对照：`results/skill-verified-20261215T045756244376Z/REPORT.md`。三例积累同例复测，V0联合0/3→V1联合1/3；V1一例连接失败、一例继续错判。配额案例唯一完整且用量齐全的改善配对：115.915s→37.364s，330119→121164Token，37→16模型调用。学习另耗321844Token；V0/V1全体用量不完整，不能据全体汇总声称整体资源节省。尚未验证泛化，未激活。

真实运行发现原Master可以省略skills，导致候选没有进入Worker。已修复并在相同新Harness上重跑两组，skills_loaded记录实际SHA256；旧失效原型、不利结果、中断与费用保留。V1正文始终同一份，没有通过反复生成挑好结果。

本地版本与指标：`versions/v0`、`versions/v1/SKILL.md`、`provenance.json`、`changes.diff`、`METRICS.json`；完整轨迹在`sessions.sqlite3`，逐例及汇总在`metrics.csv`和`RESULT.json`。累计全部15个不同会话已知5176904Token，含调试/学习/正式对照，非完整账单。测试191项通过。

## 当前验证范围

实现验收阶段未调用真实API。随后用户确认额度恢复并明确授权，已完成上面单独保存的真实批次；结果按实际数据及范围报告。此前402与失败记录保留。

可复现的纯合成脚本模型演示（两条路径）：

```bash
python -m scripts.mock_skill_transfer
python -m scripts.mock_skill_transfer --no-existing-skill
```

已保存：results/mock-skill-transfer-20261215T043427Z（追加）、results/mock-skill-transfer-20261215T043439136099Z（新建）。每条路径中，旧版只查状态→unknown；积累案例复核取得协议不匹配证据→提炼补查经验；不同服务/端口的两例故障，新版查探针协议→正确识别。另两例正常协议不误报，激活后后续任务成功加载经验。诊断和进化模型均为脚本，行为有意编写，只证明接线和版本门禁，不是模型学习能力或真实准确率证据。

---

# 历史实现：仅已有Skill局部经验块（2026-12-15）

按用户要求改为模仿EvoAgent的局部增删，取代此前整篇候选重写。以下“历史试点”仍保留作为调试记录，不能当成新实现的真实效果。

- 模型只能提交skill_name、base_digest及1～3项add/remove；不接受整篇markdown、name/kind/description改写或任意正文替换。
- add提交rule_id、积累来源会话、实际诊断工具输出中不超过240字符的单行证据，以及适用条件/操作经验/验证条件。程序校验来源与原文，再渲染带`opspilot:learned:<ID>:start/end`标记的小块。
- 原文证据、来源和diff保存在版本provenance；运行时正文仅放抽象经验，避免重复带入实例日志。原正文和元数据逐字保留。
- 已有rule_id不重复添加。remove只允许源任务evaluation.feedback中明确标为该规则false_positive的已学习块；低分、执行失败或Master任务内CONTRADICTED不等于规则误报。原始正文不能通过remove删除。
- 若需要改正经验块，可在明确误报反馈后移除，再提出有新观测证据的局部经验；不提供全篇改写通道。无可靠变更时不提交候选。
- 候选保存基线版本/摘要/正文快照、变更操作、证据引用与unified diff；验证前、激活前均检查基线仍匹配，防止覆盖用户后来的修改。
- 独立验证、确认门禁、激活和回滚沿用既有流程；模型没有激活权限。旧版本与失败记录不删除，不自动把之前整篇候选转换成局部候选。

163项全量测试与Ruff通过，包括原文保留、追加/防重、误报确认、仅删除标记块、伪造/跨批次证据拒绝、整篇输入拒绝、标记注入拒绝、预算策略、基线漂移拒绝、激活前漂移与回滚。全部Mock/本地测试，无真实API调用；不声称性能提升。

可查看纯Mock示例：results/local-skill-update-mock-20261215T034734Z/changes.diff。候选未激活，原技能文件未改；真实收益仍需独立案例测试，当前API额度未恢复。

---

## 历史试点：整篇候选版本

# Skill 自进化最小闭环

实现参考实际阅读的 EvoAgent 版本门禁与渐进加载；目前候选由统一 Runtime 的 Evolution Agent 提炼，内容只允许 Markdown，不训练模型参数、不演化源码/工具实现。

## 调用链

1. EvolutionEngine.propose只读取accumulation会话，输入实际诊断观测摘录、子任务回执、源任务评分和当前Skill；候选生成者看不到validation/confirmation/test反馈。
2. submit_candidate先做Markdown与策略检查，再写SkillStore，状态candidate，不具备激活工具。提交成功后立即结束，避免额外结束语调用。
3. validate_candidate从真实SkillLoader读当前实际正文作为基线，逐案例交替跑旧/新Skill；两组同模型、同配置。验证可显式关闭任务内反馈，避免把两个模块的收益混在一起。
4. 验证集再划分为选择组与独立确认组。每组均要求所有报告完成、逐例联合正确分不退步，并且正确数增加或模型请求总数至少降低5%。该规则是工程试点门禁，不是统计显著性或总体非劣效证明。
5. 两组门禁通过才decide_replay激活；不通过则rejected。评测、实际基线正文、配对记录与基线版本保存在版本行。Evolution Agent不能调用此接口。
6. 后续evolved模式通过SkillLoader加载已激活版本；rollback可回到已验证历史版本，rollback_to_baseline可撤销首个激活指针恢复未改动的磁盘基线。版本/评测历史不删除。

## 两类Skill及当前试点

底层支持diagnostic与collaboration。本次先生成collaboration-evidence候选，验证任务分工、证据复用与停止条件的经验是否可跨任务复用；Master会加载此类技能，减少“生成了但没有使用”的歧义。

新候选的主要内容为：按证据问题分工、明确完成条件、区分空观测/工具失败/未覆盖、校准抽样结论、避免重复取证；证据充分/无新增信息/工具不可观测时收敛。只读Skill内容变化，现有工具权限与执行策略不变。

## 数据与指标边界

- 从已有积累集中选6条历史轨迹生成一个合法候选；沿用既有全量计划中的8个validation案例，前4验证、后4确认，最终test集不使用。
- 两组mode=evolved且explicit_feedback=false，仅Skill正文不同；不把普通ReAct根据观测调整的能力禁掉。
- 主资源指标为应用层实际模型请求数；SDK retries=0，失败、格式修复等实际请求都记录。Token和耗时同列报告；用量不完整时不能声称完整Token/费用节省。
- 生成成本单独列出，不把一次性学习/评测成本说成免费。单批小样本提升不代表全Benchmark泛化。
- 第一个原始候选包含查询轮数限额，已按用户约束拒绝并保留记录。生成口现明确禁止新增固定查询次数/轮次/Token限额；只有基于信息与证据的停止条件可接受。规则预检并非完整自然语言安全证明，还需阅读候选。

## 已完成的自动化验证

153项全量测试通过；新增专项覆盖资源减少但质量降低/报告失败不能过门禁、实际磁盘基线、验证/确认隔离、成功激活及回滚、evolved模式关闭显式反馈、拒绝新增查询次数限制。真实效果以独立批次RESULT.json为准，不据Mock测试宣称真实收益。

## 真实调试记录

- skill-evolution-20261215T025628Z：候选包含查询轮次上限，拒绝；保存生成、已完成基线和中止的候选请求，未激活。
- skill-evolution-20261215T030010Z：合法候选生成并预检通过；回放基线中途连接失败，之后15次诊断均在首个模型请求连接失败。16/16未交付，门禁拒绝，不能比较收益。没有把0输出当成节省。
- 最小健康检查：公开HTTP与SDK模型元数据恢复可达；一次最小模型探针成功，45Token，单列network_probe.json，不计入诊断成功样本。连接故障根因未确定，不推断为余额不足。
- skill-replay-20261215T031633Z：候选Markdown逐字不变、没有重新生成或接收验证反馈。复制相同6条来源与同8案例，另建批次；每次诊断独立SDK客户端、遇导致诊断失败的connection_error则中止，不继续无效请求。SDK零隐式重试，请求120/子180/总600秒。临时caffeinate仅在进程运行时防止自动空闲睡眠，结束即释放，不改永久电源设置。

所有原始结果保留，不能以新批次覆盖或隐藏旧失败。真实恢复批结束前不宣称收益。

## 本次真实结果与当前阻塞

恢复批031633Z最终遇到HTTP402，已核对DeepSeek官方为余额不足；另外还记录有522与timeout。仅两对完整配对均正确，但候选80请求、基线58，没有显示节省。其余数据不完整，门禁拒绝、候选未激活，不能宣称提升。合法候选生成1请求/26855Token。详情见该批REPORT.md，全部失败保留。

最后全量154项测试与Ruff通过，包含独立确认退化必须拒绝的集成回归。恢复需先有API额度；保留同一候选及完整配对，不重新生成绕过坏成绩，不通过改评分或改旧rejected状态制造提升。
