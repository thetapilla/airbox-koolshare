#!/bin/sh
# The network around the core. sing-box installs its firewall and policy rules
# itself and removes them when it stops. This file adds what the router needs:
# an adapter for the firmware's iptables, a way through its filter for the tun,
# the way back to the state before the start, also after a crash, and the checks
# that notice a broken rule or queue.

AB_TUN=${AIRBOX_TUN:-/dev/net/tun}
# The software center's folder of additional iptables libraries.
AB_XT=${AIRBOX_XT:-/tmp/.xt}
[ ! -d "$AB_XT" ] || export XTABLES_LIBDIR=$AB_XT

# Writes the iptables and ip6tables that the core finds first in its PATH. They
# make up for what the core does not expect on these routers:
# 1. Version 1.4.15 does not know -w.
# 2. It exits with 4 when another program changed the rules meanwhile.
# 3. Its listing ends with an error at a target that it has no library for. The
#    chains come first in a listing, and they are what the core looks for.
# 4. The core puts its own rules first. A later one that restores the mark of
#    the connection, as Tailscale's does, adds bits to the mark that the core has
#    given a packet, and the core's policy rule does not know it any more. With
#    AiProtection, which numbers its flows in these bits, this is most traffic.
#    So the core's rules go behind the last one of that kind.
# 5. A packet that the core has decided passes the rules once more. When its
#    flow is older than the core's start, it meets such a rule with the number
#    already there, before the core can see its own mark. The core looks for
#    nothing but that mark, and would ask itself about the packet again, without
#    an end. So it looks at no other bits than those that it uses in the marks of
#    connections. Its next rules put the whole mark right.
# 6. AiProtection leaves the low three bits of the marks of forwarded connections
#    alone. In those that end on the router it counts packets, one by one, and the
#    core takes the count for its own marks. So there
#    a. connections that the core has taken over with TPROXY, all TCP over IPv6,
#       are known by their sockets;
#    b. each question to the router's DNS server is decided anew. TPROXY takes
#       them packet by packet, and a device may ask more than one from one port.
#       AiProtection looks into all of them, whatever the mark says;
#    c. connections that the router opens itself, or answers, have their marks in
#       the two highest bits, which no count reaches: 01 goes through the core, 11
#       goes directly. Without a counting feature, AiProtection writes 10. TCP that
#       goes directly has none. The core is asked about its first packet only, and
#       AiProtection looks no further once its count, without other bits, is full;
#    d. nothing else is written into the marks of flows that come in: 0x15 is what
#       AiProtection drops, and other low bits would make it 0x14, the full count.
# They also note in RUN/made what goes into the core's chains, and the jumps into
# them. The first list of its rules is measured by that: see ab_hooks_made.
ab_wrapper() {
    local tool real wait
    ab_marks
    mkdir -p "$RUN/bin"
    for tool in iptables ip6tables; do
        real=$(which "$tool") || continue
        "$real" -w -S INPUT >/dev/null 2>&1
        [ $? = 2 ] && wait= || wait=-w
        {
            cat <<EOT
#!/bin/sh
# The core's way to $real. Airbox writes this file at every start.
tool=$tool real="$real $wait" made=$RUN/made in=$AB_IN out=$AB_OUT
[ -d $AB_XT ] && export XTABLES_LIBDIR=$AB_XT || unset XTABLES_LIBDIR
EOT
            cat <<'EOT'
[ "$1" != -w ] || shift

# Runs the program, again while another one changes the rules.
run() {
    local tries=0 code place error
    while :; do
        case " $* " in
            ' -t mangle -I PREROUTING '*)
                # Looked for at every attempt: the program in the way may be the one that restores marks.
                # Unlike the other listing, this one goes on after a target without a library.
                place=$($real -t mangle -L PREROUTING -n --line-numbers)
                code=$?
                if [ "$code" = 0 ]; then
                    place=$(printf '%s\n' "$place" | awk '/ CONNMARK restore/ { last = $1 } END { print last + 1 }')
                    (shift 4; exec $real -t mangle -I PREROUTING "$place" "$@")
                    code=$?
                fi;;
            *' -S '*)
                exec 3>&1
                error=$($real "$@" 2>&1 >&3 3>&-)
                code=$?
                case $error in
                    '') ;;
                    *"Can't find library for "*) return 0;;
                    *) printf '%s\n' "$error" >&2;;
                esac;;
            *) $real "$@"; code=$?;;
        esac
        [ "$code" = 4 ] && [ "$tries" -lt 30 ] || return "$code"
        tries=$((tries + 1))
        usleep 100000
    done
}

# The same, and notes a rule that went into a chain of the core, or a jump into one.
put() {
    run "$@" || return
    case "$3 $4" in "-A sing-box-local-"*) ;; "-A sing-box-"*|"-I "*) echo "$tool $*" >>"$made";; esac
}

# None of the core's rules has a word with a space in it, so they are changed as text. When a
# rule that comes on top of them fails, so does the core's: it starts anew then.
set -f
rule="$* "
own=$0.own
case "$3 $4" in
    # The chains for what the router itself sends come one after the other, each with those that it leads into.
    "-N sing-box-output"*) : >"$own";;
    "-N sing-box-prerouting"*|"-N sing-box-input") rm -f "$own";;
