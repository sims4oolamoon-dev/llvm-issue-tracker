from scout.evaluator import evaluate

CFG = {
    "categories": {
        "backend_tools": {
            "display": "Target Modeling & Tools", "priority": 1.25,
            "labels": ["llvm-mca", "tablegen"],
            "keywords": ["llvm-mca", "scheduling model", "tablegen"]
        }
    },
    "good_first_issue_labels": ["good first issue"],
    "medium_labels": ["medium"],
    "claim_phrases": ["working on this"]
}

def test_relevant_unassigned_issue():
    bundle = {
        "issue": {
            "number": 123, "title": "Missing scheduling model test for llvm-mca",
            "body": "Expected throughput differs. Steps to reproduce are included. Please add a test.",
            "labels": [{"name": "llvm-mca"}, {"name": "good first issue"}],
            "assignees": [], "updated_at": "2026-11-20T00:00:00Z"
        },
        "comments": [], "events": [], "prs": []
    }
    result = evaluate(bundle, CFG)
    assert result["score"] >= 45
    assert result["availability"] == "likely available"

def test_assigned_issue_is_claimed():
    bundle = {
        "issue": {
            "number": 124, "title": "TableGen issue",
            "body": "Wrong scheduling model", "labels": [],
            "assignees": [{"login": "contributor"}],
            "updated_at": "2026-11-20T00:00:00Z"
        },
        "comments": [], "events": [], "prs": []
    }
    result = evaluate(bundle, CFG)
    assert result["availability"] == "claimed"
