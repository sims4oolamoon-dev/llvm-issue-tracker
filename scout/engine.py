import random
from datetime import datetime, timedelta, timezone
from dateutil.parser import isoparse
from .evaluator import evaluate

VALID_STAGES = {
    "interested",
    "investigating",
    "claimed_by_me",
    "working",
    "pr_submitted",
    "merged",
    "abandoned",
}


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def process_updates(telegram, store, cfg):
    offset = int(store.state.get("last_telegram_update_id", 0)) + 1
    updates = telegram.updates(offset)
    snooze_days = int(cfg.get("later_snooze_days", 7))

    for update in updates:
        store.state["last_telegram_update_id"] = max(
            int(store.state.get("last_telegram_update_id", 0)),
            int(update["update_id"]),
        )

        callback = update.get("callback_query")
        if callback:
            cb_chat_id = str(callback.get("message", {}).get("chat", {}).get("id", ""))
            if cb_chat_id != telegram.chat_id:
                continue

            data = callback.get("data", "")
            if data == "noop":
                telegram.answer_callback(callback["id"], "Already recorded.")
                continue

            parts = data.split(":")
            if len(parts) == 3 and parts[0] == "dec" and parts[1].isdigit():
                number = int(parts[1])
                decision = parts[2]
                if decision == "interested":
                    store.set_decision(number, "interested")
                    store.set_stage(number, "interested")
                    msg = f"Issue #{number} added to your backlog."
                    badge = "✓ Interested"
                elif decision == "later":
                    store.record(number, {
                        "decision": "later",
                        "decision_at": iso(datetime.now(timezone.utc)),
                        "snoozed_until": iso(datetime.now(timezone.utc) + timedelta(days=snooze_days)),
                    })
                    msg = f"Issue #{number} snoozed for {snooze_days} days."
                    badge = f"💤 Snoozed ({snooze_days}d)"
                elif decision == "skip":
                    store.set_decision(number, "skip")
                    msg = f"Issue #{number} suppressed."
                    badge = "✕ Skipped"
                elif decision == "taken":
                    store.set_decision(number, "taken")
                    msg = f"Issue #{number} marked as taken."
                    badge = "👤 Marked Taken"
                else:
                    telegram.answer_callback(callback["id"], "Unknown action.")
                    continue

                telegram.answer_callback(callback["id"], msg)
                message_id = callback.get("message", {}).get("message_id")
                if message_id:
                    telegram.update_decision_markup(message_id, badge)
            else:
                telegram.answer_callback(callback["id"], "Unrecognized button payload.")
            continue

        message = update.get("message", {})
        if str(message.get("chat", {}).get("id")) != telegram.chat_id:
            continue

        text = (message.get("text") or "").strip()
        if text == "/help":
            telegram.send_text(
                "<b>LLVM Issue Scout</b>\n"
                "/status — pipeline counts\n"
                "/digest — backlog summary\n"
                "/stage ISSUE STAGE — update a contribution stage\n"
                f"Stages: {', '.join(sorted(VALID_STAGES))}"
            )
        elif text == "/status":
            issues = store.state.get("issues", {}).values()
            counts = {}
            for item in issues:
                if item.get("filtered"):
                    continue
                key = item.get("stage") or item.get("decision") or "untriaged"
                counts[key] = counts.get(key, 0) + 1
            body = "\n".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "No tracked issues yet."
            telegram.send_text(f"<b>Your pipeline</b>\n{body}")
        elif text == "/digest":
            rows = [
                (n, v)
                for n, v in store.state.get("issues", {}).items()
                if v.get("decision") == "interested"
                or v.get("stage") in {"investigating", "claimed_by_me", "working", "pr_submitted"}
            ]
            lines = [
                f"#{n}: {v.get('title', '(title unavailable)')} — {v.get('stage', v.get('decision'))}"
                for n, v in rows[:30]
            ]
            telegram.send_text("<b>Backlog</b>\n" + ("\n".join(lines) if lines else "No saved issues."))
        elif text.startswith("/stage "):
            bits = text.split()
            issue_num = bits[1].lstrip("#") if len(bits) >= 2 else ""
            if len(bits) == 3 and issue_num.isdigit() and bits[2] in VALID_STAGES:
                store.set_stage(int(issue_num), bits[2])
                telegram.send_text(f"Issue #{issue_num} stage set to <b>{bits[2]}</b>.")
            else:
                telegram.send_text("Usage: /stage ISSUE STAGE")

    store.save()


def _resurface_snoozed(cfg, gh, tg, store, now):
    for num_str, rec in list(store.state.get("issues", {}).items()):
        if rec.get("decision") != "later" or not rec.get("snoozed_until"):
            continue
        if isoparse(rec["snoozed_until"]) > now:
            continue
        try:
            bundle = gh.issue_bundle({"number": int(num_str)})
            issue = bundle["issue"]
            if issue.get("state") != "open":
                store.record(num_str, {"decision": "closed_while_snoozed", "snoozed_until": None})
                continue
            ev = evaluate(bundle, cfg)
            tg.send_issue(issue, ev, "SNOOZED ISSUE")
            store.record(num_str, {
                "title": issue.get("title"),
                "url": issue.get("html_url"),
                "score": ev["score"],
                "decision": "pending",
                "snoozed_until": None,
            })
        except Exception as exc:
            print(f"Failed resurfacing snoozed issue #{num_str}: {exc}")


