#!/bin/sh
# Shared by every Airbox script: paths, lock, log, JSON and state. Source it
# and call ab_init before anything else.
#
# The scripts run under the firmware's BusyBox 1.25 ash. Its arithmetic has 32
# bits, and it has no "command", $RANDOM, od, stat, timeout, setsid, mkfifo or
# mktemp; some models have no sha256sum either.

ab_init() {
    # Only the firmware's commands: Entware's, when it is installed, differ.
    export PATH="${AIRBOX_PATH:-/sbin:/bin:/usr/sbin:/usr/bin:/koolshare/bin}"
    export LC_ALL=C
    KSROOT=${AIRBOX_ROOT:-/koolshare}
    RUN=${AIRBOX_RUN:-/var/run/airbox}
    WEB=${AIRBOX_WEB:-/tmp/upload}
    PROC=${AIRBOX_PROC:-/proc}
    DATA=$KSROOT/airbox
    CONF=$KSROOT/configs/airbox
    AB_LOG_MAX=${AIRBOX_LOG_MAX:-262144}
    AB_TASK=${AB_TASK:-0}
    AB_LOCKED=0
    export RUN DATA
    umask 077
    # RUN holds copies of the configs. One that somebody else made, or a link,
    # is never used and its permissions stay as they are.
    [ -d "$RUN" ] || { mkdir -p "$RUN" && chmod 700 "$RUN"; } 2>/dev/null
    [ -d "$RUN" ] && [ ! -L "$RUN" ] && [ -O "$RUN" ] || return 1
    [ -f "$RUN/log.gen" ] || date +%s >"$RUN/log.gen"
}

# One operation at a time. Programs that outlive it must close descriptor 9.
ab_lock() {
    [ "$AB_LOCKED" = 0 ] || return 0
    exec 9>"$RUN/lock" || return 1
    flock -n 9 || { exec 9>&-; return 1; }
    AB_LOCKED=1
}

ab_lock_wait() {
    local left=$1
    until ab_lock; do
        [ "$left" -gt 0 ] || return 1
        left=$((left - 1))
        sleep 1
    done
}

ab_unlock() {
    [ "$AB_LOCKED" = 1 ] || return 0
    exec 9>&-
    AB_LOCKED=0
}

# Runs CODE in the background. It gets a shell of its own, because a subshell
# would keep the caller's pipe open, and with it the page's request.
ab_later() { sh -c "$@" </dev/null >/dev/null 2>&1 9>&- & }

# Writes FILE through to the storage, so that a power cut right after it takes
# the place of another file cannot leave it empty. Fails when the storage
# reports an error. Without the fsync command, a sync does it.
ab_flush() {
    fsync "$1" 2>/dev/null
    case $? in 0) ;; 127) sync;; *) return 1;; esac
}

# The log: "time<TAB>kind<TAB>text" lines. Kind is c for the core's output and
# i, w or e for the plugin's own. Every line opens the file anew, so it may be
# replaced at any time. The number in log.gen changes then, and also with a
# reboot, and tells the page to read the log from the start.
ab_log() {
    local kind text=$2
    case $1 in info) kind=i;; warn) kind=w;; *) kind=e;; esac
    ab_one_line "$text"; text=$AB_LINE
    printf '%s\t%s\t%s\n' "$(date +%s)" "$kind" "$text" >>"$RUN/log"
    [ "$kind" != e ] || logger -t Airbox "$text"
    [ "$(wc -c <"$RUN/log")" -le "$AB_LOG_MAX" ] || ab_log_trim
}

ab_log_trim() { sh -c "$AB_TRIM" sh "$RUN/log" $((AB_LOG_MAX / 2)); }

ab_log_new() { echo $(($(cat "$RUN/log.gen") + 1)) >"$RUN/log.gen.new" && mv -f "$RUN/log.gen.new" "$RUN/log.gen"; }

# Keeps the last BYTES of FILE, without the line that cuts in two.
AB_TRIM='tail -c "$2" "$1" | sed 1d >"$1.new" && mv -f "$1.new" "$1" &&
    echo $(($(cat "$1.gen") + 1)) >"$1.gen.new" && mv -f "$1.gen.new" "$1.gen"'

