import React from 'react';

export type Report = {component:string;fault_type:string;summary:string;evidence:string[];recommendations:string[]};
export type ProcessEvaluation = {milestone_count:number;missing:string[];process_complete:boolean;milestone_coverage_score?:number;evidence_order_coverage_score:number};
export type Evaluation = {status?:'completed'|'unavailable'|'not_applicable';method?:string;component_accuracy?:number;fault_type_accuracy?:number;joint_accuracy?:number;reference?:{component:string;fault_type:string};process?:ProcessEvaluation|null;process_status?:string;error?:string;evaluated_at?:string};
export type Session = {id:string;status:string;query:string;environment?:string;model?:string;config:{mode:string;case_id?:string;split?:string;explicit_feedback?:boolean|null;max_tokens?:number|null;worker_max_tokens?:number|null};report?:Report;metrics?:Record<string,number|boolean>;feedback?:Array<Record<string,any>>;evaluation?:Evaluation;error?:string;created:string};

const faultLabels:Record<string,string> = {
 unknown:'证据不足，原因未确定',missing_service_account:'ServiceAccount 缺失',missing_secret_binding:'Secret 绑定缺失',missing_image_pull_secret:'镜像拉取凭据缺失',incorrect_image_reference:'镜像地址或版本错误',image_registry_dns_failure:'镜像仓库 DNS 解析失败',volume_mount_permission_denied:'卷挂载权限不足',
 service_dns_resolution_failure:'服务 DNS 解析失败',service_env_var_address_mismatch:'环境变量中的服务地址不匹配',service_selector_mismatch:'Service 选择器不匹配',service_port_mapping_mismatch:'Service 端口映射不匹配',service_protocol_mismatch:'服务通信协议不匹配',service_sidecar_port_conflict:'Sidecar 端口冲突',gateway_misrouted:'网关路由配置错误',
 namespace_service_quota_exceeded:'命名空间 Service 配额耗尽',namespace_cpu_quota_exceeded:'命名空间 CPU 配额不足',namespace_memory_quota_exceeded:'命名空间内存配额不足',namespace_pod_quota_exceeded:'命名空间 Pod 配额不足',namespace_storage_quota_exceeded:'命名空间存储配额不足',
 pod_network_delay:'Pod 网络延迟',node_network_delay:'节点网络延迟',node_network_packet_loss:'节点网络丢包',pod_cpu_overload:'Pod CPU 过载',container_memory_limit_too_low:'容器内存上限过低',deployment_zero_replicas:'Deployment 副本数为零',
 liveness_probe_incorrect_port:'存活探针端口错误',liveness_probe_incorrect_protocol:'存活探针协议错误',liveness_probe_incorrect_timing:'存活探针时序配置错误',readiness_probe_incorrect_port:'就绪探针端口错误',readiness_probe_incorrect_protocol:'就绪探针协议错误',
 node_selector_mismatch:'节点选择器不匹配',node_affinity_mismatch:'节点亲和性不匹配',pod_anti_affinity_conflict:'Pod 反亲和性冲突',taint_toleration_mismatch:'污点与容忍配置不匹配',node_cordon_mismatch:'节点不可调度',cpu_capacity_mismatch:'节点 CPU 容量不足',memory_capacity_mismatch:'节点内存容量不足',
 mysql_invalid_credentials:'MySQL 认证信息错误',mysql_invalid_port:'MySQL 端口配置错误',db_connection_exhaustion:'数据库连接耗尽',db_readonly_mode:'数据库处于只读模式',connection_pool_exhaustion:'连接池耗尽',
 code_artificial_delay:'应用代码引入人为延迟',code_busy_loop:'应用代码忙循环',code_memory_leak:'应用代码内存泄漏',code_missing_parameter:'代码调用缺少参数',code_wrong_argument_order:'函数参数顺序错误',code_wrong_return:'函数返回值错误',code_excessive_file_reads:'代码过量读取文件',code_excessive_file_writes:'代码过量写入文件',
 kubelet_unavailable:'kubelet 不可用',containerd_unavailable:'容器运行时不可用',kube_proxy_unavailable:'kube-proxy 不可用',kube_scheduler_unavailable:'调度器不可用',pvc_capacity_mismatch:'PVC 容量不匹配',pvc_storage_class_mismatch:'PVC 存储类不匹配',pvc_access_mode_mismatch:'PVC 访问模式不匹配',pvc_selector_mismatch:'PVC 选择器不匹配',pv_binding_occupied:'PV 绑定被占用'
};
export function faultLabel(value?:string){return value?(faultLabels[value]??value):'未生成诊断结论';}
function Match({value}:{value?:number}){return <span className={'match-badge '+(value===1?'match-good':value===0?'match-bad':'match-neutral')}>{value===1?'匹配':value===0?'不匹配':'未评测'}</span>;}
export function evaluationLabel(run:Session){
 if(['running','queued'].includes(run.status))return '诊断进行中';
 if(run.status!=='completed')return '诊断未完成';
 if(run.evaluation?.status==='not_applicable')return run.environment==='MockEnvironment'?'合成演示，未评分':'无独立标准答案';
 if(run.evaluation?.status==='unavailable')return '评测暂不可用';
 if(run.evaluation?.joint_accuracy===1)return '联合诊断正确';
 if(run.evaluation?.joint_accuracy===0)return '联合诊断不正确';
 return '尚未评测';
}
export default function DiagnosisResult({run,onEvaluate,evaluating}:{run:Session;onEvaluate:()=>void;evaluating:boolean}){
 const e=run.evaluation,process=e?.process,finished=!['running','queued'].includes(run.status),bench=run.environment==='CloudOpsEnvironment';
 const graded=e?.component_accuracy!==undefined&&e?.fault_type_accuracy!==undefined;
 const tone=run.status==='completed'&&graded?(e?.joint_accuracy===1?'match-good':'match-bad'):'match-neutral';
 return <section className="card diagnosis-result" aria-label="诊断结果与评测">
  <div className="result-heading"><h2>诊断结果与评测</h2><span role="status" className={'verdict '+tone}>{evaluationLabel(run)}</span></div>
  <div className="result-context"><span>案例 <code>{run.config.case_id??'自定义故障'}</code></span><span>模型 {run.model??'—'}</span><span title={run.id}>会话 {run.id.slice(0,12)}</span></div>
  <div className="diagnosis-overview"><div><span>故障组件</span><strong data-testid="diagnosed-component">{run.report?.component??(finished?'未生成诊断结论':'等待诊断结果')}</strong></div><div><span>故障原因（类型）</span><strong data-testid="diagnosed-cause">{faultLabel(run.report?.fault_type)}</strong>{run.report?.fault_type&&<code>{run.report.fault_type}</code>}</div></div>
  {graded&&<div className="comparison-wrap"><table className="comparison-table" aria-label="模型诊断与标准答案对照"><thead><tr><th>评测指标</th><th>模型诊断</th><th>标准答案</th><th>结果</th></tr></thead><tbody><tr><th>故障组件定位</th><td><code>{run.report?.component??'未生成'}</code></td><td><code>{e?.reference?.component??'标准答案未提供'}</code></td><td><Match value={e?.component_accuracy}/></td></tr><tr><th>故障原因识别</th><td>{faultLabel(run.report?.fault_type)}<code>{run.report?.fault_type??'—'}</code></td><td>{e?.reference?faultLabel(e.reference.fault_type):'标准答案未提供'}<code>{e?.reference?.fault_type??'—'}</code></td><td><Match value={e?.fault_type_accuracy}/></td></tr></tbody></table><p className="scoring-rule">联合判定要求组件与原因同时精确匹配。单次案例显示匹配结果，不代表整个数据集的准确率。</p></div>}
  {process&&<div className="process-score" aria-label="过程评测"><div><span>诊断里程碑</span><b>{process.milestone_count-process.missing.length} / {process.milestone_count}</b></div><div><span>证据顺序覆盖</span><b>{Math.round(process.evidence_order_coverage_score*100)}%</b></div><div><span>诊断过程</span><b>{process.process_complete?'已覆盖全部里程碑':'仍有未覆盖项'}</b>{process.missing.length>0&&<small>未覆盖：{process.missing.join('、')}</small>}</div></div>}
  {graded&&!process&&<p className="evaluation-note">过程评测暂不可用（标注缺失或格式不兼容），上方最终答案评分正常。</p>}
  {!graded&&finished&&<p className="evaluation-note">{e?.status==='not_applicable'?'当前环境没有独立 Benchmark 标准答案，需人工核对；任务完成不代表诊断正确。':e?.status==='unavailable'?'评测暂不可用，请检查本地 Benchmark 配置后重新评测。':'尚未取得评分，已完成任务可进行本地评测。'}</p>}
  <div className="evaluation-footer"><span>{bench?'评分在诊断结束后执行，标准答案不进入 Agent 排查上下文。':'实际工具调用、证据和完整分析见下方。'}{e?.evaluated_at&&` 评测时间：${new Date(e.evaluated_at).toLocaleString('zh-CN')}`}</span>{bench&&finished&&<button className="evaluate-button" disabled={evaluating} onClick={onEvaluate}>{evaluating?'正在评测…':'重新评测（不调用模型）'}</button>}</div>
 </section>;
}
