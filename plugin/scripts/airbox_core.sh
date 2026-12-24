#!/bin/sh
# Running the core: start, stop, switch, and recover from failures.
#
# The guard, "airbox_service run", starts the core and waits for its end. It
# takes every end for a failure, so whoever stops the core on purpose ends the
# guard first. Everybody but the guard holds the lock.

# The seconds that a start may take
AB_START_LIMIT=${AIRBOX_START_LIMIT:-180}
# The shell that becomes the core of the run $1, unless a stop has begun. It notes
# its number before it looks for the stop file. When it got no time until the
# stop was over, its run is no longer the present one. All of it is on one line:
# the shell's read of a command line ends at the first line's end.
AB_LAUNCH='{ read -r run <"$RUN/run"; } 2>/dev/null; [ "$run" = "$1" ] || exit 0; echo $$ >"$RUN/core"; [ -f "$RUN/stop" ] || exec "$0" run --disable-color -D "$DATA/work" -c "$RUN/config.json"'

ab_enabled() { [ "$(dbus get airbox_enable)" = 1 ]; }

# True when the core is meant to run: the switch is on, or a core is at work
# all the same, also while the switch cannot be read. A stop that was cut off
# leaves its note, whatever the guard wrote since.
ab_wanted() {
    ab_enabled && return 0
    [ ! -f "$RUN/stop" ] || return 1
    ab_phase
    case $AB_PHASE in stopped|gaveup|stopping) return 1;; esac
}

# Sets AB_PID to the process noted in RUN/NAME while its command line has TEXT.
# The shell's read leaves out the zero bytes between the words, so TEXT has no
# spaces between them. It names the program's job as well: the numbers of
# processes are used again, and the next one may belong to this plugin, too.
ab_process() {
    local line=
    AB_PID=
    [ -f "$RUN/$1" ] && read -r AB_PID <"$RUN/$1"
    [ -z "$AB_PID" ] || { read -r line <"/proc/$AB_PID/cmdline"; } 2>/dev/null
    case $line in *"$2"*) return 0;; esac
    AB_PID=
    return 1
}
ab_guard() { ab_process guard airbox_servicerun; }
ab_rechecker() { ab_process recheck airbox_servicerecheck; }
ab_core() { ab_process core "$DATA/core/sing-boxrun"; }
# The page's latest longer action, while it is at work.
ab_job() { ab_process job airbox_api; }

# Makes this process the one with the page's latest longer action, unless there
# is one at work. Of two that ask at the same moment only one gets it.
ab_claim() { (flock -n 8 && ! ab_job && echo $$ >"$RUN/job") 8>"$RUN/job.lock"; }

# Sets AB_ITEM to the latest action as the page gets it. The process writes the
# result before it ends, so one that is gone without a result was cut off.
ab_task_get() {
    local part='"state":"running","message":""' before
    AB_ITEM=null
    [ ! -f "$RUN/task" ] || read -r AB_ITEM <"$RUN/task"
    case $AB_ITEM in *"$part"*) ;; *) return 0;; esac
    if ! ab_job; then
        before=$AB_ITEM
        read -r AB_ITEM <"$RUN/task"
        [ "$AB_ITEM" = "$before" ] || return 0
        AB_ITEM="${AB_ITEM%%"$part"*}\"state\":\"failed\",\"message\":\"操作意外中断\"${AB_ITEM#*"$part"}"
        return 0
    fi
    case $AB_ITEM in *'"stage":"download"'*) [ ! -f "$RUN/new.core" ] || AB_ITEM="${AB_ITEM%\}},\"done\":$(($(wc -c <"$RUN/new.core")))}";; esac
}

# Prints the processes that have one of the TEXTS in their command line. An empty
# text means none, not all.
ab_processes() {
    local path line text
    for path in /proc/[0-9]*; do
        line=
        { read -r line <"$path/cmdline"; } 2>/dev/null
        for text; do
            [ -n "$text" ] || continue
            case $line in *"$text"*) echo "${path#/proc/}"; break;; esac
        done
    done
}