esac
case $rule in
    '-t mangle -A '*'-prerouting-prematch -m mark --mark '*'/0xffffffff -j CONNMARK --set-xmark '*)
        rule="${rule%%/0xffffffff -j *}/${rule##*/}${rule#*/0xffffffff }";;
    '-t mangle -A '*'-prerouting-prematch -i '*' -j CONNMARK --set-xmark '*)
        # A connection out of the tun that ends on the router: its answers go back into the tun.
        put ${rule%%-j *}-m addrtype --dst-type LOCAL -m connmark ! --mark 0x15 -j CONNMARK --set-xmark 0x40000000/0xc0000000 || exit
        rule="${rule%%-j *}-m addrtype ! --dst-type LOCAL -j ${rule#* -j }";;
    '-t mangle -A '*'-prerouting-mark -j CONNMARK --set-xmark '*)
        rule="${rule%%-j *}-m addrtype ! --dst-type LOCAL -j ${rule#* -j }";;
    '-t mangle -A '*"-prematch -m connmark --mark $in/"*|'-t mangle -A '*"-prematch -m connmark --mark $out/"*) ;;
    '-t mangle -A '*'-prematch -m connmark --mark '*' -j RETURN ')
        # The third mark is for the TCP connections that the core has taken over.
        if [ -z "$out" ]; then :
        elif [ -f "$own" ]; then rule="${rule%%-m *}-p tcp -m ${rule#* -m }"
        else
            mask=${rule##*/}
            put ${rule%%-m *}-p udp --dport 53 -m addrtype --dst-type LOCAL -j CONNMARK --set-xmark "0x0/${mask%% *}" || exit
        fi;;
    '-t mangle -A '*"-output-prematch -m mark --mark $out/"*' -j CONNMARK '*)
        rule="${rule%%-m *}! -p tcp -m ${rule#* -m }";;
    '-t mangle -A '*'-output-tproxy -m connmark --mark '*' -j MARK '*)
        # A connection into the tun, through loopback_address, has the same mark. What it sends is marked for the tun by now.
        [ -z "$out" ] || rule="${rule%%-m *}-m mark ! --mark $in/0xffffffff -m ${rule#* -m }";;
    '-t mangle -A '*'-prerouting-tproxy -m mark --mark '*' -j TPROXY '*)
        # A kernel without this match leaves the core with its own rule. That another program was in the way is no answer.
        put ${rule%%-m *}-m socket --transparent -p tcp -j ${rule#* -j } 2>/dev/null || [ $? != 4 ] || exit 4;;
    '-t mangle -A '*'-prerouting-tproxy -m connmark --mark '*' -j TPROXY '*)
        # Once the socket is gone only the mark tells. With an address of the router as the destination it is a count.
        ! grep -q -- '-prerouting-tproxy -m socket ' "$made" || rule="${rule%%-m *}-m addrtype ! --dst-type LOCAL -m ${rule#* -m }";;
    '-t filter -A '*'-input -p tcp '*' -m connmark ! --mark '*)
        rule="${rule%%-m connmark *}-m addrtype --dst-type LOCAL -j ${rule#* -j }";;
