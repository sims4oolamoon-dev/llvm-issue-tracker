import json
import requests
from datetime import datetime, timedelta, timezone
from dateutil.parser import isoparse

GIST_FILENAME = "llvm-issue-scout-state.json"


class GistStore:
    def __init__(self, token):
        if not token:
            raise RuntimeError("TOKEN_SCOUT is required for persistent state.")
        self.token = token
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "llvm-issue-scout",
        })
        self.gist_id = None
        self._last_saved_json = None
        self.state = self._load()

    def _load(self):
        r = self.session.get("https://api.github.com/gists", params={"per_page": 100}, timeout=30)
        r.raise_for_status()
        for gist in r.json():
            if GIST_FILENAME in gist.get("files", {}):
                self.gist_id = gist["id"]
                detail = self.session.get(f"https://api.github.com/gists/{self.gist_id}", timeout=30)
                detail.raise_for_status()
                raw = detail.json().get("files", {}).get(GIST_FILENAME, {}).get("content", "{}")
                try:
                    loaded = json.loads(raw or "{}")
                except json.JSONDecodeError:
                    raise RuntimeError("Stored Gist state is invalid JSON; refusing to overwrite it.")
                if not isinstance(loaded, dict):
                    raise RuntimeError("Stored Gist state is not a JSON object; refusing to overwrite it.")
                state = self._empty()
                state.update(loaded)
                if not isinstance(state.get("issues"), dict):
                    state["issues"] = {}
                self._last_saved_json = json.dumps(loaded, indent=2, sort_keys=True)
                return state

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
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    def _save(self):
        serialized = json.dumps(self.state, indent=2, sort_keys=True)
        if serialized == self._last_saved_json:
            return
        payload = {"files": {GIST_FILENAME: {"content": serialized}}}
        if self.gist_id:
            r = self.session.patch(f"https://api.github.com/gists/{self.gist_id}", json=payload, timeout=30)
        else:
            payload["description"] = "Private state for LLVM Issue Scout"
            payload["public"] = False
            r = self.session.post("https://api.github.com/gists", json=payload, timeout=30)
        r.raise_for_status()
        self.gist_id = r.json()["id"]
        self._last_saved_json = serialized

    def save(self):
        self._save()

    def record(self, number, data):
        issues = self.state.setdefault("issues", {})
        key = str(number)
        old = issues.get(key, {})
        old.update(data)
        old.setdefault("first_seen_at", datetime.now(timezone.utc).isoformat())
        old["last_seen_at"] = datetime.now(timezone.utc).isoformat()
        issues[key] = old

    def set_decision(self, number, decision):
        self.record(number, {"decision": decision, "decision_at": datetime.now(timezone.utc).isoformat()})

    def set_stage(self, number, stage):
        self.record(number, {"stage": stage, "stage_updated_at": datetime.now(timezone.utc).isoformat()})

    def seen(self, number):
        return str(number) in self.state.get("issues", {})

    def was_sent(self, number):
        rec = self.state.get("issues", {}).get(str(number))
        return bool(rec) and not rec.get("filtered", False)

    def prune_filtered(self, max_age_days=60):
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        issues = self.state.get("issues", {})
        to_delete = []
        for num_str, rec in issues.items():
            if not rec.get("filtered"):
                continue
            if rec.get("decision") or rec.get("stage"):
                continue
            seen_at = rec.get("last_seen_at") or rec.get("first_seen_at")
            if seen_at and isoparse(seen_at) < cutoff:
                to_delete.append(num_str)
        for num_str in to_delete:
            del issues[num_str]