# Prints every process of the running core, and the shell that is just about to
# become the core (see AB_LAUNCH), noted or not: one that has seen that its run is
# the present one would note its number whenever it goes on, also in the place of
# the next core's. The noted one may become the core between the two looks, so it
# may be printed twice.
ab_cores() {
    local pid= line=
    ab_processes "$DATA/core/sing-boxrun" "$AB_LAUNCH$DATA/core/sing-box"
    { read -r pid <"$RUN/core"; read -r line <"/proc/$pid/cmdline"; } 2>/dev/null
    case $line in *"$DATA/core/sing-boxrun"*|*"$DATA/core/sing-box"[0-9]*) echo "$pid";; esac
}

# Sets AB_OTHER to another plugin that handles the LAN's traffic now.
ab_conflict() {
    AB_OTHER=
    if [ "$(dbus get ss_basic_enable)" = 1 ]; then AB_OTHER=fancyss
    elif [ "$(dbus get merlinclash_enable)" = 1 ]; then AB_OTHER=MC2
    elif [ -n "$(pidof CrashCore)" ]; then AB_OTHER=ShellCrash
    fi
    [ -n "$AB_OTHER" ]
}

# Has the core, or AB_PROGRAM when that is set, check FILE. When it objects, its
# words are printed, with NAME for the file and as far as they fit into an answer
# to the page. About an outdated option the last line only names a variable that
# would permit it; the line before says which.
ab_check() {
    local out code
    out=$("${AB_PROGRAM:-$DATA/core/sing-box}" check --disable-color -D "$DATA/work" -c "$1" 2>&1 </dev/null 9>&-)
    code=$?
    [ "$code" != 0 ] || return 0
    printf '%s\n' "$out" | AB_FILE=$1 AB_NAME=${2:-${1##*/}} awk -v code="$code" '
        /^ERROR/ { error = $0 }
        /^FATAL/ { fatal = 1; text = $0; next }
        !fatal && $0 != "" { text = $0 }
        END {
            if (text ~ /this feature, set environment variable/ && error != "") text = error
            sub(/^(FATAL|ERROR)(\[[0-9]+\])? */, "", text)
            if (at = index(text, ENVIRON["AB_FILE"]))
                text = substr(text, 1, at - 1) ENVIRON["AB_NAME"] substr(text, at + length(ENVIRON["AB_FILE"]))
            print text == "" ? "核心没有说明原因，退出代码 " code : substr(text, 1, 1000)
        }'
    return 1
}

# The firmware rebuilds its firewall now and then. Each time counts as an event.
ab_events() {
    AB_EVENTS=0
    [ ! -f "$RUN/events" ] || read -r AB_EVENTS <"$RUN/events"
}

# True once the core has started. It says so itself, unless the config's log
# hides that. Then rules that have not changed for 5 seconds tell, or 20 seconds
# of life when the config installs none. Rules that stay also clear a core that
# should have spoken and has not for a minute.
ab_core_ready() {
    local hooks
    [ ! -f "$RUN/started" ] || return 0
    if [ "$AB_INSTALLS" = 0 ]; then
        [ "$AB_QUIET" = 1 ] && [ $((AB_UPTIME - AB_BEGAN)) -ge 20 ]
        return
    fi
    [ "$AB_QUIET" = 1 ] || [ $((AB_UPTIME - AB_BEGAN)) -ge 60 ] || return 1
    # The packet queue comes before the rules and takes no program to look at.
    [ "$AB_LISTENS" = 0 ] || [ "$AB_BOUND" = 1 ] || return 1
    # Until the core has reacted to a signal, its old rules are there.
    [ "$AB_QUEUED" != 1 ] || [ "$AB_LOADING" = 1 ] || return 1
    # Listing the rules takes several programs: once a second is enough.
    [ "$AB_UPTIME" != "$AB_LOOKED" ] || return 1
    AB_LOOKED=$AB_UPTIME
    hooks=$(ab_hooks) || return 1
    if [ "$hooks" != "$AB_SEEN" ]; then
        AB_SEEN=$hooks AB_SEEN_AT=$AB_UPTIME
        return 1
    fi
    [ -n "$hooks" ] && [ $((AB_UPTIME - AB_SEEN_AT)) -ge 5 ] || return 1
    # Without a queue only the missing rules show that it has reacted.
    [ "$AB_QUEUED" != 0 ] || grep -qx disturbed "$RUN/hooks" || ! ab_hooks_lost
}

# Waits up to LIMIT seconds until the core of the run AB_RUN has started, and
# fails when it has ended or was left behind, or the time is over. After the
# signal to reload QUEUED tells whether the core had its packet queue then, and
# LISTENER with which socket. Once the queue is missing or has another one,
# AB_LOADING is 1: the core has reacted, but another signal would end it now, so
# it gets 2 minutes.
ab_settle() {
    local limit=$1 listener=${3:-} kind
    AB_QUEUED=${2:-} AB_LOADING=0 AB_LOOKED= AB_SEEN= AB_INSTALLS=0 AB_LISTENS=0 AB_QUIET=0
    while read -r kind _; do case $kind in rules) AB_INSTALLS=1;; queue) AB_LISTENS=1;; quiet) AB_QUIET=1;; esac; done <"$RUN/plan"
    ab_uptime
    AB_BEGAN=$AB_UPTIME AB_SEEN_AT=$AB_UPTIME
    while :; do
        ab_queue
        if [ "$AB_LOADING" = 0 ] && { [ "$AB_BOUND" = 0 ] || [ "$AB_LISTENER" != "$listener" ]; }; then
            AB_LOADING=1
            [ -z "${2:-}" ] || limit=120
        fi
        ! ab_core_ready || return 0
        [ ! -f "$RUN/exit.$AB_RUN" ] && [ -z "$AB_LEFT" ] && [ $((AB_UPTIME - AB_BEGAN)) -lt "$limit" ] || return 1
        usleep 200000
        ab_uptime
    done
}

