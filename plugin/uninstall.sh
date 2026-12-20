#!/bin/sh
# Removes Airbox with everything that belongs to it: the core, the configs and
# all settings. The software center runs it as uninstall_airbox.sh.
set -u
export LC_ALL=C PATH="${AIRBOX_PATH:-/sbin:/bin:/usr/sbin:/usr/bin:/koolshare/bin}"
KSROOT=${AIRBOX_ROOT:-/koolshare}
RUN=${AIRBOX_RUN:-/var/run/airbox}
WEB=${AIRBOX_WEB:-/tmp/upload}
whole=1
for lib in lib store net core; do
    if [ -f "$KSROOT/scripts/airbox_$lib.sh" ]; then . "$KSROOT/scripts/airbox_$lib.sh"; else whole=0; fi
done
if [ "$whole" = 1 ] && ab_init; then
    ab_lock_wait 60 || { echo "插件的另一个操作还没结束，请稍后再卸载"; exit 1; }
    ab_stop
    ab_download_end
else
    echo "插件文件不完整，直接删除。如果网络不正常，请重启路由器。"
    cru d airbox
fi
rm -rf "${KSROOT:?}/airbox" "${KSROOT:?}/configs/airbox" "${KSROOT:?}/.airbox-install"
rm -f "${KSROOT:?}"/scripts/airbox_* "${KSROOT:?}"/init.d/?98airbox.sh "${KSROOT:?}"/res/airbox.* "${KSROOT:?}/res/icon-airbox.png" \
    "${KSROOT:?}/webs/Module_airbox.asp" "${WEB:?}"/airbox-*
# The whole list first: the database skips a setting when another goes away meanwhile.
settings=$(dbus list airbox_; dbus list softcenter_module_airbox_)
echo "$settings" | while IFS='=' read -r name value; do [ -z "$name" ] || dbus remove "$name"; done
rm -rf "${RUN:?}"
rm -f "${KSROOT:?}/scripts/uninstall_airbox.sh"
echo "Airbox 已卸载，配置、核心和设置都已删除。"