# Writes the core's output from stdin to the log, without empty lines and the
# core's own time, and with NAME for the copy of the config that it runs, until
# the line END.
# Two files tell the guard how the start went: "started", and "fatal" with the
# reason for an exit; as in ab_check, it is cut to a length that fits into an
# answer, and an outdated option is in the line before the last one. This ends
# a pipeline, and exec saves the shell that would wait there.
ab_logger() {
    AB_NAME=$1 exec awk -v run="$RUN" -v end="$2" -v trim="$AB_TRIM" -v max="$AB_LOG_MAX" '
        function trimmed() { system("sh -c \047" trim "\047 sh \047" log_file "\047 " int(max / 2)); size = int(max / 2) }
        function mark(name, text) { print text > (run "/" name); close(run "/" name) }
        BEGIN {
            log_file = run "/log"
            config = run "/config.json"
            while ((getline line < log_file) > 0) size += length(line) + 1
            close(log_file)
        }
        $0 == end { exit }
        $0 == "" { next }
        {
            sub(/^[+-][0-9][0-9][0-9][0-9] [0-9]+-[0-9]+-[0-9]+ [0-9:]+ /, "")
            if (match($0, /^[A-Z]+\[[0-9]+\] /)) $0 = substr($0, 1, index($0, "[") - 1) substr($0, RLENGTH)
            if (at = index($0, config)) $0 = substr($0, 1, at - 1) ENVIRON["AB_NAME"] substr($0, at + length(config))
            gsub(/\t/, " ")
            if (/^INFO sing-box started \(/) mark("started", "")
            if (/^ERROR /) error = substr($0, 7)
            if (/^FATAL /) mark("fatal", substr(/this feature, set environment variable/ && error != "" ? error : substr($0, 7), 1, 1000))
            line = systime() "\tc\t" $0
            print line >> log_file
            close(log_file)
            if ((size += length(line) + 1) > max) trimmed()
        }'
}

# Sets AB_LINE to TEXT on one line.
ab_one_line() {
    AB_LINE=$1
    case $1 in *[[:cntrl:]]*) AB_LINE=$(printf '%s' "$1" | tr '\n\t' '  ' | tr -d '[:cntrl:]');; esac
}

# Prints TEXT as a JSON string.
ab_quote() {
    case $1 in
        *[\"\\]*|*[[:cntrl:]]*)
            # The dot keeps a newline at the end of the text.
            printf '%s.' "$1" | awk '
                { gsub(/["\\]/, "\\\\&"); gsub(/\t/, "\\t"); gsub(/\r/, "\\r"); gsub(/[[:cntrl:]]/, " ")
                  if (NR > 1) text = text "\\n"; text = text $0 }
                END { printf "\"%s\"", substr(text, 1, length(text) - 1) }';;
        *) printf '"%s"' "$1";;
    esac
}

# Answers the page's request $ID, or prints when a person runs the script. The
# software center puts the answer inside a JSON string as it is.
ab_reply() {
    if [ -n "${ID:-}" ]; then
        printf '%s' "$1" | sed 's/["\\]/\\&/g' |
            curl --noproxy '*' -fsS --connect-timeout 2 --max-time 10 -X POST --data-binary @- "http://127.0.0.1:3030/_resp/$ID" >/dev/null 2>&1
    else
        printf '%s\n' "$1"
    fi
}

# Sets AB_UPTIME to the seconds since the boot. Unlike the time of day it does
# not jump when the router sets its clock.
ab_uptime() { IFS=. read -r AB_UPTIME _ <"$PROC/uptime"; }

# What the plugin is doing: "phase|since|reason|text".
ab_phase_set() {
    ab_one_line "${3:-}"
    ab_uptime
    printf '%s|%s|%s|%s\n' "$1" "$AB_UPTIME" "${2:-}" "$AB_LINE" >"$RUN/phase.new" && mv -f "$RUN/phase.new" "$RUN/phase"
}

ab_phase() {
    AB_PHASE=stopped AB_SINCE=0 AB_REASON= AB_TEXT=
    [ -f "$RUN/phase" ] || return 0
    IFS='|' read -r AB_PHASE AB_SINCE AB_REASON AB_TEXT <"$RUN/phase"
}

# The result of the latest operation, as one line of JSON for the page.
# EXTRA is a list of further JSON members.
ab_task() {
    local extra=${5:-}
    printf '{"id":"%s","kind":"%s","state":"%s","message":%s,"name":%s%s}\n' "$AB_TASK" "$1" "$2" \
        "$(ab_quote "${3:-}")" "$(ab_quote "${4:-}")" "${extra:+,$extra}" >"$RUN/task.new" && mv -f "$RUN/task.new" "$RUN/task"
}

# Prints the text that the page sent as base64url without padding.
ab_decode() {
    local text=$1
    case $text in ''|*[!A-Za-z0-9_-]*) return 1;; esac
    case $((${#text} % 4)) in 1) return 1;; 2) text=$text==;; 3) text=$text=;; esac
    printf '%s' "$text" | tr '_-' '/+' | base64 -d
}

# True when core A is newer than core B: "1.15.0-beta.4-r1" and the like.
ab_newer() {
    printf '%s\n%s\n' "$1" "$2" | awk '
        function key(v,   p, build, stage, pre) {
            build = 0; stage = 3; pre = 0
            if (match(v, /-r[0-9]+$/)) { build = substr(v, RSTART + 2); v = substr(v, 1, RSTART - 1) }
            if (match(v, /-(alpha|beta|rc)\.[0-9]+$/)) {
                split(substr(v, RSTART + 1), p, ".")
                stage = p[1] == "alpha" ? 0 : p[1] == "beta" ? 1 : 2; pre = p[2]; v = substr(v, 1, RSTART - 1)
            }
            split(v, p, ".")
            return sprintf("%05d.%05d.%05d.%d.%05d.%05d", p[1], p[2], p[3], stage, pre, build)
        }
        NR == 1 { a = key($0) } NR == 2 { b = key($0) } END { exit !(a > b) }'
}

# The firmware's view: a connected WAN, and a clock that has been set.
ab_wan_up() { [ "$(nvram get wan0_state_t)" = 2 ] || [ "$(nvram get wan1_state_t)" = 2 ]; }
ab_clock_set() { [ "$(nvram get ntp_ready)" = 1 ]; }
