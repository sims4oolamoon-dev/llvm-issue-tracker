import base64
import html
import json
import os
from http.server import BaseHTTPRequestHandler
import requests

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"])
STATE_RAW_URL = os.environ["STATE_RAW_URL"]
GITHUB_PAT = os.environ.get("GITHUB_PAT", "")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "")  # e.g. sims4oolamoon-dev/llvm-issue-tracker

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
<code>/removelabel &lt;name&gt;</code> — Stop tracking a label"""


def send_telegram(text: str) -> None:
    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=10,
    )


def fetch_state() -> dict:
    resp = requests.get(STATE_RAW_URL, timeout=10)
    resp.raise_for_status()
    return resp.json()


def get_github_config() -> tuple[dict, str]:
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/config.json"
    headers = {"Authorization": f"Bearer {GITHUB_PAT}", "Accept": "application/vnd.github+json"}
    resp = requests.get(url, headers=headers, timeout=10)
    resp.raise_for_status()
    payload = resp.json()
    content = json.loads(base64.b64decode(payload["content"]).decode("utf-8"))
    return content, payload["sha"]


def update_github_config(cfg: dict, sha: str, message: str) -> None:
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/config.json"
    headers = {"Authorization": f"Bearer {GITHUB_PAT}", "Accept": "application/vnd.github+json"}
    encoded = base64.b64encode(json.dumps(cfg, indent=2).encode("utf-8")).decode("utf-8")
    resp = requests.put(
        url,
        headers=headers,
        json={"message": message, "content": encoded, "sha": sha},
        timeout=10,
    )
    resp.raise_for_status()


def format_card(info: dict) -> str:
    icon = "🗂️" if info.get("is_meta") else ("🌱" if info.get("is_gfi") else "🔧")
    kind = "Meta-Issue" if info.get("is_meta") else ("Good First Issue" if info.get("is_gfi") else "Medium-Easy")
    title = html.escape(info["title"])
    tags = ", ".join(f"<code>{html.escape(l)}</code>" for l in info.get("labels", [])) or "None"

    lines = [
        f"<b>{icon} {kind}</b>",
        f"<b>#{info['number']}:</b> {title}",
        f"<b>Opened:</b> {info['created_at'][:10]}",
        f"<b>Tags:</b> {tags}",
    ]
    if info.get("is_meta"):
        lines.append(f"<b>Open sub-tasks:</b> {info.get('open_sub_issues', 0)}")
    if info.get("status") == "stale":
        lines.append(f"<b>Idle:</b> {info['days_idle']} days (no open PR)")
    lines.append(f"<a href=\"{info['url']}\">Open on GitHub</a>")
    return "\n".join(lines)


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or "{}")
        msg = body.get("message") or {}

        if str(msg.get("chat", {}).get("id")) != TELEGRAM_CHAT_ID:
            self.send_response(200)
            self.end_headers()
            return

        text = (msg.get("text") or "").strip()
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/help", "/start"):
            send_telegram(HELP_TEXT)

        elif cmd == "/status":
            state = fetch_state()
            issues = list(state.get("issues", {}).values())
            meta = sum(1 for i in issues if i.get("is_meta") and i["status"] == "unclaimed")
            gfi = sum(1 for i in issues if i.get("is_gfi") and i["status"] == "unclaimed")
            med = sum(1 for i in issues if not i.get("is_gfi") and not i.get("is_meta") and i["status"] == "unclaimed")
            stale = sum(1 for i in issues if i["status"] == "stale")
            send_telegram(
                f"<b>📊 LLVM Tracker Status</b>\n"
                f"<b>Last scan:</b> {state.get('last_scan', 'Never')}\n"
                f"• 🗂️ Unclaimed Meta-Issues: <b>{meta}</b>\n"
                f"• 🌱 Unclaimed Good First Issues: <b>{gfi}</b>\n"
                f"• 🔧 Unclaimed Medium-Easy: <b>{med}</b>\n"
                f"• ⏳ Stale (&gt;7d, no PR): <b>{stale}</b>"
            )

        elif cmd == "/meta":
            state = fetch_state()
            issues = [
                i for i in state.get("issues", {}).values()
                if i.get("is_meta") and i["status"] == "unclaimed"
                and (not arg or any(arg.lower() in l.lower() for l in i.get("labels", [])))
            ]
            issues.sort(key=lambda x: x.get("open_sub_issues", 0), reverse=True)
            if not issues:
                send_telegram("No unassigned meta-issues found right now.")
            else:
                for item in issues[:5]:
                    send_telegram(format_card(item))

        elif cmd in ("/unclaimed", "/stale"):
            target = "unclaimed" if cmd == "/unclaimed" else "stale"
            state = fetch_state()
            issues = [
                i for i in state.get("issues", {}).values()
                if i["status"] == target
                and (not arg or any(arg.lower() in l.lower() for l in i.get("labels", [])) or (arg.lower() == "good first issue" and i.get("is_gfi")))
            ]
            # Sort: Meta-issues first, then newest (or most idle for stale)
            if target == "stale":
                issues.sort(key=lambda x: (x.get("is_meta", False), x["days_idle"]), reverse=True)
            else:
                issues.sort(key=lambda x: (x.get("is_meta", False), x.get("is_gfi", False), x["created_at"]), reverse=True)

            if not issues:
                send_telegram(f"No <b>{target}</b> issues found.")
            else:
                for item in issues[:5]:
                    send_telegram(format_card(item))

        elif cmd in ("/labels", "/addlabel", "/removelabel"):
            if not GITHUB_PAT or not GITHUB_REPO:
                send_telegram("⚠️ Set <code>GITHUB_PAT</code> and <code>GITHUB_REPO</code> in Vercel to manage labels via Telegram.")
            else:
                cfg, sha = get_github_config()
                labels = cfg.get("labels", [])

                if cmd == "/labels":
                    lbl_list = "\n".join(f"• <code>{html.escape(l)}</code>" for l in labels) or "None"
                    send_telegram(f"<b>🏷️ Tracked Labels:</b>\n{lbl_list}")

                elif cmd == "/addlabel":
                    if not arg:
                        send_telegram("Usage: <code>/addlabel llvm:instcombine</code>")
                    elif arg.lower() in [l.lower() for l in labels]:
                        send_telegram(f"Label <code>{html.escape(arg)}</code> is already tracked.")
                    else:
                        labels.append(arg)
                        cfg["labels"] = labels
                        update_github_config(cfg, sha, f"Add tracked label: {arg}")
                        send_telegram(f"✅ Added <code>{html.escape(arg)}</code>. It will be included on the next scan.")

                elif cmd == "/removelabel":
                    if not arg:
                        send_telegram("Usage: <code>/removelabel clang-tidy</code>")
                    else:
                        new_labels = [l for l in labels if l.lower() != arg.lower()]
                        if len(new_labels) == len(labels):
                            send_telegram(f"Label <code>{html.escape(arg)}</code> is not in your tracked list.")
                        else:
                            cfg["labels"] = new_labels
                            update_github_config(cfg, sha, f"Remove tracked label: {arg}")
                            send_telegram(f"🗑️ Removed <code>{html.escape(arg)}</code>.")

        self.send_response(200)
        self.end_headers()
