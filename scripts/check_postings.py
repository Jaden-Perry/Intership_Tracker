"""Hourly job: check every tracked firm's careers page for new postings,
diff against the last known state, email alerts for anything new, and
regenerate the dashboard's data file.

Usage: python check_postings.py
Env vars (only required if there's something new to email about):
    RESEND_API_KEY, ALERT_EMAIL, ALERT_FROM_EMAIL (optional)
"""
import hashlib
import json
import re
import sys
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from classify import classify, is_candidate, is_non_us_location, is_full_time_role, is_graduate_level, is_engineering_role, is_equity_research
from emailer import send_alerts
from fetchers import fetch_for_firm, close_browser

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "firms.json"
TRACKED_PROGRAMS_PATH = ROOT / "config" / "tracked_programs.json"
STATE_PATH = ROOT / "data" / "state.json"
DASHBOARD_PATH = ROOT / "docs" / "dashboard.json"
# Written only by scripts/local_workday.py (the user's Mac), read only here.
LOCAL_READS_PATH = ROOT / "data" / "local_reads.json"
LOCAL_FRESH_HOURS = 36

STATUS_LABELS = {
    "open_now": "Open to me now",
    "not_yet_eligible": "Not yet eligible (junior seat)",
    "unknown": "Needs review",
}


# Workday throttles GitHub's servers (HTTP 429) when every Workday firm is read
# every hour, so each run reads only a few of them, least recently tried first.
# With ~19 Workday firms each comes up about every 4 hours (at hourly runs).
WORKDAY_FIRMS_PER_RUN = 5


def is_workday(firm: dict) -> bool:
    return firm["fetch"]["type"] == "workday_api"


def pick_workday_batch(firms: list, last_attempt: dict) -> set:
    workday = [f for f in firms if is_workday(f)]
    workday.sort(key=lambda f: last_attempt.get(f["id"], ""))  # never tried first
    return {f["id"] for f in workday[:WORKDAY_FIRMS_PER_RUN]}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Some ATS platforms embed a fresh random per-request/session token directly
# in every URL on every page load (observed on Evercore's Oleeo/tal.net board:
# a "/xf-<12 hex chars>/" segment that differs on every single fetch even for
# the exact same posting). Left alone, that makes every scrape look "new"
# forever, since the dedup id is derived from the URL. Strip known volatile
# patterns before hashing so the id is stable across runs.
_VOLATILE_URL_SEGMENT_RE = re.compile(r"/xf-[0-9a-f]{8,}(?=/)")


def normalize_url_for_id(url: str) -> str:
    return _VOLATILE_URL_SEGMENT_RE.sub("", url)


def posting_id(firm_id: str, url: str) -> str:
    return hashlib.sha1(f"{firm_id}|{normalize_url_for_id(url)}".encode()).hexdigest()[:16]


def location_text(title: str, url: str, location: str = "") -> str:
    """Title plus the URL path with separators turned into spaces. Workday
    puts the job's location only in the URL (".../job/Mumbai-India/..."), so
    checking the title alone let non-US roles through."""
    path = urlparse(url).path.replace("-", " ").replace("_", " ").replace("/", " ")
    return f"{title} {path} {location}"


def load_json(path: Path, default):
    if not path.exists():
        return default
    with open(path) as f:
        return json.load(f)


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2, default=str)
        f.write("\n")


