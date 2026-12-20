#!/bin/sh
# Builds BusyBox 1.25.1 into /opt/busybox with a link for each applet, then
# checks that it has the firmware's limits.
set -eu
tar -xjf busybox-1.25.1.tar.bz2
cd busybox-1.25.1
# Two changes to the source: glibc 2.31 removed stime, which only the code that
# sets the clock uses; and the firmware's BusyBox is a 32-bit program, so its
# shell calculates with 32 bits, while "long" has 64 bits here.
python3 - <<'PY'
from pathlib import Path


def replace(name, pairs):
    path = Path(name)
    text = path.read_text()
    for old, new in pairs:
        if text.count(old) != 1:
            raise SystemExit(f"{name} no longer matches: {old}")
        text = text.replace(old, new)
    path.write_text(text)


replace("coreutils/date.c", [("stime(&ts.tv_sec)", "clock_settime(CLOCK_REALTIME, &(struct timespec){ .tv_sec = ts.tv_sec, .tv_nsec = 0 })")])
replace("shell/math.h", [("typedef long arith_t;", "typedef int arith_t;"), ('#define ARITH_FMT "%ld"', '#define ARITH_FMT "%d"')])
PY
make allnoconfig >/dev/null
for option in \
    BUSYBOX SHOW_USAGE FEATURE_VERBOSE_USAGE FEATURE_ALLOW_EXEC LFS LONG_OPTS \
    ASH ASH_BASH_COMPAT ASH_JOB_CONTROL ASH_ALIAS ASH_GETOPTS ASH_BUILTIN_ECHO ASH_BUILTIN_PRINTF ASH_BUILTIN_TEST \
    SH_MATH_SUPPORT FEATURE_SH_IS_ASH \
    AWK FEATURE_AWK_LIBM FEATURE_AWK_GNU_EXTENSIONS BASE64 BASENAME CAT CHMOD CMP CP CUT \
    DATE FEATURE_DATE_ISOFMT DD DF DIRNAME DU ENV EXPR \
    FIND FEATURE_FIND_TYPE FEATURE_FIND_MAXDEPTH FEATURE_FIND_EXEC FEATURE_FIND_MTIME FEATURE_FIND_PRINT0 \
    FLOCK GREP FEATURE_GREP_EGREP_ALIAS FEATURE_GREP_FGREP_ALIAS FEATURE_GREP_CONTEXT GUNZIP GZIP \
    HEAD FEATURE_FANCY_HEAD KILL KILLALL LN \
    LS FEATURE_LS_FILETYPES FEATURE_LS_FOLLOWLINKS FEATURE_LS_RECURSIVE FEATURE_LS_SORTFILES FEATURE_LS_TIMESTAMPS FEATURE_LS_USERNAME \
    MD5SUM FEATURE_MD5_SHA1_SUM_CHECK MKDIR MV NOHUP PIDOF PRINTF PS FEATURE_PS_WIDE READLINK RM RMDIR SED \
    SLEEP FEATURE_FANCY_SLEEP SORT FEATURE_SORT_BIG SYNC TAIL FEATURE_FANCY_TAIL \
    TAR FEATURE_TAR_CREATE FEATURE_SEAMLESS_GZ TEE TEST TOUCH FEATURE_TOUCH_SUSV3 TR FEATURE_TR_CLASSES \
    UNAME UNIQ USLEEP WC WHICH XARGS FEATURE_XARGS_SUPPORT_ZERO_TERM; do
    grep -q "CONFIG_${option}[ =]" .config || { echo "unknown option $option" >&2; exit 1; }
    sed -i "s/# CONFIG_${option} is not set/CONFIG_${option}=y/" .config
done
sed -i 's/CONFIG_FEATURE_SH_IS_NONE=y/# CONFIG_FEATURE_SH_IS_NONE is not set/' .config
yes '' | make oldconfig >/dev/null
make -j"$(nproc)" busybox >build.log 2>&1 || { tail -30 build.log >&2; exit 1; }

mkdir -p /opt/busybox
cp busybox /opt/busybox/busybox
for applet in $(./busybox --list); do
    ln -s busybox "/opt/busybox/$applet"
done
cat >/src/check.sh <<'SH'
fail() { echo "The test shell differs from the firmware's: $1" >&2; exit 1; }
[ "$((2147483647 + 1))" = -2147483648 ] || fail "shell arithmetic is not 32 bits wide"
[ -z "$RANDOM" ] || fail '$RANDOM is available'
for name in command od stat timeout setsid mkfifo mktemp sha256sum; do
    "$name" --help >/dev/null 2>&1
    [ "$?" = 127 ] || fail "$name is available"
done
[ "$(echo x | awk '{ print (systime() > 0) strftime("%Y", 0) system("exit 3") }')" = 119703 ] || fail "awk functions"
[ "$(printf abc | head -c 2)" = ab ] || fail "head -c"
[ "$(printf YQ== | base64 -d)" = a ] || fail "base64 -d"
SH
env PATH=/opt/busybox /opt/busybox/ash /src/check.sh
