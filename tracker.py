import html
import json
import os
import re
import time
from datetime import datetime, timezone
import requests

GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"])

STATE_FILE = "state.json"
CONFIG_FILE = "config.json"
STALE_DAYS = 7
MIN_CREATED_AT = "2026-01-01T00:00:00Z"
MAX_PAGES_PER_LABEL = 5  # Up to 100 issues per label (2026+)

CLAIM_RE = re.compile(
    r"\b(can i work on|i('d| would) like to work|work(ing)? on this|assign( me)?|"
    r"i('ll| will) take|claim(ing)? this|sure,? go ahead|all yours)\b",
    re.IGNORECASE,
)

DROP_RE = re.compile(
    r"\b(can'?t work on|unable to work|no longer working|dropping this|"
    r"unassign me|feel free to take|someone else can take)\b",
    re.IGNORECASE,
)

UNCHECKED_BOX_RE = re.compile(r"^\s*[-*]\s+\[\s\]", re.MULTILINE)

GRAPHQL_QUERY = """
query($label: String!, $cursor: String) {
  repository(owner: "llvm", name: "llvm-project") {
    issues(
      first: 20
      after: $cursor
      states: OPEN
      labels: [$label]
      orderBy: { field: CREATED_AT, direction: DESC }
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        url
        body
        createdAt
        updatedAt
        subIssuesSummary {
          total
          completed
        }
        labels(first: 10) {
          nodes { name }
        }
        assignees(first: 5) {
          nodes { login }
        }
        comments(last: 10) {
          nodes {
            author { login }
            createdAt
            bodyText
          }
        }
        timelineItems(last: 10, itemTypes: [CROSS_REFERENCED_EVENT]) {
          nodes {
            ... on CrossReferencedEvent {
              source {
                ... on PullRequest {
                  number
                  state
                  url
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()


def type_icon(info: dict) -> str:
    if info["is_meta"]:
        return "🗂️"
    if info["is_gfi"]:
        return "🌱"
    return "🔧"


def format_issue(event_prefix: str, info: dict, extra_note: str = "") -> str:
    icon = type_icon(info)
    kind = "Meta-Issue" if info["is_meta"] else ("Good First Issue" if info["is_gfi"] else "Medium-Easy")
    title = html.escape(info["title"])
    tags_str = ", ".join(f"<code>{html.escape(l)}</code>" for l in info["labels"]) or "None"

    lines = [
        f"<b>{event_prefix} {icon} {kind}</b>",
        f"<b>#{info['number']}:</b> {title}",
        f"<b>Opened:</b> {info['created_at'][:10]}",
        f"<b>Tags:</b> {tags_str}",
    ]
    if info["is_meta"]:
        lines.append(f"<b>Open sub-tasks:</b> {info['open_sub_issues']}")
    if extra_note:
        lines.append(f"<b>Note:</b> {html.escape(extra_note)}")
    lines.append(f"<a href=\"{info['url']}\">Open on GitHub</a>")
    return "\n".join(lines)


def load_config() -> dict:
    default = {
        "labels": ["good first issue", "llvm:instcombine", "missed-optimization", "clang-tidy"],
        "min_sub_issues": 3,
    }
    if not os.path.exists(CONFIG_FILE):
        return default
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        default.update(json.load(f))
    return default


def fetch_issues_for_label(label: str) -> list[dict]:
    results = []
    cursor = None
    for page in range(MAX_PAGES_PER_LABEL):
        data = None
        for attempt in range(3):
            resp = requests.post(
                "https://api.github.com/graphql",
                json={"query": GRAPHQL_QUERY, "variables": {"label": label, "cursor": cursor}},
                headers={"Authorization": f"Bearer {GITHUB_TOKEN}"},
                timeout=30,
            )
            if resp.status_code in (502, 503, 504):
                time.sleep(3 * (attempt + 1))
                continue
            resp.raise_for_status()
            data = resp.json()
            break

        if data is None or "errors" in data:
            print(f"Skipping page {page + 1} for label '{label}': {data}")
            break

        issues_block = data["data"]["repository"]["issues"]
        reached_cutoff = False
        for issue in issues_block["nodes"]:
            if issue["createdAt"] < MIN_CREATED_AT:
                reached_cutoff = True
                break
            results.append(issue)

        if reached_cutoff or not issues_block["pageInfo"]["hasNextPage"]:
            break
        cursor = issues_block["pageInfo"]["endCursor"]
        time.sleep(0.5)
    return results


def analyze_issue(issue: dict, now: datetime, min_sub_issues: int) -> dict:
    assignees = sorted(a["login"] for a in issue["assignees"]["nodes"])
    all_labels = [lbl["name"] for lbl in issue["labels"]["nodes"]]
    is_gfi = any(l.lower() == "good first issue" for l in all_labels)
    display_labels = [l for l in all_labels if l.lower() != "good first issue"]

    # Detect meta-issues via GitHub native sub-issues OR Markdown checklists
    sub_summary = issue.get("subIssuesSummary") or {}
    native_open = max(0, (sub_summary.get("total") or 0) - (sub_summary.get("completed") or 0))
    checkbox_open = len(UNCHECKED_BOX_RE.findall(issue.get("body") or ""))
    open_sub_issues = max(native_open, checkbox_open)
    is_meta = open_sub_issues >= min_sub_issues

    linked_prs = {}
    for item in issue["timelineItems"]["nodes"]:
        src = item.get("source")
        if src and "number" in src:
            linked_prs[str(src["number"])] = src["state"]

    has_open_pr = any(st == "OPEN" for st in linked_prs.values())

    comment_claimed_by = None
    last_comment_at = None
    for c in issue["comments"]["nodes"]:
        body = c["bodyText"] or ""
        author = (c.get("author") or {}).get("login", "unknown")
        last_comment_at = c["createdAt"]
        if DROP_RE.search(body):
            comment_claimed_by = None
        elif CLAIM_RE.search(body):
            comment_claimed_by = author

    last_activity_str = last_comment_at or issue["updatedAt"]
    last_activity = datetime.fromisoformat(last_activity_str.replace("Z", "+00:00"))
    days_idle = (now - last_activity).days
    is_claimed = bool(assignees) or (comment_claimed_by is not None)

    if has_open_pr:
        status = "in_progress"
    elif not is_claimed:
        status = "unclaimed"
    elif days_idle >= STALE_DAYS:
        status = "stale"
    else:
        status = "active"

    return {
        "number": issue["number"],
        "title": issue["title"],
        "url": issue["url"],
        "created_at": issue["createdAt"],
        "updated_at": issue["updatedAt"],
        "labels": display_labels,
        "is_gfi": is_gfi,
        "is_meta": is_meta,
        "open_sub_issues": open_sub_issues,
        "assignees": assignees,
        "comment_claimed_by": comment_claimed_by,
        "prs": linked_prs,
        "days_idle": days_idle,
        "status": status,
    }


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {"last_scan": None, "issues": {}}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)


def main() -> None:
    now = datetime.now(timezone.utc)
    cfg = load_config()
    state = load_state()
    prev_issues = state.get("issues", {})
    first_run = len(prev_issues) == 0

    # Fetch and deduplicate issues across all configured labels
    raw_by_num = {}
    for label in cfg["labels"]:
        for issue in fetch_issues_for_label(label):
            raw_by_num[issue["number"]] = issue

    new_issues_map = {}

    for raw in raw_by_num.values():
        info = analyze_issue(raw, now, cfg["min_sub_issues"])
        num = str(info["number"])
        prev = prev_issues.get(num)
        info["notified_stale"] = prev.get("notified_stale", False) if prev else False

        if not first_run:
            # 1. Brand-new issue (prioritize unassigned meta-issues & new issues)
            if prev is None:
                if info["status"] == "unclaimed":
                    send_telegram(format_issue("🆕", info))
            else:
                # 2. Dropped
                if prev.get("status") in ("active", "stale", "in_progress") and info["status"] == "unclaimed":
                    send_telegram(
                        format_issue("🔄 Dropped", info, "Previously claimed/assigned, now appears free.")
                    )
                    info["notified_stale"] = False

                # 3. Newly stale (>7 days, no open PR)
                elif info["status"] == "stale" and not info["notified_stale"]:
                    who = ", ".join(info["assignees"]) or info["comment_claimed_by"] or "someone"
                    send_telegram(
                        format_issue("⏳ Stale", info, f"Claimed by {who}, idle {info['days_idle']}d with no PR.")
                    )
                    info["notified_stale"] = True

        new_issues_map[num] = info

    if first_run:
        meta_cnt = sum(1 for i in new_issues_map.values() if i["is_meta"] and i["status"] == "unclaimed")
        gfi_cnt = sum(1 for i in new_issues_map.values() if i["is_gfi"] and i["status"] == "unclaimed")
        med_cnt = sum(1 for i in new_issues_map.values() if not i["is_gfi"] and not i["is_meta"] and i["status"] == "unclaimed")
        send_telegram(
            f"✅ <b>LLVM Tracker v3 Initialized!</b>\n"
            f"Tracked labels: <b>{len(cfg['labels'])}</b>\n"
            f"• 🗂️ Unclaimed Meta-Issues: <b>{meta_cnt}</b>\n"
            f"• 🌱 Unclaimed Good First Issues: <b>{gfi_cnt}</b>\n"
            f"• 🔧 Unclaimed Medium-Easy: <b>{med_cnt}</b>\n\n"
            f"Send <code>/help</code> for instant commands."
        )

    save_state({"last_scan": now.strftime("%Y-%m-%d %H:%M UTC"), "issues": new_issues_map})


if __name__ == "__main__":
    main()
