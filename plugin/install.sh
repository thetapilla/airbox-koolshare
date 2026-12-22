#!/bin/sh
# Installs Airbox or brings it up to date, from the unpacked package around this
# file. When a step fails, everything is put back as it was. The software center
# takes the plugin off its list after exit code 1, so a failed upgrade ends with
# code 2. The software center may run this twice at the same time: only the one
# with the plugin's lock changes anything, and cleans up after itself.
set -u
export LC_ALL=C PATH="${AIRBOX_PATH:-/sbin:/bin:/usr/sbin:/usr/bin:/koolshare/bin}"
PKG=$(cd "$(dirname "$0")" && pwd) || exit 1
KSROOT=${AIRBOX_ROOT:-/koolshare}
STAGE=${KSROOT:?}/.airbox-install
KEYS=softcenter_module_airbox_
old_version= changed=0 done=0 was=stopped had_run=1 staged=0 new_core=0 MANIFEST=

fail() { echo "安装失败：$1"; exit 1; }

# The software center knows the platforms by the model, and so does this.
check_platform() {
    local model platform
    [ -d "$KSROOT/scripts" ] && which dbus nvram >/dev/null 2>&1 || fail "没有找到软件中心"
    model=$(nvram get odmpid)
    [ -n "$model" ] || model=$(nvram get productid)
    case $model in
        TX-AX6000|TUF-AX4200Q|RT-AX57_Go|GS7|ZenWiFi_BT8P|GS7_Air|GS-BE7200X) platform=mtk;;
        ZenWiFi_BD4) platform=ipq32;;
        RT-AX89X) platform=qca;;
        TUF_6500) fail "TUF-BE6500 的内核缺少核心需要的功能，不能使用 Airbox";;
        *) platform=hnd;;
    esac
    grep -qx "$platform" "$PKG/.valid" || fail "这个安装包不适合 $model，请换对应平台的安装包或者通用包"
    arch=arm
    [ "$(uname -m)" != aarch64 ] || [ ! -d "$PKG/core/arm64" ] || arch=arm64
    # Before any program of the package runs: the shell would take a program
    # that the kernel cannot run for a script.
    [ -d "$PKG/core/$arch" ] || fail "这个安装包只有 64 位核心，而这台路由器的内核是 32 位，请改用 _hnd 或 _universal 安装包"
}

# Every file has to be the one that was packed, and there must be no others.
check_files() {
    local found
    found=$(cd "$PKG" && [ -z "$(find . -type l)" ] && find . -type f | grep -vxF ./manifest | sort | xargs openssl dgst -sha256 -r 2>/dev/null | sed 's/ \*/  /')
    [ -n "$found" ] && [ "$found" = "$(cat "$PKG/manifest" 2>/dev/null)" ] || fail "安装包不完整，请重新下载"
    MANIFEST=$found
}

check_programs() {
    local name missing=
    for name in awk base64 cmp cru curl cut df find flock grep head ip ip6tables iptables modprobe openssl pidof sed sort tail tr usleep wc; do
        which "$name" >/dev/null 2>&1 || missing="$missing $name"
    done
    [ -z "$missing" ] || fail "固件里缺少这些命令：$missing"
}

# True when CORE runs on this router. ID is the one that it should have.
core_runs() {
    local out
    case $(head -c 4 "$1" 2>/dev/null | tr -d '\177') in ELF|'#!'*) ;; *) return 1;; esac
    out=$("$1" version 2>/dev/null </dev/null | head -n 1)
    [ "${out#sing-box version }" != "$out" ] && { [ -z "${2:-}" ] || [ "$out" = "sing-box version ${2%-r*}" ]; }
}

# An installed core stays, whatever it is. The one of the package is for a
# router without a core, or with one that does not run.
choose_core() {
    local installed=
    if [ -f "$DATA/core/info" ]; then read -r _ _ _ installed _ <"$DATA/core/info"; fi
    if [ -x "$DATA/core/sing-box" ] && { [ "$installed" != arm64 ] || [ "$(uname -m)" = aarch64 ]; } && core_runs "$DATA/core/sing-box"; then return 0; fi
    new_core=1
    read -r _ core_id core_edition _ <"$PKG/core/$arch/info"
    core_runs "$PKG/core/$arch/sing-box" "$core_id" || fail "安装包里的核心在这台路由器上跑不起来"
}

check_space() {
    local need free
    need=$(du -sk "$PKG/scripts" "$PKG/init.d" "$PKG/webs" "$PKG/res" | awk '{ sum += $1 } END { print sum + 2048 }')
    [ "$new_core" = 0 ] || need=$((need + $(wc -c <"$PKG/core/$arch/sing-box") / 1024))
    free=$(df -Pk "$KSROOT" | awk 'END { print $4 + 0 }')
    [ "$free" -ge "$need" ] || fail "存储空间不够，还差 $(((need - free) / 1024 + 1)) MiB"
}