def build_entries(firm: dict, candidates: list, run_time: str) -> dict:
    """Filter a firm's raw listings down to the ones the user wants, keyed by id."""
    entries = {}
    for cand in candidates:
        if not is_candidate(cand["title"]):
            continue  # e.g. unrelated full-time roles on a general job board
        if is_full_time_role(cand["title"]):
            continue  # e.g. "Manager, Performance Insights" matching bare "insight"
        if is_engineering_role(cand["title"]):
            continue  # user doesn't want engineering/IT roles
        if is_graduate_level(cand["title"], firm.get("summer_associate_is_graduate", False)):
            continue  # MBA/JD programs (incl. "Summer Associate"): not for an undergrad
        if is_non_us_location(location_text(cand["title"], cand["url"], cand.get("location", ""))):
            continue  # user only wants US postings
        pid = posting_id(firm["id"], cand["url"])
        status = classify(cand["title"])
        if firm.get("info_page_source"):
            # Links here are program info pages / job-board homepages, not
            # individual postings, so we can't claim anything is open.
            status = "unknown"
        entries[pid] = {
            "id": pid,
            "firm": firm["name"],
            "firm_id": firm["id"],
            "category": firm["category"],
            "title": cand["title"],
            "url": cand["url"],
            "status": status,
            "track": "equity_research" if is_equity_research(cand["title"]) else None,
            "first_seen": run_time,
            "last_seen": run_time,
            "currently_listed": True,
        }
    return entries


def apply_local_reads(state: dict, local_reads: dict, active_firm_ids: set) -> None:
    """Fold in what the Mac job read since the last run. Postings it found are
    already emailed, so adding them to "seen" here also stops a second email."""
    seen = state["seen"]
    applied = state.setdefault("local_applied", {})
    for firm_id, read in local_reads.items():
        checked_at = read["checked_at"]
        if firm_id not in active_firm_ids or checked_at <= applied.get(firm_id, ""):
            continue
        for pid, entry in read["postings"].items():
            old = seen.get(pid)
            if old is None:
                seen[pid] = dict(entry)
            elif old["last_seen"] < checked_at:
                old.update(last_seen=checked_at, currently_listed=True,
                           status=entry["status"], track=entry["track"])
        if read["complete"]:
            for pid, old in seen.items():
                if old["firm_id"] == firm_id and pid not in read["postings"] and old["last_seen"] < checked_at:
                    old["currently_listed"] = False
        applied[firm_id] = checked_at


