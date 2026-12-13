#!/bin/sh
# Publish the local time until the controller requests a graceful stop.
set -eu
TZ=$(cat zone)
export TZ
while [ -f enabled ]; do
    date '+%H:%M:%S' > time.tmp
    mv time.tmp time.txt
    sleep "$1"
done