# Puts copies of package files, all with the same MODE, beside their later place
# in the folder TO. Each copy has to be the file that was checked: the software
# center may unpack another package into the same folder meanwhile.
add() {
    local mode=$1 to=$2 path sum lines=
    shift 2
    mkdir -p "$STAGE/new/$to" && cp "$@" "$STAGE/new/$to/" 2>/dev/null && chmod "$mode" "$STAGE/new/$to"/* || {
        for path in "$@"; do [ -f "$path" ] || fail "安装包在安装途中被改动了，请重新安装"; done
        fail "写不进 $KSROOT"
    }
    for path in "$@"; do
        sum=$(openssl dgst -sha256 -r "$STAGE/new/$to/${path##*/}" 2>/dev/null | cut -c 1-64)
        printf '%s\n' "$MANIFEST" | grep -qxF "$sum  ./${path#"$PKG/"}" || fail "安装包在安装途中被改动了，请重新安装"
        lines="$lines$to/${path##*/}
"
    done
    { printf '%s' "$lines" >>"$STAGE/files"; } 2>/dev/null || fail "写不进 $KSROOT"
}

# The same for the files of a folder of the package, MODE and TO as for add, as
# the checked list names them: another package unpacked meanwhile may have taken
# one away. The core comes from the folder of this router's architecture.
add_folder() {
    local folder=$2 path
    [ "$folder" != airbox/core ] || folder=core/$arch
    while read -r _ path; do
        [ "${path%/*}" != "./$folder" ] || set -- "$@" "$PKG/${path#./}"
    done <<EOT
$MANIFEST
EOT
    add "$@"
}