# Notes in RUN/hooks which rules the core has installed. EVENTS is the number of
# firewall events before it began. One that came later may have taken rules
# along. The line for that is never found among the rules, so the next check
# reloads the core. So it is when a chain has fewer rules than the core put there.
# With "whole" the list also has to have at least what the core always installs:
# the firmware may have taken rules away before it ran the hook. After a reload
# the list is what it is. A list of the policy rules that did not come counts as
# disturbed too.
ab_hooks_note() {
    local listed=1
    # The list from before must not decide which rules belong to the core.
    ab_hooks /dev/null >"$RUN/hooks.new" || listed=0
    mv -f "$RUN/hooks.new" "$RUN/hooks"
    ab_events
    AB_DISTURBED=0
    [ "$listed" = 1 ] && [ "$AB_EVENTS" = "$1" ] && ab_hooks_made "${2:-}" && { [ "${2:-}" != whole ] || ab_hooks_whole; } || { AB_DISTURBED=1; echo disturbed >"$RUN/hooks"; }
}

# The guard

ab_pause() {
    sleep "$1" &
    AB_PAUSE=$!
    wait "$AB_PAUSE"
    AB_PAUSE=
}

# After a boot the core needs the WAN, and TLS needs the right time. Without an
# answer from a time server it starts after 2 minutes all the same.
ab_wait_for_network() {
    local left=120
    ab_wan_up || { ab_phase_set waiting wan; until ab_wan_up; do ab_pause 3; done; }
    ab_clock_set && return 0
    ab_phase_set waiting clock
    until ab_clock_set; do
        [ "$left" -gt 0 ] || { ab_log warn "路由器还没对好时间，不再等待"; break; }
        ab_pause 3
        left=$((left - 3))
    done
}

# Gives the core a copy of its own of the selected config. It reads that one also
# when it reloads: editing the file in the meantime does not change what runs.
ab_config_copy() {
    ab_active
    [ -n "$AB_ACTIVE" ] && cat "$CONF/$AB_ACTIVE" 2>/dev/null >"$RUN/config.json"
}

