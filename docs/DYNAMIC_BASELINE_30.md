# 动态多Agent中规模基线（2026-12-14）

用户要求先完成中规模基线，后续才开启自反馈对比。目录：results/dynamic-baseline30-20261214-v1。

## 固定方案

预先从积累集选择30个此前没有会话运行记录的案例，覆盖12个系统/故障类别组合，各2～3例。按原冻结哈希顺序选择，执行顺序另用固定baseline30哈希，不预读标准答案，不替换失败/超时样本。验证集和最终测试集不参与本基线。

模式dynamic：保留动态角色创建与任务调度，禁用显式submit_feedback/FeedbackController提交，不启用Skill演化/激活版本。共享Harness里的常规推理、故障假设和结构化子任务回执仍保留；不是禁止模型进行任何比较或思考。本次不修改自反馈模块或评测模块。

配置：总600秒、子任务90秒、并发2、最多4Agent、静态观测缓存开启，金额/累计Token/模型工具调用次数/执行轮数均不限；单次生成8192、SDK重试0，模型与SDK版本及endpoint host在plan.json记录（不含密钥）。30例串行执行，避免额外跨案例并发影响耗时口径。

运行前135项自动化通过、Ruff通过。plan.json固定案例/划分/配置与源码摘要，source_at_execution.zip保存核心Python、技能与runner，不含.env。整个基线期间不调提示、不改运行代码或激活Skill。

## 结果与后续对比口径

逐例保存报告、最终匹配、错误原因、Token、模型/工具次数、耗时、Agent数量、回执修复、上下文裁剪和完整轨迹。失败/超时保留在分母；未运行案例单独标记，批次完成前指标仅为临时结果。过程评测异常与最终字段正确性分开记录，后者执行后通过可信评测参考接口比较，不更改原评分。

dynamic模式下应无成功submit_feedback调用且feedback历史为空；尝试调用不存在工具若出现也保留，不伪装成“没有思考”。默认review_ranked可能出现no_explicit_comparison，这是本模式预期，不直接作为基线故障。

后续自反馈组复用同样30例、相同Harness/技能快照、模型/工具/资源配置，仅切换mode=feedback。若中间修复Harness，必须另建可比的版本组，不能将其他改动都算成自反馈增益。当前使用提供方默认采样参数且未固定seed，每例一次；后续正式结论需考虑模型采样与提供方版本变化，不把单次前后差异全部归因于机制。

## 自动汇总文件

实验进程退出、执行锁释放后，独立离线进程自动生成final_baseline_summary.json、FINAL_BASELINE.md、completion.json（完成时间和是否跑完）。如果进程提前退出，complete=false，未运行案例单列；不会生成虚假的完整准确率。运行期间baseline_summary.json只是临时汇总，不作最终结论。审查器不调用模型，失败/过程评分异常均保留。

源码和技能冻结以plan.source_hash核验；未来对照不能在此进程尚未结束时修改这些文件，否则runner会在下一例前停止并标source_changed。

## 最终完成结果

30/30例全部尝试并生成报告，零超时/未运行。组件26/30（86.67%）、类型24/30（80.00%）、联合22/30（73.33%）。仅代表这30个分层积累集案例，不是全数据集总体准确率或自反馈效果。

共12,393,521 Token、1,252次模型请求，usage完整；平均每例413,117 Token、41.73次模型调用、101.80秒，最大185.03秒。逐例耗时合计3054.04秒（约50.9分钟，未计全部进程开销）。

反馈历史0条、成功submit_feedback调用0次，mode=dynamic，未启用进化。源码摘要与计划匹配，冻结版本为30ba8ef20db570b3fd8fc4ff5698c5a1f17580e47b3a5ef327b45fbb7bdaecaa。

### 运行可靠性与评分口径

1,252个模型请求事件与账本相符；审查未发现额外工具请求/额外完成事件/重复模型请求事件/重复子任务启动/无派发子任务/同成功缓存重复执行。上述结论限于记录到的精确事件和静态观测ID，不能排除所有语义重复或提供方内部行为。

共5次context_compacted、18次回执校验失败，18次局部修复成功（18个修复模型请求）；没有llm_failed事件。局部修复属于共享Harness输出处理，不是显式诊断自反馈模块，两组后续必须保持一致。

有5例原过程评分异常，原evaluation/error不改；所有最终组件/类型指标在诊断结束后通过可信参考接口独立核对，没有给Agent补答案。

### 联合未匹配的8例（只记录，暂不调参）

| 案例 | 问题 |
| --- | --- |
| boutique/scheduling/150 | 类型正确，故障归属输出node而标准为checkoutservice |
| boutique/performance/28 | worker-02正确，网络延迟与丢包类型混淆 |
| trainticket/performance/42 | ts-route-service正确，代码延迟与Pod网络延迟混淆 |
| boutique/admission/54 | 输出shippingservice DNS故障，标准为namespace Service配额超限 |
| trainticket/service/17 | 输出food-delivery DNS故障，标准为gateway路由错误 |
| boutique/scheduling/10 | 类型正确，故障归属输出node而标准为checkoutservice |
| boutique/codedefect/59 | frontend正确，缺参数与错误返回值混淆 |
| trainticket/performance/27 | ts-price-service正确，代码延迟与Pod网络延迟混淆 |

完整逐例指标、报告、错误、轨迹审查见results/dynamic-baseline30-20261214-v1/final_baseline_summary.json，便于阅读的报告为FINAL_BASELINE.md。已完成时间与完整性标志在completion.json。基线到此冻结，后续不得覆盖或根据这8例调整同一基线；自反馈对照需相同病例、配置与共享Harness版本，单独建立新目录。
