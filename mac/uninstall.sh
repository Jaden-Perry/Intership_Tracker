#!/bin/bash
# Removes the Mac checker, including the saved email key.
LABEL="com.internshiptracker.workday"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -rf "$HOME/.internship-tracker-mac"
echo "Removed."
