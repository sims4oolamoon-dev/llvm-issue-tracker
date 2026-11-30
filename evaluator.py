import re
from datetime import datetime, timezone
from dateutil.parser import isoparse

def norm(s):
    return re.sub(r"\s+", " ", (s or "").lower()).strip()

def evaluate(bundle, cfg):
    issue = bundle["issue"]
    title = issue.get("title", "")
    body = issue.get("body") or ""
    labels = [x.get("name", "") for x in issue.get("labels", [])]
    label_text = [norm(x) for x in labels]
    comments = bundle.get("comments", [])
    comment_text = " ".join(norm(c.get("body", "")) for c in comments)
    all_text = norm(title + " " + body + " " + comment_text)

    categories = []
    priority = 0.0
    for key, category in cfg["categories"].items():
        label_hit = any(norm(x) in label_text for x in category.get("labels", []))
        keyword_hits = [kw for kw in category.get("keywords", []) if norm(kw) in all_text]
        if label_hit or keyword_hits:
            categories.append({
                "key": key,
                "name": category["display"],
                "priority": category.get("priority", 1.0),
                "matched_labels": [x for x in category.get("labels", []) if norm(x) in label_text],
                "matched_keywords": keyword_hits[:6]
            })
            priority = max(priority, category.get("priority", 1.0))

    score = 0
    reasons = []
    def add(points, reason):
        nonlocal score
        score += points
        if points:
            reasons.append(f"+{points}: {reason}")

    if categories:
        add(round(20 * priority), "matches an area of interest")
    if any(x in label_text for x in map(norm, cfg.get("good_first_issue_labels", []))):
        add(22, "Good First Issue label")
    if any(x in label_text for x in map(norm, cfg.get("medium_labels", []))):
        add(15, "Medium difficulty label")

    if re.search(r"\b(reproduc|steps to reproduce|test case|reduced test|godbolt)\b", all_text):
        add(10, "reproduction or test-case information")
    if re.search(r"\b(expected|should|instead|incorrectly|wrong|crash|assertion|regression)\b", all_text):
        add(8, "describes observable incorrect behavior")
    if re.search(r"\b(test|lit|filecheck|regression test|unit test)\b", all_text):
        add(7, "testing clues present")
    if len(body.strip()) >= 250:
        add(5, "issue description has useful detail")
    if comments:
        add(3, "discussion exists")

    assignees = issue.get("assignees") or []
    prs = bundle.get("prs") or []
    state_reason = norm(issue.get("state_reason", ""))
    if state_reason == "duplicate" or "duplicate" in label_text:
        return {"reject": True, "score": 0, "reasons": ["marked duplicate"],
                "availability": "uncertain", "categories": categories}
    if prs:
        score -= 35
        reasons.append("-35: associated PR reference found; inspect whether it fixes the issue")
    if assignees:
        score -= 25
        reasons.append("-25: issue has assignee(s)")
    if any(phrase in comment_text for phrase in cfg.get("claim_phrases", [])):
        score -= 20
        reasons.append("-20: discussion contains a possible claim/work signal")

    updated = issue.get("updated_at")
    if updated:
        age_days = (datetime.now(timezone.utc) - isoparse(updated)).days
        if age_days > 730:
            score -= 10
            reasons.append("-10: no recent update for more than two years")

    score = max(0, min(100, score))
    if assignees:
        availability = "claimed"
        confidence = "high"
    elif prs or any(p in comment_text for p in cfg.get("claim_phrases", [])):
        availability = "uncertain"
        confidence = "medium"
    else:
        availability = "likely available"
        confidence = "low"

    difficulty = estimate_difficulty(all_text, labels, categories)
    return {
        "reject": False, "score": score, "reasons": reasons,
        "availability": availability, "availability_confidence": confidence,
        "categories": categories, "difficulty": difficulty,
        "assignees": [a.get("login") for a in assignees],
        "linked_pr_count": len(prs),
        "label_names": labels,
    }

def estimate_difficulty(text, labels, categories):
    t = norm(text)
    if any(x in t for x in ["good first issue", "documentation", "typo", "add test", "missing test"]):
        return "Easy–Medium (heuristic)"
    if any(x in t for x in ["crash", "assertion", "wrong code", "miscompile", "race", "memory corruption"]):
        return "Medium–Hard (heuristic)"
    if any(x in t for x in ["register allocator", "isel", "instruction selection", "globalisel", "legalizer", "loop vectorizer"]):
        return "Hard (heuristic)"
    return "Unknown — inspect code and discussion"
