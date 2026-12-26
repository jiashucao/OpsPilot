"""统一超时语义：None/0/none/off表示不设本地时限，正数表示秒。"""

import math
from typing import Annotated

from pydantic import BeforeValidator, Field


def optional_timeout(value):
    if value is None or isinstance(value, str) and value.strip().lower() in {"none", "off"}:
        return None
    if isinstance(value, bool):
        raise ValueError("超时必须为正数秒，或0/none表示不限时")  # noqa: TRY004 - Pydantic/argparse统一报配置错误
    try:
        number = float(value)
    except (ValueError, TypeError):
        raise ValueError("超时必须为正数秒，或0/none表示不限时") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError("超时必须为正数秒，或0/none表示不限时")
    return number or None


TimeoutSeconds = Annotated[
    Annotated[float, Field(gt=0, allow_inf_nan=False)] | None, BeforeValidator(optional_timeout)
]


def shorter_timeout(*values):
    finite = [value for value in values if value is not None]
    return min(finite) if finite else None
