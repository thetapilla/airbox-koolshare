#!/bin/sh
# Replacing the core. A signed list names the core that every update channel
# offers, with its size and hash. A new core is downloaded into memory, checked
# against the list, and tried there before it takes the place of the old one.
#
# What fails returns 1 and prints a word, some with more about it:
#   offline               neither GitHub nor the mirror delivered it
#   bad_signature         what they delivered is not what was published
#   none                  the channel has no core
#   no_space, no_memory   and how many KiB are missing
#   busy                  another operation did not come to its end
#   cannot_run            the file does not run on this router
#   rejected              the core objects to the config in use; its words follow
#   start_failed          it did not start, the old one is back; its words follow
#   changed               the list offers an older core than the user was shown
#   lost                  the old core could not be put back; it waits in memory

AB_GITHUB=${AIRBOX_GITHUB:-https://github.com/thetapilla/airbox-koolshare/releases/download}
AB_MIRROR=${AIRBOX_MIRROR:-https://sbcore.thetapilla.xyz}

# Downloads PATH of SOURCE into FILE, which has at most SIZE bytes, until END on
# the clock of ab_uptime. GitHub has to keep a pace that the mirror would surely
# better. IPv4 goes first: some lines cut off HTTPS over IPv6, and curl would not
# try the other one then.
# FILE lies in memory. Before version 8.4 curl stops at --max-filesize only when
# the server has told the size, so the shell sets a limit as well. It is the one
# that would report a curl that ran into it.
ab_fetch() {
    local way code=28 left pace="--speed-limit 1000 --speed-time 30"
    [ "$1" != "$AB_GITHUB" ] || pace="--speed-limit 20000 --speed-time 15"
    for way in -4 -6; do
        rm -f "$3"
        ab_uptime
        left=$(($5 - AB_UPTIME))
        [ "$left" -gt 0 ] || break
        {
            (
                ulimit -S -f $(($4 / 512 + 1))
                exec curl "$way" -fsSL --connect-timeout 10 --max-time "$left" $pace --max-filesize "$4" -o "$3" "$1/$2" </dev/null 9>&-
            )
            code=$?
        } 2>/dev/null
        # After an error page (22) or a file that is too large (63) the other way would bring the same.
        case $code in 0|22|63) break;; esac
    done
    return "$code"
}

# True when FILE is a list with a valid signature. The signature covers all
# that precedes it.
ab_index_good() {
    local line code
    [ -f "$1" ] && [ "$(head -n 1 "$1")" = "airbox-core-index 1" ] || return 1
    line=$(tail -n 1 "$1")
    case $line in "signature "*) ;; *) return 1;; esac
    sed '$d' "$1" >"$1.body"
    printf '%s' "${line#signature }" | base64 -d >"$1.signature" 2>/dev/null
    openssl dgst -sha256 -verify "$DATA/release.pem" -signature "$1.signature" "$1.body" >/dev/null 2>&1
    code=$?
    rm -f "$1.body" "$1.signature"
    return "$code"
}

# Gets the newest list into RUN/index, until END on the clock of ab_uptime when
# that comes before 5 minutes are over. Its files have names of their own: a
# fetch whose action was ended may still be at work.
ab_index_fetch() {
    local source error=offline end=${1:-} new=$RUN/new.index.$$
    ab_uptime
    [ -n "$end" ] && [ "$end" -lt $((AB_UPTIME + 300)) ] || end=$((AB_UPTIME + 300))
    for source in "$AB_GITHUB" "$AB_MIRROR"; do
        ab_fetch "$source" core-feed/index.txt "$new" 65536 "$end" || continue
        if ab_index_good "$new"; then
            mv -f "$new" "$RUN/index" && return 0
            error=no_space
        else error=bad_signature
        fi
    done
    rm -f "$new"
    echo "$error"
    return 1
}

