import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opspilot.api.app import create_app


def test_case_catalog_filter_pagination_and_no_answer_leak(tmp_path):
    for system, category, index in [
        ("boutique", "runtime", "1"),
        ("boutique", "startup", "2"),
        ("trainticket", "runtime", "3"),
    ]:
        case = tmp_path / "dataset" / "benchmark" / system / category / index
        case.mkdir(parents=True)
        (case / "metadata.json").write_text(
            json.dumps(
                {
                    "query": "Service unreachable",
                    "namespace": system,
                    "difficulty": "easy",
                    "result": {
                        "root_cause": "SECRET_GOLDEN_LABEL",
                        "fault_object": "SECRET_TARGET",
                    },
                }
            )
        )
    with TestClient(
        create_app(tmp_path / "db.sqlite3", benchmark_root=tmp_path / "dataset")
    ) as client:
        response = client.get("/api/cases?limit=2").json()
        assert response["total"] == response["dataset_total"] == 3 and len(response["items"]) == 2
        assert "SECRET" not in json.dumps(response)
        assert all(
            set(row) == {"case_id", "system", "category", "query", "namespace", "difficulty"}
            for row in response["items"]
        )
        assert client.get("/api/cases?system=boutique").json()["total"] == 2
        assert client.get("/api/cases?category=startup").json()["total"] == 1
        assert client.get("/api/cases?q=trainticket").json()["total"] == 1
        assert len(client.get("/api/cases?offset=2&limit=2").json()["items"]) == 1
        assert client.get("/api/cases?limit=101").status_code == 422
        assert client.get("/api/environment?kind=cloudops&case_id=../../secret").status_code == 404
        mock = client.get("/api/environment").json()
        assert set(mock["tools"]) == {"query_metrics", "query_logs"}


@pytest.mark.skipif(
    not Path("/Users/jiashucao/code/Cloud-OpsBench").is_dir(), reason="Local dataset absent"
)
def test_actual_case_environment_exposes_tools_and_files_only(tmp_path):
    with TestClient(
        create_app(tmp_path / "db.sqlite3", benchmark_root="/Users/jiashucao/code/Cloud-OpsBench")
    ) as client:
        rows = client.get("/api/cases?system=trainticket").json()
        assert rows["total"] > 0
        info = client.get("/api/environment?kind=cloudops&case_id=boutique/admission/1").json()
        assert len(info["tools"]) == 12 and "tool_cache.json" in info["files"]
        assert "root_cause" not in json.dumps(info) and "missing_service_account" not in json.dumps(
            info
        )
