# 无累计Token上限的3例开发复测（2026-12-14）

## 用户要求与实现

用户要求扩充故障类型、名称允许正则匹配，取消Token预算上限跑少量案例观察消耗，让子Agent回答Master任务，并改善故障归属判断与异常提示。

- 公共类型来自Cloud-OpsBench `agents/cloudops_agent/runtime/contracts.py:root_cause_list_str`和全局fault_knowledge文件名；不从案例metadata/result提取候选。当前共62个规范选项（含unknown）。
- `opspilot/environments/taxonomy.py`使用完整标识锚定匹配，归一化大小写、空格/连字符、已知地址缩写和storageclass写法。CPU/内存不足与公开规范capacity_mismatch标识按同一公开知识定义归一。不同机制如incorrect_image_reference与image_registry_dns_failure不合并。Report提交前规范化；评测保留原精确指标，额外输出normalized指标，不改旧分数。
- `RunConfig.max_tokens`、`worker_max_tokens`与AgentSpec/Budget支持null。全局子任务配置为null时，不接受Master偷偷加回的子任务Token限额。总Token无上限也不触发百分比预算收敛。逐请求usage继续累计。
- 子Agent实际收到Master的假设与预期，明确其为待验证命题而非事实。要求JSON回执：task_completion、hypothesis_status、summary、actual_vs_expected、evidence、gaps。Scheduler验证并将task_response交回Master；格式不合格保留原文并标response_error，不伪造已完成。回执不自动证明证据真实性，Master仍需核对。
- Master提示区分报错位置与故障资源；frontend下游连接失败不能自动归因frontend，Pod Ready不能排除节点网络/系统组件问题。提示要求反馈下一步落实为任务或说明关闭理由；本次并未引入自动执行任意反思文本的调度器。
- Runtime增加llm_failed脱敏事件，记录timeout/connection/provider_http等类别及HTTP状态，不记录异常正文、URL、headers、body或密钥。提供方异常不是单靠提示词能消除的问题。
- llm_requested增加tool_schema_chars，供离线开销分析；它是字符数，不是Token或账单。

## 执行前固定配置

目录：results/unlimited-token-check-20261214-v1。

复测固定3个已用于开发的积累集案例：boutique/startup/5、boutique/runtime/21、boutique/infrastructure/16，分别覆盖镜像启动、探针、节点基础设施。它们不是未见测试集；同时改了目录/提示/回执/费用与Token限制，不能将前后差异归因于单一改动。

累计Token上限null、子任务Token上限null、批次Token停止线null、无金额上限。保留每例40次模型调用（此前24）、100次工具、20轮Master、240秒、子任务90秒、并发2、最多4个Agent及既有轮次策略。单次生成输出max_tokens=8192和上下文字符限制仍保留，区别于跨请求累计Token预算；前端默认数值预算未整体改成无限，API/实验配置可显式传null。

源码/技能/runner摘要、完整配置与名单在plan.json。运行时不改源码、不看案例答案来指导Agent；每例结束后由评测模块比较组件和类型。保留失败例，不替换重跑。

## 自动化验证

115项pytest通过，Ruff通过。新增Mock覆盖公开目录不读案例答案、正则不合并不同机制、无Token上限仍记录大用量且模型调用次数生效、Master假设/预期实际下发、结构化回执验证、脱敏HTTP错误事件。真实结果随后单列，不将Mock通过当作真实诊断效果。


## 真实结果（已结束）

3例都完成尝试，2份报告，组件准确2/3，组件与类型同时正确1/3。累计700,887 Token、93次模型调用，usage完整，无费用限制或Token预算中止，未追加真实调用。

| 案例 | 结果 | Token | 模型调用 | 时间 |
| --- | --- | ---: | ---: | ---: |
| boutique/startup/5 | 组件正确，类型incorrect_image_reference；标准image_registry_dns_failure | 235,184 | 34 | 83.73s |
| boutique/runtime/21 | 组件recommendationservice、类型liveness_probe_incorrect_timing均正确 | 234,165 | 32 | 111.07s |
| boutique/infrastructure/16 | context_limit_reached，未生成最终报告 | 231,538 | 27 | 59.93s |

### 开销与结论的边界

提供方累计输入633,659、输出67,228 Token，约90.4%是输入；单例约23万。输入是多Agent、多请求累计，不能当成单次上下文长度，更不能断言23万全部必要。

按消息序列化字符统计，三例完全重复的跨请求消息分别占44.8%、45.3%、52.7%；工具定义累计字符分别182,142、185,269、142,847。这些不是Token占比，也不能直接当作可节省费用。公开工具schema、系统提示和任务本来需要重复提供；判断“浪费”仍要结合是否推进判断。

可具体确认的重复包括：子Agent先返回长Markdown解释再附同内容JSON；runtime/21和startup/5精确重复工具观测分别7次和8次，虽命中缓存不再次读取环境，但仍有模型输入开销；Master还会复查证据与重新派任务。缓存复用有合理用途，不能将这15次全部计作无价值。

节点例失败是Master 24,000字符工作上下文限制，不是Token预算、提供方最大上下文或金额限制。当前compact只删完整旧轮次，系统/任务/工作状态和最后一轮仍可能放不下；尚不能据此说模型不能定位该节点故障。镜像例的标签选择仍与标准不符，不能靠正则把两个不同机制合并算对。

多个配置和提示同时变化、案例已经用于开发，故只能报告当前表现与开销，不能把探针例查对归因于单一的取消Token预算。

## 真实运行结束后的回执格式修正

运行中子Agent实际返回了任务完成度与预期对比，但经常放在Markdown代码块内，actual_vs_expected还可能是列表/对象，原严格JSON字符串解析器标记invalid_task_response。运行期间未改代码或结果。结束后另补：接受单个JSON块（多个块拒绝猜测）、保留结构化对比、允许较长证据清单；wait/working_state仅返回有界回执摘要与完整项数，原文及完整回执保留在按run_id可读取的归档中。提示进一步要求只返回JSON，避免重复解释。

该后续版本用Mock验证，并对原11份终止回答离线重放，11/11可解析。重放结果另存各例__response_replay.json，不回填原执行，不改原0/1评分，不假装模型实际运行时已经接收到这些新摘要。3个改变文件的运行时旧版本保存在code_before_response_parser/，原plan.source_hash记录真实运行版本。

最终自动化116 passed、Ruff与git diff --check通过。后续如验证有界回执是否减少上下文溢出，必须另建实验目录；当前没有重新真实调用，不能声称该问题已在真实环境解决。