# Gets everything ready for a start. When something is in the way, AB_REASON says
# what. Without a reason it did not work this time, and AB_TEXT says what. Rules
# of the run before have to go first, also those that a guard left which was
# killed: they could not be told from what the core is about to install.
ab_prepare() {
    AB_REASON= AB_TEXT=
    [ ! -f "$RUN/net" ] || ab_net_back || { AB_TEXT="上次运行的规则还没能撤掉"; return 1; }
    # The page may be giving the config another name at this moment.
    if ! ab_config_copy && { ab_pause 1; ! ab_config_copy; }; then
        [ -n "$AB_ACTIVE" ] && AB_TEXT="读不到 $AB_ACTIVE" || AB_REASON=no_config
        return 1
    fi
    if [ ! -x "$DATA/core/sing-box" ]; then AB_REASON=no_core
    elif ab_conflict; then AB_REASON=conflict AB_TEXT=$AB_OTHER
    else
        AB_TEXT=$(echo $(ab_kernel_missing))
        [ -z "$AB_TEXT" ] || AB_REASON=kernel
    fi
    [ -z "$AB_REASON" ] || return 1
    mkdir -p "$DATA/work"
    ab_net_plan || { AB_TEXT="读不出配置里的网络设置"; return 1; }
    ! ab_ipv6_off || { AB_REASON=ipv6 AB_TEXT="tun 写了 IPv6 地址，但固件没有开启 IPv6"; return 1; }
    [ -z "$(ab_kernel_ipv6)" ] || { AB_REASON=kernel AB_TEXT="TPROXY，tun 有 IPv6 地址时要用到它"; return 1; }
    ab_wrapper
    ab_net_save || { AB_TEXT="读不到路由器现在的网络设置"; return 1; }
    # Before the core gives the first packet its mark. The notes are there by now, so whatever comes next, the rule goes again.
    ab_unmark || :
}

# Notes CODE as the exit code of the core of the run RUN. Each run has a file of
# its own: a core that hung in the kernel ends only after the guard has gone on.
ab_core_ended() { echo "$1" >"$RUN/exit.$2"; }

# Ends the logger of the run of the core when it is still there 2 seconds after
# a stop has ended the core: it must not mark anything for the next run. It ends
# by itself after the core, unless that hangs in the kernel.
ab_release() {
    local pid= line tries=0
    { read -r pid <"$RUN/logger"; } 2>/dev/null
    [ -n "$pid" ] || return 0
    while :; do
        line=
        { read -r line <"/proc/$pid/cmdline"; } 2>/dev/null
        case $line in awk*"run=$RUN"*) ;; *) return 0;; esac
        [ "$tries" -lt 20 ] || { kill "$pid" 2>/dev/null; return 0; }
        usleep 100000
        tries=$((tries + 1))
    done
}

