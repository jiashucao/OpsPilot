"""只恢复JSON传输包装，不推断、补造或截断任何诊断字段。"""

import json
import re


def _layout(text):
    # 只还原JSON字符串之外的转义空白；引文中的反斜杠保持原样。
    result, quoted, escaped, index = [], False, False, 0
    while index < len(text):
        char = text[index]
        if not quoted and char == "\\" and index + 1 < len(text) and text[index + 1] in "nrt":
            result.append({"n": "\n", "r": "\r", "t": "\t"}[text[index + 1]])
            index += 2
            continue
        result.append(char)
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        index += 1
    return "".join(result)


def decode_receipt(text):
    """允许单个对象/JSON字符串包装/代码围栏；多个对象时拒绝猜选。"""
    text = text.strip()
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, dict):
        return value
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if len(fenced) > 1:
        raise ValueError("ambiguous_json_objects")
    body = _layout(fenced[0] if fenced else text)
    decoder = json.JSONDecoder()
    objects, offset = [], 0
    while offset < len(body):
        start = body.find("{", offset)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(body, start)
        except ValueError:
            # 不尝试从损坏的顶层对象里抽出一个嵌套子对象。
            raise ValueError("invalid_receipt_json") from None
        objects.append(value)
        offset = end
    if len(objects) != 1 or not isinstance(objects[0], dict):
        raise ValueError("expected_one_json_object")
    return objects[0]
