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
MAX_PAGES_PER_LABEL = 5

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

HELP_TEXT = """<b>🤖 LLVM Issue Tracker Commands</b>

<b>Browse Issues:</b>
<code>/meta</code> — Priority unassigned meta-issues (🗂️)
<code>/unclaimed</code> — Unclaimed issues (🗂️ → 🌱 → 🔧)
<code>/unclaimed clang</code> — Filter unclaimed by tag
<code>/stale</code> — Stale issues (&gt;7d idle, no PR)
<code>/status</code> — Summary counts &amp; last scan

<b>Manage Tracked Labels:</b>
<code>/labels</code> — Show currently tracked labels
<code>/addlabel &lt;name&gt;</code> — Add a label to track
<code>/removelabel &lt;name&gt;</code> — Stop tracking a label

<i>Commands are processed on the next 30-minute check.</i>"""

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


def format_issue(event_prefix: str, info: dict, extra_note: str = "") -> str:
    icon = "🗂️" if info["is_meta"] else ("🌱" if info["is_gfi"] else "🔧")
    kind = "Meta-Issue" if info["is_meta"] else ("Good First Issue" if info["is_gfi"] else "Medium-Easy")
    title = html.escape(info["title"])
    tags_str = ", ".join(f"<code>{html.escape(l)}</code>" for l in info["labels"]) or "None"

    header = f"{event_prefix} {icon} {kind}".strip()
    lines = [
        f"<b>{header}</b>",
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
        "labels": [
            "good first issue",
            "llvm:instcombine",
            "missed-optimization",
            "clang-tidy",
            "clang:diagnostics",
            "llvm:transforms",
            "llvm:analysis",
        ],
        "min_sub_issues": 3,
    }
    if not os.path.exists(CONFIG_FILE):
        return default
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        default.update(json.load(f))
    return default


def save_config(cfg: dict) -> None:
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def load_state() -> dict:
    default = {"last_update_id": 0, "last_scan": None, "issues": {}}
    if not os.path.exists(STATE_FILE):
        return default
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        default.update(json.load(f))
    return default


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)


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


def fetch_telegram_updates(state: dict) -> list[str]:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates"
    params = {"offset": state["last_update_id"] + 1, "timeout": 5}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()

    commands = []
    for update in resp.json().get("result", []):
        state["last_update_id"] = max(state["last_update_id"], update["update_id"])
        msg = update.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != TELEGRAM_CHAT_ID:
            continue
        text = (msg.get("text") or "").strip()
        if text.startswith("/"):
            commands.append(text)
    return commands


def handle_label_commands(commands: list[str], cfg: dict) -> list[str]:
    remaining = []
    for text in commands:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/labels":
            lbl_list = "\n".join(f"• <code>{html.escape(l)}</code>" for l in cfg["labels"]) or "None"
            send_telegram(f"<b>🏷️ Tracked Labels:</b>\n{lbl_list}")

        elif cmd == "/addlabel":
            if not arg:
                send_telegram("Usage: <code>/addlabel llvm:instcombine</code>")
            elif arg.lower() in [l.lower() for l in cfg["labels"]]:
                send_telegram(f"Label <code>{html.escape(arg)}</code> is already tracked.")
            else:
                cfg["labels"].append(arg)
                send_telegram(f"✅ Added <code>{html.escape(arg)}</code>. Scanning it now...")

        elif cmd == "/removelabel":
            if not arg:
                send_telegram("Usage: <code>/removelabel clang-tidy</code>")
            else:
                new_labels = [l for l in cfg["labels"] if l.lower() != arg.lower()]
                if len(new_labels) == len(cfg["labels"]):
                    send_telegram(f"Label <code>{html.escape(arg)}</code> is not in your tracked list.")
                else:
                    cfg["labels"] = new_labels
                    send_telegram(f"🗑️ Removed <code>{html.escape(arg)}</code>.")
        else:
            remaining.append(text)
    return remaining


