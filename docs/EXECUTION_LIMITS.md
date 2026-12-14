# 诊断执行资源配置（2026-12-14）

用户明确要求取消调用次数上限，并接受排障可能需要几十万Token。当前默认不根据Token总量或调用次数判定任务异常，重点检查是否存在Harness重复启动、重复执行或隐式重试。

## 当前默认

RunConfig.max_model_calls、max_tool_calls、max_tokens、worker_max_tokens、max_steps均为null；AgentSpec默认max_steps/max_tokens也是null。null表示不限，指标始终统计实际调用与已知用量。Master不再给无限调用模式的子Agent加回模型生成的max_steps值，避免间接按轮数截断；无全局子任务Token限制时也不加回子任务Token限额。

保留总任务超时（默认600秒）、子任务超时（默认90秒，可单独配置）、手动取消、上下文窗口大小、工具权限、Agent创建数量、并发及委派轮次策略。这些不等于模型/工具调用次数上限，也未在本次取消。单次输出长度仍由模型/显式配置决定。

RunConfig仍允许为对照实验显式配置正整数上限，相关限制回归测试保留。Evolution的候选生成预算及历史固定协议实验脚本不属于默认诊断策略，本次未改写。旧批次plan里的40/24调用等配置与旧结果保持原样；新源码摘要需要新批次目录，不能冒充旧批次断点续跑。

## 入口同步

- API/CLI默认诊断不限模型、工具调用及累计Token/轮数；CLI的--max-model-calls只在显式提供时限制。
- full_benchmark.prepare使用新的默认诊断配置，nominal_tokens=null；run的--total-token-limit仍可选，省略不限。
- validate_cloudops与validate_real_feedback默认不限；历史feedback_ablation固定实验协议保留，以免混淆原对照配置。
- 页面总/子任务Token输入默认为空（不限），发送null；若用户显式填入数值则按该实验设置运行。既有服务进程需加载新代码后，新的任务才使用新默认；已经运行和历史任务不自动变更。
- 默认SDK重试次数设为0，.env.example同步。显式环境配置仍可覆盖，未读出或修改真实.env；批量真实runner原本就固定重试0。

## Harness重复执行检查

新增Mock回归：

1. 连续61次模型调用、120次工具请求不被旧40/100/轮数上限截断，调用计数与模型显式提出的请求一一对应。
2. 120次相同静态工具请求复用同一快照：实际handler只执行1次，其余119次缓存命中。模型重复读取仍会消耗输入Token，但不是程序重新执行诊断工具。
3. 重复wait同一个Worker不重新启动任务，只有显式assign_task才启动新run。
4. 无限调用Runtime每轮主动让出事件循环，本地/缓存模型不等待网络时也能响应超时与取消。
5. Master不能在无限模式给子任务偷偷加回max_steps上限；调用/Token剩余状态为null而非耗尽。

验证结果：123项pytest通过、Ruff通过、TypeScript无错误；Vite生产构建通过，使用emptyOutDir=false保留已有产物（未执行清空目录）。依赖的use client指令被Vite忽略，不影响构建。未新增真实API请求，也没有据此宣称排障Token用量全部必要或Harness已不存在任何其他问题。
