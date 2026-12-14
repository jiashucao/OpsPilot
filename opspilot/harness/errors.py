"""用于事件记录的脱敏错误类别；不返回异常正文、请求、响应或凭据。"""

from openai import APIConnectionError, APIStatusError, APITimeoutError


def model_error_details(error):
    if isinstance(error, (APITimeoutError, TimeoutError)):
        return {"error_category": "timeout"}
    if isinstance(error, APIStatusError):
        return {"error_category": "provider_http_error", "http_status": error.status_code}
    if isinstance(error, APIConnectionError):
        return {"error_category": "connection_error"}
    if isinstance(error, ValueError):
        return {"error_category": "invalid_response_or_request"}
    return {"error_category": "unexpected_error"}
