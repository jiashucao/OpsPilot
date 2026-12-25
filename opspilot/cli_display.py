"""CLI展示：纯结果格式化与基于已保存事件的实时进度，不参与诊断决策。"""

import asyncio
import json
import os
import shutil
import time
import unicodedata
from typing import ClassVar

from opspilot.orchestration.experts import EXPERT_BY_ID


def _width(text):
    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in text)


def _wrap(text, width):
    lines, current, size = [], "", 0
    for char in text:
        cells = _width(char)
        if current and size + cells > width:
            lines.append(current)
            current, size = "", 0
        current += char
        size += cells
    return lines + ([current] if current else [])


def one_line(value, limit=240):
    text = " ".join("".join(char if char.isprintable() else " " for char in str(value)).split())
    return text if len(text) <= limit else text[:limit] + "…"


def run_summary(run):
    report, score, metrics = (
        run.get("report") or {},
        run.get("evaluation") or {},
        run.get("metrics") or {},
    )
    lines = [f"会话ID：{one_line(run['id'])}"]
    if report:
        fault = report.get("fault_type", "unknown")
        fault = "unknown（未查明）" if fault == "unknown" else one_line(fault)
        lines.append(f"诊断结论：{one_line(report.get('component', '未确定'))}；故障类型 {fault}")
        if report.get("summary"):
            lines.append(f"诊断说明：{one_line(report['summary'])}")
    else:
        lines.append("诊断结论：未形成报告")
    if run["status"] != "completed":
        lines.append(
            f"诊断状态：{one_line(run['status'])}（{one_line(run.get('error') or '未完成')}）"
        )
    if report.get("evidence_limits"):
        limits = report["evidence_limits"]
        lines.append(
            f"证据边界：保留 {len(limits)} 项限制/未决问题；{one_line(limits[0].get('reason') or '详见完整报告', 120)}"
        )
    if score.get("status") == "completed":

        def label(value):
            return "正确" if value == 1 else "错误" if value == 0 else "未评分"

        lines.append(
            "评分（规范化匹配）："
            + "；".join(
                f"{name}{label(score.get(key))}"
                for name, key in [
                    ("组件", "component_accuracy"),
                    ("类型", "fault_type_accuracy"),
                    ("联合", "joint_accuracy"),
                ]
            )
        )
        reference = score.get("reference") or {}
        if reference:
            lines.append(
                f"标准答案：{one_line(reference.get('component', '未知'))}；{one_line(reference.get('fault_type', '未知'))}"
            )
    elif score.get("status") == "not_applicable":
        lines.append("评分：未评分（无独立标准答案）")
    elif score.get("status") == "unavailable":
        lines.append(f"评分：不可用（{one_line(score.get('error') or '评分异常')}）")
    else:
        lines.append("评分：尚未评分")
    if score.get("persistence_status") == "failed":
        lines.append("评分保存：失败，诊断记录已保留")
    tokens = metrics.get("tokens")
    token_text = f"{tokens:,}" if isinstance(tokens, int) else "未知"
    if metrics.get("usage_complete") is False:
        token_text += "（仅已知部分）"
    elapsed = metrics.get("elapsed_seconds")
    duration = f"{elapsed:.2f}秒" if isinstance(elapsed, (int, float)) else "未知"
    lines.append(
        f"消耗：{duration} | 模型 {metrics.get('model_calls', '未知')} 次 | {token_text} Token"
        f" | 工具请求 {metrics.get('tool_calls', '未知')} 次"
        f"（诊断执行 {metrics.get('diagnostic_executed_calls', '未知')}，缓存 {metrics.get('diagnostic_cache_hits', '未知')}）"
        f" | Agent {metrics.get('agents_created', '未知')}，峰值并发 {metrics.get('peak_concurrency', '未知')}"
    )
    width = max(54, min(96, shutil.get_terminal_size((96, 24)).columns))
    sections = {"诊断结果": [], "评分": [], "资源消耗": [], "会话记录": [lines[0]]}
    for line in lines[1:]:
        if line.startswith(("评分", "标准答案")):
            sections["评分"].append(line)
        elif line.startswith("消耗："):
            parts = line.split(" | ")
            sections["资源消耗"].extend([" | ".join(parts[:3]), " | ".join(parts[3:])])
        else:
            sections["诊断结果"].append(line)
    display = []
    for title, items in sections.items():
        display.extend(["", f"── {title} " + "─" * max(0, width - _width(title) - 4)])
        for item in items:
            display.extend("  " + segment for segment in _wrap(item, width - 4))
    return "\n".join(display)