# Runs the core until it ends and sets AB_TEXT to the reason. One that does not
# get its start done is ended. The guard waits for the logger, which ends after
# the core: the shell that waited for the core prints a line that nothing else
# can print, also while another process keeps the output open. A core that
# hangs in the kernel ends neither, and is left behind (AB_LEFT): when a signal
# cannot end it at its start, or when the minute task tells by USR1.
ab_core_run() {
    local job events code= late= run end=
    AB_RUNS=$((AB_RUNS + 1))
    run=$$.$AB_RUNS AB_LEFT=
    AB_RUN=$run
    echo "$run" >"$RUN/run"
    # What the last core installed tells nothing about this one.
    rm -f "$RUN/started" "$RUN/fatal" "$RUN/hooks" "$RUN/made" "$RUN/tuns" "$RUN"/exit.*
    { read -r end </proc/sys/kernel/random/uuid; } 2>/dev/null
    end="$run $end"
    ab_events
    events=$AB_EVENTS
    {
        PATH="$RUN/bin:$PATH" DISABLE_NFTABLES=1 sh -c "$AB_LAUNCH" "$DATA/core/sing-box" "$run"
        ab_core_ended $? "$run"
        # The core may have been cut off halfway through a line. The log takes no empty ones.
        printf '\n%s\n' "$end"
    } 2>&1 | ab_logger "$AB_ACTIVE" "$end" &
    job=$!
    echo "$job" >"$RUN/logger"
    if ab_settle "$AB_START_LIMIT"; then
        ab_hooks_note "$events" whole
        ! ab_core || ab_admit new
        ab_phase_set running
        AB_BEGAN=$AB_UPTIME
        AB_TRY=0
        [ "$AB_DISTURBED" = 0 ] || ab_recheck_later
    elif [ ! -f "$RUN/exit.$run" ] && [ -z "$AB_LEFT" ]; then
        late="核心启动了 3 分钟还没完成"
        ab_log warn "$late，正在结束它"
        ab_end 12 $(ab_cores)
        ! ab_core || AB_LEFT=1
    fi
    [ -n "$AB_LEFT" ] || wait "$job"
    if [ -n "$AB_LEFT" ]; then
        kill "$job" 2>/dev/null
        ab_log warn "核心结束不了，不再等它"
    fi
    ab_uptime
    if [ -n "$late" ]; then AB_TEXT=$late
    elif [ -s "$RUN/fatal" ]; then read -r AB_TEXT <"$RUN/fatal"
    else
        { read -r code <"$RUN/exit.$run"; } 2>/dev/null
        AB_TEXT="核心退出，代码 $code"
    fi
}

ab_give_up() {
    local gone="，已撤掉全部规则"
    # Those that stay have been reported already.
    [ ! -f "$RUN/net" ] || gone=
    ab_files_clear
    cru d airbox
    case $1 in
        config) ab_log error "$AB_ACTIVE 有问题，核心没有启动";;
        start) ab_log error "核心连续启动失败$gone";;
        try) ab_log error "核心启动失败";;
        conflict) ab_log error "$2 正在运行，没有启动";;
        kernel) ab_log error "内核缺少 $2，没有启动";;
        ipv6) ab_log error "$2，没有启动";;
        no_core) ab_log error "找不到核心，没有启动";;
        no_config) ab_log error "没有选用的配置，没有启动";;
    esac
    ab_phase_set gaveup "$1" "$2"
}

# The guard itself. MODE is "boot" to wait for the network first, "try" to give
# up after the first failed start, and "now".
ab_guard_run() {
    local failures=0 delay tries=0 noted=
    AB_PAUSE= AB_TRY=0 AB_RUNS=0
    [ "$1" != try ] || AB_TRY=1
    trap '' HUP
    trap '[ -z "$AB_PAUSE" ] || kill "$AB_PAUSE"; exit 0' TERM
    trap 'AB_LEFT=1' USR1
    # Whoever started it notes its number. Another number, or none for a while,
    # means that another guard has begun since, or that the core was stopped
    # before this one got going.
    until [ -s "$RUN/guard" ] || [ "$tries" -ge 50 ]; do usleep 100000; tries=$((tries + 1)); done
    [ ! -f "$RUN/guard" ] || read -r noted <"$RUN/guard"
    [ "$noted" = $$ ] || exit 0
    ulimit -n 65536 2>/dev/null
    [ "$1" != boot ] || ab_wait_for_network
    while :; do
        ab_phase_set starting
        if ab_prepare; then
            ab_core_run
            [ ! -f "$RUN/net" ] || ab_net_back
        elif [ -n "$AB_REASON" ]; then
            ab_give_up "$AB_REASON" "$AB_TEXT"
            return
        else
            ab_log warn "$AB_TEXT"
            ab_uptime
            AB_BEGAN=$AB_UPTIME
        fi
        case $AB_TEXT in "read config"*|"decode config"*|"create service"*|*" is deprecated in sing-box "*) ab_give_up config "$AB_TEXT"; return;; esac
        [ "$AB_TRY" = 0 ] || { ab_give_up try "$AB_TEXT"; return; }
        [ $((AB_UPTIME - AB_BEGAN)) -lt 600 ] || failures=0
        failures=$((failures + 1))
        case $failures in
            1) delay=5;; 2) delay=15;; 3) delay=60;; 4) delay=300;;
            *) ab_give_up start "$AB_TEXT"; return;;
        esac
        ab_log warn "核心退出，$delay 秒后重试"
        ab_phase_set retrying start "$AB_TEXT"
        ab_pause "$delay"
    done
}

