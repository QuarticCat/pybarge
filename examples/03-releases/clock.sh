#!/bin/sh
# The demo application owns its lifecycle in the current working directory.
set -eu

# A running clock holds the lock and publishes at least once every five seconds.
healthy() {
    [ -s time.txt ] && [ -n "$(find time.txt -mmin -1 -print)" ] || return 1
    if flock -n -E 75 clock.lock true; then
        return 1
    else
        [ "$?" = 75 ]
    fi
}

# Let the worker finish its current tick before releasing its files.
stop() {
    rm -f enabled
    flock -w 10 clock.lock true
    rm -f running
}

case "$1" in
    serve)
        while [ -f enabled ]; do
            TZ="$2" date '+%H:%M:%S' > time.tmp
            mv time.tmp time.txt
            sleep "$3"
        done
        ;;
    status)
        healthy
        ;;
    stop)
        if [ -f enabled ] || [ -f running ]; then
            stop
            echo changed
        fi
        ;;
    start)
        # Compare the installed code and settings with the last successful start.
        settings="$(dirname "$0")/zone"
        zone=$(cat "$settings")
        revision="$(sha256sum "$0" "$settings") $2"
        if [ -f enabled ] && [ -f running ] && [ "$(cat running)" = "$revision" ] && healthy; then
            exit 0
        fi

        # Start with fresh output and wait for the worker to report readiness.
        stop
        rm -f time.txt
        touch enabled
        nohup flock -n clock.lock sh "$0" serve "$zone" "$2" >clock.log 2>&1 </dev/null &
        for attempt in 1 2 3 4 5; do
            if healthy; then
                printf '%s\n' "$revision" > running
                echo changed
                exit 0
            fi
            sleep 1
        done

        # Leave diagnostic output for the operator.
        tail -n 5 clock.log >&2
        exit 1
        ;;
    *)
        echo 'Usage: sh clock.sh start SECONDS | status | stop' >&2
        exit 2
        ;;
esac