def handle_query_commands(commands: list[str], state: dict) -> None:
    issues_list = list(state["issues"].values())
    for text in commands:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/help", "/start"):
            send_telegram(HELP_TEXT)

        elif cmd == "/status":
            meta = sum(1 for i in issues_list if i["is_meta"] and i["status"] == "unclaimed")
            gfi = sum(1 for i in issues_list if i["is_gfi"] and i["status"] == "unclaimed")
            med = sum(1 for i in issues_list if not i["is_gfi"] and not i["is_meta"] and i["status"] == "unclaimed")
            stale = sum(1 for i in issues_list if i["status"] == "stale")
            send_telegram(
                f"<b>📊 LLVM Tracker Status</b>\n"
                f"<b>Last scan:</b> {state.get('last_scan', 'Never')}\n"
                f"• 🗂️ Unclaimed Meta-Issues: <b>{meta}</b>\n"
                f"• 🌱 Unclaimed Good First Issues: <b>{gfi}</b>\n"
                f"• 🔧 Unclaimed Medium-Easy: <b>{med}</b>\n"
                f"• ⏳ Stale (&gt;7d, no PR): <b>{stale}</b>"
            )

        elif cmd == "/meta":
            matches = [
                i for i in issues_list
                if i["is_meta"] and i["status"] == "unclaimed"
                and (not arg or any(arg.lower() in l.lower() for l in i["labels"]))
            ]
            matches.sort(key=lambda x: x["open_sub_issues"], reverse=True)
            if not matches:
                send_telegram("No unassigned meta-issues found right now.")
            else:
                for item in matches[:5]:
                    send_telegram(format_issue("", item))

        elif cmd in ("/unclaimed", "/stale"):
            target = "unclaimed" if cmd == "/unclaimed" else "stale"
            matches = [
                i for i in issues_list
                if i["status"] == target
                and (not arg or any(arg.lower() in l.lower() for l in i["labels"]) or (arg.lower() == "good first issue" and i["is_gfi"]))
            ]
            if target == "stale":
                matches.sort(key=lambda x: (x["is_meta"], x["days_idle"]), reverse=True)
            else:
                matches.sort(key=lambda x: (x["is_meta"], x["is_gfi"], x["created_at"]), reverse=True)

            if not matches:
                send_telegram(f"No <b>{target}</b> issues found.")
            else:
                for item in matches[:5]:
                    note = f"Idle {item['days_idle']} days (no open PR)" if target == "stale" else ""
                    send_telegram(format_issue("", item, note))

        else:
            send_telegram("Unknown command. Send <code>/help</code> to see available commands.")


def main() -> None:
    now = datetime.now(timezone.utc)
    cfg = load_config()
    state = load_state()

    # 1. Read Telegram commands; apply any label edits before scanning
    commands = fetch_telegram_updates(state)
    query_commands = handle_label_commands(commands, cfg)

    prev_issues = state.get("issues", {})
    first_run = len(prev_issues) == 0

    # 2. Fetch and deduplicate issues across all configured labels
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
            if prev is None and info["status"] == "unclaimed":
                send_telegram(format_issue("🆕", info))
            elif prev is not None:
                if prev.get("status") in ("active", "stale", "in_progress") and info["status"] == "unclaimed":
                    send_telegram(format_issue("🔄 Dropped", info, "Previously claimed/assigned, now appears free."))
                    info["notified_stale"] = False
                elif info["status"] == "stale" and not info["notified_stale"]:
                    who = ", ".join(info["assignees"]) or info["comment_claimed_by"] or "someone"
                    send_telegram(format_issue("⏳ Stale", info, f"Claimed by {who}, idle {info['days_idle']}d with no PR."))
                    info["notified_stale"] = True

        new_issues_map[num] = info

    state["last_scan"] = now.strftime("%Y-%m-%d %H:%M UTC")
    state["issues"] = new_issues_map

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
            f"Send <code>/help</code> to see available commands."
        )

    # 3. Reply to /help, /meta, /unclaimed, /stale, /status using the fresh scan
    handle_query_commands(query_commands, state)

    save_config(cfg)
    save_state(state)


if __name__ == "__main__":
    main()
