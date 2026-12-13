#!/bin/sh
# Create a disposable local source repository outside the pybarge checkout.
set -eu
repo=$(mktemp -d /tmp/pybarge-clock.XXXXXXXX)
git init -q -b stable "$repo"
git -C "$repo" config user.name "Clock Demo"
git -C "$repo" config user.email "demo@example.invalid"
cp "$(dirname "$0")/clock.sh" "$repo/clock.sh"

# The preview branch also prints the calendar date.
cd "$repo"
git add clock.sh
git commit -qm "Display the time"
git switch -qc preview
sed -i 's/%H:%M:%S/%F %H:%M:%S/' clock.sh
git commit -qam "Show the date before the time"
pwd
