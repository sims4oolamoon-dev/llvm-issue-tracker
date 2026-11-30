import json
import requests
from datetime import datetime, timezone

GIST_FILENAME = "llvm-issue-scout-state.json"

class GistStore:
    def __init__(self, token):
        if not token:
            raise RuntimeError("GITHUB_TOKEN_SCOUT is required for persistent state.")
        self.token = token
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "llvm-issue-scout"
        })
        self.gist_id = None
        self.state = self._load()

    def _load(self):
        r = self.session.get("https://api.github.com/gists", params={"per_page": 100}, timeout=30)
        r.raise_for_status()
        for gist in r.json():
            if GIST_FILENAME in gist.get("files", {}):
                self.gist_id = gist["id"]
                raw = gist["files"][GIST_FILENAME].get("content", "{}")
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    raise RuntimeError("Stored Gist state is invalid JSON; refusing to overwrite it.")
        self.state = self._empty()
        self._save()
        return self.state

    @staticmethod
    def _empty():
        return {
            "version": 1,
            "last_new_scan": None,
            "last_historical_day": None,
            "last_telegram_update_id": 0,
            "issues": {},
            "created_at": datetime.now(timezone.utc).isoformat()
        }

    def _save(self):
        payload = {"files": {GIST_FILENAME: {"content": json.dumps(self.state, indent=2, sort_keys=True)}}}
        if self.gist_id:
            r = self.session.patch(f"https://api.github.com/gists/{self.gist_id}", json=payload, timeout=30)
        else:
            payload["description"] = "Private state for LLVM Issue Scout"
            payload["public"] = False
            r = self.session.post("https://api.github.com/gists", json=payload, timeout=30)
        r.raise_for_status()
        self.gist_id = r.json()["id"]

    def save(self):
        self._save()

    def record(self, number, data):
        key = str(number)
        old = self.state["issues"].get(key, {})
        old.update(data)
        old.setdefault("first_seen_at", datetime.now(timezone.utc).isoformat())
        old["last_seen_at"] = datetime.now(timezone.utc).isoformat()
        self.state["issues"][key] = old

    def set_decision(self, number, decision):
        self.record(number, {"decision": decision, "decision_at": datetime.now(timezone.utc).isoformat()})

    def set_stage(self, number, stage):
        self.record(number, {"stage": stage, "stage_updated_at": datetime.now(timezone.utc).isoformat()})

    def seen(self, number):
        return str(number) in self.state["issues"]
