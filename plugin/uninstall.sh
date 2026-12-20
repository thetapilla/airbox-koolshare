#!/bin/sh
# Removes Airbox with everything that belongs to it: the core, the configs and
# all settings. The software center runs it as uninstall_airbox.sh. After exit
# code 1 the plugin stays on its list, so that the removal can be repeated.
set -u
export LC_ALL=C PATH="${AIRBOX_PATH:-/sbin:/bin:/usr/sbin:/usr/bin:/koolshare/bin}"
KSROOT=${AIRBOX_ROOT:-/koolshare}
RUN=${AIRBOX_RUN:-/var/run/airbox}
WEB=${AIRBOX_WEB:-/tmp/upload}
whole=1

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

list_settings() { dbus list airbox_; dbus list softcenter_module_airbox_; }

for lib in lib store net core; do
    if [ -f "$KSROOT/scripts/airbox_$lib.sh" ]; then . "$KSROOT/scripts/airbox_$lib.sh"; else whole=0; fi
done
if [ "$whole" = 1 ] && ab_init; then
    ab_lock_wait 60 || { echo "插件的另一个操作还没结束，请稍后再卸载"; exit 1; }
    ab_stop
    ab_jobs_end
else
    echo "插件文件不完整，直接删除。如果网络不正常，请重启路由器。"
    end_core
fi
set -- "${KSROOT:?}/airbox" "$KSROOT/configs/airbox" "$KSROOT/.airbox-install" "$KSROOT"/scripts/airbox_* "$KSROOT"/init.d/?98airbox.sh \
    "$KSROOT"/res/airbox.* "$KSROOT/res/icon-airbox.png" "$KSROOT/webs/Module_airbox.asp" "$WEB"/airbox-*
rm -rf "$@"
left=$(ls -d "$@" 2>/dev/null)
[ -z "$left" ] || { echo "这些文件没能删除，请重启路由器后再卸载一次："; echo "$left"; exit 1; }
# The whole list first: the database skips a setting when another goes away meanwhile.
settings=$(list_settings)
echo "$settings" | while IFS='=' read -r name value; do [ -z "$name" ] || dbus remove "$name"; done
[ -z "$(list_settings)" ] || { echo "软件中心里的设置没能全部删除，请再卸载一次"; exit 1; }
rm -rf "${RUN:?}"
rm -f "${KSROOT:?}/scripts/uninstall_airbox.sh"
echo "Airbox 已卸载，配置、核心和设置都已删除。"
