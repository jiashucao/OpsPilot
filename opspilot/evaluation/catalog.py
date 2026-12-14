"""案例浏览只投影允许展示的元数据，绝不返回 result/根因/过程标注。"""

import json
from pathlib import Path


def case_catalog(root):
    root = Path(root).resolve()
    benchmark = root / "benchmark"
    cases = []
    for path in benchmark.glob("*/*/*/metadata.json"):
        if not path.resolve().is_relative_to(benchmark):
            continue
        relative = path.parent.relative_to(benchmark)
        if relative.parts[0] not in {"boutique", "trainticket"}:
            continue
        meta = json.loads(path.read_text())
        cases.append(
            {
                "case_id": relative.as_posix(),
                "system": relative.parts[0],
                "category": relative.parts[1],
                "namespace": str(meta.get("namespace", "")),
                "query": str(meta["query"]),
                "difficulty": str(meta.get("difficulty", "unknown")),
            }
        )
    return sorted(
        cases,
        key=lambda c: (
            c["system"],
            c["category"],
            int(c["case_id"].split("/")[-1]) if c["case_id"].split("/")[-1].isdigit() else 0,
        ),
    )
