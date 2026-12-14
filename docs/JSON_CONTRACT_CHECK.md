# JSON回执与结构化上下文真实复测（2026-12-14）

## 执行范围

用户要求重新测试是否有问题。先执行自动化：118 passed，Ruff及git diff --check通过；然后固定复测boutique/runtime/21、boutique/infrastructure/16两个已用于开发的积累集案例。前者此前诊断正确，后者此前context_limit_reached；不替换样本或重跑失败结果。保留原报告和逐事件轨迹。

目录results/json-contract-check-20261214-v1，源码与技能快照source_at_execution.zip、配置与源码摘要plan.json。无费用上限、整次诊断/子任务/批次累计Token上限均null；每例40模型调用、100工具、240秒、Master20轮、并发2、最多4Agent、单次输出8192及原上下文字符限制保留。源码摘要在全程保持不变，没有临时改提示来追答案。

## 真实结果

| 案例 | 组件 | 类型 | 正确性 | Token | 模型调用 | 时间 |
| --- | --- | --- | --- | ---: | ---: | ---: |
| boutique/runtime/21 | app/recommendationservice | liveness_probe_incorrect_timing | 组件与类型均匹配 | 317,913 | 40 | 130.56s |
| boutique/infrastructure/16 | node/worker-02 | kube_proxy_unavailable | 组件与类型均匹配 | 528,314 | 40 | 185.01s |

两例均生成结构化报告；共846,227 Token、80次模型调用，usage完整。没有context_limit_reached、模型接口异常或Token/金额停止。节点例这次完成，不能据两个开发样本认定所有上下文溢出已解决或准确率稳定。

## 回执及上下文检查

- 子Agent共有8个终止回答，7份合法JSON，1份非法JSON。核对原始字符和JSONDecodeError后确认：末尾gaps数组缺少闭合方括号]，对象直接以}结束；并非多了反斜杠。错误位于第1行第4154列，响应总长4154字符。校验器拒绝并在wait_agents标invalid_task_response。此前错误转义的解释已更正。
- Master随后通过assign_task重新分配startup-timing-source-check，取得有效回执；不是程序绕过校验提取内容，也不是自动隐式重试。原始非法回答仍在事件归档中，未修改。
- wait_agents返回中raw answer均为空，结构化回执与长文本没有双份回传；检查Master工作状态也没有原始answer_excerpt回传。
- runtime/21有2次Master请求在结构化状态下归档了过大的最近整轮交互，仍保留当前状态。两例实际发送Master messages字符数最大分别23,491、23,388，低于原24,000字符限制。字符不是Token，无法由此估计计费或证明语义压缩完全正确。

## 仍存在的问题与边界

1. 提示词不能保证模型总返回合法JSON；本次1/8被拒绝，说明错误仍会发生，但已阻止进入有效回执。当前通过Master显式补派恢复，没有增加隐式真实重试。
2. 两例都消耗到40次调用，最终报告恰好在上限内提交。更复杂案例仍可能因模型调用上限而无法生成报告，不能把本次通过理解为资源收尾问题已全部解决。
3. 真实消耗没有减少：探针例由上一轮234,165到317,913 Token，节点例由231,538（未报告）到528,314（报告正确）。模型路径、任务分配和采样均有差异，不能把变化完全归因于JSON或上下文策略；需要继续观察任务范围、重复核查、全局工具schema等开销。暂未追加更多真实调用。
4. 两例是已用开发样本，每例一次，无随机种子控制或重复采样，仅证明当前两条执行路径成功。不得作为最终测试准确率或自反馈效果证明。

## 文件

summary.json含最终报告、精确/归一化评分、资源用量、JSON检查、失败回执位置及重新委派记录；accumulation/保存每例原始运行结果，runs.sqlite3保存完整消息和工具事件；各例__context_audit.json保存离线开销分析。没有修改此前实验或人工放宽评分。
