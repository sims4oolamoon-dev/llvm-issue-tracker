import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dateutil.parser import isoparse
from .evaluator import evaluate
from .telegram import escape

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


def local_now(cfg):
    tz_name = cfg.get("timezone", "Europe/Berlin")
    return datetime.now(ZoneInfo(tz_name))


def _check_batch_completion(telegram, store, batch_id):
    if not batch_id:
        return
    announced = store.state.setdefault("announced_batches", [])
    if batch_id in announced:
        return

    batch_items = [
        (num, rec)
        for num, rec in store.state.get("issues", {}).items()
        if rec.get("batch_id") == batch_id
    ]
    if not batch_items:
        return
    if any(rec.get("decision") in (None, "pending") for _, rec in batch_items):
        return

    announced.append(batch_id)
    if len(announced) > 60:
        del announced[:-60]

    counts = {"interested": 0, "later": 0, "skip": 0, "taken": 0}
    interested_lines = []
    for num, rec in batch_items:
        dec = rec.get("decision", "skip")
        counts[dec] = counts.get(dec, 0) + 1
        if dec == "interested":
            title = escape(rec.get("title", "(untitled)"))
            url = rec.get("url", "")
            gfi_tag = "🌱 " if rec.get("is_good_first_issue") else ""
            interested_lines.append(f"• {gfi_tag}<a href=\"{url}\">#{num}</a> {title}")

    lines = [
        f"📋 <b>Batch Triage Complete ({len(batch_items)}/{len(batch_items)})</b>",
        f"✅ Interested: {counts.get('interested', 0)} | "
        f"💤 Later: {counts.get('later', 0)} | "
        f"⏭️ Skipped: {counts.get('skip', 0)} | "
        f"👤 Taken: {counts.get('taken', 0)}",
    ]
    if interested_lines:
        lines.append("\n<b>Saved to your backlog:</b>")
        lines.extend(interested_lines)
    telegram.send_text("\n".join(lines))


def process_updates(telegram, store, cfg):
    offset = int(store.state.get("last_telegram_update_id", 0)) + 1
    updates = telegram.updates(offset)
    snooze_days = int(cfg.get("later_snooze_days", 7))
    touched_batches = set()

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
                    badge = "✅ Interested"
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
                    badge = "⏭️ Skipped"
                elif decision == "taken":
                    store.set_decision(number, "taken")
                    msg = f"Issue #{number} marked as taken."
                    badge = "👤 Marked Taken"
                else:
                    telegram.answer_callback(callback["id"], "Unknown action.")
                    continue

                rec = store.state.get("issues", {}).get(str(number), {})
                if rec.get("batch_id"):
                    touched_batches.add(rec["batch_id"])

                telegram.answer_callback(callback["id"], msg)
                message_id = callback.get("message", {}).get("message_id")
                if message_id:
                    telegram.update_decision_markup(
                        message_id,
                        badge,
                        issue_url=rec.get("url"),
                        number=number,
                    )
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
                f"#{n}: {escape(v.get('title', '(title unavailable)'))} — {v.get('stage', v.get('decision'))}"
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

    for batch_id in touched_batches:
        _check_batch_completion(telegram, store, batch_id)

    store.save()


def _resurface_snoozed(cfg, gh, tg, store, now_utc, today_local):
    for num_str, rec in list(store.state.get("issues", {}).items()):
        if rec.get("decision") != "later" or not rec.get("snoozed_until"):
            continue
        if isoparse(rec["snoozed_until"]) > now_utc:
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
                "is_good_first_issue": ev["is_good_first_issue"],
                "is_task_type": ev["is_task_type"],
                "category": [c["name"] for c in ev["categories"]],
                "category_keys": [c["key"] for c in ev["categories"]],
                "resurfaced_local_date": today_local,
            })
        except Exception as exc:
            print(f"Failed resurfacing snoozed issue #{num_str}: {exc}")


