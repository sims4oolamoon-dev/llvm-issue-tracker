from datetime import datetime, timedelta, timezone
from dateutil.parser import isoparse
from .github_api import GitHub
from .evaluator import evaluate

def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def process_updates(telegram, store):
    offset = int(store.state.get("last_telegram_update_id", 0)) + 1
    updates = telegram.updates(offset)
    for update in updates:
        store.state["last_telegram_update_id"] = max(
            int(store.state.get("last_telegram_update_id", 0)), int(update["update_id"])
        )
        callback = update.get("callback_query")
        if callback:
            data = callback.get("data", "")
            parts = data.split(":")
            if len(parts) == 3 and parts[0] == "dec":
                number, decision = int(parts[1]), parts[2]
                if decision == "interested":
                    store.set_decision(number, "interested")
                    store.set_stage(number, "interested")
                    msg = f"Issue #{number} added to your investigation backlog."
                elif decision == "later":
                    store.record(number, {
                        "decision": "later",
                        "snoozed_until": iso(datetime.now(timezone.utc) + timedelta(days=7))
                    })
                    msg = f"Issue #{number} snoozed for seven days."
                elif decision == "skip":
                    store.set_decision(number, "skip")
                    msg = f"Issue #{number} suppressed from future recommendations."
                else:
                    store.set_decision(number, "taken")
                    msg = f"Issue #{number} marked as taken by someone else."
                telegram.answer_callback(callback["id"], msg)
            continue

        message = update.get("message", {})
        if str(message.get("chat", {}).get("id")) != telegram.chat_id:
            continue
        text = (message.get("text") or "").strip()
        if text == "/help":
            telegram.send_text(
                "<b>LLVM Issue Scout</b>\n/status — pipeline counts\n/digest — backlog summary\n"
                "/stage ISSUE STAGE — update a contribution stage\n"
                "Stages: interested, investigating, claimed_by_me, working, pr_submitted, merged, abandoned"
            )
        elif text == "/status":
            issues = store.state.get("issues", {}).values()
            counts = {}
            for item in issues:
                key = item.get("stage") or item.get("decision") or "untriaged"
                counts[key] = counts.get(key, 0) + 1
            telegram.send_text("<b>Your pipeline</b>\n" + "\n".join(f"{k}: {v}" for k,v in sorted(counts.items())))
        elif text == "/digest":
            rows = [(n, v) for n,v in store.state.get("issues", {}).items()
                    if v.get("decision") == "interested" or v.get("stage") in
                    {"investigating", "claimed_by_me", "working", "pr_submitted"}]
            lines = [f"#{n}: {v.get('title','(title unavailable)')} — {v.get('stage',v.get('decision'))}"
                     for n,v in rows[:30]]
            telegram.send_text("<b>Backlog</b>\n" + ("\n".join(lines) if lines else "No saved issues."))
        elif text.startswith("/stage "):
            bits = text.split()
            valid = {"interested", "investigating", "claimed_by_me", "working",
                     "pr_submitted", "merged", "abandoned"}
            if len(bits) == 3 and bits[2] in valid:
                store.set_stage(int(bits[1]), bits[2])
                telegram.send_text(f"Issue #{bits[1]} stage set to <b>{bits[2]}</b>.")
            else:
                telegram.send_text("Usage: /stage ISSUE STAGE")
    store.save()

def run_discovery(cfg, gh, tg, store, force=False):
    now = datetime.now(timezone.utc)
    last_scan = store.state.get("last_new_scan")
    due = force or not last_scan or (
        now - isoparse(last_scan) >= timedelta(minutes=cfg["scan_interval_minutes"])
    )

    if due:
        if cfg.get("bootstrap_mode", False) and not last_scan:
            # Bootstrap watermark: do not flood the user with every old matching issue.
            store.state["last_new_scan"] = iso(now)
        else:
            since = isoparse(last_scan) if last_scan else now - timedelta(minutes=cfg["scan_interval_minutes"])
            query = f"repo:{cfg['repository']} is:issue is:open created:>={since.strftime('%Y-%m-%dT%H:%M:%S')}"
            candidates = gh.search_issues(query, per_page=100, pages=2, sort="created", order="desc")
            for item in candidates:
                if store.seen(item["number"]):
                    continue
                try:
                    bundle = gh.issue_bundle(item)
                    ev = evaluate(bundle, cfg)
                    if ev["reject"] or ev["score"] < cfg["min_score_new"]:
                        store.record(item["number"], {
                            "title": item.get("title"), "url": item.get("html_url"),
                            "source": "new", "filtered": True, "score": ev["score"]
                        })
                        continue
                    if item.get("pull_request"):
                        continue
                    if ev["availability"] == "claimed":
                        continue
                    tg.send_issue(bundle["issue"], ev, "NEW ISSUE")
                    store.record(item["number"], {
                        "title": item.get("title"), "url": item.get("html_url"),
                        "source": "new", "score": ev["score"], "decision": "pending",
                        "category": [c["name"] for c in ev["categories"]]
                    })
                except Exception as exc:
                    print(f"Failed evaluating issue #{item.get('number')}: {exc}")
            store.state["last_new_scan"] = iso(now)

    # Historical search: one daily batch, limited to five sent notifications.
    today = now.strftime("%Y-%m-%d")
    if store.state.get("last_historical_day") != today:
        oldest = (now - timedelta(days=cfg["historical_lookback_days"])).date().isoformat()
        newest = (now - timedelta(days=cfg["historical_min_age_days"])).date().isoformat()
        query = (f"repo:{cfg['repository']} is:issue is:open created:{oldest}..{newest} "
                 "no:assignee")
        pool = gh.search_issues(query, per_page=min(100, cfg["historical_candidate_pool"]),
                                pages=1, sort="updated", order="desc")
        # Stable pseudo-randomization avoids repeatedly selecting the same top-ranked results.
        import random
        random.Random(today).shuffle(pool)
        sent = 0
        for item in pool:
            if sent >= cfg["historical_daily_limit"]:
                break
            if store.seen(item["number"]) or item.get("pull_request"):
                continue
            try:
                bundle = gh.issue_bundle(item)
                ev = evaluate(bundle, cfg)
                if ev["reject"] or ev["score"] < cfg["min_score_historical"]:
                    store.record(item["number"], {
                        "title": item.get("title"), "url": item.get("html_url"),
                        "source": "historical", "filtered": True, "score": ev["score"]
                    })
                    continue
                if ev["availability"] == "claimed":
                    continue
                tg.send_issue(bundle["issue"], ev, "OLDER ISSUE")
                store.record(item["number"], {
                    "title": item.get("title"), "url": item.get("html_url"),
                    "source": "historical", "score": ev["score"], "decision": "pending",
                    "category": [c["name"] for c in ev["categories"]]
                })
                sent += 1
            except Exception as exc:
                print(f"Failed evaluating historical issue #{item.get('number')}: {exc}")
        store.state["last_historical_day"] = today

    # Weekly digest: send once per ISO week (Monday-based).
    iso_year, iso_week, _ = now.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    if store.state.get("last_weekly_digest") != week_key and now.weekday() == 0:
        all_issues = store.state.get("issues", {})
        counts = {}
        for record in all_issues.values():
            stage = record.get("stage") or record.get("decision") or "untriaged"
            counts[stage] = counts.get(stage, 0) + 1
        lines = [f"{key}: {value}" for key, value in sorted(counts.items())]
        tg.send_text("<b>Weekly LLVM contribution summary</b>\\n" +
                     ("\\n".join(lines) if lines else "No tracked issues yet."))
        store.state["last_weekly_digest"] = week_key

    store.save()
