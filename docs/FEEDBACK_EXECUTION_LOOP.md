# 自反馈的执行闭环与验收

本轮目标是让预期偏差改变后续排查，而不只是保存反思文本。语义判断仍由Master完成，控制器不判断自然语言真假，也不能保证每次诊断正确。

## 执行链

1. 系统显式提供execution→review→action/report阶段工具。收集完必须先review本轮全部回执；有未决项进入action，只能落实补查或关闭；全部关闭后report只允许提交报告。旧对话是否归档不改变该状态。

2. Scheduler启动任务时生成attempt_id，保存任务、假设和预期的独立快照。完成、失败时再绑定实际结果；Agent复用不会覆盖旧记录。
3. Master收集观测，用submit_feedback提交判断、实际与预期差异及下一步。可传run_id，错误运行引用与同任务重复反馈被拒绝。原始观测独立复制留档。
4. 仍有缺口时disposition=followup，产生pending反馈。assign_task/spawn_agent通过feedback_id关联补查，只有调度成功才转为awaiting_review；同一Agent有唯一待办时支持自动关联。
5. 补查上下文自动带入原假设、预期、实际回执摘要、反思及计划；新任务另有修正后的假设和预期。execution阶段可用read_observation查询当前会话原文；review/action阶段先完成比较与处置，证据不足应明确补派任务。
6. wait收集补查后，Master必须再提交反馈，旧项才转为followup_reviewed。新反馈若仍需补查会形成新的pending，不能用“任务执行过”代替核对结果。
7. 已有证据充分时可evidence_sufficient关闭；无法验证或受执行限制时可unverifiable/execution_blocked关闭，必须写明理由并在最终报告说明不确定性。尚未派发的待办可用close_feedback关闭；已派发项不能绕过复核直接关闭。
8. finish_diagnosis拒绝未决反馈。收敛阶段保留反馈提交和close_feedback，不再开放原文检索或扩展任务；已收集完的一轮隐藏wait_agents，允许用已有证据复核或明确记录受限原因。

SUPPORTED默认已有证据足够；其他状态及partial/blocked回执默认需要补查。Master可显式选择其他处置，程序验证动作状态，不冒充语义裁判。关闭理由是否充分仍是模型质量与后续过程评审问题。

## 持久化与开关

会话feedback保存完整反馈、动作状态、前后反馈引用与后续attempt_id；task_attempts保存任务历史。超时和取消也保存已发生的记录。既有模型/工具事件可还原原始调用及动作。

mode=dynamic不注册submit_feedback/close_feedback，不添加反馈专用提示；公共Runtime、环境和资源配置保持一致，适合与mode=feedback成对比较。先前冻结的30例基线不覆盖；新增公共账本等代码后，新对照两组均使用各自批次固定源码。

本轮未修改评测模块、标准答案隔离或Skill进化；未增加Token、费用、调用数或Agent轮数上限。保留原有600秒总超时、90秒子任务超时及调度策略。

## 验证边界

自动化验证观测快照、错误run引用、重复反馈、未决项阻止报告、调度拒绝不伪装成已执行、补查执行后仍需复核、充分证据无需补查，以及原有dynamic模式回归。

Mock用例能证明控制链被执行，不能证明真实模型准确率提升。真实小样本由scripts/check_feedback_effect.py预先固定两例和两组顺序；归档同一源码，两组仅切换mode；全部运行结束后才读取答案。一次小样本不能证明统计显著性，也不能把多调用/多反思自动算作收益。

真实结果需同时列：最终正确性、被反驳/不确定反馈数量、已复核补查次数、未决/受限项，以及Token、调用量、耗时。没有改善时如实记录，不能挑选成功例替换失败例。

## 首轮真实检查暴露的重复检索问题

首批results/feedback-effect-20261214T122841Z在第二例开启组被手动取消：Master反复读取完全相同的run/query/page，原工作状态没有已读索引，归档对话后再次查同一内容。取消时80模型请求、已知866299Token，最后一次调用被取消，usage_complete=false；不当成功报告或完整对照。前两份完成报告和第三份取消会话均保留，第四份未运行，详情interruption.json。

修复后Master工作状态保留observation_reads（已读关键词、页码、摘录）；完全相同的读取返回observation_already_read及先前引用/摘录，引导复核而非重复搜索。其它关键词/页码仍可查询，没有加总调用次数上限。该控制只阻止已确认的相同请求，不能声称能识别所有语义重复或保证模型不反复尝试被拒请求。新增回归验证索引、重复请求拒绝、不同关键词可读。

收敛阶段开放原文读取本身也可能增加无收益检索，不能把“有补查”直接视为效果改善。复测另建results/feedback-effect-20261214T123949Z；该轮仍发生反复wait/原文搜索，反馈组实际以llm_request_failed结束（363.15秒、109请求、已知1093367Token，usage不完整），随后dynamic启动即被手动取消。原样保留，不宣称完整对照。进一步修复收尾阶段工具权限后，新批次为results/feedback-effect-20261214T124656Z，旧结果不替换、不混成一个同源码批次。


后续复测124656Z仍出现绕过反馈的list/read循环，反馈组手动取消、另一组未运行，完整保留。修复版125203Z进一步采用上述阶段工具权限；已完成补查不能跳过review继续检索，待办不能仅写计划而无限停留在观察阶段。它不限制累计调用数，但让每一步动作符合自反馈流程；模型仍负责各阶段的语义判断。

执行失败由程序确定为EXECUTION_FAILED，requested_status保留Master原判断；不会将模型调用失败误当成环境假设被支持/反驳。反馈状态校验错误返回feedback_transition_rejected和固定的可恢复原因，不输出SDK异常正文。
