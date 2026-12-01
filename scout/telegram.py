import json
import requests
from dateutil.parser import isoparse


def format_date(iso_str):
    if not iso_str:
        return "Unknown"
    dt = isoparse(iso_str)
    return f"{dt.day} {dt.strftime('%b %Y')}"


def format_type_badge(issue_type):
    t = (issue_type or "Unset").strip()
    low = t.lower()
    if low == "task":
        return "📌 Task"
    if low == "bug":
        return "🐞 Bug"
    if low == "feature":
        return "✨ Feature"
    return f"🏷️ {t}"


class Telegram:
    def __init__(self, token, chat_id, dry_run=False):
        self.token = token
        self.chat_id = str(chat_id)
        self.dry_run = dry_run
        self.base = f"https://api.telegram.org/bot{token}"

    def call(self, method, payload=None):
        if self.dry_run:
            print(f"[DRY RUN] Telegram {method}: {payload}")
            return {}
        r = requests.post(f"{self.base}/{method}", json=payload or {}, timeout=30)
        r.raise_for_status()
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error: {data}")
        return data.get("result")

    def send_issue(self, issue, evaluation, source):
        number = issue["number"]
        url = issue["html_url"]
        created_str = format_date(issue.get("created_at"))
        is_gfi = evaluation.get("is_good_first_issue", False)
        is_task = evaluation.get("is_task_type", False)

        if is_gfi:
            header_badge = f"🌱 <b>{source} • GOOD FIRST ISSUE: LLVM #{number}</b>"
        elif is_task:
            prefix = "📌" if source == "NEW ISSUE" else "🕰️"
            header_badge = f"{prefix} <b>{source} • TASK: LLVM #{number}</b>"
        else:
            prefix = "🆕" if source == "NEW ISSUE" else "🕰️"
            header_badge = f"{prefix} <b>{source}: LLVM #{number}</b>"

        cats_list = evaluation.get("categories", [])
        if cats_list:
            cats = ", ".join(f"{c.get('emoji', '📦')} {c['name']}" for c in cats_list)
        else:
            cats = "📦 General LLVM"

        type_display = format_type_badge(evaluation.get("issue_type"))
        avail = evaluation.get("availability", "uncertain")
        avail_reason = evaluation.get("availability_reason", "")
        avail_icon = "✅" if avail == "likely available" else ("⚠️" if avail == "uncertain" else "🔒")
        avail_line = f"{avail_icon} {avail}" + (f" ({avail_reason})" if avail_reason else "")

        labels = ", ".join(evaluation.get("label_names", [])[:8]) or "none"
        reasons = "\n".join(f"• {x}" for x in evaluation.get("reasons", [])[:5]) or "No strong signals"
        snippet = evaluation.get("snippet", "")
        snippet_block = f"<i>“{escape(snippet)}”</i>\n\n" if snippet else ""

        text = (
            f"{header_badge}\n"
            f"<a href=\"{url}\">{escape(issue.get('title', '(untitled)'))}</a>\n"
            f"📅 <b>Created:</b> {escape(created_str)}\n\n"
            f"{snippet_block}"
            f"<b>Type:</b> {escape(type_display)}  |  <b>Score:</b> {evaluation['score']}/100\n"
            f"<b>Area:</b> {escape(cats)}\n"
            f"<b>Difficulty:</b> {escape(evaluation.get('difficulty', 'Unknown'))}\n"
            f"<b>Availability:</b> {escape(avail_line)}\n"
            f"<b>Labels:</b> {escape(labels)}\n\n"
            f"<b>Why it matched</b>\n{escape(reasons)}"
        )

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "✅ Interested", "callback_data": f"dec:{number}:interested"},
                    {"text": "💤 Later", "callback_data": f"dec:{number}:later"},
                ],
                [
                    {"text": "⏭️ Skip", "callback_data": f"dec:{number}:skip"},
                    {"text": "👤 Taken", "callback_data": f"dec:{number}:taken"},
                ],
                [
                    {"text": f"🌐 Open #{number}", "url": url},
                ],
            ]
        }
        self.call("sendMessage", {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": keyboard,
        })

    def send_text(self, text):
        self.call("sendMessage", {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        })

    def updates(self, offset):
        if self.dry_run:
            return []
        r = requests.get(
            f"{self.base}/getUpdates",
            params={
                "offset": offset,
                "timeout": 0,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            },
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram getUpdates error: {data}")
        return data.get("result", [])

    def answer_callback(self, callback_id, text=""):
        try:
            payload = {"callback_query_id": callback_id}
            if text:
                payload["text"] = text
            self.call("answerCallbackQuery", payload)
        except requests.HTTPError as exc:
            print(f"Ignoring expired/failed callback answer: {exc}")

    def update_decision_markup(self, message_id, status_label, issue_url=None, number=None):
        rows = [[{"text": status_label, "callback_data": "noop"}]]
        if issue_url and number:
            rows.append([{"text": f"🌐 Open #{number}", "url": issue_url}])
        try:
            self.call("editMessageReplyMarkup", {
                "chat_id": self.chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": rows},
            })
        except requests.HTTPError as exc:
            print(f"Failed updating message buttons: {exc}")


def escape(value):
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
