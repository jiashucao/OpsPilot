from scripts.expanded_feedback_check import analyze, signflip_p


def test_exact_signflip_and_incomplete_batch_cannot_pass():
    assert signflip_p([-1] * 6) == 1 / 64
    assert signflip_p([0] * 6) == 1
    assert not analyze([], 12)["accepted"]


def test_failed_reports_cannot_earn_resource_acceptance():
    rows = []
    for case in range(6):
        for mode in ["dynamic", "feedback"]:
            rows.append(
                {
                    "case_id": str(case),
                    "mode": mode,
                    "status": "failed" if mode == "feedback" else "completed",
                    "final_score": {"joint": 0},
                    "metrics": {"tokens": 1 if mode == "feedback" else 100, "usage_complete": True},
                }
            )
    result = analyze(rows, 6)
    assert result["token_one_sided_p"] < 0.025
    assert not result["resource_pass"] and not result["accepted"]