# Operations

# Registers the minute task. A firmware whose list of tasks cannot be written
# does not say so: the list tells.
ab_watch_on() {
    local tries=0
    while [ "$tries" -lt 2 ]; do
        cru a airbox "* * * * * $KSROOT/scripts/airbox_service watch"
        cru l 2>/dev/null | grep -q ' #airbox#$' && return 0
        tries=$((tries + 1))
    done
    ab_log warn "每分钟的检查没能登记，守护脚本不见了、核心卡死或者规则丢了，都要等下次启动才会处理"
    return 1
}

# Starts the guard and returns once it is at work. ab_started waits for the
# outcome. The guard holds neither the lock nor the one for the page's actions.
ab_start() {
    local tries=0 guard
    rm -f "$RUN/stop" "$RUN/guard"
    ab_phase_set starting
    ab_watch_on
    "$KSROOT/scripts/airbox_service" run "${1:-now}" </dev/null >/dev/null 2>&1 8>&- 9>&- &
    guard=$!
    # A stop finds it by this note at once.
    echo "$guard" >"$RUN/guard"
    # Its storage may be slow. It may also have given up already.
    until ab_guard || [ "$tries" -ge 600 ]; do
        ab_phase
        [ "$AB_PHASE" = starting ] && kill -0 "$guard" 2>/dev/null || break
        usleep 50000
        tries=$((tries + 1))
    done
}

# Waits for the guard's word about the first attempt: true when the core runs,
# otherwise AB_REASON and AB_TEXT tell why not. The guard's patience is limited,
# so the number of tries here only has to be larger than that.
ab_started() {
    local tries=0
    while [ "$tries" -lt 2000 ]; do
        usleep 200000
        ab_phase
        case $AB_PHASE in running) return 0;; starting|waiting) ;; *) return 1;; esac
        # The guard writes its last state just before it ends.
        ab_guard || { ab_phase; [ "$AB_PHASE" = running ]; return; }
        tries=$((tries + 1))
    done
    return 1
}

# Removes what belongs to one run of the core. The log, the state and the note
# about the guard stay: the guard clears up too, and still has to tell why. So
# do the notes about the network while rules of the core are left, with the list
# of the rules that the core had installed.
ab_files_clear() {
    local name
    rm -rf "${RUN:?}/bin"
    for name in backlog config.json core events fatal hooks.new logger made recheck run started stop tuns tuns.new; do
        rm -f "${RUN:?}/$name"
    done
    rm -f "${RUN:?}"/exit.*
    [ -f "$RUN/net" ] || rm -f "$RUN/plan" "$RUN/hooks" "$RUN/gone"
}

