"""Read the Workday firms from the user's Mac.

Workday rate-limits GitHub's servers (HTTP 429) but not a home connection, so
this runs twice a day from a private clone in ~/.internship-tracker-mac, emails
new postings, and pushes data/local_reads.json for the hourly job to merge.

Usage: local_workday.py [--dry-run | --test-email]
  --dry-run     read and report only: no git, no email, nothing written
  --test-email  send one test email to confirm the key works
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME_DIR = REPO.parent
ENV_PATH = HOME_DIR / "env"
SENT_PATH = HOME_DIR / "sent.json"
# setup.sh creates this next to its private clone. Without it we never touch git,
# so running this from a working copy can't discard anyone's changes.
MARKER = HOME_DIR / ".dedicated-clone"


def log(message: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}", flush=True)


def git(*args: str, check: bool = True) -> int:
    return subprocess.run(["git", "-C", str(REPO), *args], check=check).returncode


def load_env() -> None:
    if not ENV_PATH.exists():
        return
    for line in ENV_PATH.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep:
            os.environ[key.strip()] = value.strip()


def sync() -> None:
    """Match GitHub exactly. Retries because Wi-Fi may lag behind waking up."""
    for attempt in range(5):
        if git("fetch", "-q", "origin", "main", check=False) == 0:
            break
        time.sleep(30)
    else:
        raise SystemExit("Couldn't reach GitHub; will try again next time.")
    git("reset", "-q", "--hard", "origin/main")


def publish() -> None:
    git("add", "data/local_reads.json")
    git("-c", "user.name=internship-tracker-mac", "-c", "user.email=actions@users.noreply.github.com",
        "commit", "-q", "-m", "Workday check from Mac [skip ci]")
    for _ in range(5):
        if git("push", "-q", "origin", "HEAD:main", check=False) == 0:
            return
        git("pull", "-q", "--rebase", "origin", "main")
    raise SystemExit("Couldn't push to GitHub; will try again next time.")


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    load_env()

    if "--test-email" in sys.argv:
        from emailer import send_alerts
        send_alerts([{"firm": "Internship Tracker", "title": "Test: your Mac checker is set up",
                      "status": "unknown", "status_label": "Test",
                      "url": "https://jaden-perry.github.io/Intership_Tracker/"}])
        log("Test email sent.")
        return

    if not dry_run:
        if not MARKER.exists():
            raise SystemExit("Run this through mac/setup.sh, or use --dry-run.")
        sync()

    # Imported after sync() so each run uses the latest filters and firm list.
    import check_postings as cp
    from emailer import send_alerts
    from fetchers import fetch_for_firm

    firms = [f for f in cp.load_json(cp.CONFIG_PATH, []) if cp.is_workday(f)]
    seen = cp.load_json(cp.STATE_PATH, {"seen": {}})["seen"]
    reads = cp.load_json(cp.LOCAL_READS_PATH, {})
    sent = set(cp.load_json(SENT_PATH, []))

    new, read_count = {}, 0
    for firm in firms:
        try:
            result = fetch_for_firm(firm["fetch"])
        except Exception as e:
            log(f"{firm['name']}: not read ({str(e)[:100]})")
            continue
        read_count += 1
        run_time = cp.now_iso()
        entries = cp.build_entries(firm, result.candidates, run_time)
        reads[firm["id"]] = {"checked_at": run_time, "complete": not result.low_confidence, "postings": entries}
        new.update({pid: e for pid, e in entries.items() if pid not in seen and pid not in sent})

    log(f"Read {read_count} of {len(firms)} Workday firms; {len(new)} new posting(s).")
    if not read_count:
        raise SystemExit("Nothing could be read; will try again next time.")
    if dry_run:
        for e in new.values():
            log(f"  would email: {e['firm']} | {e['title']} | {e['status']}")
        return

    if new:
        send_alerts([{**e, "status_label": cp.STATUS_LABELS.get(e["status"], e["status"])} for e in new.values()])
        # Recorded before pushing, so a failed push can't cause a repeat email.
        cp.save_json(SENT_PATH, sorted(sent | set(new)))
    cp.save_json(cp.LOCAL_READS_PATH, reads)
    publish()
    log("Done.")


if __name__ == "__main__":
    main()
