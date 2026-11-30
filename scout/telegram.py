import json
import requests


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
        cats = ", ".join(c["name"] for c in evaluation.get("categories", [])) or "General LLVM"
        labels = ", ".join(evaluation.get("label_names", [])[:8]) or "none"
        reasons = "\n".join(f"• {x}" for x in evaluation.get("reasons", [])[:5]) or "No strong signals"
        assignees = ", ".join(evaluation.get("assignees", [])) or "None"
        text = (
            f"<b>{source}: LLVM #{number}</b>\n"
            f"<a href=\"{issue['html_url']}\">{escape(issue.get('title', '(untitled)'))}</a>\n\n"
            f"<b>Score:</b> {evaluation['score']}/100\n"
            f"<b>Area:</b> {escape(cats)}\n"
            f"<b>Difficulty:</b> {escape(evaluation.get('difficulty', 'Unknown'))}\n"
            f"<b>Availability:</b> {escape(evaluation.get('availability', 'uncertain'))} "
            f"({escape(evaluation.get('availability_confidence', 'unknown'))} confidence)\n"
            f"<b>Assignees:</b> {escape(assignees)}\n"
            f"<b>Labels:</b> {escape(labels)}\n\n"
            f"<b>Why it matched</b>\n{escape(reasons)}\n\n"
            f"<i>Heuristic assessment only. Verify ownership, related PRs and technical scope manually.</i>"
        )
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "Interested", "callback_data": f"dec:{number}:interested"},
                    {"text": "Later", "callback_data": f"dec:{number}:later"},
                ],
                [
                    {"text": "Skip", "callback_data": f"dec:{number}:skip"},
                    {"text": "Taken", "callback_data": f"dec:{number}:taken"},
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
            # Polling via GitHub Actions runs minutes after a tap; Telegram expires
            # callback_query_id after ~30s and returns 400. Ignore so state still saves.
            print(f"Ignoring expired/failed callback answer: {exc}")

    def update_decision_markup(self, message_id, status_label):
        try:
            self.call("editMessageReplyMarkup", {
                "chat_id": self.chat_id,
                "message_id": message_id,
                "reply_markup": {
                    "inline_keyboard": [[{"text": status_label, "callback_data": "noop"}]]
                },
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