def _send_daily_wrapup_if_due(cfg, tg, store, now_local):
    summary_hour = int(cfg.get("daily_summary_hour", 23))
    today_local = now_local.strftime("%Y-%m-%d")
    if now_local.hour < summary_hour:
        return
    if store.state.get("last_daily_summary_day") == today_local:
        return

    new_today = [
        rec
        for rec in store.state.get("issues", {}).values()
        if not rec.get("filtered")
        and rec.get("source") == "new"
        and rec.get("sent_local_date") == today_local
    ]

    date_label = f"{now_local.day} {now_local.strftime('%b %Y')}"
    if not new_today:
        tg.send_text(f"🌙 <b>Daily Wrap-up ({date_label})</b>\nToday no new issues matched your filters.")
    else:
        gfi_count = sum(1 for r in new_today if r.get("is_good_first_issue"))
        task_count = sum(1 for r in new_today if r.get("is_task_type"))
        area_lines = []
        for key, cat in cfg.get("categories", {}).items():
            cnt = sum(1 for r in new_today if key in (r.get("category_keys") or []))
            emoji = cat.get("emoji", "📦")
            area_lines.append(f"• {emoji} {escape(cat['display'])}: <b>{cnt}</b>")

        header = (
            f"🌙 <b>Daily Wrap-up ({date_label})</b>\n"
            f"<b>{len(new_today)}</b> new issue{'s' if len(new_today) != 1 else ''} today "
            f"(<b>{gfi_count}</b> 🌱 Good First Issue{'s' if gfi_count != 1 else ''}, "
            f"<b>{task_count}</b> 📌 Task{'s' if task_count != 1 else ''})\n\n"
        )
        tg.send_text(header + "\n".join(area_lines))

    store.state["last_daily_summary_day"] = today_local


def _discover_new_good_first_issues(cfg, gh, tg, store, since, today_local, batch_id):
    since_str = since.strftime("%Y-%m-%dT%H:%M:%S")
    gfi_label = cfg.get("good_first_issue_search_label", "good first issue")
    repo = cfg["repository"]

    # Catch both newly created GFIs and existing issues newly labeled as GFI.
    created_q = f'repo:{repo} is:issue is:open label:"{gfi_label}" created:>={since_str}'
    updated_q = f'repo:{repo} is:issue is:open label:"{gfi_label}" updated:>={since_str}'

    seen_in_run = set()
    candidates = []
    for query in (created_q, updated_q):
        for item in gh.search_issues(query, per_page=100, pages=2, sort="created", order="desc"):
            num = item["number"]
            if num not in seen_in_run:
                seen_in_run.add(num)
                candidates.append(item)

    for item in candidates:
        number = item["number"]
        if item.get("pull_request") or store.was_sent(number):
            continue
        try:
            bundle = gh.issue_bundle(item)
            ev = evaluate(bundle, cfg)
            if ev["reject"] or not ev["is_good_first_issue"]:
                continue
            if ev["availability"] == "claimed":
                continue
            tg.send_issue(bundle["issue"], ev, "NEW ISSUE")
            store.record(number, {
                "title": item.get("title"),
                "url": item.get("html_url"),
                "source": "new",
                "filtered": False,
                "score": ev["score"],
                "decision": "pending",
                "batch_id": batch_id,
                "sent_local_date": today_local,
                "is_good_first_issue": True,
                "is_task_type": ev["is_task_type"],
                "category": [c["name"] for c in ev["categories"]],
                "category_keys": [c["key"] for c in ev["categories"]],
            })
        except Exception as exc:
            print(f"Failed evaluating new Good First Issue #{number}: {exc}")


