# 无Token/调用次数/执行轮数上限的5例真实复测（2026-12-14）

## 执行前固定方案

用户授权按新默认配置真实复测5个不同类型案例，分别检查最终根因与Harness重复执行问题。自动化预检123 passed、Ruff通过。

只从既有积累集选择此前没有会话运行记录的案例；按原计划固定哈希顺序，从预先指定的5个system/category分组各取首例，选择前不读取答案。选中：boutique/admission/53、boutique/service/38、boutique/scheduling/122、boutique/codedefect/13、trainticket/startup/24。名单固定，失败/超时不替换，不自动重跑。该开发采样不代表最终测试集总体准确率。

目录results/unlimited-five-check-20261214-v1。plan.json包含完整配置、案例、源码摘要；source_at_execution.zip只归档核心Python、SKILL.md和runner，不含.env或密钥。真实模型沿用已配置deepseek-flash，runner固定SDK重试0、单次生成8192。

资源：整次诊断和子任务Token、模型调用、工具调用、Agent执行轮数、批次Token及金额限额全部null/不设；保留每例240秒、子任务90秒、最多4Agent、并发2、上下文字符窗口及既有委派策略。无调用次数限额不等于取消超时与权限。

运行期间不修改核心代码、提示、技能或名单；诊断不访问标准答案，每例结束后由评测模块评分。主要报告组件/类型/联合正确、报告是否完成和失败原因，不使用过程评分推动调整。

## Harness审查口径

- 模型入口请求计数与llm_requested事件对照，SDK重试保持0；无法据日志排除提供方内部行为。
- tool_requested是否对应同轮模型声明的工具调用，避免程序凭空重复发起。
- 同一个成功静态观测ID是否被实际执行多次，区分合法缓存读取、失败后模型显式重查和程序重复执行。
- 子任务run_started是否有成功spawn_agent/assign_task派发来源；重复wait不应产生新run。
- 子任务最终回答JSON合法性、格式错误后的恢复路径、Master是否重复收到原始answer。
- 高Token本身不判作故障；模型主动重查与必要复核分别记录，不能把所有重复都判作无效。


## 完成结果

5例均已尝试，4例生成报告且组件/根因均严格匹配，1例240秒超时无报告。所有失败保留；不是总体准确率估计。

| 案例 | 诊断结果 | 已知Token | 模型调用 | 时间 |
| --- | --- | ---: | ---: | ---: |
| boutique/admission/53 | namespace/boutique · namespace_service_quota_exceeded（正确） | 495,351 | 58 | 157.27s |
| boutique/service/38 | app/shippingservice · service_selector_mismatch（正确） | 349,768 | 41 | 125.66s |
| boutique/scheduling/122 | app/checkoutservice · pod_anti_affinity_conflict（正确） | 380,335 | 38 | 111.57s |
| boutique/codedefect/13 | app/checkoutservice · code_missing_parameter（正确） | 369,010 | 33 | 191.92s |
| trainticket/startup/24 | diagnosis_timeout，未提交报告 | 733,836 | 72 | 240.01s |

合计242次模型请求、已知2,328,300 Token。最后超时取消时有请求未返回完整usage，usage_complete=false，总Token只报告已知值，不等同于完整真实消耗。无Token、调用次数或Agent执行轮数截断；最后一例失败来自保留的240秒总超时。

代码缺陷例的原过程评测抛evaluation_failed，因此汇总在执行结束后通过可信CloudOpsEvaluator.reference独立核对最终component/fault_type。原evaluation=null及错误未改，没有伪造过程得分。

## Harness轨迹检查

源码与技能在5例运行期间保持同一摘要；执行结束后才修改回执校验，旧版本完整保留在source_at_execution.zip。

- 242个记录到的模型入口请求，与usage账本242一致；SDK重试配置0。
- 模型声明的工具调用与程序发起的工具调用逐run/step/call_id核对，没有程序凭空增加的工具请求。
- 没有同一个成功静态观测ID发生多次缓存未命中执行。
- 没有重复run_started或无成功spawn/assign来源的子任务启动。
- wait输出没有重复回传原始answer。上述结论限于已记录的会话事件，不是对网络层/提供方内部行为或所有语义重复的证明。

新增只读scripts/audit_harness.py和测试，区分模型主动重查/缓存命中与Harness额外执行；审查器本身不进入诊断上下文，不访问答案指导Agent。每例__harness_audit.json和__context_audit.json另存。

## 确认并修复的问题：合法扩展JSON被误拒

运行时19份子Agent终止回执中14份通过，5份被拒。逐条核对发现：

- 3份是合法JSON，核心字段齐全，仅额外包含summary_note、non_ready_restart_abnormal_resources或conclusion_on_H4。此前extra=forbid使整份回执失败，属于Harness校验过严，可能让Master追加不必要委派，不应统称模型输出错误。
- 另外2份确有JSON语法错误，仍必须拒绝，不能默默补字符或改原模型输出。

执行结束后将TaskResponse改为必需字段严格、额外JSON数据保留（extra=allow）；有界回执包含扩展字段摘录和总数，完整结构在归档保留。额外数据不再导致整份回执丢弃，原始非法JSON、缺少必需字段、错误枚举仍失败。

补充回归及19份原记录离线重放：修复后17/19可解析，原3份仅额外字段问题均恢复；原2份语法错误仍拒绝。新126项自动化测试及Ruff/diff检查通过。没有在修复后额外真实重跑，没有追写原来的4/5诊断结果，也不能声称已实测节省多少Token。

## 尚待处理

- train-ticket一例240秒仍未收尾，需要单独检查已有证据是否足够、任务范围是否过宽，不通过调用数或Token值直接判浪费。
- 真正的JSON语法错误目前仍可能由Master重新委派，应考虑只修最终回执、保留既有证据，避免重复取证。
- 5例较少，尚不能代替完整Benchmark或自反馈消融。下一次新增真实复测需新批次，不混合本次校验修复前后版本。
