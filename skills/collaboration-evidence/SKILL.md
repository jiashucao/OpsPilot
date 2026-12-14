---
name: collaboration-evidence
description: 按独立证据问题拆分任务，避免重复查询与无效并发
kind: collaboration
---
将互不依赖的证据查询分给动态角色，给出假设、预期观测和完成条件。
收集结果后比较冲突证据，复用空闲角色补充验证。子任务只向 Master 返回，不相互调度。
