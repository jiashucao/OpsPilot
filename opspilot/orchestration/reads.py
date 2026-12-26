"""只读观测的增量交付；分页长度变化不产生新证据。"""

from copy import deepcopy


def incremental_read(result, key, previous):
    """previous保存完整原文；模型只收到未交付区间，原日志不被改写。"""
    delivered = deepcopy(result)
    start = result["offset"]
    end = start + len(result["excerpt"])
    cursor = start
    same_query = [v for k, v in previous.items() if k[:3] == key[:3]]
    for item in sorted(same_query, key=lambda v: v["offset"]):
        old_end = item["offset"] + len(item["excerpt"])
        if item["offset"] <= cursor <= old_end:
            cursor = max(cursor, old_end)
    exact_content_seen = bool(result["excerpt"]) and any(
        k[0] == key[0] and result["excerpt"] in item["excerpt"] for k, item in previous.items()
    )
    empty_seen = not result["excerpt"] and bool(same_query)
    duplicate = cursor >= end and cursor > start or exact_content_seen or empty_seen
    if duplicate:
        delivered.update(
            excerpt="",
            already_delivered=True,
            read_cache_hit=True,
            new_content=False,
            next_offset=max(cursor, end) if max(cursor, end) < result["total_chars"] else None,
            next_action="使用已有证据引用submit_feedback；确需新内容时读取next_offset。无判别能力则保留缺口，不重复读同一页。",
        )
    elif cursor > start:
        delivered.update(
            offset=cursor,
            excerpt=result["excerpt"][cursor - start :],
            omitted_prefix_chars=cursor - start,
            new_content=True,
        )
    else:
        delivered["new_content"] = bool(result["excerpt"])
    return delivered


def read_projection(raw, key, previous, evidence_refs):
    """同一读取已交付时直接前进到未读页；分页只作用于已有观测，不查询环境。"""
    requested = key[3]
    offset, limit = key[3:]
    advanced = False
    while True:
        end = min(offset + limit, len(raw))
        result = {
            "run_id": key[0],
            "offset": offset,
            "excerpt": raw[offset:end],
            "next_offset": end if end < len(raw) else None,
            "total_chars": len(raw),
            "evidence_refs": evidence_refs,
        }
        actual_key = (*key[:3], offset, limit)
        delivered = incremental_read(result, actual_key, previous)
        previous[actual_key] = deepcopy(result)
        cursor = delivered.get("next_offset")
        if not delivered.get("already_delivered") or cursor is None or cursor <= offset:
            if advanced:
                delivered.update(requested_offset=requested, advanced_over_delivered=True)
            return delivered
        offset = cursor
        advanced = True