def main():
    firms = load_json(CONFIG_PATH, [])
    tracked_programs = load_json(TRACKED_PROGRAMS_PATH, [])
    state = load_json(STATE_PATH, {"seen": {}})
    seen = state.setdefault("seen", {})

    # Firms removed from config (e.g. private equity) shouldn't linger on the
    # dashboard: nothing would ever mark their postings delisted.
    active_firm_ids = {f["id"] for f in firms}
    for pid in [p for p, e in seen.items() if e["firm_id"] not in active_firm_ids]:
        del seen[pid]

    local_reads = load_json(LOCAL_READS_PATH, {})
    apply_local_reads(state, local_reads, active_firm_ids)

    run_time = now_iso()
    new_postings = []
    firm_status = []
    unverified_firm_ids = set()  # firms we couldn't read cleanly this run
    last_attempt = state.setdefault("workday_last_attempt", {})
    workday_batch = pick_workday_batch(firms, last_attempt)
    previous_status = {s["firm"]: s for s in state.get("firm_status", [])}

    for firm in firms:
        firm_id, name, category = firm["id"], firm["name"], firm["category"]
        if is_workday(firm):
            if firm_id not in workday_batch and name in previous_status:
                # Not this firm's turn: carry its last result forward untouched.
                previous = previous_status[name]
                firm_status.append(previous)
                if previous["status"] in ("error", "low_confidence"):
                    unverified_firm_ids.add(firm_id)
                continue
            last_attempt[firm_id] = run_time

        result = None
        error = None
        try:
            result = fetch_for_firm(firm["fetch"])
        except Exception as e:
            error = str(e)

        if error:
            firm_status.append({"firm": name, "status": "error", "detail": error, "checked_at": run_time})
            unverified_firm_ids.add(firm_id)
            continue

        if result.low_confidence:
            unverified_firm_ids.add(firm_id)
            firm_status.append({
                "firm": name, "status": "low_confidence",
                "detail": result.note or "Page returned little content — scrape may be incomplete; verify config/firms.json URL.",
                "checked_at": run_time,
            })
        else:
            firm_status.append({"firm": name, "status": "ok", "checked_at": run_time})

        if firm.get("known_blind_spot") and firm_status[-1]["status"] == "ok":
            # We read *a* page for this firm, but not the real job board.
            firm_status[-1] = {"firm": name, "status": "limited", "detail": firm["known_blind_spot"], "checked_at": run_time}

        entries = build_entries(firm, result.candidates, run_time)
        current_ids = set(entries)
        for pid, entry in entries.items():
            existing = seen.get(pid)
            if existing is None:
                seen[pid] = entry
                status = entry["status"]
                new_postings.append({**entry, "status_label": STATUS_LABELS.get(status, status)})
            else:
                existing["last_seen"] = run_time
                existing["currently_listed"] = True
                existing["status"] = entry["status"]  # re-classify in case title text changed
                existing["track"] = entry["track"]

        # Anything belonging to this firm not seen in this successful fetch is delisted.
        # A low-confidence read (e.g. a bot-check page instead of the job list)
        # proves nothing about what's still posted, so keep the last-known state
        # rather than wiping the firm's postings.
        if not result.low_confidence:
            for pid, entry in seen.items():
                if entry["firm_id"] == firm_id and pid not in current_ids:
                    entry["currently_listed"] = False

    close_browser()

    state["last_run"] = run_time
    state["firm_status"] = firm_status
    save_json(STATE_PATH, state)

    # A firm GitHub couldn't read is still covered if the Mac read it recently.
    # (Dashboard only; state keeps GitHub's own result.)
    fresh_after = (datetime.now(timezone.utc) - timedelta(hours=LOCAL_FRESH_HOURS)).isoformat(timespec="seconds")
    firm_ids_by_name = {f["name"]: f["id"] for f in firms}
    shown_status = []
    for status in firm_status:
        firm_id = firm_ids_by_name.get(status["firm"])
        read = local_reads.get(firm_id)
        if (status["status"] in ("error", "low_confidence") and read
                and read["complete"] and read["checked_at"] > fresh_after):
            status = {"firm": status["firm"], "status": "ok", "detail": "Checked from your Mac",
                      "checked_at": read["checked_at"]}
            unverified_firm_ids.discard(firm_id)
        shown_status.append(status)

    # Build dashboard buckets
    open_now = [{**e, "unverified": e["firm_id"] in unverified_firm_ids} for e in seen.values() if e["currently_listed"] and e["status"] == "open_now"]
    not_yet_eligible = [{**e, "unverified": e["firm_id"] in unverified_firm_ids} for e in seen.values() if e["currently_listed"] and e["status"] == "not_yet_eligible"]
    needs_review = [{**e, "unverified": e["firm_id"] in unverified_firm_ids} for e in seen.values() if e["currently_listed"] and e["status"] == "unknown"]

    detected_program_keys = {(e["firm_id"]) for e in open_now}
    opens_soon = [
        p for p in tracked_programs
        if not any(e["firm_id"] == p["firm_id"] and p["program_keyword"].lower() in e["title"].lower() for e in open_now)
    ]

    for bucket in (open_now, not_yet_eligible, needs_review):
        bucket.sort(key=lambda e: e["first_seen"], reverse=True)

    dashboard = {
        "generated_at": run_time,
        "open_now": open_now,
        "opens_soon": opens_soon,
        "not_yet_eligible": not_yet_eligible,
        "needs_review": needs_review,
        "firm_status": shown_status,
    }
    save_json(DASHBOARD_PATH, dashboard)

    if new_postings:
        for p in new_postings:
            p["status_label"] = STATUS_LABELS.get(p["status"], p["status"])
        send_alerts(new_postings)
        print(f"Sent alert for {len(new_postings)} new posting(s).")
    else:
        print("No new postings.")

    error_firms = [f for f in firm_status if f["status"] == "error"]
    if error_firms:
        print(f"WARNING: {len(error_firms)} firm(s) failed to fetch:", file=sys.stderr)
        for f in error_firms:
            print(f"  - {f['firm']}: {f['detail']}", file=sys.stderr)


if __name__ == "__main__":
    main()