# Ends processes and waits until they are gone. Those that do not react within
# SECONDS are killed, and have the same time to disappear.
ab_end() {
    local limit=$(($1 * 10)) signal tries pid alive
    shift
    [ $# -gt 0 ] || return 0
    for signal in TERM KILL; do
        kill "-$signal" "$@" 2>/dev/null
        tries=0
        while [ "$tries" -lt "$limit" ]; do
            alive=0
            for pid in "$@"; do ! kill -0 "$pid" 2>/dev/null || alive=1; done
            [ "$alive" = 1 ] || return 0
            usleep 100000
            tries=$((tries + 1))
        done
    done
}

# Ends the page's longer action, such as the download of a new core, which holds
# no lock, and keeps another one from beginning until descriptor 8 is closed.
ab_jobs_end() {
    local line=
    exec 8>"$RUN/job.lock"
    flock 8
    # A download has shells of its own, which would go on with the next source.
    # They have the command line of the action, with its number.
    ! ab_job || { read -r line <"/proc/$AB_PID/cmdline"; } 2>/dev/null
    ab_end 2 $(ab_processes "$line") $(ab_processes "$RUN/new.")
    rm -f "${RUN:?}"/new.*
}

# Stops the core and puts the network back. It works in every state, and twice.
ab_stop() {
    ab_phase_set stopping
    # A core that the guard is just about to start sees this file and ends.
    : >"$RUN/stop"
    # The recheck itself comes here when a reload was no help.
    ! ab_rechecker || [ "$AB_PID" = $$ ] || kill "$AB_PID"
    ! ab_guard || ab_end 2 "$AB_PID"
    # The core removes its rules itself and allows itself 10 seconds for it.
    ab_end 12 $(ab_cores)
    ab_release
    [ ! -f "$RUN/net" ] || ab_net_back
    ab_files_clear
    rm -f "$RUN/guard"
    ab_phase_set stopped
    # The minute task goes last. When this is cut off, it does the rest.
    cru d airbox
}

# Logs that the core has stopped, and whether its rules are gone. Those that
# stay have been reported already.
ab_stopped() {
    if [ -f "$RUN/net" ]; then ab_log info "已停止"; else ab_log info "已停止，规则已撤掉"; fi
}

# Stops and starts. When that fails it prints the core's words and returns 2.
# ab_use and ab_apply do the same after a check that the core had no objection
# to; after an objection they return 1 with its words, and 3 with an error of
# airbox_store.sh.
ab_restart() {
    ab_stop
    ab_start
    ab_started && return 0
    printf '%s\n' "$AB_TEXT"
    return 2
}

# Checks FILE under the name NAME and logs the outcome. OLD is what stays in
# use when the core objects. Its words are printed then.
ab_check_for() {
    local text
    if text=$(ab_check "$1" "$2"); then
        ab_log info "检查 $2：通过"
        return 0
    fi
    ab_log warn "检查 $2：没通过${3:+，继续使用 $3}"
    ab_log warn "$text"
    printf '%s\n' "$text"
    return 1
}

# Switches to the config NAME. The one in use stays when the core objects to
# the new one, and comes back when the new one cannot start. Prints the core's
# words when it fails.
ab_use() {
    local old text
    ab_has "$1" || return 3
    ab_active
    old=$AB_ACTIVE
    ab_check_for "$CONF/$1" "$1" "$old" || return 1
    ab_active_set "$1" || return 3
    ab_wanted || { ab_log info "已选用 $1"; return 0; }
    ab_phase
    # Going back only helps when the old one worked.
    [ "$AB_PHASE" = running ] && [ "$old" != "$1" ] || old=
    ab_log info "切换到 $1"
    ab_stop
    ab_start ${old:+try}
    ab_started && return 0
    text=$AB_TEXT
    if [ -z "$old" ]; then :
    elif ab_active_set "$old" >/dev/null; then
        ab_stop
        ab_start
        ab_started
        ab_log warn "$1 启动失败，已换回 $old"
    else
        ab_log warn "$1 启动失败，也没能换回 $old"
    fi
    printf '%s\n' "$text"
    return 2
}

# Gives the config in use the content of FILE and restarts, unless the core
# objects to it.
ab_apply() {
    ab_has "$1" && ab_fits "$2" || return 3
    ab_check_for "$2" "$1" "原来的内容" || return 1
    ab_save "$1" "$2" || return 3
    ab_log info "保存并应用 $1"
    ab_restart
}

# Has a running core install its rules anew when some are missing. The plugin's
# own need no reload.
ab_repair() {
    local tries=0 events
    { read -r AB_RUN <"$RUN/run"; } 2>/dev/null
    ab_phase
    [ "$AB_PHASE" = running ] && ab_core || return 0
    ab_hooks_lost || { ab_admit; return 0; }
    while [ "$tries" -lt 3 ]; do
        tries=$((tries + 1))
        if [ "$AB_LOST" = rules ]; then ab_log warn "别的程序删掉了核心的一部分规则，正在补回"
        else ab_log warn "固件重建了防火墙，正在补回规则"
        fi
        ab_events
        events=$AB_EVENTS
        ab_queue
        # While another program holds the filter, the core could not change it either. The next look comes in a minute.
        ab_expel || return 0
        rm -f "$RUN/started" "$RUN/made"
        # A rebuilt firewall has lost it, and the core gives packets its mark again before it is done.
        ab_unmark
        kill -HUP "$AB_PID"
        if ab_settle 20 "$AB_BOUND" "$AB_LISTENER"; then
            # What was noted after an undisturbed start stays the measure.
            ! grep -qx disturbed "$RUN/hooks" || ab_hooks_note "$events"
            ab_admit new
            ab_hooks_lost || return 0
            AB_LOADING=0
        fi
        # The guard takes care of a core that has ended. It may have cleared up before that rule came back.
        ab_core || { ab_unmark_off; return 0; }
        # Another signal would end a core that is still loading.
        [ "$AB_LOADING" = 0 ] || break
    done
    ab_log warn "规则补不回来，正在重启核心"
    ab_stop
    ab_start
}

# The minute task: what no event reports.
ab_watch() {
    local tries=0
    ab_phase
    # A stop that was cut off leaves its note, whatever the guard wrote since.
    [ ! -f "$RUN/stop" ] || AB_PHASE=stopping
    case $AB_PHASE in
        stopped|gaveup) cru d airbox; return 0;;
        stopping)
            # Whoever was stopping the core would still hold the lock.
            ab_log warn "上次停止没有做完，正在继续"
            ab_stop
            ! ab_enabled || ab_start
            return 0;;
    esac
    if ! ab_guard; then
        # It writes its last state before it ends.
        ab_phase
        [ "$AB_PHASE" != gaveup ] || return 0
        ab_log warn "守护脚本不见了，正在重新启动"
        ab_stop
        ab_start
        return 0
    fi
    case $AB_PHASE in starting|running) ab_core || return 0;; *) return 0;; esac
    if ab_queue_stuck; then
        ab_log warn "核心没有响应，正在重启"
        echo "核心没有响应" >"$RUN/fatal"
        kill -KILL "$AB_PID"
        # A core that hangs in the kernel takes no signal: the guard leaves it behind.
        while ab_core && [ "$tries" -lt 20 ]; do
            usleep 100000
            tries=$((tries + 1))
        done
        ! ab_core || ! ab_guard || kill -USR1 "$AB_PID"
        return 0
    fi
    ab_repair
}

# The WAN has connected. A core that runs or is about to needs nothing.
ab_wan_event() {
    ab_enabled || return 0
    ab_phase
    case $AB_PHASE in running|starting|waiting) ! ab_guard || return 0;; esac
    ab_stop
    ab_start boot
}

# The firmware rebuilt its firewall. It waits for this hook, so the work goes
# into the background.
ab_nat_event() {
    ab_guard || return 0
    ab_events
    echo $((AB_EVENTS + 1)) >"$RUN/events"
    ab_recheck_later
}

ab_recheck_later() { "$KSROOT/scripts/airbox_service" recheck </dev/null >/dev/null 2>&1 9>&- & }

# Looks after the rules 2 and 10 seconds after the event: the firmware replaces
# two of the three tables only after it has called the hook.
ab_recheck() {
    local delay newest
    echo $$ >"$RUN/recheck"
    for delay in 2 8; do
        sleep "$delay"
        # After a newer event there is a newer recheck.
        [ -f "$RUN/recheck" ] && read -r newest <"$RUN/recheck" && [ "$newest" = $$ ] || return 0
        ab_lock_wait 60 || continue
        ab_repair
        ab_unlock
    done
}