# Sets AB_ID, AB_EDITION, AB_ARCH, AB_SIZE and AB_SHA256 of the installed core.
# When the core is gone, what is left about it does not count, and neither does
# a line that is not whole.
ab_core_info() {
    AB_SHA256=
    [ ! -f "$DATA/core/sing-box" ] || [ ! -f "$DATA/core/info" ] || read -r _ AB_ID AB_EDITION AB_ARCH AB_SIZE AB_SHA256 <"$DATA/core/info"
    [ ${#AB_SHA256} = 64 ] || AB_ID= AB_EDITION= AB_ARCH= AB_SIZE=0 AB_SHA256=
}

# Notes about the installed core the LINE that the list had for it.
ab_core_note() {
    { printf '%s\n' "$1" >"$DATA/core/info.new" && ab_flush "$DATA/core/info.new" && mv -f "$DATA/core/info.new" "$DATA/core/info"; } 2>/dev/null
}

# Prints what CHANNEL offers in EDITION for this router: how it relates to the
# installed core, "same", "newer", "older" or "different", then its id,
# edition, architecture, size and hash. Or prints "none".
ab_index_pick() {
    local arch=arm offer
    [ "$(uname -m)" != aarch64 ] || arch=arm64
    offer=$(awk -v channel="$1" -v edition="$2" -v arch="$arch" '
        $1 == "channel" && $2 == channel && NF == 3 { id = $3 }
        $1 == "core" && $3 == edition && $4 == arch && NF == 6 && $5 ~ /^[0-9]+$/ && $6 ~ /^[0-9a-f]+$/ && length($6) == 64 &&
            $2 ~ /^[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?-r[0-9]+$/ { offer[$2] = $2 " " $3 " " $4 " " $5 " " $6 }
        END { if (id in offer) print offer[id] }' "$RUN/index")
    [ -n "$offer" ] || { echo none; return 0; }
    ab_core_info
    if [ "${offer##* }" = "$AB_SHA256" ]; then echo "same $offer"
    elif [ -z "$AB_ID" ] || [ "${offer%% *}" = "$AB_ID" ]; then echo "different $offer"
    elif ab_newer "${offer%% *}" "$AB_ID"; then echo "newer $offer"
    else echo "older $offer"
    fi
}

# Tells the page which step is under way: download, check or switch, and for
# which core.
ab_stage() { [ "$AB_TASK" = 0 ] || ab_task core_update running "" "" "\"stage\":\"$1\",\"size\":${2:-0}${AB_OFFER:+,\"core\":\"$AB_OFFER\"}"; }

ab_core_intact() {
    [ -f "$1" ] && [ "$(wc -c <"$1")" = "$2" ] && [ "$(openssl dgst -sha256 -r "$1" | cut -c 1-64)" = "$3" ]
}

# Gets the core at PATH, with this SIZE and SHA256, into RUN/new.core, until END
# or for a quarter of an hour. One that waits for the user's decision is used,
# or makes room for another.
ab_core_get() {
    local source error=offline end
    if ab_core_intact "$RUN/kept.core" "$2" "$3" && mv -f "$RUN/kept.core" "$RUN/new.core"; then return 0; fi
    rm -f "$RUN/kept.core"
    ab_stage download "$2"
    ab_uptime
    end=${4:-$((AB_UPTIME + 900))}
    for source in "$AB_GITHUB" "$AB_MIRROR"; do
        ab_fetch "$source" "$1" "$RUN/new.core" "$2" "$end" || continue
        ! ab_core_intact "$RUN/new.core" "$2" "$3" || return 0
        error=bad_signature
    done
    rm -f "$RUN/new.core"
    echo "$error"
    return 1
}

# Sets AB_KEEP to where the old core waits while a new one of SIZE bytes and this
# EDITION is tried: beside it on the storage, or in memory when both do not fit
# there.
ab_core_room() {
    local need free old memory want
    need=$(($1 / 1024 + 1024))
    free=$(df -Pk "$DATA" | awk 'END { print $4 + 0 }')
    old=0
    [ ! -f "$DATA/core/sing-box" ] || old=$(($(wc -c <"$DATA/core/sing-box") / 1024))
    memory=$(awk '/^Mem(Available|Free):/ { found[$1] = $2 } END { print ("MemAvailable:" in found ? found["MemAvailable:"] : found["MemFree:"]) + 0 }' "$PROC/meminfo")
    # The place of a core that waits for the user's decision is used again.
    [ ! -f "$RUN/kept.core" ] || memory=$((memory + $(wc -c <"$RUN/kept.core") / 1024))
    # The new core waits in memory, and takes about 48 MiB there when it runs, or
    # 66 MiB as the full edition.
    want=$(($1 / 1024 + 49152))
    [ "$2" != full ] || want=$((want + 18432))
    if [ "$free" -ge "$need" ]; then AB_KEEP=$DATA/core/sing-box.old
    elif [ $((free + old)) -ge "$need" ]; then AB_KEEP=$RUN/core.old want=$((want + old))
    else
        echo "no_space $((need - free - old))"
        return 1
    fi
    [ "$memory" -lt "$want" ] || return 0
    echo "no_memory $((want - memory))"
    return 1
}

# Writes FILE beside the installed core, complete and flushed.
ab_core_write() {
    { cat "$1" >"$DATA/core/sing-box.new"; } 2>/dev/null && chmod 755 "$DATA/core/sing-box.new" && ab_flush "$DATA/core/sing-box.new" && return 0
    rm -f "$DATA/core/sing-box.new"
    return 1
}

# Puts FILE, which lies beside the core, in its place, and LINE in the place of
# the note about it. The note is ready first, so that the two change hands one
# right after the other.
ab_core_place() {
    { printf '%s\n' "$2" >"$DATA/core/info.new"; } 2>/dev/null && ab_flush "$DATA/core/info.new" &&
        mv -f "$1" "$DATA/core/sing-box" && mv -f "$DATA/core/info.new" "$DATA/core/info" && return 0
    rm -f "$1" "$DATA/core/info.new"
    return 1
}

# Puts RUN/try.core, which INFO describes, in the place of the installed core
# and keeps that at AB_KEEP, and the note about it at info.old, as another name
# of the same file. When the storage holds both, the name changes hands in a
# single step, and a power cut leaves one of the two there. When it does not,
# there is no core on it for some seconds. After a power cut then, the page
# offers the download again, and a new installation brings one along.
ab_core_exchange() {
    local core=$DATA/core/sing-box info=$DATA/core/info
    rm -f "$info.old"
    [ ! -f "$info" ] || ln "$info" "$info.old" 2>/dev/null || cp "$info" "$info.old" 2>/dev/null || rm -f "$info.old"
    case $AB_KEEP in
        "$DATA"/*)
            ab_core_write "$RUN/try.core" || return 1
            [ ! -f "$core" ] || ln "$core" "$AB_KEEP" 2>/dev/null || mv -f "$core" "$AB_KEEP" || { rm -f "$DATA/core/sing-box.new"; return 1; };;
        *)
            # It gets its name when it is whole: ab_core_left goes by the name.
            [ ! -f "$core" ] || { cat "$core" >"$AB_KEEP.new" && mv -f "$AB_KEEP.new" "$AB_KEEP"; } 2>/dev/null || { rm -f "$AB_KEEP.new"; return 1; }
            rm -f "$core"
            ab_core_write "$RUN/try.core" || return 1;;
    esac
    ab_core_place "$DATA/core/sing-box.new" "$1"
}

# Puts back the note about the old core, which LINE has as well. It waits at
# info.old, so that this takes no space. When neither works, there is none.
ab_core_note_back() {
    [ -f "$DATA/core/info.old" ] && mv -f "$DATA/core/info.old" "$DATA/core/info" && return 0
    ab_core_note "$1" && return 0
    rm -f "$DATA/core/info"
    return 1
}

# Brings back the core that waits at AB_KEEP, which LINE describes. Beside the
# place of the core it only changes its name, which takes no space. One that
# cannot be written back from memory stays where it is, and the place of the
# core stays empty. The note goes last: ab_core_left finishes the step after a
# power cut.
ab_core_back() {
    [ -f "$AB_KEEP" ] || return 0
    case $AB_KEEP in
        "$DATA"/*) mv -f "$AB_KEEP" "$DATA/core/sing-box" || return 1;;
        *)
            rm -f "$DATA/core/sing-box"
            # The note at info.old tells ab_core_left to try again.
            ab_core_write "$AB_KEEP" && mv -f "$DATA/core/sing-box.new" "$DATA/core/sing-box" || {
                [ -f "$DATA/core/info.old" ] || ab_core_note_back "$1"
                return 1
            }
            rm -f "$AB_KEEP";;
    esac
    ab_core_note_back "$1"
}

# True when the core in its place works. A start that is under way tells first.
ab_core_works() {
    ab_phase
    [ "$AB_PHASE" != starting ] || ab_started
    [ "$AB_PHASE" = running ] && ab_core
}

# Clears up after an update that was cut off, and fails when that cannot be
# done: what is needed for it stays. The caller holds the lock. After a power
# cut between a core and its note, the note that fits the core counts. A note
# at info.old means that the exchange did not come to its end, or that the new
# core did not start and the old one could not be put back: the old one goes
# back, unless the new one works. When no core is in place, the old one goes back
# too.
ab_core_left() {
    local core=$DATA/core/sing-box info=$DATA/core/info note sha= runs=
    if [ -f "$core" ] && { [ -f "$info.new" ] || [ -f "$info.old" ]; }; then
        sha=$(openssl dgst -sha256 -r "$core" | cut -c 1-64)
        for note in "$info.new" "$info.old"; do
            [ -f "$note" ] && [ "$(cut -d ' ' -f 6 "$note" 2>/dev/null)" = "$sha" ] || continue
            mv -f "$note" "$info" || return 1
            # To mv, two names of the same file are the same, and both stay. When the old note
            # fits, the old core never left its place, or is back there.
            rm -f "$note"
            break
        done
    fi
    # Only the last step of the exchange is missing.
    if [ -f "$info.old" ] && [ -n "$sha" ] && [ "$(cut -d ' ' -f 6 "$info" 2>/dev/null)" = "$sha" ] && ab_core_works; then rm -f "$info.old"; fi
    if [ -f "$info.old" ]; then
        # The file of a core that runs keeps its place on the storage until it ends.
        if ab_core; then
            ! ab_wanted || runs=1
            ab_stop
        fi
        for AB_KEEP in "$core.old" "$RUN/core.old"; do
            [ -f "$AB_KEEP" ] || continue
            ab_core_back "$(cat "$info.old")" || { [ -z "$runs" ] || ab_start; return 1; }
            break
        done
    fi
    for AB_KEEP in "$core.old" "$RUN/core.old"; do
        [ -f "$core" ] || ab_core_back "$(cat "$info" 2>/dev/null)" || return 1
    done
    [ ! -f "$core" ] || rm -f "$core.old" "$RUN/core.old"
    # A download whose action was ended takes up memory.
    rm -f "$core.new" "$info.new" "$info.old" "$RUN/try.core" "$RUN/new.core" "$RUN/core.old.new"
    # What comes next may need the net, and that the core.
    [ -z "$runs" ] || { ab_start; ab_started; }
    return 0
}

# Replaces the core by the one that CHANNEL offers in EDITION. CORE is the one
# that the user was shown, and INSTALLED, the fifth argument, the installed one
# that the page knew of then, or "-" for none. When the list offers another one by now, that one is
# taken instead, unless it is older than the installed one: the page asks again
# then. AB_OFFER names the one that is taken, for the page. With "force" as the
# fourth argument it is taken also when it objects to the config in use, but
# only the core that the user was shown. The old core
# comes back when the new one does not start, if it worked or was about to. The
# caller does not hold the lock: a download may take long, and what looks after
# the running core must not wait for it. The page has nothing else to do
# meanwhile, so the downloads end after a quarter of an hour.
ab_update() {
    local offer relation id size hash info text refreshed= code end held=$AB_LOCKED
    # An installation decides about the core as well.
    ab_lock_wait 90 || { echo busy; return 1; }
    ab_core_left || { [ "$held" = 1 ] || ab_unlock; echo lost; return 1; }
    ab_core_info
    [ "$held" = 1 ] || ab_unlock
    # Another page has replaced the core since this one looked: the user decides anew.
    [ -z "${5:-}" ] || [ "$5" = "${AB_ID:--}" ] || { echo changed; return 1; }
    ab_uptime
    end=$((AB_UPTIME + 900))
    # A plugin with another key may have come since the list was fetched.
    ab_index_good "$RUN/index" || ab_index_fetch "$end" || return 1
    while :; do
        offer=$(ab_index_pick "$1" "$2")
        relation=${offer%% *} offer=${offer#* }
        case $relation in none) echo none; return 1;; same) return 0;; esac
        [ "$refreshed" != "$offer" ] || { echo offline; return 1; }
        info="core $offer" id=${offer%% *} hash=${offer##* } size=${offer% *} size=${size##* }
        if [ "$id" != "$3" ]; then
            [ "$relation" != older ] || { echo changed; return 1; }
            set -- "$1" "$2" "$id"
        fi
        AB_OFFER=$id
        ab_core_room "$size" "$2" || return 1
        text=$(ab_core_get "core-v$id/airbox-core_${id}_$2_$(echo "$offer" | cut -d ' ' -f 3)" "$size" "$hash" "$end") && break
        # A newer core may have taken its place since the list was read.
        [ "$text" = offline ] && [ -z "$refreshed" ] && ab_index_fetch "$end" >/dev/null || { echo "$text"; return 1; }
        refreshed=$offer
    done
    ab_lock_wait 90 || { rm -f "$RUN/new.core"; echo busy; return 1; }
    mv -f "$RUN/new.core" "$RUN/try.core" 2>/dev/null || { echo offline; return 1; }
    # A download that was cut off may have been at work on the same file.
    ab_core_intact "$RUN/try.core" "$size" "$hash" || { rm -f "$RUN/try.core"; echo bad_signature; return 1; }
    ab_core_try "$id" "${4:-}" "$info"
    code=$?
    rm -f "$RUN/try.core"
    return "$code"
}

# The part of ab_update after the download.
ab_core_try() {
    local old text enabled=0 running=0
    ab_stage check
    chmod 755 "$RUN/try.core"
    [ "$("$RUN/try.core" version 2>/dev/null </dev/null 9>&- | head -n 1)" = "sing-box version ${1%-r*}" ] || { echo cannot_run; return 1; }
    ab_active
    if [ "$2" != force ] && [ -n "$AB_ACTIVE" ] && ! text=$(AB_PROGRAM=$RUN/try.core ab_check "$CONF/$AB_ACTIVE"); then
        # It stays for a while, in case the user wants it all the same.
        mv -f "$RUN/try.core" "$RUN/kept.core"
        ab_later 'sleep 600; rm -f "$1"' sh "$RUN/kept.core"
        printf 'rejected\n%s\n' "$text"
        return 1
    fi
    ab_stage switch
    ! ab_wanted || enabled=1
    ab_phase
    # Going back only helps when the old one worked, or had not failed yet.
    case $AB_PHASE in running|starting|waiting) running=1;; esac
    [ "$enabled" = 0 ] || ab_stop
    old=$(cat "$DATA/core/info" 2>/dev/null)
    if ! ab_core_exchange "$3"; then
        ab_core_back "$old" && text="no_space 0" || text=lost
        # The note about the old core is in its place again, or never left it. When the
        # old core could not be put back, it tells ab_core_left to try again.
        [ "$text" = lost ] || rm -f "$DATA/core/info.old"
        [ "$enabled" = 0 ] || ab_start
        echo "$text"
        return 1
    fi
    if [ "$enabled" = 1 ]; then
        ab_start try
        if ! ab_started && [ "$running" = 1 ] && ! { [ "$2" = force ] && [ "$AB_REASON" = config ]; }; then
            text=$AB_TEXT
            ab_stop
            if ab_core_back "$old"; then
                ab_start
                ab_started
                ab_log warn "新核心启动失败，已换回原来的核心"
                printf 'start_failed\n%s\n' "$text"
            else
                ab_start
                ab_log error "新核心启动失败，原来的核心也没能放回去，它还在内存里"
                echo lost
            fi
            return 1
        fi
    fi
    rm -f "$DATA/core/info.old" "$AB_KEEP"
    set -- $3
    ab_log info "核心已换成 $2 $3"
}
