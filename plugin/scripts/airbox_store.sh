#!/bin/sh
# The config files, one file each in CONF. The file's name is the name on the
# page, so names are taken as they are, with spaces, quotes and Chinese text.
#
# What fails returns 1 and prints bad_name, exists, not_found, in_use, too_big,
# too_many or no_space. The caller holds the lock.

AB_CONFIG_MAX=1048576
AB_CONFIGS_MAX=32
AB_LEND=${AIRBOX_LEND:-15}

# True when a file of this name counts as a config.
ab_name_ok() {
    case $1 in
        .*|*/*|*[[:cntrl:]]*) return 1;;
        *.[Jj][Ss][Oo][Nn]|*.[Jj][Ss][Oo][Nn][Cc]) ;;
        *) return 1;;
    esac
}

# A name that the user chooses has at most 64 characters as well. The shell
# counts bytes; without the bytes that continue a character, so does wc.
ab_name_new() {
    ab_name_ok "$1" && { [ ${#1} -le 64 ] || [ "$(printf '%s' "$1" | tr -d '\200-\277' | wc -c)" -le 64 ]; } && return 0
    echo bad_name
    return 1
}

ab_has() {
    ab_name_ok "$1" && [ -f "$CONF/$1" ] && return 0
    echo not_found
    return 1
}

ab_fits() {
    [ "$(wc -c <"$1")" -le "$AB_CONFIG_MAX" ] && return 0
    echo too_big
    return 1
}

ab_room() {
    local file count=0
    for file in "$CONF"/*; do
        ab_name_ok "${file##*/}" && [ -f "$file" ] && count=$((count + 1))
    done
    [ "$count" -lt "$AB_CONFIGS_MAX" ] && return 0
    echo too_many
    return 1
}

# Sets AB_NAME to NAME, or to NAME-2 and so on when it is taken.
ab_free_name() {
    local number=2
    AB_NAME=$1
    while [ -e "$CONF/$AB_NAME" ]; do
        AB_NAME=${1%.*}-$number.${1##*.}
        number=$((number + 1))
    done
}

# Makes TO a private copy of FROM, or leaves nothing behind.
ab_copy_file() {
    { cat "$1" >"$2"; } 2>/dev/null && return 0
    rm -f "$2"
    echo no_space
    return 1
}

ab_put() {
    ab_copy_file "$2" "$CONF/.new" || return 1
    ab_flush "$CONF/.new" && mv -f "$CONF/.new" "$CONF/$1" && return 0
    rm -f "$CONF/.new"
    echo no_space
    return 1
}

# Prints "size<TAB>time<TAB>name" lines. The names come from the shell, because
# the firmware's ls prints only what precedes the first Chinese character. Both
# sort by bytes, so the lines of ls belong to the names in order. A file that
# goes away meanwhile leaves ls a line short: then it looks once more, and after
# that at one file at a time.
ab_list() (
    cd "$CONF" 2>/dev/null || exit 0
    for try in 1 2; do
        set --
        for file in *; do
            ab_name_ok "$file" && [ -f "$file" ] && set -- "$@" "$file"
        done
        [ $# -gt 0 ] || exit 0
        ab_list_files "$@" && exit 0
    done
    for file in "$@"; do ab_list_files "$file"; done
    exit 0
)

# The lines for these files, or a failure when ls has not one line for each.
ab_list_files() {
    local lines
    lines=$(ls -lndeL -- "$@" 2>/dev/null) && [ -n "$lines" ] || return 1
    printf '%s\n' "$@" "$lines" | awk -v count=$# '
        NR <= count { name[NR] = $0; next }
        {
            split($9, clock, ":")
            month = (index("JanFebMarAprMayJunJulAugSepOctNovDec", $7) + 2) / 3
            time = mktime($10 " " month " " $8 " " clock[1] " " clock[2] " " clock[3])
            row[NR - count] = $5 "\t" time "\t" name[NR - count]
        }
        END {
            if (NR != 2 * count) exit 1
            for (i = 1; i <= count; i++) print row[i]
        }'
}

# Sets AB_ACTIVE to the selected config, or to nothing when there is none.
ab_active() {
    AB_ACTIVE=
    [ -f "$CONF/.active" ] || return 0
    IFS= read -r AB_ACTIVE <"$CONF/.active"
    ab_name_ok "$AB_ACTIVE" && [ -f "$CONF/$AB_ACTIVE" ] || AB_ACTIVE=
}

ab_active_set() {
    ab_has "$1" || return 1
    { printf '%s\n' "$1" >"$CONF/.active.new" && ab_flush "$CONF/.active.new" && mv -f "$CONF/.active.new" "$CONF/.active"; } 2>/dev/null && return 0
    rm -f "$CONF/.active.new" 2>/dev/null
    echo no_space
    return 1
}

# Adds FILE as NAME, with a number when the name is taken, and prints the final
# name. The first config is selected.
ab_add() {
    ab_name_new "$1" && ab_fits "$2" && ab_room || return 1
    mkdir -p "$CONF"
    ab_free_name "$1"
    ab_put "$AB_NAME" "$2" || return 1
    ab_active
    [ -n "$AB_ACTIVE" ] || ab_active_set "$AB_NAME" || { rm -f "$CONF/$AB_NAME"; return 1; }
    printf '%s\n' "$AB_NAME"
}

ab_copy() {
    ab_has "$1" && ab_fits "$CONF/$1" && ab_room || return 1
    ab_free_name "$1"
    ab_put "$AB_NAME" "$CONF/$1" && printf '%s\n' "$AB_NAME"
}

ab_save() { ab_has "$1" && ab_fits "$2" && ab_put "$1" "$2"; }

# The config in use has both names until the new one is selected, so that it
# is found at any moment, also after a power cut. Without hard links on the
# storage there is a moment without it. When the old name stays, the new one
# goes again.
ab_rename() {
    ab_has "$1" && ab_name_new "$2" || return 1
    [ "$1" != "$2" ] || return 0
    [ ! -e "$CONF/$2" ] || { echo exists; return 1; }
    ab_active
    if [ "$AB_ACTIVE" = "$1" ] && ln "$CONF/$1" "$CONF/$2" 2>/dev/null; then
        ab_active_set "$2" || { rm -f "$CONF/$2"; return 1; }
        rm -f "$CONF/$1" && [ ! -e "$CONF/$1" ] && return 0
        ab_active_set "$1" >/dev/null && rm -f "$CONF/$2"
        echo no_space
        return 1
    fi
    mv -f "$CONF/$1" "$CONF/$2" || return 1
    [ "$AB_ACTIVE" != "$1" ] || ab_active_set "$2" || { mv -f "$CONF/$2" "$CONF/$1"; return 1; }
}

ab_remove() {
    ab_has "$1" || return 1
    ab_active
    [ "$AB_ACTIVE" != "$1" ] || { echo in_use; return 1; }
    rm -f "$CONF/$1"
}

# Puts a copy of NAME where the page can read it for AB_LEND seconds, and
# prints the copy's name in WEB.
ab_lend() { ab_has "$1" && ab_lend_file "$CONF/$1"; }

# The same for FILE.
ab_lend_file() {
    local copy
    copy=airbox-$$-$(date +%s).txt
    ab_copy_file "$1" "$WEB/$copy" || return 1
    ab_later 'sleep "$1"; rm -f "$2"' sh "$AB_LEND" "$WEB/$copy"
    echo "$copy"
}
