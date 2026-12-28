#!/bin/bash
# Sets up the twice-daily Workday check on this Mac. Safe to run again.
set -euo pipefail

DIR="$HOME/.internship-tracker-mac"
LABEL="com.internshiptracker.workday"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

echo "1/5 Downloading a private copy of the tracker..."
mkdir -p "$DIR" "$HOME/Library/LaunchAgents"
# Kept outside Documents: macOS blocks background jobs from reading Documents.
[ -d "$DIR/repo/.git" ] || git clone -q https://github.com/Jaden-Perry/Intership_Tracker.git "$DIR/repo"
git -C "$DIR/repo" pull -q --rebase
touch "$DIR/.dedicated-clone"

echo "2/5 Installing what it needs (takes a minute)..."
[ -x "$DIR/venv/bin/python" ] || python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --disable-pip-version-check -r "$DIR/repo/requirements.txt"

echo "3/5 Email settings"
if [ ! -f "$DIR/env" ]; then
  read -r -s -p "  Paste your Resend key (nothing will show), then press Return: " key; echo
  case "$key" in re_*) ;; *) echo "  Resend keys start with re_. Run this again."; exit 1;; esac
  read -r -p "  Email address for alerts: " email
  (umask 077; printf 'RESEND_API_KEY=%s\nALERT_EMAIL=%s\n' "$key" "$email" > "$DIR/env")
fi
if ! "$DIR/venv/bin/python" -W ignore "$DIR/repo/scripts/local_workday.py" --test-email; then
  rm -f "$DIR/env"
  echo "  The test email failed, so those settings were removed. Run this again."; exit 1
fi

echo "4/5 Checking it can save to GitHub..."
git -C "$DIR/repo" push -q --dry-run origin HEAD:main

echo "5/5 Scheduling it for 9:30 AM and 5:30 PM..."
cat > "$PLIST" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$DIR/venv/bin/python</string>
    <string>-W</string><string>ignore</string>
    <string>$DIR/repo/scripts/local_workday.py</string>
  </array>
  <key>StartCalendarInterval</key><array>
    <dict><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Hour</key><integer>17</integer><key>Minute</key><integer>30</integer></dict>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$DIR/log.txt</string>
  <key>StandardErrorPath</key><string>$DIR/log.txt</string>
</dict></plist>
PLIST_END
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"

echo "Done. A first check is running now; it takes about 3 minutes."
