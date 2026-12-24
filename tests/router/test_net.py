"""The network: plugin/scripts/airbox_net.sh."""
import copy
from pathlib import Path
import shutil
import time

import network
from network import JUMPS, REDIRECT_TABLE, TUN_TABLE
from support import Router, main

EXAMPLE = '{ "inbounds": [{ "type": "tun", "auto_route": true, "auto_redirect": true }] }'
# With the marks that AiProtection leaves alone
EXAMPLE_MARKS = EXAMPLE.replace('"type"', '"auto_redirect_input_mark": "0x3", "auto_redirect_output_mark": "0x4", "auto_redirect_reset_mark": "0x5", "type"')


class NetTests(Router):
    def config(self, text=EXAMPLE):
        self.sh(":")
        (self.run_dir / "config.json").write_text(text)

    def before_start(self, text=EXAMPLE):
        self.config(text)
        self.sh("ab_net_plan; ab_net_save")

    def install_rules(self, **numbers):
        """Change the state the way a started core does."""
        net = self.load("net")
        network.install(net, **numbers)
        self.store("net", net)
        for name in ("all", "default", "br0", "ppp0"):
            self.sysctl(f"ipv4/conf/{name}/rp_filter", "0")

    def change(self, edit):
        net = self.load("net")
        edit(net)
        self.store("net", net)

    # The wrapper

    def wrapped(self, command):
        return self.run_sh('ab_wrapper; PATH="$RUN/bin:$PATH"; ' + command)

    def test_wrapper_adapts_to_iptables(self):
        self.assertEqual(self.wrapped("iptables -w -t nat -S").returncode, 0)
        self.assertEqual(self.calls("iptables")[-1], ["-t", "nat", "-S"])
        self.change(lambda net: net.update(wait=True))
        self.assertEqual(self.wrapped("ip6tables -w -t mangle -S").returncode, 0)
        self.assertEqual(self.calls("ip6tables")[-1], ["-w", "-t", "mangle", "-S"])

    def test_wrapper_tries_again_while_another_program_changes_the_rules(self):
        self.sh("ab_wrapper")
        self.change(lambda net: net.update(codes=[4, 4, 0]))
        self.assertEqual(self.sh('"$RUN/bin/iptables" -w -t nat -A PREROUTING -j RETURN 2>/dev/null; echo $?'), "0\n")
        self.assertEqual(self.load("net")["iptables"]["nat"]["PREROUTING"][-1], "-j RETURN")
        # Other failures are final.
        count = len(self.calls("iptables"))
        self.assertEqual(self.run_sh('"$RUN/bin/iptables" -w -t nat -A NONE -j RETURN').returncode, 1)
        self.assertEqual(len(self.calls("iptables")), count + 1)

    def test_wrapper_puts_the_marks_of_the_core_behind_those_that_others_restore(self):
        restore = "-m conntrack --ctstate RELATED,ESTABLISHED -m connmark ! --mark 0x0/0xff0000 -j CONNMARK --restore-mark --nfmask 0xff0000 --ctmask 0xff0000"
        ours = ["-j sing-box-prerouting-prematch", "-p udp -j sing-box-prerouting-mark"]

        def insert(table, chain, tool="iptables"):
            self.sh("ab_wrapper")
            # The core inserts from the last one to the first.
            for rule in reversed(ours):
                self.sh(f'"$RUN/bin/{tool}" -w -t {table} -I {chain} {rule}')
            return self.load("net")[tool][table][chain]
        others = self.load("net")["iptables"]["mangle"]["PREROUTING"]
        self.assertEqual(insert("mangle", "PREROUTING"), ours + others)
        for tool in ("iptables", "ip6tables"):
            with self.subTest(tool):
                self.change(lambda net: net[tool]["mangle"].update(PREROUTING=["-i br0 -j IMQ --todev 0", restore, *others]))
                self.assertEqual(insert("mangle", "PREROUTING", tool), ["-i br0 -j IMQ --todev 0", restore, *ours, *others])
        # While another program changes the rules, the place is looked for again: that may be the very one that restores.
        self.change(lambda net: net["iptables"]["mangle"].update(PREROUTING=others))
        table = {**self.load("net")["iptables"]["mangle"], "PREROUTING": [restore, *others]}
        self.change(lambda net: net.update(codes=[4, 0, 4, 0, 0], later=[2, "iptables", "mangle", table]))
        self.sh('"$RUN/bin/iptables" -w -t mangle -I PREROUTING -j sing-box-prerouting-prematch 2>/dev/null')
        self.assertEqual(self.load("net")["iptables"]["mangle"]["PREROUTING"], [restore, ours[0], *others])
        # A target without a library ends the usual listing, and the rule that restores may come after it.
        self.change(lambda net: (net["iptables"]["mangle"].update(PREROUTING=["-p tcp -j NOTHERE", restore, *others]), net.update(missing=["NOTHERE"])))
        self.assertEqual(insert("mangle", "PREROUTING"), ["-p tcp -j NOTHERE", restore, *ours, *others])
        # Without a listing nobody knows the place, and the first one would be wrong.
        self.change(lambda net: (net["iptables"]["mangle"].update(PREROUTING=[restore, *others]), net.update(missing=[], codes=[1])))
        self.assertEqual(self.sh('"$RUN/bin/iptables" -w -t mangle -I PREROUTING -j sing-box-prerouting-prematch 2>/dev/null; echo $?'), "1\n")
        self.assertEqual(self.load("net")["iptables"]["mangle"]["PREROUTING"], [restore, *others])
        # Everywhere else the core stays the first.
        before = self.load("net")["iptables"]["nat"]["PREROUTING"]
        self.assertEqual(insert("nat", "PREROUTING"), ours + before)

    def test_wrapper_has_the_core_find_its_mark_among_other_bits(self):
        # A packet of a flow from before the start comes back from the core with its mark, and passes the rule that restores others first.
        self.sh("ab_wrapper")
        ours = "-m mark --mark {} -j CONNMARK --set-xmark {}"
        kept = [ours.format("0x4/0x5", "0x4/0x7"), "-m mark --mark 0x3/0xffffffff -j RETURN", "-m connmark --mark 0x3/0x7 -j MARK --set-xmark 0x3/0xffffffff"]
        for tool in ("iptables", "ip6tables"):
            for chain, rules in {"sing-box-prerouting-prematch": {ours.format("0x3/0xffffffff", "0x3/0x7"): ours.format("0x3/0x7", "0x3/0x7"),
                                                                  ours.format("0x2023/0xffffffff", "0x2023/0x2027"): ours.format("0x2023/0x2027", "0x2023/0x2027")},
                                 # The router's own packets pass no such rule.
                                 "sing-box-output-prematch": {ours.format("0x3/0xffffffff", "0x3/0x7"): ours.format("0x3/0xffffffff", "0x3/0x7")}}.items():
                with self.subTest(f"{tool} {chain}"):
                    self.sh(f'"$RUN/bin/{tool}" -w -t mangle -N {chain}')
                    for rule in (*rules, *kept):
                        self.sh(f'"$RUN/bin/{tool}" -w -t mangle -A {chain} {rule}')
                    self.assertEqual(self.load("net")[tool]["mangle"][chain], [*rules.values(), *kept])

    def fill(self, *rules, tool="ip6tables", table="mangle"):
        """Have the core make a chain and put RULES into it, each "CHAIN RULE". Returns what the chains have then."""
        self.sh("".join(f'"$RUN/bin/{tool}" -w -t {table} -N {chain}; ' for chain in dict.fromkeys(rule.split(" ", 1)[0] for rule in rules))
                + "; ".join(f'"$RUN/bin/{tool}" -w -t {table} -A {rule}' for rule in rules))
        chains = self.load("net")[tool][table]
        return [f"{chain} {rule}" for chain in dict.fromkeys(rule.split(" ", 1)[0] for rule in rules) for rule in chains[chain]]

    def test_wrapper_tells_connections_that_the_core_has_taken_over_by_their_sockets(self):
        # AiProtection counts packets in the mark of a connection that ends on the router, and TPROXY connections do.
        self.before_start(EXAMPLE_MARKS)
        self.sh("ab_wrapper")
        chain, action = "sing-box-prerouting-tproxy", "-p tcp -j TPROXY --on-port 40095 --tproxy-mark 0x1/0xffffffff"
        first, known = f"{chain} -m mark --mark 0x1/0xffffffff {action}", "-m connmark --mark 0x1/0x7 -m conntrack --ctdir ORIGINAL " + action
        others = [f"{chain} -i lo -j RETURN", f"{chain} -m connmark --mark 0x4/0x7 -j RETURN"]
        # The mark still tells when the socket is gone, but not for the router's own addresses: there it is a mere count.
        self.assertEqual(self.fill(first, *others, f"{chain} {known}"),
                         [f"{chain} -m socket --transparent {action}", first, *others, f"{chain} -m addrtype ! --dst-type LOCAL {known}"])
        # A kernel or an ip6tables without that match leaves the core with its own rules.
        self.change(lambda net: (net["ip6tables"]["mangle"].pop(chain), net.update(unknown=["socket"])))
        (self.run_dir / "made").unlink()
        self.assertEqual(self.fill(first, *others, f"{chain} {known}"), [first, *others, f"{chain} {known}"])

    def test_wrapper_fails_when_a_rule_that_it_adds_does(self):
        # The core tries again after a failed start. Without the rule, packets would go another way, and no check would notice.
        self.before_start(EXAMPLE_MARKS)
        self.sh("ab_wrapper")
        chain, taken = "sing-box-prerouting-{}", "-p tcp -j TPROXY --on-port 40095 --tproxy-mark 0x1/0xffffffff"
        for name, rule, codes in (("prematch", "-i tun0 -m conntrack --ctdir ORIGINAL -j CONNMARK --set-xmark 0x7/0x7", [1]), ("prematch", "-m connmark --mark 0x1/0x7 -j RETURN", [1]),
                                  # Another program changes the rules all the time. That is not the answer of a kernel without the match.
                                  ("tproxy", f"-m mark --mark 0x1/0xffffffff {taken}", [4] * 31)):
            with self.subTest(rule):
                name = chain.format(name)
                self.change(lambda net: (net["ip6tables"]["mangle"].update({name: []}), net.update(codes=list(codes))))
                self.assertEqual(self.sh(f'"$RUN/bin/ip6tables" -w -t mangle -A {name} {rule} 2>/dev/null; echo $?'), f"{codes[0]}\n")
                self.assertEqual(self.load("net")["ip6tables"]["mangle"][name], [])

    def test_wrapper_keeps_the_count_of_aiprotection_apart_from_the_marks_of_the_core(self):
        self.before_start(EXAMPLE_MARKS)
        self.sh("ab_wrapper")
        # Names that a device asks at the router's own address over one socket: each question is decided anew.
        chain = "sing-box-prerouting-prematch"
        reply, taken, direct = (f"{chain} {rule} -j RETURN" for rule in ("-m conntrack --ctdir REPLY", "-m connmark --mark 0x1/0x7", "-m connmark --mark 0x4/0x7"))
        self.assertEqual(self.fill(reply, taken, direct), [reply, f"{chain} -p udp --dport 53 -m addrtype --dst-type LOCAL -j CONNMARK --set-xmark 0x0/0x7", taken, direct])
        # Whoever comes to the port where the core takes connections over is refused by the address, not by the mark.
        rule = "sing-box-input -p tcp --dport 40095 -m conntrack ! --ctstate DNAT {} -j REJECT --reject-with tcp-reset"
        self.assertEqual(self.fill(rule.format("-m connmark ! --mark 0x1/0x7"), table="filter"), [rule.format("-m addrtype --dst-type LOCAL")])

    def test_wrapper_gives_the_routers_own_connections_other_marks(self):
        """Their low bits are AiProtection's count. The two highest bits say instead whether they go through the core or directly."""
        core, direct = "0x40000000/0xc0000000", "0xc0000000/0xc0000000"
        self.before_start(EXAMPLE_MARKS)
        self.sh("ab_wrapper")
        chain = "sing-box-output-prematch"
        for asked, wanted in {
                "! -p icmpv6 -m conntrack --ctdir REPLY -m connmark --mark 0x7/0x7 -j MARK --set-xmark 0x3/0xffffffff":
                    f"! -p icmpv6 -m conntrack --ctdir REPLY -m connmark --mark {core} -j MARK --set-xmark 0x3/0xffffffff",
                "-m conntrack --ctdir REPLY -j RETURN": None,
                "-m connmark --mark 0x1/0x7 -j RETURN": f"-p tcp -m connmark --mark {core} -j RETURN",
                "-m mark --mark 0x1/0xffffffff -j CONNMARK --set-xmark 0x1/0x7": f"-m mark --mark 0x1/0xffffffff -j CONNMARK --set-xmark {core}",
                # Only the first packet of a TCP connection is asked about. Without a mark AiProtection comes to the end of its count, also for the core's own.
                "-m mark --mark 0x4/0x5 -j CONNMARK --set-xmark 0x4/0x7": f"! -p tcp -m mark --mark 0x4/0x5 -j CONNMARK --set-xmark {direct}",
                "-m mark --mark 0x4/0x5 -j RETURN": None,
                "-m connmark --mark 0x4/0x7 -j MARK --set-xmark 0x4/0x5": f"-m connmark --mark {direct} -j MARK --set-xmark 0x4/0x5",
                "-m mark --mark 0x3/0xffffffff -j CONNMARK --set-xmark 0x3/0x7": f"-m mark --mark 0x3/0xffffffff -j CONNMARK --set-xmark {core}",
                "-m connmark --mark 0x3/0x7 -j RETURN": f"-m connmark --mark {core} -j RETURN"}.items():
            with self.subTest(asked):
                self.assertEqual(self.fill(f"{chain} {asked}"), [f"{chain} {wanted or asked}"])
                self.change(lambda net: net["ip6tables"]["mangle"].pop(chain))
        # So do the chains that such a chain leads into, until the core goes on with the devices' connections.
        rules = ["sing-box-output-tproxy -m connmark --mark {1} -j RETURN", "sing-box-cont-12 -j CONNMARK --set-xmark {1}", "sing-box-cont-12 -m connmark ! --mark {7} -j CONNMARK --set-xmark {3}"]
        low, high = {str(n): f"0x{n}/0x7" for n in (1, 3, 7)}, dict.fromkeys("137", core)
        fill = lambda rules, marks: [rule.format(None, *(marks.get(str(n)) for n in range(1, 8))) for rule in rules]
        self.assertEqual(self.fill(*fill(rules, low)), fill(rules, high))
        rules = [rule.replace("output", "prerouting").replace("12", "15") for rule in rules]
        self.assertEqual(self.fill(*fill(rules, low)), fill(rules, low))
        rule = "sing-box-output -p tcp -m connmark --mark {} -j RETURN"
        self.assertEqual(self.fill(rule.format("0x7/0x7"), tool="iptables", table="nat"), [rule.format(core)])
        # A connection into the tun, to an address of loopback_address, has the same mark. Its packets have theirs by then: only the others are for the core to take over.
        rule = "sing-box-output-tproxy {}-m connmark --mark {} -m conntrack --ctdir ORIGINAL -j MARK --set-xmark 0x1/0xffffffff"
        self.change(lambda net: net["ip6tables"]["mangle"].pop("sing-box-output-tproxy"))
        self.assertEqual(self.fill(rule.format("", "0x1/0x7")), [rule.format("-m mark ! --mark 0x3/0xffffffff ", core)])
        # What the core sends to the router itself out of the tun is answered through the tun.
        rule = "sing-box-prerouting-prematch -i tun0 -m conntrack --ctdir ORIGINAL {}-j CONNMARK --set-xmark {}"
        self.assertEqual(self.fill(rule.format("", "0x7/0x7")), [rule.format("-m addrtype --dst-type LOCAL -m connmark ! --mark 0x15 ", core), rule.format("-m addrtype ! --dst-type LOCAL ", "0x7/0x7")])

    def test_wrapper_lets_what_aiprotection_has_blocked_be(self):
        # The whole mark of such a connection is 0x15. With another value in its low bits it would be 0x14, which AiProtection does not look at.
        self.before_start(EXAMPLE_MARKS)
        self.sh("ab_wrapper")
        rules = ["sing-box-prerouting-mark -m mark --mark 0x3/0xffffffff -j RETURN", "sing-box-prerouting-mark -j MARK --set-xmark 0x4/0x5"]
        for tool in ("iptables", "ip6tables"):
            self.assertEqual(self.fill(*rules, "sing-box-prerouting-mark -j CONNMARK --set-xmark 0x4/0x7", tool=tool),
                             [*rules, "sing-box-prerouting-mark -m addrtype ! --dst-type LOCAL -j CONNMARK --set-xmark 0x4/0x7"])

    def test_wrapper_knows_the_marks_by_the_config(self):
        # Any others do as well, and the usual ones when the config has none. Without a tun that redirects there is nothing to tell apart.
        rule = "sing-box-output-mark -m connmark --mark {} -j RETURN"
        for marks, direct, other in (("", "0x2024/0x2027", "0x2023/0x2027"), ('"auto_redirect_input_mark": "0x3000", "auto_redirect_output_mark": 16384,', "0x4000/0x7000", "0x3000/0x7000")):
            with self.subTest(marks):
                self.network_again()
                self.before_start(EXAMPLE.replace('"type"', marks + '"type"'))
                self.sh("ab_wrapper")
                self.assertEqual(self.fill(rule.format(direct), rule.format(other)), [rule.format("0xc0000000/0xc0000000"), rule.format("0x40000000/0xc0000000")])

    def test_wrapper_leaves_marks_alone_that_it_cannot_read(self):
        self.before_start(EXAMPLE.replace('"type"', '"auto_redirect_input_mark": "0b11", "type"'))
        self.sh("ab_wrapper")
        for chain in ("sing-box-output-prematch", "sing-box-prerouting-prematch"):
            rules = [f"{chain} -m connmark --mark {mark}/0x2027 -j RETURN" for mark in ("0x1", "0x2024", "0x3")]
            self.assertEqual(self.fill(*rules), rules)

    def test_wrapper_leaves_a_new_chain_empty(self):
        self.sh("ab_wrapper")
        for chain in ("sing-box-prerouting-prematch", "sing-box-prerouting-tproxy", "sing-box-prerouting-dns"):
            with self.subTest(chain):
                self.assertEqual(self.sh(f'"$RUN/bin/ip6tables" -w -t mangle -N {chain}; echo $?'), "0\n")
                self.assertEqual(self.load("net")["ip6tables"]["mangle"][chain], [])

    def test_wrapper_notes_what_the_core_installs(self):
        self.sh("ab_wrapper")
        self.change(lambda net: net.update(codes=[4, 0]))
        chain = "sing-box-prerouting-prematch"
        self.sh(f'exec 2>/dev/null; cd "$RUN/bin"; ./iptables -w -t mangle -N {chain}; ./iptables -w -t mangle -A {chain} -i lo -j RETURN; ./iptables -w -t mangle -A none -j RETURN; '
                './ip6tables -w -t mangle -N sing-box-local-2; ./ip6tables -w -t mangle -A sing-box-local-2 -d fe80::/10 -j RETURN; ./iptables -w -t mangle -I PREROUTING -j ' + chain)
        # Not what failed, nor what the core changes later on by itself.
        self.assertEqual((self.run_dir / "made").read_text().splitlines(), [f"iptables -t mangle -A {chain} -i lo -j RETURN", f"iptables -t mangle -I PREROUTING -j {chain}"])

    def test_a_list_with_fewer_rules_than_the_core_installed_is_no_measure(self):
        # Another program has deleted some between their installation and the first look at them.
        self.before_start()
        self.install_rules()
        note = 'ab_hooks_note 0 whole; echo "$AB_DISTURBED"; cat "$RUN/hooks"'
        rules = ["iptables -t nat -A sing-box-prerouting -i lo -j RETURN", "iptables -t nat -A sing-box-prerouting -j sing-box-local-7", "ip6tables -t filter -A sing-box-input -i lo -j RETURN"]
        # The same rule twice counts once, here and there.
        (self.run_dir / "made").write_text("".join(line + "\n" for line in rules + rules[:1]))
        self.assertEqual(self.sh(note).splitlines()[0], "0")
        jump = "iptables -t mangle -I PREROUTING -p {} -j sing-box-prerouting-mark"
        for made, disturbed in (([jump.format("udp"), jump.format("icmp")], "0"), (["iptables -t nat -A sing-box-prerouting -m connmark --mark 0x3/0x7 -j RETURN"], "1"),
                                # A jump into them that has gone, while others are there
                                (["iptables -t nat -I OUTPUT -j sing-box-output"], "1"), ([jump.format(name) for name in ("udp", "icmp", "tcp")], "1")):
            with self.subTest(made):
                (self.run_dir / "made").write_text("".join(line + "\n" for line in rules + made))
                found = self.sh(note).splitlines()
                self.assertEqual((found[0], "disturbed" in found), (disturbed, disturbed == "1"))
        # After a reload the jumps are what they are: a target without a library in front of one hides it each time.
        self.assertEqual(self.sh(note.replace(" whole", "")).splitlines()[0], "0")

    def test_wrapper_lists_past_a_missing_library(self):
        self.change(lambda net: net.update(missing=["FULLCONENAT"]))
        result = self.wrapped("iptables -w -t nat -S")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.splitlines(), ["-P PREROUTING ACCEPT", "-P INPUT ACCEPT", "-P OUTPUT ACCEPT", "-P POSTROUTING ACCEPT",
                                                      "-N VSERVER", "-A PREROUTING -d 203.0.113.2/32 -j VSERVER"])
        result = self.wrapped("iptables -w -t none -S")
        self.assertEqual(result.returncode, 3)
        self.assertIn("Table does not exist", result.stderr)

    def test_wrapper_uses_the_software_centers_library_folder(self):
        self.wrapped("iptables -w -t nat -S")
        self.assertEqual(self.load("net")["libdir"], "")
        (self.dir / "xt").mkdir()
        self.wrapped("iptables -w -t nat -S")
        self.assertEqual(self.load("net")["libdir"], str(self.dir / "xt"))

    # Cleaning up

    def test_clear_touches_only_ours(self):
        before = self.load("net")
        self.before_start()
        self.install_rules()
        self.sh("ab_rules_clear")
        after = self.load("net")
        for name in ("iptables", "ip6tables", "rules4", "rules6"):
            self.assertEqual(after[name], before[name], name)

    def test_clear_flushes_the_table_the_rule_names(self):
        before = self.load("net")["routes"]
        self.before_start()
        self.install_rules()
        self.assertIn(REDIRECT_TABLE, self.load("net")["routes"])
        self.sh("ab_rules_clear")
        self.assertEqual(self.load("net")["routes"], before)
        flushed = [call[-1] for call in self.calls("ip") if "flush" in call]
        self.assertEqual(set(flushed), {REDIRECT_TABLE, TUN_TABLE})

    def test_clear_finds_a_table_that_has_lost_its_rule(self):
        # The firmware has cleared the policy rules, and the core ended before it could add them again.
        self.change(lambda net: (net["routes"].update({"70000": ["local default dev lo"]}),
                                 [net[rules].append([5, "from all fwmark 0x9 lookup 70000"]) for rules in ("rules4", "rules6")]))
        before = self.load("net")["routes"]
        self.before_start()
        self.install_rules()
        # The tun has gone with the core, and so have the routes into it.
        self.change(lambda net: (net["routes"].pop(TUN_TABLE), [net[rules].remove(rule) for rules in ("rules4", "rules6") for rule in network.policy()]))
        self.sh("ab_rules_clear")
        self.assertEqual(self.load("net")["routes"], before)

    def test_a_table_that_others_use_is_never_flushed(self):
        self.before_start()
        self.install_rules()
        # A config that puts the tun's routes into another plugin's table, and the strict route's rule for main.
        self.change(lambda net: net["rules4"].extend([[9003, "from all fwmark 0x1 lookup 111"], [9004, "from all lookup main suppress_prefixlength 0"]]))
        self.sh("ab_rules_clear")
        self.assertIn("111", self.load("net")["routes"])
        self.assertNotIn("main", [call[-1] for call in self.calls("ip") if "flush" in call])
        self.assertNotIn(9003, [rule[0] for rule in self.load("net")["rules4"]])

    def test_a_table_that_somebody_uses_by_now_is_not_flushed(self):
        self.before_start()
        self.install_rules()
        self.change(lambda net: ([net[rules].append([5300, f"from all fwmark 0x8 lookup {TUN_TABLE}"]) for rules in ("rules4", "rules6")],
                                 net["routes"].update({TUN_TABLE: ["default dev tun13"]})))
        self.sh("ab_rules_clear")
        self.assertEqual(self.load("net")["routes"][TUN_TABLE], ["default dev tun13"])
        self.assertIn([5300, f"from all fwmark 0x8 lookup {TUN_TABLE}"], self.load("net")["rules4"])
        self.assertNotIn(REDIRECT_TABLE, self.load("net")["routes"])

    def test_rules_that_another_program_brings_back_go_again(self):
        # It had read the table before and writes it back when the jump is already gone.
        before = self.load("net")["iptables"]["nat"]
        for calls in (7, 12, 25):
            with self.subTest(calls):
                self.before_start()
                self.install_rules()
                self.change(lambda net: net.update(later=[calls, "iptables", "nat", copy.deepcopy(net["iptables"]["nat"])]))
                self.sh("ab_rules_clear")
                self.assertNotIn("later", self.load("net"))
                self.assertEqual(self.load("net")["iptables"]["nat"], before)

    def test_the_rule_for_the_way_out_goes_again_too(self):
        # The same with the table that has it, and with the core's rules already gone.
        before = self.load("net")["iptables"]["mangle"]
        for calls in (7, 12, 25, 40):
            with self.subTest(calls):
                self.before_start(EXAMPLE_MARKS)
                self.sh("ab_unmark")
                self.install_rules()
                self.change(lambda net: net.update(later=[calls, "iptables", "mangle", copy.deepcopy(net["iptables"]["mangle"])]))
                self.sh("ab_rules_clear")
                self.assertNotIn("later", self.load("net"))
                self.assertEqual(self.load("net")["iptables"]["mangle"], before)
        # The core has taken its own away itself, and the other program read the table when only this one was left.
        for later in (False, True):
            self.before_start(EXAMPLE_MARKS)
            self.sh("ab_unmark")
            if later:
                self.change(lambda net: net.update(later=[len(calls) - 2, "iptables", "mangle", copy.deepcopy(net["iptables"]["mangle"])]))
            start = len(self.calls())
            self.sh("ab_rules_clear")
            calls = [call for call in self.calls()[start:] if call[0] in ("iptables", "ip6tables")]
        self.assertNotIn("later", self.load("net"))
        self.assertEqual(self.load("net")["iptables"]["mangle"], before)

    def test_the_rule_for_the_way_out_stays_as_long_as_the_core_s(self):
        # Another program holds the tables for a while, so nobody can tell what is still there. Then some rules cannot be deleted.
        unmark = "-m mark --mark 0x4/0xff00ffff -j MARK --set-xmark 0x0/0xff00ffff"
        before = {tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}
        for what, hold, code in (("listing", '*" -S "*) echo >>"$RUN/looks"; [ "$(wc -l <"$RUN/looks")" -gt 9 ] || return 4', 0),
                                 ("deleting", '*" mangle -D PREROUTING "*) return 1', 1)):
            with self.subTest(what):
                self.before_start(EXAMPLE_MARKS)
                self.sh("ab_unmark")
                self.install_rules()
                stub = f'ab_ipt() {{ case " $* " in {hold};; esac; "$@" 2>/dev/null; }}; '
                self.assertEqual(self.run_sh(stub + "ab_rules_clear").returncode, code)
                self.assertEqual(self.calls("leak"), [])
                net = self.load("net")
                self.assertEqual([net[tool]["mangle"]["POSTROUTING"] for tool in before], [[unmark] if code else []] * 2)
        self.sh("ab_rules_clear")
        self.assertEqual({tool: self.load("net")[tool] for tool in before}, before)

    def test_rules_that_stay_are_reported(self):
        self.before_start()
        self.install_rules()
        result = self.run_sh('ab_ipt() { case " $* " in *" -S "*) "$@" 2>/dev/null;; *) return 1;; esac; }; ab_rules_clear')
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertIn("\tw\t有规则没能撤掉，重启路由器可以清除\n", (self.run_dir / "log").read_text())

    def test_every_chain_is_looked_at(self):
        # The listing of a table ends at a target without a library, and jumps of the core may come after it.
        self.before_start()
        self.install_rules()
        before = self.load("net")["iptables"]["nat"]["PREROUTING"][1:]
        self.change(lambda net: (net["iptables"]["nat"]["PREROUTING"].append("-i ppp0 -j FULLCONENAT"), net["iptables"]["nat"].update({"sing-box-output": ["-j RETURN"]}),
                                 net["iptables"]["nat"]["OUTPUT"].insert(0, "-j sing-box-output"), net.update(missing=["FULLCONENAT"])))
        self.sh('ab_hooks >"$RUN/hooks"')
        self.assertIn("iptables nat -A OUTPUT -j sing-box-output", (self.run_dir / "hooks").read_text().splitlines())
        self.sh("ab_rules_clear")
        nat = self.load("net")["iptables"]["nat"]
        self.assertEqual((nat["PREROUTING"], nat["OUTPUT"]), ([*before, "-i ppp0 -j FULLCONENAT"], []))
        self.assertFalse([chain for chain in nat if chain.startswith("sing-box-")])

    def test_clear_uses_the_numbers_in_the_config(self):
        before = self.load("net")["rules4"]
        self.before_start('{ "inbounds": [{ "type": "tun", "auto_route": true, "auto_redirect": true,\n"iproute2_rule_index" : 12000, "auto_redirect_iproute2_fallback_rule_index":40000,"auto_redirect_nfqueue": 7 }] }')
        self.install_rules(start=12000, fallback=40000)
        self.sh("ab_rules_clear")
        self.assertEqual(self.load("net")["rules4"], before)
        self.queue(90, 10, number=7)
        self.assertEqual(self.sh('ab_queue; echo "$AB_BACKLOG"'), "90\n")

    def plan(self, text, marks=False):
        """What the plugin reads in a config, with the marks or without them."""
        self.config(text)
        self.sh("ab_net_plan")
        return sorted(line for line in (self.run_dir / "plan").read_text().splitlines() if line.startswith("marks ") == marks)

    def test_the_marks_are_the_configs_or_the_usual_ones(self):
        text = '{ "inbounds": [{ "type": "tun", "auto_route": true, %s "auto_redirect": true }] }'
        for marks, wanted in {'': ["0x2023 0x2024"], '"auto_redirect_output_mark": "0x4", "Auto_Redirect_Input_Mark": 3,': ["3 0x4"],
                              # Zero means the usual one, and what no shell can read says nothing.
                              '"auto_redirect_input_mark": 0, "auto_redirect_output_mark": "0x0",': ["0x2023 0x2024"], '"auto_redirect_output_mark": "0b100",': [],
                              '"auto_redirect": false, "x": { "auto_redirect": true },': []}.items():
            with self.subTest(marks):
                self.assertEqual(self.plan(text % marks if '": false' not in marks else text.replace(', %s "auto_redirect": true', ', "auto_redirect": false'), marks=True), [f"marks {line}" for line in wanted])

    def test_the_config_is_read_as_the_core_reads_it(self):
        tun = '"type": "tun", "auto_route": true, "auto_redirect": true'
        usual = ["queue 100", "rule 1", "rule 32768", "rules 9000"]
        self.assertEqual(self.plan(EXAMPLE), usual)
        for text, wanted in {
                # Without a tun that installs something there is nothing to look for.
                '{}': [],
                '{ "inbounds": [{ "type": "tun", "auto_route": false, "auto_redirect": false }] }': [],
                '{ "inbounds": [{ "type": "tun", "auto_route": true }] }': ["rules 9000"],
                # Comments hide, wherever they begin, and a string may look like one.
                '{ "inbounds": [{ %s\n // , "auto_redirect_nfqueue": 7\n # , "iproute2_rule_index": 8\n }] }' % tun: usual,
                '{ /* "log": { "level": "warn" }, */ "inbounds": [{ /* a\n "iproute2_rule_index": 8, /* b\n c */ %s }] }' % tun: usual,
                '{ "u": "https://a.b/*c", "inbounds": [{ %s, "iproute2_rule_index": 12000 /* x */ }], "v": "*/ # //" }' % tun:
                    ["queue 100", "rule 1", "rule 32768", "rules 12000"],
                # So may the text of a string. A quote in it does not end it, and a backslash at its end does not hide the quote.
                '{ "x": "\\"auto_redirect_nfqueue\\": 7", "y": "\\\\", "inbounds": [{ %s }] }' % tun: usual,
                # A name and its value may be apart.
                '{ "inbounds": [{ %s, "auto_redirect_nfqueue"\n\n // a\n :\n /* b */ 7\n, "auto_redirect_iproute2_fallback_rule_index":\n40000 }] }' % tun:
                    ["queue 7", "rule 1", "rule 40000", "rules 9000"],
                # Two of them, and only one has a number of its own.
                '{ "inbounds": [{ %s }, { "type": "tun", "auto_route": true, "iproute2_rule_index": 12000 }] }' % tun: usual[:3] + ["rules 12000", "rules 9000"],
                # Zero means the usual number.
                '{ "inbounds": [{ %s, "auto_redirect_nfqueue": 0, "iproute2_rule_index": 0 }] }' % tun: usual,
                # Each tun has numbers of its own, and those of one that does not route say nothing.
                '{ "inbounds": [{ %s }, { "type": "tun", "auto_route": false, "iproute2_rule_index": 12000, "auto_redirect_nfqueue": 7 }] }' % tun: usual,
                '{ "inbounds": [{ "type": "tun", "auto_redirect_nfqueue": 7, "auto_route": true }, { %s }] }' % tun: usual,
                # What lies deeper inside a tun is passed over, and what follows it is the tun's again.
                '{ "inbounds": [{ "type": "tun", "platform": { "http_proxy": { "enabled": true, "x": [{ "y": {} }] } },\n "auto_route": true, "iproute2_rule_index": 12000 }] }':
                    ["rules 12000"],
                # The families of the tun's addresses, as a list or a single one
                '{ "inbounds": [{ %s, "address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"] }] }' % tun: ["family 4", "family 6", usual[0], "redirect 4", "redirect 6"] + usual[1:],
                '{ "inbounds": [{ "address": "fdfe:dcba:9876::1/126", %s }] }' % tun: ["family 6", usual[0], "redirect 6"] + usual[1:],
                # One tun redirects, and another one has the IPv6 address.
                '{ "inbounds": [{ %s, "address": ["172.19.0.1/30"] }, { "type": "tun", "auto_route": true, "address": ["fd00::1/126"] }] }' % tun: ["family 4", "family 6", usual[0], "redirect 4"] + usual[1:],
                '{ "inbounds": [{ %s, "address": [\n // "fdfe:dcba:9876::1/126",\n "172.19.0.1/30"\n ], "auto_redirect_nfqueue": 7 }] }' % tun:
                    ["family 4", "queue 7", "redirect 4", "rule 1", "rule 32768", "rules 9000"],
                '{ "inbounds": [{ %s, "address": [] }] }' % tun: usual,
                # Those of other objects, and of a tun that installs nothing, say nothing.
                '{ "endpoints": [{ "type": "wireguard", "address": ["10.0.0.2/32", "fd00::2/128"] }], "inbounds": [{ %s }] }' % tun: usual,
                '{ "inbounds": [{ "type": "tun", "address": ["172.19.0.1/30"] }, { "type": "tun", "auto_route": true, "address": ["fd00::1/126"] }] }':
                    ["family 6", "rules 9000"]}.items():
            with self.subTest(text):
                self.assertEqual(self.plan(text), wanted)
                # The same on a single line, where no comment needs the line's end.
                if "//" not in text and "#" not in text:
                    self.assertEqual(self.plan(text.replace("\n", " ")), wanted)

    def test_the_plan_reads_escaped_strings_and_ignores_case_in_names(self):
        plain = '{ "inbounds": [{ "type": "tun", "auto_redirect": true, "auto_route": true, "address": ["fd00::1/126"], "iproute2_rule_index": 9100 }] }'
        escaped = r'''{ "inbounds": [{
            "auto\u005fredirect": true,
            "type": "tun",
            "Auto_Route": true,
            "ADDRESS": ["fd00\u003a\u003a1/126"],
            "IPROUTE2_rule_index": 9100
        }] }'''
        self.assertEqual(self.plan(escaped), self.plan(plain))
        self.assertEqual(self.plan(r'{"log": {"level": "i\u006efo"}}'), [])
        self.assertEqual(self.plan(r'{"log": {"level": "\u0049nfo"}}'), ["quiet"])

    def test_a_config_that_hides_the_start_is_known(self):
        for text, quiet in {
                '{}': False, '{ "log": {} }': False, '{ "log": { "level": "info" } }': False, '{ "log": { "level": "trace", "disabled": false } }': False,
                '{ "log": { "level": "info", "output": "stderr" } }': False, '{ "log": { "level": "info", "output": "" } }': False,
                '{ "log": { // "level": "info"\n "level":\n "warn" } }': True, '{ "log": { "level": "error" /* "info" */ } }': True,
                '{ "log": { "level": "info", "disabled": true } }': True, '{ "log": { "output": "box.log" } }': True}.items():
            with self.subTest(text):
                self.assertEqual("quiet" in self.plan(text), quiet)

    def test_a_large_config_is_read_quickly(self):
        # A list of 20,000 names inside the config, as a tool writes it: all on one line.
        names = ", ".join(f'"name-{number}.example.com"' for number in range(20000))
        text = '{ "route": { "rules": [{ "domain_suffix": [%s] }] }, %s' % (names, EXAMPLE[1:])
        began = time.monotonic()
        self.assertEqual(self.plan(text), ["queue 100", "rule 1", "rule 32768", "rules 9000"])
        self.assertLess(time.monotonic() - began, 3)
        # One long text with many escapes, such as a list that somebody has put into a string
        text = '{ "x": "%s", %s' % ("name.example.com\\n" * 30000, EXAMPLE[1:])
        began = time.monotonic()
        self.assertEqual(self.plan(text), ["queue 100", "rule 1", "rule 32768", "rules 9000"])
        self.assertLess(time.monotonic() - began, 3)

    def test_clear_leaves_what_others_add_meanwhile(self):
        # Without a tun the core installs nothing, so nothing that appears is its own.
        self.before_start('{ "inbounds": [{ "type": "mixed" }] }')
        self.change(lambda net: net["rules4"].extend([[1, "from 192.168.50.7 lookup 400"], [9005, "from all fwmark 0x1 lookup 401"]]))
        before = self.load("net")
        self.sh("ab_rules_clear")
        self.assertEqual({name: self.load("net")[name] for name in ("iptables", "rules4", "routes")}, {name: before[name] for name in ("iptables", "rules4", "routes")})
        # Nor is the packet queue of another program.
        self.queue(90, 10)
        self.assertEqual(self.sh('ab_queue; echo "$AB_BOUND/$AB_BACKLOG"'), "0/0\n")

    def test_clear_leaves_rules_that_others_add_while_the_core_runs(self):
        # Once the core has started, its rules are known by what they say.
        self.before_start()
        self.install_rules()
        self.sh('ab_hooks >"$RUN/hooks"')
        others = [[1, "from 192.168.50.7 lookup 400"], [32768, "from all fwmark 0x9 lookup 401"]]
        self.change(lambda net: (net["rules4"].extend(others), net["routes"].update({"400": ["default dev wgc2"], "401": ["local default dev lo"]})))
        self.sh("ab_rules_clear")
        net = self.load("net")
        self.assertEqual([rule for rule in net["rules4"] if rule in others], others)
        self.assertEqual({name: net["routes"].get(name) for name in ("400", "401")}, {"400": ["default dev wgc2"], "401": ["local default dev lo"]})
        self.assertFalse([rule for rule in net["rules4"] if rule in network.policy()])

    def test_rules_that_stay_keep_their_owner(self):
        # Without the notes of the start, the next run would take what is left for another program's.
        self.before_start()
        self.install_rules()
        fake = self.bin / "ip"
        result = self.run_sh(f'ip() {{ [ "$3" != del ] || return 2; "{fake}" "$@"; }}; ab_net_back')
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertEqual(sorted(path.name for path in self.run_dir.iterdir() if path.name in ("net", "plan")), ["net", "plan"])
        self.assertTrue([rule for rule in self.load("net")["rules4"] if rule in network.policy()])
        self.sh("ab_net_back")
        self.assertFalse([rule for rule in self.load("net")["rules4"] if rule in network.policy()])
        self.assertFalse((self.run_dir / "net").exists())

    def test_a_list_of_rules_that_cannot_be_read_flushes_no_table(self):
        # The firmware has cleared the core's rules, and the list of the others does not come. An IPv6 route also begins with
        # a number and a colon.
        self.change(lambda net: (net["routes"].update({"70000": ["local default dev lo"], "254": ["2001:db8::/64 dev br0"]}),
                                 [net[rules].append([5, "from all fwmark 0x9 lookup 70000"]) for rules in ("rules4", "rules6")]))
        self.before_start()
        self.install_rules()
        self.change(lambda net: [net[rules].remove(rule) for rules in ("rules4", "rules6") for rule in network.policy()])
        fake = self.bin / "ip"
        result = self.run_sh(f'ip() {{ [ "$2" != rule ] || return 1; "{fake}" "$@"; }}; ab_rules_clear')
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertIn("70000", self.load("net")["routes"])

    def test_rules_that_cannot_be_listed_are_not_taken_for_gone(self):
        # The core's rules are still there, but their list does not come this time.
        self.before_start()
        self.install_rules()
        fake = self.bin / "ip"
        result = self.run_sh(f'ip() {{ [ "$2 $#" != "rule 2" ] || return 1; "{fake}" "$@"; }}; ab_net_back')
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertTrue((self.run_dir / "net").exists())
        self.assertTrue([rule for rule in self.load("net")["rules4"] if rule in network.policy()])
        self.sh("ab_net_back")
        self.assertFalse([rule for rule in self.load("net")["rules4"] if rule in network.policy()])
        self.assertFalse((self.run_dir / "net").exists())

    def test_rules_of_one_family_go_while_the_others_cannot_be_listed(self):
        # With strict_route they would close the family that can be listed for every device, until the other list comes.
        self.before_start()
        self.install_rules()
        fake = self.bin / "ip"
        result = self.run_sh(f'ip() {{ [ "$1 $2 $#" != "-6 rule 2" ] || return 1; "{fake}" "$@"; }}; ab_net_back')
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        net = self.load("net")
        self.assertEqual([bool([rule for rule in net[rules] if rule in network.policy()]) for rules in ("rules4", "rules6")], [False, True])
        # No table goes before all is known.
        self.assertTrue({REDIRECT_TABLE, TUN_TABLE} <= set(net["routes"]))
        self.sh("ab_net_back")
        net = self.load("net")
        self.assertFalse([rule for rule in net["rules6"] if rule in network.policy()])
        self.assertFalse({REDIRECT_TABLE, TUN_TABLE} & set(net["routes"]))

    def test_a_list_of_rules_that_breaks_off_is_no_snapshot(self):
        self.config()
        fake = self.bin / "ip"
        result = self.run_sh(f'ip() {{ if [ "$2 $#" = "rule 2" ]; then printf "0:\\tfrom all lookup local \\n"; return 1; fi; "{fake}" "$@"; }}; '
                             'ab_net_plan; ab_net_save')
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.run_dir / "net").exists())

    def test_a_family_that_the_tun_has_no_address_of_has_none_of_its_rules(self):
        # sing-tun installs policy rules only for the families that the tun has addresses of.
        self.before_start('{ "inbounds": [{ "type": "tun", "address": ["172.19.0.1/30"], "auto_route": true, "auto_redirect": true }] }')
        self.install_rules()
        self.change(lambda net: net.update(rules6=[rule for rule in net["rules6"] if rule not in network.policy()]))
        self.sh('ab_hooks >"$RUN/hooks"')
        others = [[9001, "from all fwmark 0x1 lookup 402"], [1, "from 2001:db8::/32 lookup 403"], [32768, "from all fwmark 0x9 lookup 404"]]
        self.change(lambda net: net["rules6"].extend(others))
        self.sh("ab_rules_clear")
        net = self.load("net")
        self.assertEqual([rule for rule in net["rules6"] if rule in others], others)
        self.assertFalse([rule for rule in net["rules4"] if rule in network.policy()])

    def test_a_run_without_a_redirect_leaves_the_chains_of_others(self):
        # Another sing-box, with auto_redirect, that this plugin does not run
        self.before_start('{ "inbounds": [{ "type": "tun", "auto_route": true }] }')
        self.change(network.install)
        before = self.load("net")
        self.assertNotIn("iptables", self.sh("ab_hooks"))
        self.sh("ab_rules_clear")
        self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, {tool: before[tool] for tool in ("iptables", "ip6tables")})

    def test_the_list_of_the_start_stays_with_rules_that_stay(self):
        # Without it, the next attempt would take a rule of another program for the core's.
        self.before_start()
        self.install_rules()
        self.sh('ab_hooks >"$RUN/hooks"')
        other = [1, "from 192.168.50.7 lookup 400"]
        self.change(lambda net: net["rules4"].append(other))
        fake = self.bin / "ip"
        result = self.run_sh(f'ip() {{ [ "$3" != del ] || return 2; "{fake}" "$@"; }}; ab_net_back || ab_files_clear')
        self.assertEqual(result.returncode, 0)
        self.sh("ab_net_back")
        net = self.load("net")
        self.assertIn(other, net["rules4"])
        self.assertFalse([rule for rule in net["rules4"] if rule in network.policy()])

    def test_a_rule_that_differs_from_the_cores_in_its_table_is_not_the_cores(self):
        # Only the rule of priority 1 gets a table with a new number each time. The others name the tun's table.
        self.before_start()
        self.install_rules()
        self.sh('ab_hooks >"$RUN/hooks"')
        other = [9001, "from all fwmark 0x2023 lookup 402"]
        self.change(lambda net: (net["rules4"].append(other), net["routes"].update({"402": ["default dev wgc2"]})))
        self.sh("ab_rules_clear")
        net = self.load("net")
        self.assertIn(other, net["rules4"])
        self.assertEqual(net["routes"].get("402"), ["default dev wgc2"])
        self.assertFalse([rule for rule in net["rules4"] if rule in network.policy()])

    def test_a_family_without_an_address_has_only_the_closing_rule_of_the_core(self):
        # strict_route closes it with an unreachable rule. Another program adds a rule there while the core starts, before
        # the list of the core's rules is taken.
        self.before_start('{ "inbounds": [{ "type": "tun", "address": ["172.19.0.1/30"], "auto_route": true, "auto_redirect": true, '
                          '"strict_route": true }] }')
        self.install_rules()
        closing, other = [9000, "from all unreachable"], [9001, "from all fwmark 0x1 lookup 402"]
        self.change(lambda net: net.update(rules6=[rule for rule in net["rules6"] if rule not in network.policy()] + [closing, other]))
        self.sh('ab_hooks /dev/null >"$RUN/hooks"')
        self.sh("ab_rules_clear")
        rules6 = self.load("net")["rules6"]
        self.assertIn(other, rules6)
        self.assertNotIn(closing, rules6)

    def test_a_table_that_cannot_be_listed_is_not_taken_for_clean(self):
        # Another program holds it for longer than the plugin tries again.
        self.before_start()
        self.install_rules()
        busy = 'ab_ipt() { case " $* " in *" iptables -t nat -S "*) return 4;; esac; "$@" 2>/dev/null; }; '
        result = self.run_sh(busy + "ab_net_back")
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertTrue((self.run_dir / "net").exists())
        self.assertIn("不知道撤干净了没有", (self.run_dir / "log").read_text())
        self.assertEqual(self.run_sh(busy + "ab_hooks").returncode, 1)
        # Whatever can be listed goes at once: devices would wait for a core that has ended. A routing table stays as long as a jump may lead there.
        net = self.load("net")
        self.assertEqual({(tool, table) for tool, table, *_ in network.jumps(net)}, {("iptables", "nat")})
        self.assertTrue({REDIRECT_TABLE, TUN_TABLE} <= set(net["routes"]))
        self.sh("ab_net_back")
        self.assertEqual(network.jumps(self.load("net")), {})
        self.assertFalse({REDIRECT_TABLE, TUN_TABLE} & set(self.load("net")["routes"]))
        self.assertEqual([name for name in ("net", "gone") if (self.run_dir / name).exists()], [])

    def test_a_plan_that_cannot_be_made_leaves_the_last_one(self):
        self.config()
        (self.run_dir / "plan").write_text("queue 100\n")
        self.assertNotEqual(self.run_sh("awk() { return 2; }; ab_net_plan").returncode, 0)
        self.assertEqual((self.run_dir / "plan").read_text(), "queue 100\n")

    def test_a_run_without_a_redirect_leaves_the_rest_alone(self):
        # Only auto_redirect makes tables of that kind, and changes these parameters.
        self.change(lambda net: net["routes"].update({"70000": ["local default dev lo"]}))
        self.before_start('{ "inbounds": [{ "type": "mixed" }, { "type": "tun", "auto_route": true }] }')
        self.sysctl("ipv4/conf/br0/rp_filter", "0")
        self.sysctl("ipv4/ip_forward", "0")
        self.sh("ab_rules_clear; ab_net_restore")
        self.assertIn("70000", self.load("net")["routes"])
        self.assertEqual((self.sysctl("ipv4/conf/br0/rp_filter"), self.sysctl("ipv4/ip_forward")), ("0", "0"))

    def test_what_a_whole_list_of_rules_has(self):
        """What the core always installs, by family: with auto_redirect jumps in every table that it uses, and policy rules."""
        four = ["iptables nat -A PREROUTING -j sing-box-prerouting", "iptables mangle -A PREROUTING -j sing-box-prerouting-prematch",
                "iptables filter -A INPUT -j sing-box-input", "4 1 from all lookup"]
        six = ["ip6tables mangle -A PREROUTING -j sing-box-prerouting-prematch", "ip6tables filter -A INPUT -j sing-box-input", "6 1 from all lookup"]
        # strict_route closes the family that the tun has no address of.
        closed = ["ip6tables filter -A OUTPUT -j sing-box-unreachable-output", "6 9000 from all unreachable"]
        redirect, route = "queue 100\nrule 1\nrule 32768\nrules 9000\n", "rules 9000\n"
        routes4, routes6 = ["4 9000 from all to 172.19.0.0/30 lookup"], ["6 9000 from all to fdfe:dcba:9876::/126 lookup"]
        # With the families that the tun has addresses of, each of them has to be there.
        both, v4 = "family 4\nfamily 6\n", "family 4\n"
        # Which of them are redirected depends on the tun: another one may only route.
        redirect4, redirect6 = "redirect 4\n", "redirect 6\n"
        for plan, hooks, whole in ((redirect, four + six, True), (redirect, four, True), (redirect, four + closed, True), (redirect, four[1:] + six, False),
                                   (redirect, four[:3] + six, False), (redirect, four + six[1:], False), (redirect, [], False),
                                   (route, routes4, True), (route, closed[1:], False), (route, [], False), ("", [], True),
                                   (redirect + both + redirect4 + redirect6, four + six, True), (redirect + both + redirect4 + redirect6, four, False), (redirect + both + redirect4 + redirect6, six, False),
                                   (redirect + v4 + redirect4, four, True), (redirect + v4 + redirect4, four + closed, True), (redirect + "family 6\n" + redirect6, six, True),
                                   (redirect + both + redirect4, four + routes6, True), (redirect + both + redirect4, four, False), (redirect + both + redirect4, routes4 + routes6, False),
                                   (redirect + both + redirect6, routes4 + six, True), (redirect + both + redirect6, routes4 + routes6, False),
                                   (route + both, routes4 + routes6, True), (route + both, routes6, False), (route + both, routes4, False),
                                   (route + v4, routes4, True), (route + v4, routes4 + closed[1:], True),
                                   # Rules inside a chain do not stand for the jump into it.
                                   (redirect, four + six + ["iptables nat rules sing-box-prerouting 4"], True),
                                   (redirect, four[1:] + six + ["iptables nat rules sing-box-prerouting 4"], False)):
            with self.subTest(plan=plan, hooks=hooks):
                self.sh(":")
                (self.run_dir / "plan").write_text(plan)
                (self.run_dir / "hooks").write_text("".join(line + "\n" for line in hooks))
                self.assertEqual(self.run_sh("ab_hooks_whole").returncode == 0, whole)

    def test_clear_twice_is_harmless(self):
        self.before_start()
        self.install_rules()
        self.sh("ab_rules_clear")
        state = self.load("net")
        self.sh("ab_rules_clear")
        self.assertEqual(self.load("net"), state)

    def test_clear_waits_for_other_programs(self):
        self.before_start()
        self.install_rules()
        self.change(lambda net: net.update(codes=[4, 0, 4, 4, 0, 0, 4]))
        self.sh("ab_rules_clear")
        self.assertFalse([chain for tool in ("iptables", "ip6tables") for chains in self.load("net")[tool].values()
                          for chain in chains if chain.startswith("sing-box-")])

    # Kernel parameters

    def test_restore_writes_the_saved_values(self):
        self.before_start()
        self.install_rules()
        self.sysctl("ipv6/conf/all/forwarding", "1")
        self.sysctl("ipv6/conf/ppp0/accept_ra", "2")
        # A restarted core finds its own values: they must not replace the saved ones.
        self.sh("ab_net_save; ab_net_restore")
        self.assertEqual([self.sysctl(f"ipv4/conf/{name}/rp_filter") for name in ("all", "default", "br0", "ppp0", "iptv")], ["-1", "1", "1", "1", "0"])
        self.assertEqual((self.sysctl("ipv6/conf/all/forwarding"), self.sysctl("ipv6/conf/ppp0/accept_ra")), ("0", "1"))
        self.assertEqual(self.sysctl("ipv4/ip_forward"), "1")
        # The next start saves anew.
        self.sysctl("ipv4/conf/br0/rp_filter", "2")
        self.sh("ab_net_save")
        self.sysctl("ipv4/conf/br0/rp_filter", "0")
        self.sh("ab_net_restore")
        self.assertEqual(self.sysctl("ipv4/conf/br0/rp_filter"), "2")

    def test_parameters_go_back_only_once(self):
        # The rules could not be taken away the first time. Meanwhile the firmware sets a parameter to the value that the core had set.
        self.before_start()
        self.install_rules()
        fake = self.bin / "ip"
        self.assertEqual(self.run_sh(f'ip() {{ [ "$3" != del ] || return 2; "{fake}" "$@"; }}; ab_net_back').returncode, 1)
        self.assertEqual(self.sysctl("ipv4/conf/br0/rp_filter"), "1")
        self.sysctl("ipv4/conf/br0/rp_filter", "0")
        self.sh("ab_net_back")
        self.assertEqual((self.sysctl("ipv4/conf/br0/rp_filter"), self.sysctl("ipv4/conf/ppp0/rp_filter")), ("0", "1"))

    def test_save_reads_the_kernels_own_files(self):
        # The kernel answers only the first read of such a file, and the shell reads one byte at a time.
        self.sh("ab_net_save", env={"AIRBOX_PROC": "/proc"})
        saved = dict(line.split(" ", 1) for line in (self.run_dir / "net").read_text().splitlines() if line.startswith("ipv"))
        for name in ("ipv4/ip_forward", "ipv4/conf/all/rp_filter", "ipv4/conf/lo/rp_filter"):
            self.assertEqual(saved.get(name), (Path("/proc/sys/net") / name).read_text().strip(), name)

    def test_restore_keeps_what_the_firmware_set_meanwhile(self):
        self.before_start()
        self.install_rules()
        self.sysctl("ipv4/conf/ppp0/rp_filter", "2")
        # The user turned IPv6 on: forwarding is now the firmware's own wish.
        self.store("nvram", {"ipv6_service": "dhcp6"})
        self.sysctl("ipv6/conf/all/forwarding", "1")
        self.sysctl("ipv6/conf/ppp0/accept_ra", "2")
        # And an interface went away.
        (self.proc / "sys/net/ipv4/conf/br0/rp_filter").unlink()
        self.sh("ab_net_restore")
        self.assertEqual(self.sysctl("ipv4/conf/ppp0/rp_filter"), "2")
        self.assertEqual((self.sysctl("ipv6/conf/all/forwarding"), self.sysctl("ipv6/conf/ppp0/accept_ra")), ("1", "2"))
        self.assertFalse((self.proc / "sys/net/ipv4/conf/br0/rp_filter").exists())

    # Watching

    def lost(self):
        return self.run_sh("ab_hooks_lost").returncode == 0

    def test_lost_hooks_are_noticed(self):
        self.before_start()
        # A config without a tun installs nothing, so nothing can be lost.
        self.sh('ab_hooks >"$RUN/hooks"')
        self.assertFalse(self.lost())
        self.install_rules()
        self.sh('ab_hooks >"$RUN/hooks"')
        whole = self.load("net")
        self.assertFalse(self.lost())

        def without(tool, table, chain, rule):
            net = copy.deepcopy(whole)
            net[tool][table][chain].remove(rule)
            return net
        cases = {"nat": without("iptables", "nat", *JUMPS["nat"][0]), "mangle": without("iptables", "mangle", *JUMPS["mangle"][1]),
                 "ipv6": without("ip6tables", "filter", *JUMPS["filter"][3])}
        for family in "46":
            cases["rules" + family] = {**whole, "rules" + family: [rule for rule in whole["rules" + family] if rule[0] != 9002]}
        for name, net in cases.items():
            with self.subTest(name):
                self.store("net", net)
                self.assertTrue(self.lost())
        # Another random table number, or another plugin's rule above ours, is no loss.
        net = copy.deepcopy(whole)
        net["rules4"] = [[priority, text.replace(REDIRECT_TABLE, "1893")] for priority, text in net["rules4"]]
        net["iptables"]["nat"]["PREROUTING"].insert(0, "-p udp -j RETURN")
        self.store("net", net)
        self.assertFalse(self.lost())

    def test_rules_missing_inside_the_chains_of_the_core_are_noticed(self):
        # fancyss, for one, deletes every rule of the mangle table that has 0x7 anywhere in it when it is switched off or removed.
        self.before_start()
        self.install_rules()
        # The table nat can only be listed up to a target without a library.
        self.change(lambda net: net.update(missing=["FULLCONENAT"]))
        self.sh('ab_hooks >"$RUN/hooks"')
        whole = self.load("net")

        def lost(edit):
            net = copy.deepcopy(whole)
            edit(net)
            self.store("net", net)
            return self.run_sh('ab_hooks_lost && echo "$AB_LOST"').stdout.strip()
        self.assertEqual(lost(lambda net: None), "")
        for tool, table, chain in (("iptables", "mangle", "prerouting-prematch"), ("iptables", "nat", "prerouting"), ("ip6tables", "filter", "reset")):
            with self.subTest(f"{tool} {table} {chain}"):
                self.assertEqual(lost(lambda net: net[tool][table][f"sing-box-{chain}"].pop(0)), "rules")
        # A table that is replaced takes the jumps along: that is the firmware.
        self.assertEqual(lost(lambda net: (net["iptables"]["mangle"]["PREROUTING"].pop(0), net["iptables"]["mangle"]["sing-box-cont-1"].clear())), "jumps")
        # The core listens on another port after a reload, refills these chains when an address of the router changes, and others may add rules.
        self.assertEqual(lost(lambda net: net["iptables"]["nat"].update({"sing-box-prerouting": ["-p tcp -j REDIRECT --to-ports 40001", "-j sing-box-local-7"]})), "")
        self.assertEqual(lost(lambda net: net["iptables"]["mangle"]["sing-box-local-2"].clear()), "")
        self.assertEqual(lost(lambda net: net["iptables"]["mangle"]["sing-box-cont-1"].append("-j ACCEPT")), "")

    # What comes out of the tun

    ADMITTED = ["-i tun0 -j ACCEPT", "-o tun0 -j ACCEPT"]

    def tuns(self, *names, routed=None, pid=4242, table=TUN_TABLE):
        """Let the core with the number PID have these interfaces open, and its policy rules lead into those in ROUTED, or into all of them."""
        policy = [[priority, text.replace(f"lookup {TUN_TABLE}", f"lookup {table}")] for priority, text in network.policy()]
        self.change(lambda net: (net.update({rules: [rule for rule in net[rules] if rule not in network.policy()] + policy for rules in ("rules4", "rules6")}),
                                 net["routes"].update({table: [f"default via 172.19.0.2 dev {name}" for name in (names if routed is None else routed)],
                                                       REDIRECT_TABLE: ["local 127.0.0.1 dev br0"]})))
        folder = self.proc / str(pid) / "fdinfo"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        (folder / "3").write_text("pos:\t0\nflags:\t0100002\nmnt_id:\t9\n")
        for number, name in enumerate(names, 7):
            (folder / str(number)).write_text(f"pos:\t0\nflags:\t0104002\nmnt_id:\t17\niff:\t{name}\n")

    def admit(self, new="new", table="filter"):
        """What the tables have after it, and how many of its calls changed something there."""
        before = len(self.calls())
        self.sh(f"ab_core() {{ AB_PID=4242; }}; ab_core; ab_admit {new}")
        net = self.load("net")
        return {tool: net[tool][table] for tool in ("iptables", "ip6tables")}, len([call for call in self.calls()[before:] if table in call and "-S" not in call])

    def test_the_tun_gets_through_the_firmwares_filter(self):
        self.before_start()
        self.tuns("tun0")
        # Each table ends in a way of its own: with a log, without a rule, and with a rule that somebody added behind the end.
        self.change(lambda net: (net["iptables"]["filter"].update(FORWARD=["-m mac --mac-source 02:00:00:00:00:01 -j DROP", "-i br0 -j ACCEPT", "-j logdrop"]),
                                 net["ip6tables"]["filter"].update(INPUT=["-i br0 -j ACCEPT", "-j REJECT --reject-with icmp6-port-unreachable", "-j DROP", "-i wg0 -j ACCEPT"],
                                                                   FORWARD=["-i br0 -o ppp0 -j ACCEPT"])))
        found, _ = self.admit()
        # What the firmware forbids stays forbidden, as with its parental controls.
        self.assertEqual(found["iptables"], {"INPUT": ["-i br0 -j ACCEPT", "-j airbox-tun", "-j DROP"], "OUTPUT": [], "airbox-tun": self.ADMITTED,
                                             "FORWARD": ["-m mac --mac-source 02:00:00:00:00:01 -j DROP", "-i br0 -j ACCEPT", "-j airbox-tun", "-j logdrop"]})
        self.assertEqual(found["ip6tables"], {"INPUT": ["-i br0 -j ACCEPT", "-j airbox-tun", "-j REJECT --reject-with icmp6-port-unreachable", "-j DROP", "-i wg0 -j ACCEPT"],
                                              "OUTPUT": [], "airbox-tun": self.ADMITTED, "FORWARD": ["-i br0 -o ppp0 -j ACCEPT", "-j airbox-tun"]})
        # The minute task looks again, and changes nothing.
        self.assertEqual(self.admit(""), (found, 0))

    def test_the_way_out_of_the_tun_is_opened_again(self):
        self.before_start()
        self.tuns("tun0")
        whole, _ = self.admit()
        # The firmware writes the table anew, another program changes the chain or puts an end in front of it, and the tun has another name after a reload.
        self.change(lambda net: net["iptables"].update(filter={"INPUT": ["-i br0 -j ACCEPT", "-j DROP"], "FORWARD": ["-i br0 -j ACCEPT"], "OUTPUT": []}))
        self.assertEqual(self.admit("")[0], whole)
        self.change(lambda net: net["ip6tables"]["filter"].update({"airbox-tun": ["-i tun0 -j ACCEPT"]}))
        self.assertEqual(self.admit("")[0], whole)
        self.change(lambda net: net["iptables"]["filter"]["FORWARD"].insert(0, "-j DROP"))
        self.assertEqual(self.admit("")[0]["iptables"]["FORWARD"], ["-j airbox-tun", "-j DROP", "-i br0 -j ACCEPT"])
        # Nothing may stand between it and the end: that would no longer count for the tun.
        blocks = "-m mac --mac-source 02:00:00:00:00:01 -j DROP"
        self.change(lambda net: (net["iptables"]["filter"].update(FORWARD=["-i br0 -j ACCEPT", "-j airbox-tun", blocks, "-j DROP"]),
                                 net["ip6tables"]["filter"].update(FORWARD=["-i br0 -j ACCEPT", "-j airbox-tun", blocks])))
        found, _ = self.admit("")
        self.assertEqual([found[tool]["FORWARD"] for tool in found], [["-i br0 -j ACCEPT", blocks, "-j airbox-tun", "-j DROP"], ["-i br0 -j ACCEPT", blocks, "-j airbox-tun"]])
        self.assertEqual(self.admit(""), (found, 0))
        self.tuns("tun12", "home")
        found, _ = self.admit()
        self.assertEqual([found[tool]["airbox-tun"] for tool in found], [["-i tun12 -j ACCEPT", "-o tun12 -j ACCEPT", "-i home -j ACCEPT", "-o home -j ACCEPT"]] * 2)
        self.assertEqual(self.admit(), (found, 0))

    def test_only_the_tuns_that_the_core_routes_into_get_through(self):
        # A WireGuard endpoint lets others in through an interface of its own, and nobody but the core opens the way for the WAN.
        self.before_start()
        self.tuns("tun0", "wg7", routed=["tun0", "ppp0"])
        found, _ = self.admit()
        self.assertEqual([found[tool]["airbox-tun"] for tool in found], [self.ADMITTED] * 2)

    def test_a_tun_that_the_start_could_not_tell_gets_through_a_minute_later(self):
        # The list of the policy rules did not come.
        self.before_start()
        self.tuns("tun0")
        self.change(lambda net: net.update(ip_codes=[1]))
        self.assertEqual(self.admit()[1], 0)
        found, _ = self.admit("")
        self.assertEqual([found[tool]["airbox-tun"] for tool in found], [self.ADMITTED] * 2)

    def test_a_family_that_could_not_be_told_is_looked_at_again(self):
        # The routes of one family did not come: the list is not whole.
        self.before_start()
        self.tuns("tun0")
        self.change(lambda net: net.update(ip_codes=[0, 0, 0, 0, 1, 1]))
        found, _ = self.admit()
        self.assertEqual((found["iptables"].get("airbox-tun"), found["ip6tables"].get("airbox-tun")), (self.ADMITTED, None))
        found, _ = self.admit("")
        self.assertEqual([found[tool]["airbox-tun"] for tool in found], [self.ADMITTED] * 2)

    def test_a_look_at_the_tuns_that_came_to_nothing_is_no_answer(self):
        # It was cut off, or the files of the core could not be read, or its rules were not there: a tun that routes has all of it.
        self.before_start()
        self.tuns("tun0")
        folder, away = self.proc / "4242/fdinfo", self.proc / "4242/away"
        for what, code, back in (("cut off", "ab_tuns() { exit 1; }; ", lambda: None), ("no files", "", lambda: away.rename(folder)), ("no rules", "ab_core_policy() { :; }; ", lambda: None)):
            with self.subTest(what):
                if what == "no files":
                    folder.rename(away)
                self.run_sh(code + "ab_core() { AB_PID=4242; }; ab_core; ab_admit new")
                self.assertNotIn("airbox-tun", self.load("net")["iptables"]["filter"])
                back()
                found, _ = self.admit("")
                self.assertEqual([found[tool]["airbox-tun"] for tool in found], [self.ADMITTED] * 2)
                self.sh("ab_expel")

    def test_the_tuns_are_looked_for_once(self):
        # Every connection of the core is a file to look at.
        for text, names in ((EXAMPLE, ("tun0",)), ('{ "inbounds": [{ "type": "mixed" }] }', ())):
            with self.subTest(names):
                self.network_again()
                self.before_start(text)
                self.tuns(*names)
                self.admit()
                before = len(self.calls("ip"))
                self.admit("")
                self.assertEqual(len(self.calls("ip")), before)

    def test_a_routing_table_with_a_name_leads_into_the_tun_too(self):
        # The main table has routes into everything, also into an interface of a WireGuard endpoint.
        self.before_start()
        self.tuns("tun0", "wg7", routed=["tun0"], table="vpn")
        self.change(lambda net: (net["rules4"].append([9001, "from all lookup main suppress_prefixlength 0"]), net["routes"].update(main=["10.9.0.0/24 dev wg7", "default dev ppp0"])))
        found, _ = self.admit()
        self.assertEqual([found[tool]["airbox-tun"] for tool in found], [self.ADMITTED] * 2)

    def test_a_name_that_iptables_reads_as_many_gets_nothing_through(self):
        self.before_start()
        self.tuns("tun+")
        self.assertEqual(self.admit()[1], 0)

    def test_a_filter_with_an_unknown_target_is_read_chain_by_chain(self):
        self.before_start()
        self.tuns("tun0")
        self.change(lambda net: (net.update(missing=["NOTHERE"]), net["iptables"]["filter"].update({"AAA": ["-p tcp -j NOTHERE"]}), net["ip6tables"]["filter"]["FORWARD"].insert(0, "-p tcp -j NOTHERE")))
        found, _ = self.admit()
        self.assertEqual((found["iptables"]["INPUT"], found["iptables"]["FORWARD"], found["iptables"]["airbox-tun"]),
                         (["-i br0 -j ACCEPT", "-j airbox-tun", "-j DROP"], ["-i br0 -j ACCEPT", "-j airbox-tun"], self.ADMITTED))
        self.assertEqual(self.admit(""), (found, 0))
        # Where it stands in the chain itself, nobody can tell where the end is.
        self.assertNotIn("airbox-tun", found["ip6tables"])

    def test_nothing_gets_through_after_the_core_has_ended(self):
        # The guard clears up without the lock. What came after that would stay.
        self.before_start()
        self.tuns("tun0")
        before = {tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}
        self.sh("ab_core() { return 1; }; AB_PID=4242; ab_admit new")
        self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, before)

    def test_a_look_that_took_too_long_takes_nothing_from_the_next_core(self):
        # While the minute task looked after a core, that one ended and the guard has started another, which has its own way through the filter already.
        self.before_start(EXAMPLE_MARKS)
        self.tuns("tun3", pid=4343)
        self.sh("ab_core() { AB_PID=4343; }; ab_core; ab_admit new")
        whole = {tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}
        self.assertEqual([whole[tool]["filter"]["airbox-tun"] for tool in whole], [["-i tun3 -j ACCEPT", "-o tun3 -j ACCEPT"]] * 2)
        (self.run_dir / "tuns").write_text("4 tun0\n6 tun0\n")
        self.sh("ab_core() { AB_PID=4343; }; AB_PID=4242; ab_admit")
        self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, whole)

    def test_a_way_through_the_filter_that_stays_open_is_told(self):
        # Another program holds the table for longer than the plugin tries again. The core must not give up the tun's name then.
        self.before_start()
        self.tuns("tun0")
        self.admit()
        busy = 'ab_ipt() { case " $* " in *" filter -F "*) return 4;; esac; "$@" 2>/dev/null; }; '
        self.assertEqual(self.run_sh(busy + "ab_expel").returncode, 1)
        # Whether the chain is there or not
        for _ in range(2):
            self.assertEqual(self.run_sh("ab_expel").returncode, 0)
        self.assertNotIn("airbox-tun", self.load("net")["iptables"]["filter"])

    def test_a_family_that_the_tun_has_no_address_of_stays_as_it_is(self):
        self.before_start()
        self.tuns("tun0")
        self.change(lambda net: net.update(rules6=[rule for rule in net["rules6"] if rule not in network.policy()]))
        before = self.load("net")["ip6tables"]["filter"]
        found, _ = self.admit()
        self.assertEqual((found["iptables"]["airbox-tun"], found["ip6tables"]), (self.ADMITTED, before))

    def test_the_way_out_of_the_tun_waits_for_other_programs(self):
        self.before_start()
        self.tuns("tun0")
        self.change(lambda net: net.update(codes=[4, 0, 4, 0, 4, 4, 0, 0, 4]))
        found, _ = self.admit()
        self.assertEqual([found[tool]["airbox-tun"] for tool in found], [self.ADMITTED] * 2)
        # Between the look and the change, another program puts its own table back.
        self.change(lambda net: net["iptables"].update(filter={"INPUT": ["-i br0 -j ACCEPT", "-j DROP"], "FORWARD": ["-j DROP"], "OUTPUT": []}))
        self.change(lambda net: net.update(later=[3, "iptables", "filter", {"INPUT": ["-j DROP"], "FORWARD": ["-i br0 -j ACCEPT", "-j DROP"], "OUTPUT": []}]))
        self.assertEqual(self.admit()[0]["iptables"], {"INPUT": ["-j airbox-tun", "-j DROP"], "OUTPUT": [], "FORWARD": ["-i br0 -j ACCEPT", "-j airbox-tun", "-j DROP"],
                                                       "airbox-tun": self.ADMITTED})

    def test_without_a_tun_the_filter_stays_as_it_is(self):
        self.before_start('{ "inbounds": [{ "type": "mixed" }] }')
        self.tuns()
        before = self.load("net")
        self.assertEqual(self.admit()[1], 0)
        self.assertEqual(self.load("net"), before)

    # What goes out

    def leaving(self, new=""):
        """The rules that the packets pass last, by tool, and the number of changes."""
        found, changes = self.admit(new, "mangle")
        return {tool: found[tool]["POSTROUTING"] for tool in found}, changes

    def test_packets_leave_without_the_mark_of_the_core(self):
        # Its low three bits choose the queue of the network port. Tailscale's own bits in between are left alone.
        rule = "-m mark --mark {}/0xff00ffff -j MARK --set-xmark 0x0/0xff00ffff"
        for text, mark in ((EXAMPLE_MARKS, "0x4"), (EXAMPLE, "0x2024")):
            with self.subTest(mark):
                self.network_again()
                other = "-o ppp0 -j QOSO"
                self.change(lambda net: [net[tool]["mangle"].update(POSTROUTING=[other]) for tool in ("iptables", "ip6tables")])
                self.before_start(text)
                self.tuns("tun0")
                # In front of the others: the firmware may give the packet a mark of its own there.
                whole = dict.fromkeys(("iptables", "ip6tables"), [rule.format(mark), other])
                self.assertEqual(self.leaving("new")[0], whole)
                self.assertEqual(self.leaving(), (whole, 0))
                # The firmware writes one of the tables anew, and another program puts something in front that ends the listing.
                self.change(lambda net: net["iptables"]["mangle"].update(POSTROUTING=[other]))
                self.assertEqual(self.leaving()[0], whole)
                self.change(lambda net: (net["ip6tables"]["mangle"]["POSTROUTING"].insert(0, "-p tcp -j NOTHERE"), net.update(missing=["NOTHERE"])))
                self.assertEqual(self.leaving()[0]["ip6tables"], [rule.format(mark), "-p tcp -j NOTHERE", other])
                # What others put in front could end the way of a packet there, or give it a mark that this rule would take.
                self.change(lambda net: net["iptables"]["mangle"]["POSTROUTING"].insert(0, "-o eth0 -j ACCEPT"))
                self.assertEqual(self.leaving()[0]["iptables"], [rule.format(mark), "-o eth0 -j ACCEPT", other])
                self.change(lambda net: net["iptables"]["mangle"]["POSTROUTING"].append(rule.format(mark)))
                self.assertEqual(self.leaving()[0]["iptables"], [rule.format(mark), "-o eth0 -j ACCEPT", other])
                # It goes with the core, also from behind a target that ends the listing. A rule of the same kind with another mark is somebody else's.
                self.change(lambda net: (net["ip6tables"]["mangle"].update(POSTROUTING=["-p tcp -j NOTHERE", rule.format(mark), other]),
                                         net["iptables"]["mangle"].update(POSTROUTING=[rule.format("0x2"), rule.format(mark), other])))
                self.sh("ab_net_back")
                net = self.load("net")
                self.assertEqual({tool: net[tool]["mangle"]["POSTROUTING"] for tool in whole}, {"iptables": [rule.format("0x2"), other], "ip6tables": ["-p tcp -j NOTHERE", other]})

    def test_a_rule_for_the_way_out_that_cannot_be_deleted_counts_as_left(self):
        # Another program holds the table for longer than the plugin tries again, and the listing does not show the rule.
        self.before_start(EXAMPLE_MARKS)
        self.tuns("tun0")
        rule = self.leaving("new")[0]["iptables"][0]
        self.change(lambda net: (net["iptables"]["mangle"]["POSTROUTING"].insert(0, "-p tcp -j NOTHERE"), net.update(missing=["NOTHERE"])))
        busy = 'ab_ipt() { case " $* " in *" iptables -t mangle -D POSTROUTING "*) return 4;; esac; "$@" 2>/dev/null; }; '
        self.assertEqual(self.run_sh(busy + "ab_net_back").returncode, 1)
        self.assertTrue((self.run_dir / "net").exists())
        self.sh("ab_net_back")
        self.assertNotIn(rule, self.load("net")["iptables"]["mangle"]["POSTROUTING"])

    def test_a_core_that_ends_during_a_repair_leaves_no_rule_behind(self):
        # The guard has cleared up already when the rule for the way out comes back, and may have given up.
        self.before_start(EXAMPLE_MARKS)
        self.sh("""ab_phase_set running; echo 1.1 >"$RUN/run"; looks=0
                   ab_core() { looks=$((looks + 1)); AB_PID=999999; [ "$looks" = 1 ]; }
                   ab_hooks_lost() { AB_LOST=jumps; }; ab_expel() { ab_net_back; }; ab_settle() { return 1; }; kill() { :; }; ab_repair""")
        net = self.load("net")
        self.assertEqual([net[tool]["mangle"]["POSTROUTING"] for tool in ("iptables", "ip6tables")], [[], []])

    def test_a_mark_with_the_bits_of_tailscale_is_compared_as_a_whole(self):
        # Without these bits it would match no packet at all.
        self.before_start(EXAMPLE_MARKS.replace('"0x4"', '"0x10004"'))
        self.tuns("tun0")
        self.assertEqual(self.leaving("new")[0], dict.fromkeys(("iptables", "ip6tables"), ["-m mark --mark 0x10004/0xffffffff -j MARK --set-xmark 0x0/0xffffffff"]))
        self.sh("ab_net_back")
        self.assertEqual(self.load("net")["iptables"]["mangle"]["POSTROUTING"], [])

    def test_a_mark_that_no_queue_looks_at_stays(self):
        # Those for the firmware's own QoS have their bits higher up. Without auto_redirect there are none.
        for text in (EXAMPLE_MARKS.replace('0x3"', '0x3000"').replace('0x4"', '0x4000"').replace('0x5"', '0x5000"'),
                     '{ "inbounds": [{ "type": "tun", "auto_route": true }] }', EXAMPLE.replace('"type"', '"auto_redirect_output_mark": "0b100", "type"')):
            with self.subTest(text):
                self.network_again()
                self.before_start(text)
                self.tuns("tun0")
                self.assertEqual(self.leaving("new"), ({"iptables": [], "ip6tables": []}, 0))

    def test_clear_closes_the_way_out_of_the_tun(self):
        # Also with auto_route alone, where the core has no chains. Those of another sing-box stay.
        for text in (EXAMPLE, '{ "inbounds": [{ "type": "tun", "auto_route": true }] }'):
            with self.subTest(text):
                self.network_again()
                self.before_start(text)
                self.tuns("tun0")
                if "auto_redirect" not in text:
                    self.change(network.install)
                # Another program may use the name in other tables.
                self.change(lambda net: net["iptables"]["mangle"].update({"airbox-tun": ["-j RETURN"], "PREROUTING": ["-j airbox-tun"]}))
                before = self.load("net")
                self.admit()
                if "auto_redirect" in text:
                    self.install_rules()
                self.sh("ab_net_back")
                self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, {tool: before[tool] for tool in ("iptables", "ip6tables")})

    def network_again(self):
        shutil.rmtree(self.proc)
        self.proc.mkdir()
        shutil.rmtree(self.run_dir, ignore_errors=True)
        self.network()

    def queue(self, total, handled, number=100):
        sequence = total + handled
        (self.proc / "net/netfilter/nfnetlink_queue").write_text(f"    9   4242     0 2 65531     0     0        7  1\n"
                                                                 f"{number:5}  31337 {total:5} 2 65531     0     0 {sequence:8}  1\n")

    def sockets(self, *sockets):
        (self.proc / "net/netlink").write_text("sk               Eth Pid        Groups   Rmem     Wmem     Dump  Locks    Drops    Inode\n" + "".join(
            f"000000002dca0dc5 {protocol:<3} {port:<10} 00000000 0        0        0     2        0        {inode:<8}\n" for protocol, port, inode in sockets))

    def test_the_listener_of_the_queue_is_told_apart(self):
        """Its socket is another one after every reload. The same process has others, and other programs have theirs."""
        self.config()
        self.sh("ab_net_plan")
        self.queue(0, 5)
        listener = lambda: self.sh('ab_queue; echo "$AB_BOUND/$AB_LISTENER"').strip()
        self.assertEqual(listener(), "1/")
        self.sockets((0, 31337, 11), (12, 4242, 22), (12, 31337, 33), (16, 31337, 44), (12, 0, 55))
        self.assertEqual(listener(), "1/33")
        (self.proc / "net/netfilter/nfnetlink_queue").write_text("")
        self.assertEqual(listener(), "0/")

    def stuck(self, *samples):
        """Whether the queue counts as stuck when it looks like SAMPLES, 3 seconds apart."""
        self.queue(*samples[0])
        (self.dir / "next").write_text("")
        real, self.stand_in = (self.proc / "net/netfilter/nfnetlink_queue"), self.bin / "sleep"
        first = real.read_text()
        self.queue(*samples[-1])
        (self.dir / "next").write_text(real.read_text())
        real.write_text(first)
        self.stand_in.write_text(f'#!/opt/busybox/ash\necho "$1" >>{self.dir}/slept\nexec cat {self.dir}/next >{real}\n')
        self.stand_in.chmod(0o755)
        (self.dir / "slept").write_text("")
        (self.run_dir / "backlog").unlink(missing_ok=True)
        return self.run_sh("ab_queue_stuck").returncode == 0

    def test_stuck_queue(self):
        self.config()
        self.sh("ab_net_plan")
        self.assertTrue(self.stuck((80, 500), (95, 500)))
        self.assertEqual((self.dir / "slept").read_text(), "3\n")
        self.assertFalse(self.stuck((80, 500), (10, 585)))
        # As many as before, but the core is working: it is only busy.
        self.assertFalse(self.stuck((80, 500), (95, 9000)))
        self.assertFalse(self.stuck((3, 500), (3, 500)))
        self.assertEqual((self.dir / "slept").read_text(), "")
        (self.proc / "net/netfilter/nfnetlink_queue").unlink()
        self.assertEqual(self.run_sh("ab_queue_stuck").returncode, 1)

    def test_stuck_queue_with_little_traffic(self):
        """One look a minute, at a queue that never gets long."""
        self.config()
        self.sh("ab_net_plan")

        def looks(*samples):
            (self.run_dir / "backlog").unlink(missing_ok=True)
            found = []
            for total, handled, socket in samples:
                self.queue(total, handled)
                self.sockets((12, 31337, socket))
                found.append(self.run_sh("ab_queue_stuck").returncode == 0)
            return found
        self.assertEqual(looks((2, 500, 33), (2, 500, 33)), [False, True])
        # More arrive, and none is decided.
        self.assertEqual(looks((1, 500, 33), (5, 500, 33)), [False, True])
        self.assertEqual(looks((1, 500, 33), (1, 501, 33)), [False, False])
        self.assertEqual(looks((3, 500, 33), (0, 503, 33), (3, 503, 33)), [False] * 3)
        # After a reload the numbers begin anew.
        self.assertEqual(looks((1, 0, 33), (1, 0, 44), (1, 0, 44)), [False, False, True])

    # The kernel

    def missing(self):
        return self.sh("ab_kernel_missing").split()

    def test_missing_kernel_features_are_named(self):
        self.assertEqual(self.missing(), [])
        self.assertEqual(self.calls("modprobe"), [])
        matches = self.proc / "net/ip_tables_matches"
        matches.write_text("conntrack\nconnmark\nmark\n")
        self.assertEqual(self.missing(), ["addrtype"])
        self.assertEqual(self.calls("modprobe"), [["xt_addrtype"]])
        # A module that can be loaded is not missing.
        (self.bin / "modprobe").write_text(f'#!/opt/busybox/ash\n[ "$1" != xt_addrtype ] || echo addrtype >>{matches}\n')
        self.assertEqual(self.missing(), [])

    def test_every_needed_feature_is_checked(self):
        (self.bin / "sleep").write_text("#!/opt/busybox/ash\n")
        (self.bin / "sleep").chmod(0o755)
        for name in ("ip_tables_matches", "ip_tables_targets"):
            (self.proc / "net" / name).write_text("")
        (self.proc / "net/netfilter/nfnetlink_queue").unlink()
        (self.dir / "tun").unlink()
        self.change(lambda net: net.update(rules4=[], rules6=[]))
        everything = ["addrtype", "conntrack", "connmark", "mark", "NFQUEUE", "CONNMARK", "MARK", "REDIRECT", "nfnetlink_queue", "tun", "ip-rule"]
        self.assertEqual(self.missing(), everything + ["ip6-rule"])
        # Without IPv6 in the kernel its policy rules are not needed.
        (self.proc / "net/if_inet6").unlink()
        self.assertEqual(self.missing(), everything)

    def test_a_tun_with_ipv6_addresses_needs_one_more_feature(self):
        # The core takes the devices' IPv6 connections over with TPROXY. No firmware loads its module by itself.
        targets, both = self.proc / "net/ip6_tables_targets", "queue 100\nrules 9000\nfamily 4\nfamily 6\nredirect 4\nredirect 6\n"
        targets.write_text("NFQUEUE\nMARK\n")

        def lacks(plan):
            (self.run_dir / "plan").write_text(plan)
            return self.sh("ab_kernel_ipv6")
        self.sh("ab_init")
        # Not without IPv6 addresses, nor when nothing is redirected there.
        self.assertEqual([lacks("queue 100\nrules 9000\nfamily 4\nredirect 4\n"), lacks("queue 100\nrules 9000\nfamily 4\nfamily 6\nredirect 4\n")], ["", ""])
        self.assertEqual(self.calls("modprobe"), [])
        # Without the match for sockets the core works as long as no AiProtection counts in its marks: the log tells.
        self.assertEqual(lacks(both), "TPROXY\n")
        self.assertEqual(self.calls("modprobe"), [["xt_socket"], ["xt_TPROXY"]])
        words = "\tw\t内核没有 socket 匹配，路由器开着 AiProtection 时，走代理的 IPv6 TCP 会不通\n"
        self.assertEqual((self.run_dir / "log").read_text().count(words), 1)
        (self.proc / "net/ip6_tables_matches").write_text("addrtype\nsocket\n")
        self.assertEqual(lacks(both), "TPROXY\n")
        self.assertEqual((self.run_dir / "log").read_text().count(words), 1)
        self.assertEqual(self.calls("modprobe")[2:], [["xt_TPROXY"]])
        (self.bin / "modprobe").write_text(f'#!/opt/busybox/ash\n[ "$1" != xt_TPROXY ] || echo TPROXY >>{targets}\n')
        self.assertEqual((lacks(both), targets.read_text()), ("", "NFQUEUE\nMARK\nTPROXY\n"))


if __name__ == "__main__":
    main()
