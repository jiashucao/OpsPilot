# 10例真实诊断检查（2026-12-14）

用户要求补跑多个案例，主要检查Agent能否找出故障组件与根因，暂不围绕过程评分调整系统。

## 执行前固定范围

目录：`results/diagnosis-sample-20261214-v1`。仅用原全量计划中的积累集，排除已有运行记录的案例，按原冻结哈希顺序从指定分组各取一例；先确定10例再读取答案，不替换失败样本。boutique覆盖admission/startup/runtime/service/scheduling/infrastructure/performance/codedefect八类，trainticket覆盖startup/runtime两类。该分层小样本不是随机总体估计，也不是最终测试。

沿用既有feedback配置：模型deepseek-flash，每例100,000 Token软限、24次模型调用、100工具调用、240秒、最多4个Agent、并发2、子任务24,000 Token软限，单次输出8192。角色和任务仍由Master动态生成，不修改源码、提示或技能。运行计划、源码摘要、配置与案例名单见plan.json。

这轮人民币保守停止线8元、累计Token软限1,000,000；沿用逐请求完整上下文费用预留策略。官方价格于2026-12-14核对：https://api-docs.deepseek.com/zh-cn/quick_start/pricing/ 。按高峰未缓存输入2元/百万、输出8元/百万估计，忽略实际缓存/空闲折扣；这是保守用量换算，不是提供方账单。计入此前25元授权；旧批已知估算0.898170元并有1个未结算请求，旧账本原样保留，不自动清零。

案例名单：boutique/admission/26、boutique/startup/5、boutique/runtime/21、boutique/service/6、boutique/scheduling/23、boutique/infrastructure/16、boutique/performance/29、boutique/codedefect/84、trainticket/startup/21、trainticket/runtime/32。

## 结果口径

主要报告组件准确率、类型准确率、两者同时正确率、结构化报告完成数和执行失败原因。没有报告的案例保留在分母，禁止只统计成功案例。类型按标准答案精确匹配，词表不兼容单列说明，不事后改分。真实运行不访问标准答案，评分在该案例结束后执行。过程评分会由既有runner留存，但本轮不分析或用它调整系统。


## 实际完成结果

10/10例全部尝试，未替换失败样本。4例生成结构化报告、6例未生成报告。以全部10例为分母：组件正确2/10，故障类型正确0/10，联合正确0/10。该结果不能解释为正常执行条件下的模型能力：9例遇到batch_cost_stop_line子任务中止，且允许类型目录存在缺项。

已知用量842,355 Token、147个实际准入请求，按既定高峰无缓存价格估算2.292474元；另外1个请求usage未知，不是最终提供方账单。模型和诊断核心源码、提示词、技能均未改，原批次source_hash仍一致。所有运行进程已结束。

| 案例 | 状态 | 输出组件 | 输出类型 | 标准组件 | 标准类型 |
| --- | --- | --- | --- | --- | --- |
| boutique/admission/26 | failed | — | — | namespace/boutique | namespace_memory_quota_exceeded |
| boutique/startup/5 | completed | app/productcatalogservice | incorrect_image_reference | app/productcatalogservice | image_registry_dns_failure |
| boutique/runtime/21 | failed | — | — | app/recommendationservice | liveness_probe_incorrect_timing |
| boutique/service/6 | completed | app/frontend | service_env_var_addr_mismatch | app/checkoutservice | service_env_var_address_mismatch |
| boutique/scheduling/23 | completed | app/recommendationservice | insufficient_cpu | app/recommendationservice | cpu_capacity_mismatch |
| boutique/infrastructure/16 | completed | app/frontend | service_port_mapping_mismatch | node/worker-02 | kube_proxy_unavailable |
| boutique/performance/29 | failed | — | — | node/worker-02 | node_network_packet_loss |
| boutique/codedefect/84 | failed | — | — | app/productcatalogservice | code_excessive_file_writes |
| trainticket/startup/21 | failed | — | — | app/ts-travel-service | missing_secret_binding |
| trainticket/runtime/32 | failed | — | — | app/ts-user-service | deployment_zero_replicas |

## 运行干扰与系统缺陷

1. **费用准入的并发处理有缺陷，是此次新增费用保护逻辑的问题。** 每个请求按完整1M上下文预留2.162688元，`cost_blocked()`将“目前其他请求占着预留额度”直接作为BudgetExceeded返回，没有等待在途请求释放额度。在后续5.5元账本下，Master与两个子Agent同时请求时可能立即拒绝其中一个；随着实际费用累计，并发容纳量进一步下降。因此大量子任务在实际已知费用很低时中止，影响了取证。应区分永久额度不足与暂时在途占用：暂时不足排队等待，真正不足才停止。这个缺陷不能记成模型推理能力差。
2. **类型目录与标准答案不一致。** 例如scheduling/23的标准cpu_capacity_mismatch不在当前全局允许目录，service/6的标准service_env_var_address_mismatch与目录service_env_var_addr_mismatch不一致，performance/29的node_network_packet_loss也未在当前目录。系统又用Literal约束只能选择目录内类型，部分标准答案因此无法被输出。应核对官方公开分类/工具知识定义并统一标识；不能按每例答案动态开放候选项，也不能事后修改原分数。
3. **有可见的根因混淆与证据不足下过早结论。** startup/5已定位productcatalogservice，却将镜像仓库DNS解析失败归为incorrect_image_reference；scheduling/23将CPU请求超节点容量归为insufficient_cpu，且目录缺少正确类型；infrastructure/16在缺少节点级观测时把frontend/端口映射作为结论，实际根因在worker-02的kube-proxy。service/6的异常日志出现在frontend不代表错误配置一定归属frontend。需要将观测位置与故障归属分开，未证实的推断不能写成排除其他层。
4. **调用异常记录不足。** 第一例一名子Agent发生llm_request_failed，现有运行事件未保留脱敏后的异常类型/HTTP状态，无法确定底层原因；其后unknown_usage保护使Master停止，错误标签却为batch_token_stop_line（当时仅40,738 Token，未达到百万Token批次限制）。应保留安全的异常分类并区分未知用量与Token耗尽，禁止输出原始异常中的凭据。
5. **报告收尾仍不可靠。** runtime/21耗尽100,000软预算后未生成报告；另4例missing_structured_report伴随2个子任务费用中止。不能把子任务完成状态、模型文本回答等同于已提交结构化报告。

## 中断和续跑记录

首目录第一例出现未知用量后自动停止。原usage.json的unknown_usage与未结算请求完整保留。未重跑第一例，未改变10例名单；剩余9例使用`results/diagnosis-sample-20261214-v1-cont1`独立账本继续，停止线5.5元。为第一例未结算请求预留2.162688元：已知0.106202 + 未结算预留2.162688 + 后续准入上限5.5 = 7.768890元，低于本轮8元上限。更早的全量批次另有0.898170元已知估算及1个未结算请求，未清零或合并覆盖。

## 结果文件与下一步

原始数据在两个目录的accumulation/、runs.sqlite3与runner.log；combined_summary.json在首目录，保存逐例预测、标准答案、执行错误和最终正确性，不包含过程指标。对code_defect中评测器异常的情况，汇总仍通过可信评测模块在执行结束后读取参考答案，直接比较最终报告字段；没有报告保留在分母。

本轮停止追加付费请求，未为提升分数更换案例或修改提示词。优先修正费用准入排队与全局类型目录，再做固定小样本真实复核；不能把本轮0/10当作无干扰模型效果，也不能据两例组件定位正确宣称系统已能稳定排障。
