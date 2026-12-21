#!/bin/sh
# Removes Airbox with everything that belongs to it: the core, the configs and
# all settings. The software center runs it as uninstall_airbox.sh. After exit
# code 1 the plugin stays on its list, so that the removal can be repeated.
set -u
export LC_ALL=C PATH="${AIRBOX_PATH:-/sbin:/bin:/usr/sbin:/usr/bin:/koolshare/bin}"
KSROOT=${AIRBOX_ROOT:-/koolshare}
RUN=${AIRBOX_RUN:-/var/run/airbox}
WEB=${AIRBOX_WEB:-/tmp/upload}
KEYS=softcenter_module_airbox_
whole=0

fail() { echo "$1"; exit 1; }

# Waits while the command succeeds, up to 12 seconds.
wait_while() {
    local tries=0
    while "$@" 2>/dev/null; do
        [ "$tries" -lt 24 ] || return 1
        tries=$((tries + 1))
        usleep 500000
    done
}

# Ends the core when the plugin's functions are gone from the storage. Its guard
# still has them in memory, and puts the network back once the core has ended.
end_core() {
    local name pid line
    cru d airbox
    [ -d "$RUN" ] && [ ! -L "$RUN" ] || return 0
    # The guard starts no other core then.
    : >"$RUN/stop"
    for name in core guard; do
        pid= line=
        # The shell's read leaves out the zero bytes between the words.
        { read -r pid <"$RUN/$name"; read -r line <"/proc/$pid/cmdline"; } 2>/dev/null
        case $line in *"$KSROOT/airbox/core/sing-boxrun"*|*"$KSROOT/scripts/airbox_servicerun"*) ;; *) continue;; esac
        [ "$name" = core ] || wait_while [ -f "$RUN/net" ]
        kill "$pid"
        wait_while kill -0 "$pid" || kill -KILL "$pid"
    done
}

# Removes the settings that begin with PREFIX, all but KEEP, and fails when one
# is left or the list cannot be read. The whole list comes first: the database
# skips a setting when another goes away meanwhile.
clear_settings() {
    local settings name
    settings=$(dbus list "$1") || return 1
    for name in $(echo "$settings" | sed 's/=.*//'); do [ "$name" = "${2:-}" ] || dbus remove "$name"; done
    settings=$(dbus list "$1") || return 1
    [ -z "$(echo "$settings" | grep -v "^${2:--}=")" ]
}

# One operation at a time, as with ab_lock_wait, which may be among what is
# missing. An upgrade may be halfway through its files.
[ -d "$RUN" ] || { mkdir -p "$RUN" && chmod 700 "$RUN"; } 2>/dev/null
if [ -d "$RUN" ] && [ ! -L "$RUN" ] && [ -O "$RUN" ]; then
    exec 9>"$RUN/lock"
    tries=0
    until flock -n 9; do
        [ "$tries" -lt 60 ] || fail "插件的另一个操作还没结束，请稍后再卸载"
        tries=$((tries + 1))
        sleep 1
    done
fi
# Every file has to load, and has its last function: a power cut may have cut
# one short.
if (for lib in lib store net core; do . "$KSROOT/scripts/airbox_$lib.sh" || exit 1; done
    type ab_clock_set ab_lend_file ab_kernel_missing ab_recheck) >/dev/null 2>&1; then
    for lib in lib store net core; do . "$KSROOT/scripts/airbox_$lib.sh"; done
    ! ab_init || whole=1
fi
if [ "$whole" = 1 ]; then
    AB_LOCKED=1
    ab_stop
    ab_jobs_end
    [ ! -f "$RUN/net" ] || echo "有规则没能撤掉，重启路由器可以清除。"
else
    echo "插件文件不完整，直接删除。如果网络不正常，请重启路由器。"
    end_core
fi
set -- "${KSROOT:?}/airbox" "$KSROOT/configs/airbox" "$KSROOT/.airbox-install" "$KSROOT"/scripts/airbox_* "$KSROOT"/init.d/?98airbox.sh \
    "$KSROOT"/res/airbox.* "$KSROOT/res/icon-airbox.png" "$KSROOT/webs/Module_airbox.asp" "$WEB"/airbox-*
rm -rf "$@"
left=$(ls -d "$@" 2>/dev/null)
[ -z "$left" ] || { echo "这些文件没能删除，请重启路由器后再卸载一次："; echo "$left"; exit 1; }
# The software center's own note "install" goes after everything that may ask for
# another attempt: while it is there, the plugin stays on its list, and the
# removal can be repeated.
clear_settings airbox_ && clear_settings "$KEYS" "${KEYS}install" || fail "软件中心里的设置没能全部删除，请再卸载一次"
rm -rf "${RUN:?}"
[ ! -e "$RUN" ] || fail "运行目录 $RUN 没能删除，请重启路由器后再卸载一次"
clear_settings "$KEYS" || fail "软件中心里的设置没能全部删除，请再卸载一次"
rm -f "${KSROOT:?}/scripts/uninstall_airbox.sh"
[ ! -e "$KSROOT/scripts/uninstall_airbox.sh" ] || fail "其余都已删除，只有 $KSROOT/scripts/uninstall_airbox.sh 没能删除，请手动删掉它"
echo "Airbox 已卸载，配置、核心和设置都已删除。"