def _discover_new_task_issues(cfg, gh, tg, store, since, today_local, batch_id):
    since_str = since.strftime("%Y-%m-%dT%H:%M:%S")
    repo = cfg["repository"]
    require_task = cfg.get("require_task_type_for_new", True)
    require_score = cfg.get("new_task_require_score", True)

    type_clause = "type:Task " if require_task else ""
    query = f"repo:{repo} is:issue is:open {type_clause}created:>={since_str}"
    candidates = gh.search_issues(query, per_page=100, pages=2, sort="created", order="desc")

    for item in candidates:
        number = item["number"]
        if item.get("pull_request") or store.seen(number):
            continue
        try:
            bundle = gh.issue_bundle(item)
            ev = evaluate(bundle, cfg)
            if ev["reject"]:
                store.record(number, {
                    "title": item.get("title"),
                    "url": item.get("html_url"),
                    "source": "new",
                    "filtered": True,
                    "score": ev["score"],
                })
                continue
            if require_task and not ev["is_task_type"]:
                store.record(number, {
                    "title": item.get("title"),
                    "url": item.get("html_url"),
                    "source": "new",
                    "filtered": True,
                    "score": ev["score"],
                })
                continue
            if require_score and ev["score"] < cfg["min_score_new"]:
                store.record(number, {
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
            store.record(number, {
                "title": item.get("title"),
                "url": item.get("html_url"),
                "source": "new",
                "filtered": False,
                "score": ev["score"],
                "decision": "pending",
                "batch_id": batch_id,
                "sent_local_date": today_local,
                "is_good_first_issue": ev["is_good_first_issue"],
                "is_task_type": ev["is_task_type"],
                "category": [c["name"] for c in ev["categories"]],
                "category_keys": [c["key"] for c in ev["categories"]],
            })
        except Exception as exc:
            print(f"Failed evaluating new Task issue #{number}: {exc}")


def run_discovery(cfg, gh, tg, store, force=False):
    now_utc = datetime.now(timezone.utc)
    now_local = local_now(cfg)
    today_local = now_local.strftime("%Y-%m-%d")

    _resurface_snoozed(cfg, gh, tg, store, now_utc, today_local)

    last_scan = store.state.get("last_new_scan")
    due = force or not last_scan or (
        now_utc - isoparse(last_scan) >= timedelta(minutes=cfg["scan_interval_minutes"])
    )

    if due:
        if cfg.get("bootstrap_mode", False) and not last_scan:
            store.state["last_new_scan"] = iso(now_utc)
        else:
            since = isoparse(last_scan) if last_scan else now_utc - timedelta(minutes=cfg["scan_interval_minutes"])
            new_batch_id = f"{today_local}:new:{now_utc.strftime('%H%M')}"
            # 1) Send ALL new Good First Issues first (deduplicated via store.was_sent).
            _discover_new_good_first_issues(cfg, gh, tg, store, since, today_local, new_batch_id)
            # 2) Send new issues with type "Task".
            _discover_new_task_issues(cfg, gh, tg, store, since, today_local, new_batch_id)
            store.state["last_new_scan"] = iso(now_utc)

    if store.state.get("last_historical_day") != today_local:
        oldest = (now_utc - timedelta(days=cfg["historical_lookback_days"])).date().isoformat()
        newest = (now_utc - timedelta(days=cfg["historical_min_age_days"])).date().isoformat()
        require_task_hist = cfg.get("require_task_type_historical", True)
        extra_filter = (cfg.get("historical_query_filter") or "").strip()
        if require_task_hist and "type:task" not in extra_filter.lower():
            extra_filter = f"type:Task {extra_filter}".strip()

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
        random.Random(today_local).shuffle(pool)
        hist_batch_id = f"{today_local}:historical"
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
                if require_task_hist and not ev["is_task_type"]:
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
                    "filtered": False,
                    "score": ev["score"],
                    "decision": "pending",
                    "batch_id": hist_batch_id,
                    "sent_local_date": today_local,
                    "is_good_first_issue": ev["is_good_first_issue"],
                    "is_task_type": ev["is_task_type"],
                    "category": [c["name"] for c in ev["categories"]],
                    "category_keys": [c["key"] for c in ev["categories"]],
                })
                sent += 1
            except Exception as exc:
                print(f"Failed evaluating historical issue #{item.get('number')}: {exc}")
        store.state["last_historical_day"] = today_local

    _send_daily_wrapup_if_due(cfg, tg, store, now_local)

    iso_year, iso_week, _ = now_local.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    if store.state.get("last_weekly_digest") != week_key and now_local.weekday() == 0:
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
