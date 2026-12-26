"""恢复提供方漏放到content的顶层DSML调用；不执行工具、不解释观测正文。"""

import json
import re

from openai.types.chat import ChatCompletionMessage

TOKEN = "｜｜DSML｜｜"
ROOT = f"<{TOKEN} calls>"
CLOSE = f"</{TOKEN} calls>"
INVOKE = re.compile(
    r'<｜｜DSML｜｜ invoke name="([A-Za-z_][\w.-]*)">(.*?)</｜｜DSML｜｜ invoke>', re.DOTALL
)
PARAM = re.compile(
    r'<｜｜DSML｜｜ parameter name="([A-Za-z_][\w.-]*)" string="(true|false)">(.*?)</｜｜DSML｜｜ parameter>',
    re.DOTALL,
)


class TextCallError(ValueError):
    pass


def _parts(pattern, text):
    cursor = 0
    for match in pattern.finditer(text):
        if text[cursor : match.start()].strip():
            raise TextCallError("malformed_text_tool_call")
        yield match.groups()
        cursor = match.end()
    if text[cursor:].strip():
        raise TextCallError("malformed_text_tool_call")


def recover_text_calls(message, prefix):
    """只有顶层调用包可恢复。JSON回执、代码围栏和已存在的原生调用保持原样。"""
    text = message.content or ""
    stripped = text.lstrip()
    if message.tool_calls or stripped.startswith(("{", "[", '"', "```")):
        return None
    position = text.find(ROOT)
    if position < 0:
        # 截断的调用包也必须进入调用协议处理，不送回执修复。
        if stripped.startswith(f"<{TOKEN}"):
            raise TextCallError("malformed_text_tool_call")
        return None
    preamble = text[:position].strip()
    if any(marker in preamble for marker in ("<", "```", ROOT)):
        return None
    if not text.rstrip().endswith(CLOSE):
        raise TextCallError("malformed_text_tool_call")
    body = text[position + len(ROOT) : text.rfind(CLOSE)]
    calls = []
    for name, parameters in _parts(INVOKE, body):
        arguments = {}
        for key, string, value in _parts(PARAM, parameters):
            if key in arguments:
                raise TextCallError("duplicate_text_tool_parameter")
            try:
                arguments[key] = value if string == "true" else json.loads(value)
                json.dumps(arguments[key], allow_nan=False)
            except ValueError:
                raise TextCallError("invalid_text_tool_parameter") from None
        calls.append(
            {
                "id": f"{prefix}_{len(calls)}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            }
        )
    if not calls:
        raise TextCallError("empty_text_tool_calls")
    return ChatCompletionMessage.model_validate(
        {
            **message.model_dump(exclude_none=True),
            "content": preamble or None,
            "tool_calls": calls,
        }
    )