esac
set -- $rule
if [ "$3" = -A ] && [ -f "$own" ] && [ -n "$out" ]; then
    rule= last= part=
    for word; do
        case $last in -m|-j) part=$word;; esac
        case "$part $last" in 'connmark --mark'|'CONNMARK --set-xmark')
            case $word in "$out"/*) word=0xc0000000/0xc0000000;; *) word=0x40000000/0xc0000000;; esac;;
        esac
        rule="$rule$word " last=$word
    done
fi
put $rule
EOT
        } >"$RUN/bin/$tool"
        chmod 700 "$RUN/bin/$tool"
    done
}

# Runs the plugin's own iptables commands, again while other programs change
# the rules.
ab_ipt() {
    local tries=0 code
    while :; do
        "$@" 2>/dev/null
        code=$?
        [ "$code" = 4 ] && [ "$tries" -lt 30 ] || return "$code"
        tries=$((tries + 1))
        usleep 100000
    done
}

# Notes in RUN/plan what to expect from the core with its config: "queue N" for
# its packet queue, "rules N" for the first of ten priorities of policy rules and
# "rule N" for a single one, as far as a tun installs any, "family 4" and
# "family 6" for the families of the addresses of a tun that routes, "redirect 4"
# and "redirect 6" for those of one that redirects, "marks IN OUT" for the marks
# of what goes through the core and of what goes directly, and "quiet" when the
# log does not tell that the core has started. The core installs policy rules and
# firewall rules only for those families.
#
# A config has comments, as //, # and /* */, and a value may be on another line
# than its name. The names that matter here are used nowhere else in a config, so
# it is enough to tell the texts in quotes from what is between them, and to
# count the braces there: each tun has numbers of its own. Lines that cannot
# matter are passed over, because a config may contain long lists. As the core,
# it takes names in any case and with JSON escapes.
ab_net_plan() {
    awk '
        BEGIN {
            split("level disabled output auto_route auto_redirect auto_redirect_nfqueue iproute2_rule_index auto_redirect_iproute2_fallback_rule_index auto_redirect_input_mark auto_redirect_output_mark address", part, " ")
            for (i in part) wanted[part[i]] = 1
            owner = -1
        }
        function decode(text,   out, at, c, code, j) {
            while (at = index(text, "\\")) {
                out = out substr(text, 1, at - 1)
                c = substr(text, at + 1, 1)
                text = substr(text, at + 2)
                if (c == "u") {
                    code = 0
                    for (j = 1; j <= 4; j++) code = code * 16 + index("0123456789abcdef", tolower(substr(text, j, 1))) - 1
                    c = code < 128 ? sprintf("%c", code) : "?"
                    if (c == "") c = "?"
                    text = substr(text, 5)
                } else if (at = index("bfnrt", c)) c = substr("\b\f\n\r\t", at, 1)
                out = out c
            }
            return out text
        }
        function note(name, value) {
            if (name == "level") hidden = value != "" && value !~ /^(trace|debug|info)$/
            else if (name == "disabled") disabled = value == "true"
            else if (name == "output") elsewhere = value != "" && value != "stdout" && value != "stderr"
            else if (name == "address") { tun["family " (index(value, ":") ? 6 : 4)] = 1; owner = depth }
            else { tun[name] = value; owner = depth }
        }
        function mark(value, usual) { return value ~ /^(0[xX])?0*$/ ? usual : value }
        # The object with the names of a tun has ended. A number that is zero, or missing, is the usual one.
        function done(   marks) {
            if (tun["auto_route"] == "true") {
                plan["rules " (tun["iproute2_rule_index"] + 0 ? tun["iproute2_rule_index"] + 0 : 9000)] = 1
                if ("family 4" in tun) plan["family 4"] = 1
                if ("family 6" in tun) plan["family 6"] = 1
            }
            if (tun["auto_redirect"] == "true") {
                plan["queue " (tun["auto_redirect_nfqueue"] + 0 ? tun["auto_redirect_nfqueue"] + 0 : 100)] = 1
                plan["rule 1"] = plan["rule " (tun["auto_redirect_iproute2_fallback_rule_index"] + 0 ? tun["auto_redirect_iproute2_fallback_rule_index"] + 0 : 32768)] = 1
                if ("family 4" in tun) plan["redirect 4"] = 1
                if ("family 6" in tun) plan["redirect 6"] = 1
                marks = "marks " mark(tun["auto_redirect_input_mark"], "0x2023") " " mark(tun["auto_redirect_output_mark"], "0x2024")
                # The core knows more ways to write a number than the shell does.
                if (marks ~ /^marks (0[xX][0-9a-fA-F]+|[0-9]+) (0[xX][0-9a-fA-F]+|[0-9]+)$/) plan[marks] = 1
            }
            split("", tun)
            owner = -1
        }
        function braces(text,   at) {
            while (at = match(text, /[{}]/)) {
                if (substr(text, at, 1) == "{") depth++
                else { if (depth == owner) done(); depth-- }
                text = substr(text, at + 1)
            }
        }
        # Adds what stands between two texts, without the comments, to GAP.
        function outside(text,   at) {
            while (text != "") {
                if (comment) {
                    if (!(at = index(text, "*/"))) return
                    comment = 0
                    text = substr(text, at + 2)
                } else if (at = match(text, /#|\/[\/*]/)) {
                    gap = gap substr(text, 1, at - 1)
                    if (substr(text, at, 2) != "/*") { rest = 1; return }
                    comment = 1
                    text = substr(text, at + 2)
                } else { gap = gap text; return }
            }
        }
        # A value without quotes ends where the next text begins.
        function bare() {
            gsub(/[ \t\r]/, "", gap)
            if (name != "" && match(gap, /^:[^][{},]+/)) note(name, substr(gap, 2, RLENGTH - 1))
            braces(gap)
        }
        !comment && name == "" && tolower($0) !~ /[{}]|"(level|disabled|output|auto_route|auto_redirect|auto_redirect_nfqueue|iproute2_rule_index|auto_redirect_iproute2_fallback_rule_index|auto_redirect_input_mark|auto_redirect_output_mark|address)"|\/\*|\\u/ { next }
        {
            rest = 0
            count = split($0, part, "\"")
            for (i = 1; i <= count; i++) {
                outside(part[i])
                if (rest) break
                if (comment || i == count) continue
                bare()
                # The addresses may be a list, which ends at its bracket.
                if (name == "address" && !list && gap ~ /^:\[/) list = 1
                if (list && index(gap, "]")) list = name = ""
                owner_name = gap == ":" || list && gap ~ /^(:\[|,)$/ ? name : ""
                # After an odd number of backslashes a quote belongs to the text.
                text = part[++i]
                while (i < count && match(part[i], /\\+$/) && RLENGTH % 2) text = text "\"" part[++i]
                # None that matters is longer than this, also when each letter is written as a number.
                if (length(text) < 300 && index(text, "\\")) text = decode(text)
                if (owner_name != "") note(owner_name, text)
                else text = tolower(text)
                if (!list) name = owner_name == "" && (text in wanted) ? text : ""
                gap = ""
            }
        }
        END {
            bare()
            if (owner >= 0) done()
            for (line in plan) print line
            if (hidden || disabled || elsewhere) print "quiet"
        }' "$RUN/config.json" >"$RUN/plan.new" && mv -f "$RUN/plan.new" "$RUN/plan"
}

# True when RUN/plan has a line of KIND, or the one with VALUE.
ab_planned() {
    local kind value
    [ -f "$RUN/plan" ] || return 1
    while read -r kind value _; do
        [ "$kind" != "$1" ] || [ "$value" != "${2:-$value}" ] || return 0
    done <"$RUN/plan"
    return 1
}

# Sets AB_IN and AB_OUT to the marks of the plan, written as the core writes them.
ab_marks() {
    local kind in out
    AB_IN= AB_OUT=
    [ -f "$RUN/plan" ] || return 0
    while read -r kind in out; do
        [ "$kind" != marks ] || AB_IN=$(printf '0x%x' "$in") AB_OUT=$(printf '0x%x' "$out")
    done <"$RUN/plan"
}

# Prints the kernel parameters that the core changes, as "NAME VALUE" lines.
# The kernel answers only the first read of these files, so the shell's own
# read, which takes one byte at a time, cannot be used.
ab_net_values() {
    (cd "$PROC/sys/net" && grep -sH . ipv4/ip_forward ipv4/conf/*/rp_filter ipv6/conf/all/forwarding ipv6/conf/*/accept_ra) | sed 's/:/ /'
}

# Prints the policy rules of FAMILY, and fails when their list does not come
# whole. Without IPv6 in the kernel there are none of that family.
ab_rules_of() {
    local list
    [ "$1" = 4 ] || [ -e "$PROC/net/if_inet6" ] || return 0
    list=$(ip "-$1" rule 2>/dev/null) || return 1
    # The kernel always has one with the priority 0.
    case $list in "0:"*) printf '%s\n' "$list";; *) return 1;; esac
}

# Saves these parameters and the policy rules, which are not the core's, unless
# they are saved already. Without the whole list of the rules the core's could
# not be told later.
ab_net_save() {
    local four six
    [ ! -f "$RUN/net" ] || return 0
    four=$(ab_rules_of 4) && six=$(ab_rules_of 6) || return 1
    {
        ab_net_values
        echo "ipv6_service $(nvram get ipv6_service)"
        printf '%s\n' "$four" | sed 's/^/rule4 /; s/[[:space:]]*$//'
        [ -z "$six" ] || printf '%s\n' "$six" | sed 's/^/rule6 /; s/[[:space:]]*$//'
    } >"$RUN/net.new" && mv -f "$RUN/net.new" "$RUN/net"
}

# Puts the saved parameters back where the core's value still stands. A value
# that changed since is the firmware's, and so is IPv6 forwarding once the user
# has switched IPv6 on or off. The core changes accept_ra only together with
# IPv6 forwarding, and all of them only with auto_redirect. With "keep" the
# notes about the start stay, but not the parameters: they are back.
ab_net_restore() {
    local name value
    [ -f "$RUN/net" ] || return 0
    [ -f "$RUN/plan" ] && ! ab_planned queue || { echo "ipv6_service $(nvram get ipv6_service)"; ab_net_values; } | awk -v net="$RUN/net" '
        BEGIN { while ((getline line < net) > 0) { split(line, part, " "); saved[part[1]] = part[2] } }
        $1 == "ipv6_service" { same = ($2 == saved[$1]); next }
        !($1 in saved) { next }
        $1 ~ /rp_filter$/ { if ($2 == 0 && saved[$1] != 0) print $1, saved[$1]; next }
        $1 == "ipv6/conf/all/forwarding" { ipv6 = same }
        $1 ~ /forward(ing)?$/ && ($1 !~ /^ipv6/ || ipv6) && $2 == 1 && saved[$1] == 0 { print $1, 0; changed[$1] = 1 }
        $1 ~ /accept_ra$/ && changed["ipv6/conf/all/forwarding"] && $2 == 2 && saved[$1] == 1 { print $1, 1 }' |
        while read -r name value; do echo "$value" >"$PROC/sys/net/$name"; done
    if [ "${1:-}" = keep ]; then
        grep -v '^ipv' "$RUN/net" >"$RUN/net.new" && mv -f "$RUN/net.new" "$RUN/net"
    else rm -f "$RUN/net"
    fi
}

# Puts the network back as it was before the start. Rules that stay keep the
# notes about the start, by which they are known the next time.
ab_net_back() {
    ab_rules_clear && ab_net_restore || { ab_net_restore keep; return 1; }
}

# Prints the core's chains as "iptables nat -N ..." lines, the jumps into them
# as "iptables nat -A ..." and how many different rules each chain has as
# "iptables nat rules CHAIN NUMBER". The chains with the router's own addresses
# come without a number: the core fills them anew when one changes. The listing
# of a table ends at a target without a library. What else matters is listed
# chain by chain then. Only auto_redirect has the core install chains: those of
# another program stay as they are. With "all" it is about what has to go: the
# plugin's own chain, which auto_route alone has as well, comes along, and
# nothing is counted. It fails when a table that the kernel has cannot be listed,
# because another program holds it for longer than the plugin tries, and prints
# what the others have.
ab_core_rules() {
    local tool table tables="nat mangle filter" redirect=1 failed=0 chain chains code found listing
    if ab_planned queue; then :
    elif [ "${1:-}" = all ] && ab_planned rules; then tables=filter redirect=0
    else return 0
    fi
    listing=$(
        for tool in iptables ip6tables; do
            for table in $tables; do
                echo "# $tool $table"
                found=$(ab_ipt "$tool" -t "$table" -S)
                code=$?
                [ "$code" != 4 ] || { failed=1; continue; }
                printf '%s\n' "$found"
                # 3: the kernel has no such table
                [ "$code" != 0 ] && [ "$code" != 3 ] || continue
                chains=
                [ "${1:-}" = all ] || chains=$(printf '%s\n' "$found" | sed -n 's/^-N \(sing-box-[^ ]*\).*/\1/p')
                for chain in PREROUTING INPUT FORWARD OUTPUT POSTROUTING $chains; do
                    ab_ipt "$tool" -t "$table" -S "$chain"
                    [ $? != 4 ] || failed=1
                done
            done
        done
        exit "$failed"
    ) || failed=1
    printf '%s\n' "$listing" | awk -v redirect="$redirect" -v all="${1:-}" '
        # The plugin has its chain in the table filter only.
        function ours(chain) { return redirect && chain ~ /^sing-box-/ || all && at ~ / filter$/ && chain == "airbox-tun" }
        $1 == "#" { at = $2 " " $3; next }
        ($1 != "-N" && $1 != "-A") || seen[at, $0]++ { next }
        $1 == "-N" { if (ours($2)) print at, $0; next }
        !ours($2) && match($0, / -j [^ ]+/) && ours(substr($0, RSTART + 4, RLENGTH - 4)) { print at, $0 }
        !all && $2 ~ /^sing-box-/ && $2 !~ /^sing-box-local-/ && !rules[at " rules " $2]++ { counted[++chains] = at " rules " $2 }
        END { for (i = 1; i <= chains; i++) print counted[i], rules[counted[i]] }'
    return "$failed"
}

# Prints the core's policy rules as "4 PRIORITY RULE" and "6 PRIORITY RULE"
# lines. When the list of a family does not come, it fails and prints those of the
# other one. They have the core's priorities and were not there when ab_net_save
# ran. Once the list HOOKS, RUN/hooks unless named, has been taken after the
# start, a rule also has to be on it: another program may add rules of the same
# priority later. A family that the list has none of is then one that the core
# installs nothing in, unless the tun has an address there. In a family that the
# tun has no address of, the core installs only the rule with which strict_route
# closes it.
ab_core_policy() {
    local four six failed=0
    [ -f "$RUN/net" ] && [ -f "$RUN/plan" ] || return 0
    four=$(ab_rules_of 4) || failed=1
    six=$(ab_rules_of 6) || failed=1
    printf '# 4\n%s\n# 6\n%s\n' "$four" "$six" | awk -v plan="$RUN/plan" -v hooks="${1:-$RUN/hooks}" -v net="$RUN/net" '
        BEGIN {
            while ((getline line < plan) > 0) {
                split(line, part, " ")
                if (part[1] == "rules") first[part[2]] = 1
                if (part[1] == "rule") single[part[2]] = 1
                if (part[1] == "family") { covered[part[2]] = 1; told = 1 }
            }
            while ((getline line < hooks) > 0) {
                if (line != "disturbed") listed = 1
                if (line ~ /^[46] /) { known[line] = 1; noted[substr(line, 1, 1)] = 1 }
            }
            while ((getline line < net) > 0) saved[line] = 1
        }
        function within(priority,   start) {
            for (start in first) if (priority >= start + 0 && priority <= start + 10) return 1
            return priority in single
        }
        function claimed(text, family) {
            if (text in known) return 1
            if (family in noted) return 0
            if (!told || family in covered) return 1
            return !listed && text ~ / unreachable$/
        }
        $1 == "#" { family = $2; next }
        $0 == "" { next }
        {
            sub(/[ \t]+$/, "")
            if (("rule" family " " $0) in saved) next
            priority = $1 + 0
            sub(/^[0-9]+:[ \t]*/, "")
            gsub(/ \[[a-z]+\]/, "")
            # As ab_hooks writes it. Only at the priority 1 the core picks a new table each time.
            text = family " " priority " " $0
            if (priority == 1) sub(/lookup [0-9]+/, "lookup", text)
            if (within(priority) && claimed(text, family)) print family, priority, $0
        }'
    return "$failed"
}

# Removes everything that the core installed, and the plugin's own chain, and
# nothing else. Fails when some of it stays, or when the rules cannot be listed.
# RUN/gone keeps the policy rules that went until the tables that they named are
# seen to as well.
ab_rules_clear() {
    local left=3 tool table kind rule family priority code=0 redirect=0 listed list
    : >>"$RUN/gone"
    ab_unmark_rule
    # It looks again afterwards: a program that had read a table before and
    # writes it back now brings the jumps back. The rule of ab_unmark goes last:
    # as long as the core's are there, packets get its mark.
    while
        listed=1
        ab_core_rules all >"$RUN/rules" || listed=0
        ab_core_policy >"$RUN/policy" || listed=0
        [ "$listed" = 0 ] || [ -s "$RUN/rules" ] || ab_unmark_off || listed=0
        [ -s "$RUN/rules" ] || [ -s "$RUN/policy" ] || [ "$listed" = 0 ]
    do
        if [ "$left" = 0 ]; then
            if [ "$listed" = 1 ]; then ab_log warn "有规则没能撤掉，重启路由器可以清除"
            else ab_log warn "读不到规则列表，不知道撤干净了没有"
            fi
            code=1
            break
        fi
        left=$((left - 1))
        # The jumps go first: without them traffic takes the firmware's way again.
        while read -r tool table kind rule; do
            [ "$kind" != -A ] || ab_ipt "$tool" -t "$table" -D $rule
        done <"$RUN/rules"
        while read -r family priority rule; do
            ip "-$family" rule del $rule pref "$priority" 2>/dev/null
        done <"$RUN/policy"
        cat "$RUN/policy" >>"$RUN/gone"
        for kind in -F -X; do
            while read -r tool table family rule; do
                [ "$family" != -N ] || ab_ipt "$tool" -t "$table" "$kind" "$rule"
            done <"$RUN/rules"
        done
        [ "$listed" = 1 ] || usleep 200000
    done
    rm -f "$RUN/rules" "$RUN/policy"
    # The routing tables have random numbers that only the rules know. When the
    # firmware cleared the rules first, no rule names the table any more, but only
    # the core picks numbers as large as that, and only for auto_redirect. Tables
    # with a name, and those that a rule still names, are not the core's. Without
    # the whole list of the rules nobody can tell, and a table of the firewall that
    # cannot be listed may still have a jump whose packets go there.
    [ "$listed" = 1 ] || return 1
    ! ab_planned queue || redirect=1
    for family in 4 6; do
        list=$(ab_rules_of "$family") || continue
        [ -n "$list" ] || continue
        { printf '%s\n' "$list" | sed 's/^/rule /'; sed -n "s/^$family /gone /p" "$RUN/gone"; ip "-$family" route show table all 2>/dev/null; } |
            awk -v redirect="$redirect" '
                function table(text) { return match(text, /lookup [0-9]+/) ? substr(text, RSTART + 7, RLENGTH - 7) : 0 }
                /^rule / { named[table($0)] = 1; next }
                /^gone / { if (table($0) + 0 > 255) found[table($0)] = 1; next }
                /^local / && redirect { for (i = 2; i < NF; i++) if ($i == "table" && $(i + 1) + 0 > 65535) found[$(i + 1)] = 1 }
                END { for (number in found) if (!(number in named)) print number }' |
            while read -r table; do ip "-$family" route flush table "$table" 2>/dev/null; done
    done
    rm -f "$RUN/gone"
    # Once more, in case that program has brought it back, too.
    [ "$code" != 0 ] || ab_unmark_off
    return "$code"
}

# Prints what must stay in place while the core runs: the jumps, the numbers of
# the rules in its chains, and the policy rules, the one of priority 1 without
# its random table number. Fails when the rules cannot be listed. HOOKS is as
# for ab_core_policy.
ab_hooks() {
    local policy rules
    policy=$(ab_core_policy "${1:-}") && rules=$(ab_core_rules) || return 1
    [ -z "$rules" ] || printf '%s\n' "$rules" | grep -v ' -N '
    [ -z "$policy" ] || printf '%s\n' "$policy" | sed 's/^\([46] 1 .*lookup\) [0-9][0-9]*/\1/'
}

# True when RUN/hooks has what the core installs at the least: for each family
# that it covers, jumps in each table that it uses and policy rules. A firewall
# rebuild replaces whole tables, and the firmware clears all policy rules of a
# family at once. The families are those of the tun's addresses, when the config
# names them, and a tun that only routes has no jumps. What strict_route adds to
# close the family that the tun has no address of covers nothing.
ab_hooks_whole() {
    awk -v plan="$RUN/plan" '
        BEGIN {
            while ((getline line < plan) > 0) {
                if (line ~ /^queue /) redirect = 1
                if (line ~ /^rules /) route = 1
                if (line ~ /^family /) { covered[substr(line, 8)] = 1; told = 1 }
                if (line ~ /^redirect /) redirected[substr(line, 10)] = 1
            }
        }
        / -j sing-box-unreachable-| unreachable$/ || $3 == "rules" { next }
        $1 == "iptables" { seen[4, $2] = 1 } $1 == "ip6tables" { seen[6, $2] = 1 } $1 ~ /^[46]$/ { seen[$1, "rules"] = 1 }
        END {
            for (family = 4; family <= 6; family += 2) {
                count = seen[family, "nat"] + seen[family, "mangle"] + seen[family, "filter"] + seen[family, "rules"]
                if (count) any = 1
                # IPv6 has no nat table here.
                whole = redirect && (!told || redirected[family]) ? count >= (family == 4 ? 4 : 3) : seen[family, "rules"]
                if (told ? covered[family] && !whole : redirect && count && !whole) exit 1
            }
            exit route && !any
        }' "$RUN/hooks"
}

# True when something is missing that ab_hooks printed into RUN/hooks after the
# start. AB_LOST is "jumps" then, or "rules" when only chains of the core have
# fewer rules than they had. The firmware replaces whole tables, so that was
# another program: fancyss, for one, deletes every rule with a certain text in
# it when it is switched off. A reload may change what the rules say, as the
# port that the core listens on, but not how many there are. When the rules
# cannot be listed, it cannot tell.
ab_hooks_lost() {
    local hooks
    AB_LOST=
    hooks=$(ab_hooks) || return 1
    AB_LOST=$(printf '%s\n' "$hooks" | awk -v file="$RUN/hooks" '
        $3 == "rules" { number[$1, $2, $4] = $5; next }
        { present[$0] = 1 }
        END {
            while ((getline line < file) > 0) {
                split(line, part, " ")
                if (part[3] == "rules") { if (number[part[1], part[2], part[4]] + 0 < part[5] + 0) lost = lost ? lost : "rules" }
                else if (!(line in present)) lost = "jumps"
            }
            print lost
        }')
    [ -n "$AB_LOST" ]
}

# True when no chain of the core has fewer rules, by RUN/hooks, than the core has
# put into it, by the notes of the wrapper. Another program may have deleted some
# before anybody has looked. With "whole" it is about the jumps into them, too. A
# listing that ends in front of one, at a target without a library, hides it from
# every look.
ab_hooks_made() {
    [ ! -f "$RUN/made" ] || awk -v whole="${1:-}" '
        function target() { return match($0, / -j [^ ]+/) ? substr($0, RSTART + 4, RLENGTH - 4) : "" }
        FILENAME == ARGV[1] {
            if ($3 == "rules") number[$1, $2, $4] = $5
            else if ($3 == "-A") number[$1, $2, $4, target()]++
            next
        }
        !seen[$0]++ { if ($4 != "-I") made[$1, $3, $5]++; else if (whole != "") made[$1, $3, $5, target()]++ }
        END { for (what in made) if (number[what] + 0 < made[what]) exit 1 }' "$RUN/hooks" "$RUN/made"
}

# Prints the tuns that the core routes into, as "4 NAME" and "6 NAME" lines for
# the families, and fails when not all lists came. The kernel tells which
# interfaces the core has open, and the core's policy rules name the routing
# tables that lead into the tuns. While a tun routes, there are some of both. The
# interface of a WireGuard endpoint, through which others may come in, is only
# among the former. The main table leads everywhere. A name that ends with a plus
# sign means many names to iptables.
ab_tuns() {
    local open rules family table
    ab_planned rules || return 0
    rules=$(ab_core_policy) && open=$(grep -hs '^iff:' "$PROC/$AB_PID"/fdinfo/*)
    [ -n "$rules" ] && [ -n "$open" ] || return 1
    {
        printf '%s\n' "$open"
        printf '%s\n' "$rules" | sed -n 's/^\([46]\) .* lookup \([^ ]*\).*/\1 \2/p' | sort -u | while read -r family table; do
            case $table in local|main|default) continue;; esac
            echo "# $family"
            ip "-$family" route show table "$table" 2>/dev/null || echo failed
        done
    } | awk '
        $1 == "iff:" { if ($2 !~ /\+$/) open[$2] = 1; next }
        $1 == "#" { family = $2; next }
        $1 == "failed" { failed = 1; next }
        $1 != "local" { for (i = 1; i < NF; i++) if ($i == "dev" && ($(i + 1) in open) && !seen[family, $(i + 1)]++) print family, $(i + 1) }
        END { exit failed }'
}

# Sets AB_UNMARK to the rule of ab_unmark, by the marks of the plan, or to nothing
# when there is no need for one. The bits 16 to 23 are Tailscale's: they are left
# out, unless the core's mark has some of them.
ab_unmark_rule() {
    local mask=0xff00ffff
    ab_marks
    AB_UNMARK=
    [ $((${AB_OUT:-0} & 7)) != 0 ] || return 0
    [ $((AB_OUT & 0xff0000)) = 0 ] || mask=0xffffffff
    AB_UNMARK="-m mark --mark $AB_OUT/$mask -j MARK --set-xmark 0x0/$mask"
}

# Takes the core's mark off what leaves the router, before the firmware may give
# it one for its way out. Broadcom's network drivers choose the queue of a port by
# the low three bits. The first queue is the one for everything: the others go
# before it, and the firmware's queue management leaves them out. The core
# remembers by the marks of connections, so nothing depends on this one any more.
# Its own connections have it in both families, whatever addresses the tun has.
# The rule stands in front of the others: one of them could end the way of a
# packet, or give it a mark that this one would take. True when it was not there.
ab_unmark() {
    local tool rest found=1
    ab_unmark_rule
    [ -n "$AB_UNMARK" ] || return 1
    for tool in iptables ip6tables; do
        rest=$(ab_ipt "$tool" -t mangle -S POSTROUTING)
        rest=${rest#*-A POSTROUTING }
        case $rest in "$AB_UNMARK"*) case ${rest#"$AB_UNMARK"} in *" $AB_UNMARK"*) ;; *) continue;; esac;; esac
        ab_unmark_off "$tool"
        ab_ipt "$tool" -t mangle -I POSTROUTING $AB_UNMARK && found=0
    done
    return "$found"
}

# Deletes the rule AB_UNMARK, with TOOL or in both families, also where the
# listing of the chain ends before it. Fails when another program holds the table
# for longer than the plugin tries.
ab_unmark_off() {
    local tool code failed=0
    [ -n "$AB_UNMARK" ] || return 0
    for tool in ${1:-iptables ip6tables}; do
        while
            ab_ipt "$tool" -t mangle -D POSTROUTING $AB_UNMARK
            code=$?
            [ "$code" = 0 ]
        do :; done
        [ "$code" != 4 ] || failed=1
    done
    return "$failed"
}

# Lets what comes out of these tuns, or goes into them, pass the firmware's
# filter. INPUT and FORWARD end with a rule that drops every new flow that they
# do not know: an answer from an address that the device has not asked, for one,
# and over IPv6 whatever a device sends into the tun. The core cares for that on
# Android and OpenWrt only. The jump goes right before this last rule, so that
# whatever the firmware forbids, as its parental controls do, stays forbidden.
# While all is in place, nothing is changed. RUN/tuns has the names. They are
# looked for once, and again with "new", when the core has started or loaded
# anew. When not all lists came, what did come counts for this time only. The
# caller has set AB_PID.
ab_admit() {
    local tool family=4 found tuns listing change changes tries changed= core=$AB_PID
    ! ab_unmark || changed=1
    [ -z "${1:-}" ] || rm -f "$RUN/tuns"
    if [ -f "$RUN/tuns" ]; then found=$(cat "$RUN/tuns")
    elif found=$(ab_tuns); then printf '%s\n' "$found" >"$RUN/tuns.new" && mv -f "$RUN/tuns.new" "$RUN/tuns"
    fi
    for tool in iptables ip6tables; do
        tuns=$(echo $(printf '%s\n' "$found" | sed -n "s/^$family //p"))
        family=6 tries=0
        [ -n "$tuns" ] || continue
        # It looks again afterwards: another program may have written the table back as it was before.
        while [ "$tries" -lt 3 ]; do
            tries=$((tries + 1))
            # The listing ends at a target without a library, which may be in a chain that does not matter.
            listing=$(ab_ipt "$tool" -t filter -S) ||
                listing=$(ab_ipt "$tool" -t filter -S INPUT && ab_ipt "$tool" -t filter -S FORWARD && { ab_ipt "$tool" -t filter -S airbox-tun || :; }) || break
            changes=$(printf '%s\n' "$listing" | awk -v tuns="$tuns" '
                BEGIN {
                    count = split(tuns, name, " ")
                    for (i = 1; i <= count; i++) wanted = wanted "-A airbox-tun -i " name[i] " -j ACCEPT\n-A airbox-tun -o " name[i] " -j ACCEPT\n"
                }
                { sub(/[ \t]+$/, "") }
                $0 == "-N airbox-tun" { there = 1 }
                $1 != "-A" { next }
                $2 == "airbox-tun" { found = found $0 "\n" }
                $3 " " $4 == "-j airbox-tun" { jumps[$2]++; before[$2] = rules[$2] + 0; next }
                { rules[$2]++; if (!last[$2] && $3 == "-j" && $4 ~ /^(DROP|REJECT|logdrop)$/) last[$2] = rules[$2] }
                END {
                    if (found != wanted) printf "%s airbox-tun\n%s", there ? "-F" : "-N", wanted
                    split("INPUT FORWARD", base, " ")
                    for (i = 1; i <= 2; i++) {
                        at = base[i]
                        place = last[at] ? last[at] : rules[at] + 1
                        if (jumps[at] == 1 && before[at] + 1 == place) continue
                        while (jumps[at]-- > 0) print "-D", at, "-j airbox-tun"
                        print "-I", at, place, "-j airbox-tun"
                    }
                }')
            [ -n "$changes" ] || break
            changed=1
            printf '%s\n' "$changes" | while read -r change; do ab_ipt "$tool" -t filter $change || break; done
        done
    done
    # The guard clears up without the lock when the core ends. What has come after that would stay.
    [ -z "$changed" ] || { ab_core && [ "$AB_PID" = "$core" ]; } || {
        ab_expel
        ab_unmark_off
        # The guard has started another core by now, and may have let its tun through already.
        ! ab_core || ab_admit new
    }
}

# Closes this way again, and fails when it stays open. The core gives its tun up
# when it loads anew, and another program may get the name meanwhile.
ab_expel() {
    local tool chain failed=0
    rm -f "$RUN/tuns"
    for tool in iptables ip6tables; do
        # Without its rules the chain lets nothing through, whatever jumps are left.
        ab_ipt "$tool" -t filter -F airbox-tun
        [ $? != 4 ] || failed=1
        for chain in INPUT FORWARD; do
            while ab_ipt "$tool" -t filter -D "$chain" -j airbox-tun; do :; done
        done
        ab_ipt "$tool" -t filter -X airbox-tun
    done
    return "$failed"
}

# Reads the core's packet queue: AB_BOUND is 1 while the core listens,
# AB_BACKLOG counts the packets that wait, AB_HANDLED those that it has decided.
# AB_LISTENER is the number of its socket, which is a new one after every reload.
ab_queue() {
    local kind value number= queue port total dropped sequence protocol owner socket
    AB_BOUND=0 AB_BACKLOG=0 AB_HANDLED=0 AB_LISTENER=
    [ ! -f "$RUN/plan" ] || while read -r kind value; do [ "$kind" != queue ] || number=$value; done <"$RUN/plan"
    [ -n "$number" ] && [ -r "$PROC/net/netfilter/nfnetlink_queue" ] || return 0
    while read -r queue port total _ _ _ dropped sequence _; do
        [ "$queue" = "$number" ] || continue
        AB_BOUND=1 AB_BACKLOG=$total AB_HANDLED=$((sequence - total - dropped))
        break
    done <"$PROC/net/netfilter/nfnetlink_queue"
    [ "$AB_BOUND" = 1 ] && [ -r "$PROC/net/netlink" ] || return 0
    # The sockets of the packet filter have the protocol 12.
    while read -r _ protocol owner _ _ _ _ _ _ socket; do
        [ "$protocol $owner" != "12 $port" ] || AB_LISTENER=$socket
    done <"$PROC/net/netlink"
}

# True when the core decides nothing any more. Either packets have piled up and
# none is decided within 3 seconds, or some were waiting at the look before, a
# minute ago, and none was decided since: with little traffic they pile up
# slowly. A core that is only busy keeps deciding.
ab_queue_stuck() {
    local before= now
    ab_queue
    [ ! -f "$RUN/backlog" ] || read -r before <"$RUN/backlog"
    rm -f "$RUN/backlog"
    [ "$AB_BACKLOG" -gt 0 ] || return 1
    now=$AB_HANDLED/$AB_LISTENER
    [ "$before" != "$now" ] || return 0
    echo "$now" >"$RUN/backlog"
    [ "$AB_BACKLOG" -ge 64 ] || return 1
    sleep 3
    ab_queue
    [ "$AB_BACKLOG" -gt 0 ] && [ "$AB_HANDLED/$AB_LISTENER" = "$now" ]
}

ab_kernel_lacks() {
    local name have
    have=" $(cat "$PROC/net/ip_tables_matches" "$PROC/net/ip_tables_targets" 2>/dev/null | tr '\n' ' ')"
    for name in addrtype conntrack connmark mark NFQUEUE CONNMARK MARK REDIRECT; do
        case $have in *" $name "*) ;; *) echo "$name";; esac
    done
    [ -e "$PROC/net/netfilter/nfnetlink_queue" ] || echo nfnetlink_queue
    [ -e "$AB_TUN" ] || echo tun
    [ -n "$(ip -4 rule 2>/dev/null)" ] || echo ip-rule
    [ ! -e "$PROC/net/if_inet6" ] || [ -n "$(ip -6 rule 2>/dev/null)" ] || echo ip6-rule
}

# True when ip6_tables has NAME among its KIND, "matches" or "targets", after a
# look for its module: the firmware does not load these by itself.
ab_kernel_has() {
    local tries
    for tries in 1 2; do
        grep -qx "$2" "$PROC/net/ip6_tables_$1" 2>/dev/null && return 0
        [ "$tries" = 2 ] || modprobe "xt_$2" 2>/dev/null
    done
    return 1
}

# Prints what a tun with IPv6 addresses needs beyond the rest and the kernel does
# not have: the core takes the devices' IPv6 connections over with it. Without the
# match that ab_wrapper has a use for, the core works by its own rules.
ab_kernel_ipv6() {
    ab_planned redirect 6 || return 0
    ab_kernel_has matches socket || ab_log warn "内核没有 socket 匹配，路由器开着 AiProtection 时，走代理的 IPv6 TCP 会不通"
    ab_kernel_has targets TPROXY || echo TPROXY
}

# True when a tun has an IPv6 address and the firmware's IPv6 is off. The kernel
# lets no new interface have such an address then, and lo no route for the
# connections that the core takes over. The firmware switches it off for a moment
# as well, when it restarts the network: its setting has to say the same.
ab_ipv6_off() {
    local lo=
    ab_planned family 6 && [ "$(nvram get ipv6_service)" = disabled ] || return 1
    ! ab_planned redirect 6 || lo=$PROC/sys/net/ipv6/conf/lo/disable_ipv6
    grep -qs 1 "$PROC/sys/net/ipv6/conf/default/disable_ipv6" $lo
}

# Loads the kernel modules that the core needs and prints what is still
# missing, one name per line.
ab_kernel_missing() {
    local name tries
    for name in $(ab_kernel_lacks); do
        case $name in
            CONNMARK|MARK) modprobe "xt_$(echo "$name" | tr A-Z a-z)";;
            REDIRECT) modprobe xt_REDIRECT; modprobe ipt_REDIRECT;;
            nfnetlink_queue) modprobe nfnetlink_queue;;
            tun)
                modprobe tun
                # The firmware creates the device a moment later.
                for tries in 1 2 3 4 5; do [ -e "$AB_TUN" ] || sleep 1; done;;
            ip-rule|ip6-rule) ;;
            *) modprobe "xt_$name";;
        esac 2>/dev/null
    done
    ab_kernel_lacks
}