def run_discovery(cfg, gh, tg, store, force=False):
    now = datetime.now(timezone.utc)
    _resurface_snoozed(cfg, gh, tg, store, now)

    last_scan = store.state.get("last_new_scan")
    due = force or not last_scan or (
        now - isoparse(last_scan) >= timedelta(minutes=cfg["scan_interval_minutes"])
    )

    if due:
        if cfg.get("bootstrap_mode", False) and not last_scan:
            store.state["last_new_scan"] = iso(now)
        else:
            since = isoparse(last_scan) if last_scan else now - timedelta(minutes=cfg["scan_interval_minutes"])
            query = f"repo:{cfg['repository']} is:issue is:open created:>={since.strftime('%Y-%m-%dT%H:%M:%S')}"
            candidates = gh.search_issues(query, per_page=100, pages=2, sort="created", order="desc")
            for item in candidates:
                if item.get("pull_request") or store.seen(item["number"]):
                    continue
                try:
                    bundle = gh.issue_bundle(item)
                    ev = evaluate(bundle, cfg)
                    if ev["reject"] or ev["score"] < cfg["min_score_new"]:
                        store.record(item["number"], {
                            "title": item.get("title"),
                            "url": item.get("html_url"),
                            "source": "new",
                            "filtered": True,
                            "score": ev["score"],
                        })
                        continue
                    if ev["availability"] == "claimed":
                        continue
                    tg.send_issue(bundle["issue"], ev, "NEW ISSUE")
                    store.record(item["number"], {
                        "title": item.get("title"),
                        "url": item.get("html_url"),
                        "source": "new",
                        "score": ev["score"],
                        "decision": "pending",
                        "category": [c["name"] for c in ev["categories"]],
                    })
                except Exception as exc:
                    print(f"Failed evaluating issue #{item.get('number')}: {exc}")
            store.state["last_new_scan"] = iso(now)

    today = now.strftime("%Y-%m-%d")
    if store.state.get("last_historical_day") != today:
        oldest = (now - timedelta(days=cfg["historical_lookback_days"])).date().isoformat()
        newest = (now - timedelta(days=cfg["historical_min_age_days"])).date().isoformat()
        extra_filter = (cfg.get("historical_query_filter") or "").strip()
        query = (
            f"repo:{cfg['repository']} is:issue is:open created:{oldest}..{newest} no:assignee"
            + (f" {extra_filter}" if extra_filter else "")
        )
        pool = gh.search_issues(
            query,
            per_page=min(100, cfg["historical_candidate_pool"]),
            pages=1,
            sort="updated",
            order="desc",
        )
        random.Random(today).shuffle(pool)
        sent = 0
        for item in pool:
            if sent >= cfg["historical_daily_limit"]:
                break
            if item.get("pull_request") or store.seen(item["number"]):
                continue
            try:
                bundle = gh.issue_bundle(item)
                ev = evaluate(bundle, cfg)
                if ev["reject"] or ev["score"] < cfg["min_score_historical"]:
                    store.record(item["number"], {
                        "title": item.get("title"),
                        "url": item.get("html_url"),
                        "source": "historical",
                        "filtered": True,
                        "score": ev["score"],
                    })
                    continue
                if ev["availability"] == "claimed":
                    continue
                tg.send_issue(bundle["issue"], ev, "OLDER ISSUE")
                store.record(item["number"], {
                    "title": item.get("title"),
                    "url": item.get("html_url"),
                    "source": "historical",
                    "score": ev["score"],
                    "decision": "pending",
                    "category": [c["name"] for c in ev["categories"]],
                })
                sent += 1
            except Exception as exc:
                print(f"Failed evaluating historical issue #{item.get('number')}: {exc}")
        store.state["last_historical_day"] = today

    iso_year, iso_week, _ = now.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    if store.state.get("last_weekly_digest") != week_key and now.weekday() == 0:
        all_issues = store.state.get("issues", {})
        counts = {}
        for record in all_issues.values():
            if record.get("filtered"):
                continue
            stage = record.get("stage") or record.get("decision") or "untriaged"
            counts[stage] = counts.get(stage, 0) + 1
        lines = [f"{key}: {value}" for key, value in sorted(counts.items())]
        tg.send_text(
            "<b>Weekly LLVM contribution summary</b>\n"
            + ("\n".join(lines) if lines else "No tracked issues yet.")
        )
        store.state["last_weekly_digest"] = week_key

    store.prune_filtered(int(cfg.get("prune_filtered_days", 60)))
    store.save()
