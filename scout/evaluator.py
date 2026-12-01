import re
from datetime import datetime, timezone
from dateutil.parser import isoparse


def norm(s):
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def keyword_in_text(kw, text):
    k = norm(kw)
    if not k:
        return False
    if k.endswith("-"):
        pattern = rf"(?<![a-z0-9_]){re.escape(k)}"
    else:
        pattern = rf"(?<![a-z0-9_]){re.escape(k)}(?![a-z0-9_])"
    return re.search(pattern, text) is not None


def is_bot_comment(comment):
    user = comment.get("user") or {}
    login = (user.get("login") or "").lower()
    return user.get("type") == "Bot" or login.endswith("[bot]") or login == "llvmbot"


def extract_issue_type(issue):
    raw_type = issue.get("type")
    if isinstance(raw_type, dict):
        return (raw_type.get("name") or "").strip()
    if isinstance(raw_type, str):
        return raw_type.strip()
    return ""


def extract_snippet(body, max_len=140):
    if not body:
        return ""
    cleaned = re.sub(r"```.*?```", " ", body, flags=re.DOTALL)
    lines = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip().lstrip("#>-* ").strip()
        if line and not line.startswith("http"):
            lines.append(line)
        if sum(len(x) for x in lines) >= max_len:
            break
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def evaluate(bundle, cfg):
    issue = bundle["issue"]
    title = issue.get("title", "")
    body = issue.get("body") or ""
    labels = [x.get("name", "") for x in issue.get("labels", [])]
    label_text = [norm(x) for x in labels]

    issue_type = extract_issue_type(issue)
    is_task = norm(issue_type) == "task" or "type:task" in label_text

    comments = bundle.get("comments", [])
    human_comments = [c for c in comments if not is_bot_comment(c)]
    comment_text = " ".join(norm(c.get("body", "")) for c in human_comments)
    all_text = norm(title + " " + body + " " + comment_text)

    categories = []
    priority = 0.0
    for key, category in cfg["categories"].items():
        label_hit = any(norm(x) in label_text for x in category.get("labels", []))
        keyword_hits = [kw for kw in category.get("keywords", []) if keyword_in_text(kw, all_text)]
        if label_hit or keyword_hits:
            categories.append({
                "key": key,
                "name": category["display"],
                "emoji": category.get("emoji", "📦"),
                "priority": category.get("priority", 1.0),
                "matched_labels": [x for x in category.get("labels", []) if norm(x) in label_text],
                "matched_keywords": keyword_hits[:6],
            })
            priority = max(priority, category.get("priority", 1.0))

    score = 0
    reasons = []

    def add(points, reason):
        nonlocal score
        score += points
        if points:
            reasons.append(f"+{points}: {reason}")

    is_gfi = any(x in label_text for x in map(norm, cfg.get("good_first_issue_labels", [])))

    if categories:
        add(round(20 * priority), "matches an area of interest")
    if is_gfi:
        add(22, "Good First Issue label")
    if is_task:
        add(8, "Task issue type")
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
    if human_comments:
        add(3, "discussion exists")

    assignees = issue.get("assignees") or []
    prs = bundle.get("prs") or []
    active_or_merged_prs = [
        p for p in prs
        if p.get("state") == "open" or (p.get("pull_request") or {}).get("merged_at")
    ]
    closed_unmerged_prs = [p for p in prs if p not in active_or_merged_prs]

    state_reason = norm(issue.get("state_reason", ""))
    if state_reason == "duplicate" or "duplicate" in label_text:
        return {
            "reject": True,
            "score": 0,
            "reasons": ["marked duplicate"],
            "availability": "uncertain",
            "categories": categories,
            "is_good_first_issue": is_gfi,
            "is_task_type": is_task,
            "issue_type": issue_type or "Unset",
        }

    if active_or_merged_prs:
        score -= 35
        reasons.append("-35: open or merged PR reference found; verify whether it resolves the issue")
    elif closed_unmerged_prs:
        score -= 5
        reasons.append("-5: closed unmerged PR reference found")

    if assignees:
        score -= 25
        reasons.append("-25: issue has assignee(s)")

    has_claim_signal = any(phrase in comment_text for phrase in cfg.get("claim_phrases", []))
    if has_claim_signal:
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
        availability_reason = f"assigned to {', '.join(a.get('login', '?') for a in assignees)}"
    elif active_or_merged_prs:
        pr_refs = ", ".join(f"#{p.get('number')}" for p in active_or_merged_prs[:3])
        availability = "uncertain"
        confidence = "medium"
        availability_reason = f"linked PR {pr_refs}"
    elif has_claim_signal:
        availability = "uncertain"
        confidence = "medium"
        availability_reason = "claim/duplicate phrase in comments"
    else:
        availability = "likely available"
        confidence = "low"
        availability_reason = "no assignees or open PRs"

    difficulty = estimate_difficulty(all_text)
    return {
        "reject": False,
        "score": score,
        "reasons": reasons,
        "availability": availability,
        "availability_confidence": confidence,
        "availability_reason": availability_reason,
        "categories": categories,
        "is_good_first_issue": is_gfi,
        "is_task_type": is_task,
        "issue_type": issue_type or "Unset",
        "difficulty": difficulty,
        "snippet": extract_snippet(body),
        "assignees": [a.get("login") for a in assignees],
        "linked_pr_count": len(prs),
        "label_names": labels,
    }


def estimate_difficulty(text):
    t = norm(text)
    if any(x in t for x in ["good first issue", "documentation", "typo", "add test", "missing test"]):
        return "Easy–Medium (heuristic)"
    if any(x in t for x in ["crash", "assertion", "wrong code", "miscompile", "race", "memory corruption"]):
        return "Medium–Hard (heuristic)"
    if any(x in t for x in ["register allocator", "isel", "instruction selection", "globalisel", "legalizer", "loop vectorizer"]):
        return "Hard (heuristic)"
    return "Unknown — inspect code and discussion"
