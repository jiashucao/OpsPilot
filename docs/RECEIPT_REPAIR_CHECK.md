# 子Agent回执局部修复与3例真实验证（2026-12-14）

用户明确要求只修JSON回执局部纠正，不修改自反馈与评测模块，然后运行Cloud-OpsBench案例检查。

## 实现与Mock验收

仅在Runtime的task_json输出路径增加局部修复：终止回答未通过TaskResponse校验时，保留同一run和所有原始工具事件，进入receipt_repair阶段。修复请求只包含原回执、脱敏字段错误与schema；提示禁止重新诊断或新增事实，不提供任何工具。若模型仍返回工具调用，记录拒绝，不执行，不将孤立tool_calls送回模型；继续在同任务内纠正。通过后规范化JSON交回Scheduler，Master不因已修好的格式问题重新派任务。

所有修复请求沿用模型包装器计数、usage与当前子任务/全局超时，可取消；API失败返回receipt_repair_failed并保留已取证事件。没有额外隐式SDK重试、没有固定修复次数上限，也不自动重启Agent。模型纠正语义仍需结合原证据核对，不能由格式合法推断事实一定未改。

Mock新增覆盖：诊断工具执行1次→坏JSON→修复时试图调用工具被拒→合法JSON，最终只有1个run、1次真实工具执行，4次模型usage都计入；修复失败保留观测并脱敏；修复可取消。131项自动化通过，Ruff通过。自反馈控制器与评测源文件未改。

## 真实运行前固定计划

目录results/receipt-repair-check-20261214-v1。从积累集固定哈希顺序选此前未执行的3例：boutique/startup/33、boutique/runtime/2、trainticket/service/7；先选再读取答案，不替换失败样本。

总超时600秒、子任务90秒、并发2、最多4Agent，金额/累计Token/模型或工具调用次数/执行轮数均不限。源码/技能/runner快照ZIP与plan.json保存；运行期间固定代码。自反馈与评测仍按原逻辑执行，没有为这次测试改动。

## 真实完成结果

| 案例 | 最终结果 | 模型调用 | Token | 耗时 |
| --- | --- | ---: | ---: | ---: |
| boutique/startup/33 | recommendationservice · incorrect_image_reference，正确 | 25 | 187,152 | 41.28s |
| boutique/runtime/2 | checkoutservice · liveness_probe_incorrect_protocol，正确 | 21 | 153,784 | 43.16s |
| trainticket/service/7 | context_limit_reached，未出报告 | 38 | 566,258 | 98.27s |

3例均已尝试，2例组件与根因正确，1例未完成。合计907,194 Token、84次模型调用，usage完整。本轮没有600秒超时，没有Token/次数截断。运行期间源码摘要保持一致；原始记录不改、不替换失败样本。

runtime/2真实触发一次回执局部修复：restart-scout的task_completion不符合枚举，在同一run_id的第4轮校验失败，第5轮修复通过。该阶段没有tool_requested，未重新启动子任务；纯JSON缺括号情况有Mock测试，本次真实触发是字段结构问题，不能称为真实语法缺括号验证。

Harness审查未发现无源工具请求、重复模型请求事件、重复run_started或同成功缓存重复执行。自反馈控制器与评测代码与原源码归档逐字节一致，没有修改其功能。

## 真实结束后补充有效字段锁定

对实际修复前后JSON作比较，模型除了修正task_completion，还整理改写了evidence与actual_vs_expected。没有重新取证，但仅靠提示词不能保证逐字段不改。因此补充：原JSON可解析但字段校验错误时，由程序锁定原有合法字段，只接纳校验失败顶层字段的修复，证据/结论等合法字段不被模型替换。纯语法错误无法解析原对象时仍依靠原回执修复，完整原始观测与修复前后记录保留，不声称能自动保证全部语义一致。

字段锁定在真实运行结束后用Mock验证，未重新付费测试，不追写真实原结果。最终132项自动化通过，Ruff和diff通过。失败train-ticket案例来自现有Master 24,000字符窗口：结构化状态/任务前缀本身仍可能过大；该问题不在用户本次允许修改范围，未修改context、自反馈或评测模块。

结果/summary、逐例Harness与上下文审查在results/receipt-repair-check-20261214-v1。两个正确案例不是总体准确率或节省Token的对照证据。