class CliProgress:
    """监听已落盘事件，只展示真实阶段；不用百分比猜测完成度。"""

    TOOL_LABELS: ClassVar[dict[str, str]] = {
        "query_metrics": "查询指标",
        "query_logs": "查询日志",
        "GetAlerts": "查询告警",
        "GetResources": "查询资源",
        "DescribeResource": "查看资源详情",
        "GetAppYAML": "核对配置",
        "GetErrorLogs": "读取错误日志",
        "GetRecentLogs": "读取近期日志",
        "GetServiceDependencies": "核对调用链",
        "CheckServiceConnectivity": "检查连通性",
        "GetClusterConfiguration": "核查集群",
        "CheckNodeServiceStatus": "检查节点服务",
        "ListCodeFiles": "定位源码文件",
        "GetSourceCode": "读取源码",
    }

    def __init__(self, stream, *, clock=time.perf_counter):
        self.stream, self.clock = stream, clock
        self.started = self.last_write = clock()
        self.phase = "准备"
        self.runs, self.requests = {}, {}
        self.color = (
            bool(getattr(stream, "isatty", lambda: False)()) and "NO_COLOR" not in os.environ
        )

    def _style(self, text, code):
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def _line(self, stage, text, *, marker="›", force=True):
        now = self.clock()
        if not force and stage == self.phase and now - self.last_write < 8:
            return
        self.phase, self.last_write = stage, now
        elapsed = int(now - self.started)
        prefix = f"  {elapsed // 60:02d}:{elapsed % 60:02d}  {marker} {stage}  "
        width = max(54, min(100, shutil.get_terminal_size((100, 24)).columns))
        segments = _wrap(one_line(text, 100), max(20, width - _width(prefix)))
        for index, segment in enumerate(segments):
            lead = self._style(prefix, "36") if index == 0 else " " * _width(prefix)
            print(lead + segment, file=self.stream, flush=True)

    def start(self, args, sid):
        real = args.real or args.case_id != "mock" or bool(args.mcp_url)
        mode = {
            "feedback": "动态调度 + 自反馈",
            "dynamic": "动态调度",
            "fixed": "静态专家对照",
            "single": "单 Agent",
        }[args.mode]
        print(self._style("\n╭─ OpsPilot · 故障诊断 " + "─" * 36, "1;36"), file=self.stream)
        print(f"│ 案例  {one_line(args.case_id)}", file=self.stream)
        print(f"│ 模式  {mode} · {'真实模型' if real else 'Mock 合成演示'}", file=self.stream)
        print(f"│ 会话  {sid}", file=self.stream)
        print("╰" + "─" * 58, file=self.stream, flush=True)
        self._line("准备", "正在初始化模型、环境和本次记录")

    def tick(self):
        if self.clock() - self.last_write < 20:
            return
        active = [info["label"] for info in self.runs.values() if not info.get("ended")]
        detail = "、".join(dict.fromkeys(active)) if active else "等待当前阶段返回"
        self._line(self.phase, f"仍在进行：{detail}", marker="·")

    async def heartbeat(self):
        while True:
            await asyncio.sleep(20)
            self.tick()

    def interrupted(self):
        self._line("已中断", "已保存的诊断记录可按会话ID查看", marker="!")

    @staticmethod
    def _expert(expert_id, fallback):
        expert = EXPERT_BY_ID.get(expert_id)
        return expert.name if expert else one_line(fallback, 40)

    def on_event(self, event):
        kind, data = event.kind, event.data
        key = (event.run_id, event.step, data.get("call_id"))
        if kind == "baseline_episode_started":
            self._line(
                "准备", f"模型配置：{data.get('model', '未知')}；正在加载诊断工具", force=False
            )
        elif kind == "run_started":
            spec = data.get("agent_spec", {})
            if event.agent_name == "master":
                self._line("Master规划", "分析故障描述，选择调查方向与专家")
            else:
                label = self._expert(
                    spec.get("expert_id"),
                    "诊断 Agent" if event.agent_name == "single" else event.agent_name,
                )
                self.runs[event.run_id] = {
                    "label": label,
                    "tools": 0,
                    "cache": 0,
                    "last_tool": None,
                }
                stage = (
                    "报告汇总"
                    if event.agent_name == "single"
                    and any(r.get("ended") for r in self.runs.values())
                    else "专家取证"
                )
                self._line(
                    stage,
                    f"{label} · {one_line(data.get('task', {}).get('description', '开始调查'), 70)}",
                )
        elif kind == "llm_requested" and event.agent_name == "master":
            names = set(data.get("supplied_tool_names", data.get("available_tools", [])))
            if "submit_feedback" in names and names <= {"submit_feedback", "read_observation"}:
                self._line("自反馈", "对比假设与实际观测，复核调查缺口", force=False)
            elif names == {"finish_diagnosis"}:
                self._line("生成报告", "汇总证据、故障归属与未决问题", force=False)
            elif names and names <= {
                "spawn_agent",
                "assign_task",
                "close_feedback",
                "inspect_diagnostic_tools",
            }:
                self._line(
                    "补查规划", "根据反馈选择补查专家，或明确保留无法验证的缺口", force=False
                )
            else:
                self._line("Master规划", "复核当前证据并决定下一步", force=False)
        elif kind == "tool_requested":
            try:
                arguments = json.loads(data.get("arguments", "{}"))
                arguments = arguments if isinstance(arguments, dict) else {}
            except (TypeError, ValueError):
                arguments = {}
            self.requests[key] = (data["name"], arguments)
            if event.agent_name == "master":
                if data["name"] == "wait_agents":
                    self._line("收集回执", "等待已派发专家完成本轮调查", force=False)
                elif data["name"] == "read_observation":
                    self._line("证据复核", "定向读取已采集观测，检查关键字段", force=False)
                elif data["name"] == "finish_diagnosis":
                    self._line("生成报告", "正在校验并提交最终诊断报告", force=False)
            elif event.run_id in self.runs:
                info = self.runs[event.run_id]
                info["tools"] += 1
                if info["last_tool"] is None or self.clock() - info["last_tool"] >= 8:
                    info["last_tool"] = self.clock()
                    name = data["name"].removeprefix("mcp_")
                    self._line(
                        "取证进度",
                        f"{info['label']} · 工具请求 {info['tools']} 次 · {self.TOOL_LABELS.get(name, one_line(name, 35))}",
                        marker="·",
                    )
        elif kind == "tool_finished":
            name, arguments = self.requests.pop(key, (data.get("name"), {}))
            result = data.get("result", {})
            if event.agent_name == "master":
                if name == "submit_feedback" and result.get("ok"):
                    status = result.get("data", {}).get("status")
                    label = {
                        "SUPPORTED": "观测支持当前假设",
                        "CONTRADICTED": "观测反驳当前假设",
                        "INCONCLUSIVE": "证据仍不足",
                        "EXECUTION_FAILED": "执行受阻",
                    }.get(status, "已记录复核")
                    self._line(
                        "自反馈", f"{one_line(arguments.get('agent_id', '专家'), 35)} · {label}"
                    )
                elif name in {"spawn_agent", "assign_task"} and not result.get("ok"):
                    self._line(
                        "调度调整",
                        f"请求未通过准入：{one_line(result.get('error', '未知'))}",
                        marker="!",
                    )
            elif event.run_id in self.runs:
                self.runs[event.run_id]["cache"] += int(bool(result.get("cache", {}).get("hit")))
        elif kind == "receipt_validation_failed" and event.run_id in self.runs:
            info = self.runs[event.run_id]
            if not info.get("repair_shown"):
                info["repair_shown"] = True
                self._line("回执整理", f"{info['label']} · 正在修正回执格式")
        elif kind == "llm_failed":
            self._line(
                "请求异常",
                f"模型请求未完成：{one_line(data.get('error_category', '未知'))}",
                marker="!",
            )
        elif kind == "run_finished" and event.run_id in self.runs:
            info = self.runs[event.run_id]
            info["ended"] = True
            ok = data.get("state") == "completed"
            self._line(
                "专家回执",
                f"{info['label']} · {'回执已返回，待核对' if ok else '任务未完成'} · 工具请求 {info['tools']} 次，缓存命中 {info['cache']} 次",
                marker="✓" if ok else "!",
            )
        elif kind == "baseline_episode_finished":
            complete = data.get("status") == "completed"
            self._line(
                "诊断结束",
                "报告已生成，准备本地评分"
                if complete
                else f"本次未形成完整报告：{one_line(data.get('termination_reason', '未知'))}",
                marker="✓" if complete else "!",
            )
        elif kind == "evidence_request_dispatched":
            request = data["evidence_request"]
            label = self._expert(request["expert_id"], request["expert_id"])
            self._line("证据补查", f"{label} · {one_line(request['missing_evidence'], 70)}")
        elif kind == "evaluation_started":
            self._line(
                "本地评分",
                "读取独立标准答案并比较诊断结果"
                if data.get("reference_available")
                else "无独立标准答案，记录未评分状态",
            )
        elif kind == "evaluation_finished":
            saved = data.get("persistence_status") == "saved"
            status = {
                "completed": "评分完成",
                "not_applicable": "无参考答案，未评分",
                "unavailable": "评分不可用",
            }.get(data.get("status"), one_line(data.get("status")))
            self._line(
                "评分结束",
                f"{status} · {'已保存到数据库' if saved else '评分保存失败，诊断记录保留'}",
                marker="✓" if saved else "!",
            )