prepare() {
    local path
    staged=1
    rm -rf "${STAGE:?}"
    mkdir -p "$STAGE/old" || fail "写不进 $KSROOT"
    add_folder 755 scripts "$PKG/uninstall.sh"
    # The name under which the software center looks for it
    mv "$STAGE/new/scripts/uninstall.sh" "$STAGE/new/scripts/uninstall_airbox.sh" &&
        sed -i 's#^scripts/uninstall.sh$#scripts/uninstall_airbox.sh#' "$STAGE/files" || fail "写不进 $KSROOT"
    add_folder 755 init.d
    add_folder 644 webs
    add_folder 644 res
    add 644 airbox "$PKG/release.pem" "$PKG/version" "$PKG/LICENSE" "$PKG/NOTICE"
    if [ "$new_core" = 1 ]; then
        add_folder 644 airbox/core
        chmod 755 "$STAGE/new/airbox/core/sing-box" || fail "写不进 $KSROOT"
    fi
    # What an older version had and this one has not.
    { printf '' >"$STAGE/retired"; } 2>/dev/null || fail "写不进 $KSROOT"
    for path in "$KSROOT"/scripts/airbox_* "$KSROOT"/init.d/?98airbox.sh "$KSROOT"/res/airbox.*; do
        path=${path#"$KSROOT/"}
        [ ! -f "$KSROOT/$path" ] || grep -qxF "$path" "$STAGE/files" ||
            { echo "$path" >>"$STAGE/retired"; } 2>/dev/null || fail "写不进 $KSROOT"
    done
    cat "$STAGE/retired" >>"$STAGE/files" || fail "写不进 $KSROOT"
    { dbus list airbox_ && dbus list "$KEYS"; } >"$STAGE/dbus" || fail "读不到软件中心的设置"
}

# The old files move to STAGE/old, so that going back needs no space.
replace() {
    local path folder
    changed=1
    for folder in scripts init.d webs res airbox airbox/core; do
        mkdir -p "$STAGE/old/$folder" || fail "写不进 $KSROOT"
        [ -d "$KSROOT/$folder" ] || { mkdir "$KSROOT/$folder" && echo "$folder" >>"$STAGE/folders"; } || fail "写不进 $KSROOT"
    done
    while read -r path; do
        [ ! -e "$KSROOT/$path" ] || mv -f "$KSROOT/$path" "$STAGE/old/$path" || fail "换不掉 $KSROOT/$path"
        [ ! -e "$STAGE/new/$path" ] || mv -f "$STAGE/new/$path" "$KSROOT/$path" || fail "写不进 $KSROOT/$path"
    done <"$STAGE/files"
}

register() {
    local item enable
    # The version that was checked and installed: another package may be in the package's folder by now.
    version=$(cat "$KSROOT/airbox/version" 2>/dev/null) && [ -n "$version" ] || fail "软件中心登记不了插件"
    # A setting that cannot be read is not one that is missing.
    enable=$(dbus get airbox_enable) || fail "读不到插件的设置"
    [ -n "$enable" ] || dbus set airbox_enable=0 || fail "保存不了设置"
    for item in name=airbox title=Airbox "version=$version" "description=一份 sing-box 配置决定分流，直连流量留在内核" \
            author=ThetaPilla link=https://github.com/thetapilla/airbox-koolshare install=1; do
        dbus set "$KEYS$item" || fail "软件中心登记不了插件"
    done
}

# Puts everything back. A file that is neither in STAGE/old nor in STAGE/new came
# with the package, or it is an old one whose turn had not come.
undo() {
    local path line settings name value whole=1
    [ "$changed" = 1 ] || return 0
    [ "$was" = stopped ] || ab_stop
    while read -r path; do
        if [ -e "$STAGE/old/$path" ]; then mv -f "$STAGE/old/$path" "${KSROOT:?}/${path:?}" || whole=0
        elif [ ! -e "$STAGE/new/$path" ] && ! grep -qxF "$path" "$STAGE/retired"; then rm -f "${KSROOT:?}/${path:?}"
        fi
    done <"$STAGE/files"
    [ ! -f "$STAGE/folders" ] || sort -r "$STAGE/folders" | while read -r path; do rmdir "${KSROOT:?}/${path:?}" 2>/dev/null; done
    # The whole list first: the database skips a setting when another goes away
    # meanwhile. Only what differs changes, so that a setting that is right stays.
    settings=$(dbus list airbox_ && dbus list "$KEYS") || whole=0
    printf '%s\n' "$settings" | while IFS='=' read -r name value; do
        [ -z "$name" ] || grep -q "^$name=" "$STAGE/dbus" || dbus remove "$name"
    done
    while IFS= read -r line; do printf '%s\n' "$settings" | grep -qxF "$line" || dbus set "$line"; done <"$STAGE/dbus"
    settings=$({ dbus list airbox_ && dbus list "$KEYS"; } 2>/dev/null) && [ "$settings" = "$(cat "$STAGE/dbus")" ] || whole=0
    [ "$whole" = 1 ] || { echo "没能全部恢复，原来的文件和设置在 $STAGE"; return 1; }
}

finish() {
    local code=$? version= restored=0 registered=1 started=1
    trap - EXIT HUP INT TERM
    if [ "$done" = 0 ]; then
        if undo; then restored=1; [ "$staged" = 0 ] || rm -rf "${STAGE:?}"; fi
        # What is installed now: another installer may have been at work meanwhile.
        installed
        [ -n "$version" ] || version=$old_version
        if [ -n "$version" ]; then
            code=2
            dbus set "${KEYS}version=$version" || registered=0
        fi
        # Whatever the old version starts must not hold the lock for the page's actions.
        exec 8>&-
        if [ "$was" != stopped ] && [ "$changed" = 1 ]; then
            ab_unlock
            "$KSROOT/scripts/airbox_service" restart >/dev/null 2>&1 || started=0
        fi
        if [ -n "$version" ] && [ "$restored" = 1 ]; then
            if [ "$changed" = 0 ]; then
                [ "$registered" = 1 ] || echo "插件没有变化，但软件中心没能重新登记它，请再装一次。"
            elif [ "$registered" = 0 ]; then echo "文件和设置已恢复，但软件中心没能重新登记插件，请再装一次。"
            elif [ "$started" = 0 ]; then echo "已恢复成安装前的样子，但核心没能重新启动，原因见插件页面。"
            else echo "已恢复成安装前的样子。"
            fi
        fi
        [ "$had_run" = 1 ] || rm -rf "${RUN:?}"
    fi
    exit "$code"
}

# Sets VERSION to the version that is installed, by its own file: the software
# center has already removed what it knew about it.
installed() { version=; [ ! -f "$KSROOT/airbox/version" ] || read -r version <"$KSROOT/airbox/version"; }

installed
old_version=$version
trap finish EXIT
trap 'exit 1' HUP INT TERM
check_platform
check_files
check_programs
RUN=${AIRBOX_RUN:-/var/run/airbox}
[ -d "$RUN" ] && found=1 || found=0
for lib in lib store net core; do . "$PKG/scripts/airbox_$lib.sh"; done
ab_init || fail "不能使用 $RUN，它不属于 root 或者是一个链接"
umask 022
ab_lock_wait 60 || fail "插件的另一个操作还没结束，请稍后再装"
# Copies that an installation cut off by a power cut left: they only take space.
rm -rf "${STAGE:?}/new"
# Only a first installation may take away the folder that it made itself. Until
# now another installer may have been at work.
installed
[ -n "$version" ] || had_run=$found
missing=$(echo $(ab_kernel_missing))
[ -z "$missing" ] || fail "这台路由器的内核缺少核心需要的功能：$missing"
choose_core
check_space
# The page's download of a new core holds no lock, and would go on with the old
# scripts. Its actions wait from now on: a setting that one of them changed
# after the copy would go back with a failed upgrade.
ab_jobs_end
prepare
ab_phase
was=$AB_PHASE
case $was in stopped) ;; *) echo "正在停止核心…"; changed=1; ab_stop;; esac
replace
register
if [ "$was" != stopped ]; then
    echo "正在启动核心…"
    umask 077
    # Only a core that ran before has to run again, and at the first attempt.
    if [ "$was" = running ]; then
        ab_start try
        ab_started || fail "更新后核心没有启动：$AB_TEXT"
    else ab_start
    fi
fi
done=1
exec 8>&-
rm -rf "${STAGE:?}"
if [ "$new_core" = 1 ]; then echo "Airbox $version 已安装，核心是 $core_id ${core_edition}。"
else echo "Airbox $version 已安装，核心和配置保持不变。"
fi
