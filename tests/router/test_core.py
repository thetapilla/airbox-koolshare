"""Starting, stopping, switching and recovering: plugin/scripts/airbox_core.sh and airbox_service."""
import copy
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import network
from support import BUSYBOX, REPO, Router, TUN, main


class CoreTests(Router):
    def setUp(self):
        super().setUp()
        self.virtual_time()
        self.core()

    def run_core(self, *plans, phase="running"):
        self.store("core", {"plans": list(plans)})
        self.service("start")
        self.reach(phase)

    def locked(self, code, *args):
        """Run CODE as an operation of the page does: with the lock."""
        return self.run_sh("ab_lock_wait 60 && " + code, *args)

    def pid(self):
        return int((self.run_dir / "core").read_text())

    def active(self):
        return (self.root / "configs/airbox/.active").read_text().rstrip("\n")

    def rules(self):
        return network.jumps(self.load("net"))

    def level(self, name, config="home.json", tun=TUN, **fake):
        """Give a config a log level. The stand-in for the core says what they hide."""
        self.config(config, json.dumps({"log": {"level": name}, "inbounds": [tun], "fake": fake}))

    def uptime(self):
        return float((self.proc / "uptime").read_text().split()[0])

    def kernel(self):
        return {str(path): path.read_text() for path in (self.proc / "sys").rglob("*") if path.is_file()}

    # Start and stop

    def test_stop_leaves_nothing_behind(self):
        net, kernel = self.load("net"), self.kernel()
        self.run_core()
        self.assertTrue(self.rules())
        self.assertNotEqual(self.kernel(), kernel)
        self.assertEqual([call[:2] for call in self.calls("cru") if call[0] != "l"][-1], ["a", "airbox"])
        self.assertEqual((self.run_dir / "config.json").stat().st_mode & 0o777, 0o600)
        self.service("stop")
        self.assertEqual(self.phase(), "stopped")
        after = self.load("net")
        self.assertEqual({name: after[name] for name in ("iptables", "ip6tables", "rules4", "rules6", "routes")},
                         {name: net[name] for name in ("iptables", "ip6tables", "rules4", "rules6", "routes")})
        self.assertEqual(self.kernel(), kernel)
        self.assertEqual(self.calls("cru")[-1], ["d", "airbox"])
        self.assertEqual(self.processes(), [])
        # Only the lock, the log and the state stay, and no copy of the config.
        self.assertEqual({path.name for path in self.run_dir.iterdir()} - {"lock", "log", "log.gen", "phase"}, set())
        self.assertNotIn("\tc\t\n", (self.run_dir / "log").read_text())
        self.service("stop")
        self.assertEqual(self.phase(), "stopped")

    def test_core_that_ignores_the_stop_is_ended(self):
        self.run_core({"term": False})
        pid = self.pid()
        self.service("stop")
        self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))
        self.assertEqual((self.rules(), self.processes()), ({}, []))

    def test_only_the_running_core_is_ended(self):
        # Somebody copies its file meanwhile, and the page has it check a config.
        self.run_core()
        others = [subprocess.Popen([BUSYBOX / "ash", "-c", "read -r line; :", self.root / "airbox/core/sing-box", *words], stdin=subprocess.PIPE)
                  for words in ([], ["check", "-c", "home.json"])]
        try:
            self.service("stop")
            self.assertEqual([other.poll() for other in others], [None, None])
            self.assertEqual(self.sh("ab_cores"), "")
        finally:
            for other in others:
                other.kill()
                other.communicate()

    def test_nothing_is_ended_for_want_of_a_name(self):
        # An empty text is part of every command line.
        self.assertEqual(self.sh('ab_processes ""'), "")
        # The page's action goes away just when its command line is to be read.
        self.assertEqual(self.sh("""ab_job() { AB_PID=999999; }; ab_end() { shift; [ $# = 0 ] || echo "ended $*"; }; ab_jobs_end"""), "")
        self.assertEqual(self.sh("""ab_job() { return 1; }; ab_end() { shift; [ $# = 0 ] || echo "ended $*"; }; ab_jobs_end"""), "")

    def test_a_process_is_gone_when_its_end_is_reported(self):
        # It takes a moment until a killed process has left its ports and its queue.
        done = self.sh("""kill() { case $1 in -0) [ "$left" -gt 0 ] && left=$((left - 1));; -KILL) left=3; killed=1;; esac; }
                          left=1000 killed=0; ab_end 1 4242; echo "$killed $left" """)
        self.assertEqual(done, "1 0\n")

    def test_a_stop_that_was_cut_off_is_finished(self):
        # The page's process ended after the guard and before the core.
        for enabled, phase, runs in (("1", "running", 2), ("0", "stopped", 2)):
            with self.subTest(enabled=enabled):
                self.store("dbus", {"airbox_enable": "1"})
                self.service("start")
                self.reach("running")
                pid, guard = self.pid(), int((self.run_dir / "guard").read_text())
                self.run_sh("ab_lock_wait 1; kill -TERM $(cat $RUN/guard); ab_end() { [ $1 = 2 ] || exit 1; }; ab_stop")
                self.assertEqual((self.phase(), self.pid()), ("stopping", pid))
                self.store("dbus", {"airbox_enable": enabled})
                self.until(lambda: not os.path.exists(f"/proc/{guard}/exe"), "the end of the guard")
                # The minute task is still there.
                self.assertIn("airbox", self.load("cru"))
                self.service("watch")
                self.reach(phase)
                self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))
                self.assertEqual((self.core_calls("run"), set(self.rules().values()), "airbox" in self.load("cru")),
                                 (runs, {1} if enabled == "1" else set(), enabled == "1"))

    def test_a_stop_that_was_cut_off_before_the_guard_ended(self):
        # The guard noted afterwards that the core runs: the stop's own note tells the minute task.
        self.run_core()
        pid = self.pid()
        self.sh(': >"$RUN/stop"')
        self.store("dbus", {"airbox_enable": "0"})
        self.service("watch")
        self.reach("stopped")
        self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))
        self.assertEqual((self.rules(), "airbox" in self.load("cru"), self.core_calls("run")), ({}, False, 1))

    def test_a_stop_from_the_command_line_is_not_cut_off(self):
        # Ctrl-C or the end of the SSH session must not leave it half done: the minute task would start the core again.
        self.run_core({"term": False})
        stop = self.start('exec "$AIRBOX_ROOT/scripts/airbox_service" stop')
        self.until(lambda: self.phase() == "stopping", "the stop")
        for number in (signal.SIGINT, signal.SIGHUP):
            os.killpg(stop.pid, number)
        stop.communicate(timeout=60)
        self.reach("stopped")
        self.service("watch")
        self.assertEqual((self.phase(), self.core_calls("run"), self.rules()), ("stopped", 1, {}))

    def test_a_guard_that_comes_too_late_does_nothing(self):
        # Its start took so long that another one has begun, or it was stopped, before it got going.
        self.sh(':')
        for note in ("1\n", None):
            with self.subTest(note):
                if note:
                    (self.run_dir / "guard").write_text(note)
                else:
                    (self.run_dir / "guard").unlink()
                guard = self.start('exec "$AIRBOX_ROOT/scripts/airbox_service" run now')
                self.assertEqual(guard.wait(30), 0)
                self.assertEqual((self.core_calls("run"), self.phase()), (0, "stopped"))

    def test_a_restart_from_the_command_line_keeps_to_the_switch(self):
        self.store("dbus", {"airbox_enable": "0"})
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/airbox_service" restart')
        self.assertEqual((result.returncode, self.core_calls("run"), self.phase()), (1, 0, "stopped"))
        self.assertIn("开关", result.stdout)

    def test_what_is_left_of_the_last_run_does_not_disturb_the_next(self):
        # The shell that waits for the old core gets no time to write down its end until the new one runs.
        self.run_core()
        guard, old = int((self.run_dir / "guard").read_text()), self.pid()
        waits = int(Path(f"/proc/{old}/stat").read_text().rsplit(")", 1)[1].split()[1])
        self.assertNotEqual(waits, guard)
        os.kill(waits, signal.SIGSTOP)
        self.service("stop")
        self.service("start")
        self.reach("running")
        run = (self.run_dir / "run").read_text().strip()
        os.kill(waits, signal.SIGCONT)
        self.until(lambda: not os.path.exists(f"/proc/{waits}/exe"), "the end of the old shell")
        self.assertEqual((self.run_dir / f"exit.{run}").exists(), False)
        self.sh("sleep 1")
        self.assertEqual(self.phase(), "running")

    def test_a_number_that_another_process_has_now_means_nothing(self):
        # The files with the numbers outlive their processes, and the numbers are used again.
        (self.dir / "airbox_service").write_text("#!/opt/busybox/ash\nread -r line\n:\n")
        (self.dir / "airbox_service").chmod(0o755)
        for word, guard, recheck in (("run", 0, 1), ("recheck", 1, 0), ("watch", 1, 1), ("start", 1, 1)):
            with self.subTest(word), subprocess.Popen([self.dir / "airbox_service", word], stdin=subprocess.PIPE) as other:
                self.until(lambda: word in Path(f"/proc/{other.pid}/cmdline").read_text(), "the process")
                self.sh(f'echo {other.pid} >"$RUN/guard"; echo {other.pid} >"$RUN/recheck"')
                self.assertEqual((self.run_sh("ab_guard").returncode, self.run_sh("ab_rechecker").returncode), (guard, recheck))
                other.kill()

    def test_switched_off_means_off(self):
        self.store("dbus", {"airbox_enable": "0"})
        self.service("start")
        self.assertEqual((self.phase(), self.core_calls("run")), ("stopped", 0))

    def test_a_stop_that_was_cut_off_keeps_the_switch_off(self):
        # A page switched off, and its stop was cut off after the core had ended. Another page asks for a restart.
        self.store("dbus", {"airbox_enable": "0"})
        self.sh('ab_phase_set stopping; : >"$RUN/stop"')
        self.sh('exec "$AIRBOX_ROOT/scripts/airbox_api" 0 restart')
        self.assertEqual(json.loads((self.run_dir / "task").read_text())["error"], "off")
        self.assertEqual(self.core_calls("run"), 0)

    def test_what_is_missing_is_named(self):
        (self.root / "configs/airbox/home.json").unlink()
        self.service("start")
        self.reach("gaveup")
        self.assertEqual(self.reason(), ("no_config", ""))
        self.config("home.json")
        (self.proc / "net/ip_tables_matches").write_text("conntrack\nconnmark\n")
        self.service("start")
        self.until(lambda: self.reason()[0] == "kernel", "the kernel check")
        self.assertEqual(self.reason(), ("kernel", "addrtype mark"))
        (self.proc / "net/ip_tables_matches").write_text("addrtype\nconntrack\nconnmark\nmark\n")
        (self.proc / "net/ip6_tables_targets").write_text("NFQUEUE\n")
        self.config("home.json", json.dumps({"inbounds": [{**TUN, "address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"]}], "fake": {}}))
        self.service("start")
        self.until(lambda: self.reason()[1].startswith("TPROXY"), "the check for IPv6")
        self.assertEqual(self.reason(), ("kernel", "TPROXY，tun 有 IPv6 地址时要用到它"))
        (self.root / "airbox/core/sing-box").unlink()
        self.service("start")
        self.until(lambda: self.reason()[0] == "no_core", "the check for the core")
        self.assertEqual(self.core_calls("run"), 0)

    def test_quiet_configs_count_as_started_too(self):
        # The log level hides "sing-box started": the queue and the rules tell.
        self.level("warn")
        self.run_core()
        self.assertIn("iptables nat -A PREROUTING -j sing-box-prerouting", (self.run_dir / "hooks").read_text().splitlines())
        self.service("stop")
        # Without a tun nothing but the time is left.
        self.config("home.json", json.dumps({"log": {"level": "warn"}, "fake": {}}))
        began = self.uptime()
        self.run_core()
        self.assertGreaterEqual(self.uptime() - began, 19)

    def test_a_silent_start_counts_only_with_its_rules(self):
        # A slow rule set: for 40 seconds there is nothing that could work yet.
        self.level("warn")
        self.store("core", {"plans": [{"slow": [[40, 0]]}]})
        self.service("start")
        seen = set()
        self.until(lambda: seen.add((self.phase(), bool(self.rules()))) or self.phase() == "running", "the start")
        self.assertNotIn(("running", False), seen)
        self.assertIn("iptables nat -A PREROUTING -j sing-box-prerouting", (self.run_dir / "hooks").read_text().splitlines())
        # A rebuild right after it is noticed, then.
        self.lose("nat")
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run"), set(self.rules().values())), (1, 1, {1}))

    def test_a_silent_start_that_never_ends_is_a_failure_too(self):
        del self.env["AIRBOX_START_LIMIT"]
        self.level("warn", slow=[[100000, 0]])
        self.speed(25)
        self.assertEqual(self.locked("ab_start try").returncode, 0)
        self.reach("gaveup")
        self.assertEqual(self.reason(), ("try", "核心启动了 3 分钟还没完成"))

    def test_a_core_that_works_without_a_word_is_left_alone(self):
        # The config should let it tell, but it does not. Its rules stay, so it has started.
        del self.env["AIRBOX_START_LIMIT"]
        self.level("info")
        self.store("core", {"plans": [{"hang": True}]})
        self.speed(25)
        self.service("start")
        self.reach("running")
        self.assertEqual((self.core_calls("run"), set(self.rules().values())), (1, {1}))

    def test_no_packet_leaves_with_the_mark_of_the_core(self):
        # What takes it off is there before the core gives it to anybody, also after a crash and when the core loads anew, and goes last.
        before = self.load("net")
        self.run_core({"after": 0, "exit": 2})
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start")
        for reloads, table in enumerate(("nat", "mangle"), 1):
            for tool in ("iptables", "ip6tables"):
                if table in self.load("net")[tool]:
                    self.lose(table, tool)
            self.service("watch")
            self.assertEqual((self.core_calls("SIGHUP"), set(self.rules().values())), (reloads, {1}))
        self.service("stop")
        self.assertEqual(self.calls("leak"), [])
        after = self.load("net")
        self.assertEqual([after[tool]["mangle"]["POSTROUTING"] for tool in ("iptables", "ip6tables")], [before[tool]["mangle"]["POSTROUTING"] for tool in ("iptables", "ip6tables")])

    def test_a_tun_with_ipv6_addresses_needs_the_ipv6_of_the_firmware(self):
        # While that is off, the kernel lets no interface have such an address, and lo no such route.
        both, four = ({"inbounds": [{**TUN, "address": addresses}], "fake": {}} for addresses in (["172.19.0.1/30", "fdfe:dcba:9876::1/126"], ["172.19.0.1/30"]))
        (self.proc / "net/ip6_tables_targets").write_text("NFQUEUE\n")
        for name in ("all", "default", "lo"):
            self.sysctl(f"ipv6/conf/{name}/disable_ipv6", "1")
        before = self.load("net")
        self.config("home.json", json.dumps(both))
        self.service("start")
        self.reach("gaveup")
        self.assertEqual(self.reason(), ("ipv6", "tun 写了 IPv6 地址，但固件没有开启 IPv6"))
        self.assertIn("\te\ttun 写了 IPv6 地址，但固件没有开启 IPv6，没有启动\n", (self.run_dir / "log").read_text())
        # Nothing is tried, nothing is loaded into the kernel, and nothing is left.
        self.assertEqual((self.core_calls("run"), self.slept(), self.calls("modprobe"), (self.run_dir / "net").exists()), (0, [], [], False))
        self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, {tool: before[tool] for tool in ("iptables", "ip6tables")})
        # The page tells it as the outcome of a switch as well.
        self.config("travel.json", json.dumps(both))
        self.config("home.json", json.dumps(four))
        self.service("start")
        self.reach("running")
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout), (2, "tun 写了 IPv6 地址，但固件没有开启 IPv6\n"))
        self.assertEqual((self.active(), self.phase()), ("home.json", "running"))

    def test_only_the_firmwares_setting_makes_a_start_with_ipv6_hopeless(self):
        # The firmware switches IPv6 off for a moment, too, when it restarts the network. Then the core tries, and tries again.
        plan = {"redirect": "queue 100\nrules 9000\nfamily 4\nfamily 6\nredirect 4\nredirect 6\n", "route": "rules 9000\nfamily 4\nfamily 6\n", "four": "queue 100\nrules 9000\nfamily 4\nredirect 4\n"}
        self.sh(":")
        for what, setting, default, lo, off in (("redirect", "disabled", "1", "1", True), ("route", "disabled", "1", "1", True), ("four", "disabled", "1", "1", False),
                                                ("redirect", "dhcp6", "1", "1", False), ("redirect", "disabled", "0", "0", False),
                                                # Only the connections that the core takes over need a route on lo.
                                                ("redirect", "disabled", "0", "1", True), ("route", "disabled", "0", "1", False)):
            with self.subTest(what=what, setting=setting, default=default, lo=lo):
                (self.run_dir / "plan").write_text(plan[what])
                self.store("nvram", {"ipv6_service": setting})
                self.sysctl("ipv6/conf/default/disable_ipv6", default)
                self.sysctl("ipv6/conf/lo/disable_ipv6", lo)
                self.assertEqual(self.run_sh("ab_ipv6_off").returncode == 0, off)

    # Failures

    def test_crash_clears_rules_before_retrying(self):
        self.run_core({"after": 0, "exit": 2})
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start")
        # Each run notes whether it found rules of the one before.
        self.assertEqual([call[1] for call in self.calls("core") if call[0] == "run"], [False, False])
        calls = [call[0] + " " + call[1] for call in self.calls()]
        second = len(calls) - 1 - calls[::-1].index("core run")
        self.assertLess(max(i for i, call in enumerate(self.calls()) if "-X" in call), second)
        self.assertEqual(self.slept()[:1], ["5"])
        self.assertEqual(set(self.rules().values()), {1})

    def test_gives_up_after_five_failures(self):
        self.config("home.json", fail="start service: listen tcp 0.0.0.0:2080: bind: address already in use")
        before = self.load("net")
        self.run_core(phase="gaveup")
        self.assertEqual(self.core_calls("run"), 5)
        self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, {tool: before[tool] for tool in ("iptables", "ip6tables")})
        self.assertEqual(self.slept(), ["5", "15", "60", "300"])
        self.assertEqual(self.reason(), ("start", "start service: listen tcp 0.0.0.0:2080: bind: address already in use"))
        self.assertEqual(self.rules(), {})
        self.assertEqual(self.calls("cru")[-1], ["d", "airbox"])
        self.until(lambda: not self.processes(), "the guard to end")
        # The minute task of a plugin that gave up does nothing.
        self.service("watch")
        self.assertEqual((self.phase(), self.core_calls("run")), ("gaveup", 5))

    def test_ten_minutes_of_running_resets_the_count(self):
        failure = {"fail": "start service: no"}
        self.store("core", {"plans": [failure, failure, failure, {"after": 600, "exit": 1}]})
        self.service("start")
        self.until(lambda: self.core_calls("run") == 5 and self.phase() == "running", "the fifth start")
        self.assertEqual(self.slept(), ["5", "15", "60", "5"])

    def test_only_the_time_that_it_runs_counts(self):
        # Each start takes two and a half minutes, and each core works for less than eight.
        self.level("info", slow=[[150, 0]], after=460, exit=1)
        self.speed(25)
        self.service("start")
        self.reach("gaveup")
        self.assertEqual((self.core_calls("run"), self.slept()), (5, ["5", "15", "60", "300"]))

    def test_a_state_that_cannot_be_read_is_no_reason_to_go_on(self):
        # Without the policy rules that were there before, the core's could not be told from them later.
        # The check of the kernel looks at them four times before.
        self.store("net", {**self.load("net"), "ip_codes": [0, 0, 0, 0, 1]})
        before = self.load("net")["rules4"]
        self.run_core()
        self.assertEqual((self.core_calls("run"), self.slept()), (1, ["5"]))
        self.assertIn("\tw\t读不到路由器现在的网络设置\n", (self.run_dir / "log").read_text())
        self.service("stop")
        self.assertEqual(self.load("net")["rules4"], before)

    def test_a_start_that_could_not_note_the_network_touches_nothing(self):
        # Another sing-box, with auto_redirect, that this plugin does not run. The list of policy rules always breaks off.
        net = self.load("net")
        network.install(net, redirect="70001")
        net["rules4"] = [rule for rule in net["rules4"] if rule[0] != 0]
        self.store("net", net)
        before = {tool: copy.deepcopy(net[tool]) for tool in ("iptables", "ip6tables")}
        self.service("start")
        self.reach("gaveup")
        self.assertEqual(self.core_calls("run"), 0)
        after = self.load("net")
        self.assertEqual({tool: after[tool] for tool in ("iptables", "ip6tables")}, before)

    def test_a_plan_that_cannot_be_made_stops_the_start(self):
        # Without it the core's queue and rules would not be known.
        self.assertEqual(self.sh('ab_net_plan() { return 1; }; ab_prepare; echo "$? $AB_REASON|$AB_TEXT"'), "1 |读不出配置里的网络设置\n")

    def test_a_new_name_while_the_guard_starts_the_core(self):
        # The guard holds no lock. It finds the old name while the page gives the config a new one.
        rename = """mv "$CONF/home.json" "$CONF/new.json"; ab_pause() { echo new.json >"$CONF/.active"; }; """
        self.assertEqual(self.sh(rename + 'ab_prepare; echo "$? $AB_ACTIVE"; cmp "$CONF/new.json" "$RUN/config.json"'), "0 new.json\n")
        # Nothing is selected, and it stays like that.
        self.assertEqual(self.sh('rm -f "$CONF/.active"; ab_pause() { :; }; ab_prepare; echo "$? $AB_REASON"'), "1 no_config\n")

    def test_config_errors_are_not_retried(self):
        self.config("home.json", '{\n  "log": {},\n  "inbounds": [ }\n}')
        self.run_core(phase="gaveup")
        self.assertEqual(self.core_calls("run"), 1)
        reason, text = self.reason()
        self.assertEqual(reason, "config")
        self.assertRegex(text, r"^decode config at home\.json: .*: row 3, column 1\d$")
        self.config("home.json", fail="create service: initialize outbound[0]: missing server")
        self.service("start")
        self.until(lambda: self.reason()[1].startswith("create service"), "the second error")
        self.assertEqual((self.phase(), self.reason()[0], self.core_calls("run")), ("gaveup", "config", 2))

    def test_an_outdated_option_is_named(self):
        # The core's last line only names a switch that the plugin does not have. The line before tells what is wrong.
        words = "legacy `download_detour` remote rule-set option is deprecated in sing-box 1.14.0 and will be removed in sing-box 1.16.0."
        self.config("home.json", check="outdated: " + words)
        result = self.run_sh('ab_check "$CONF/home.json"')
        self.assertEqual((result.returncode, result.stdout), (1, words + "\n"))
        # Some options only show at the start. No further attempt would go better.
        self.config("home.json", fail="outdated: " + words)
        self.run_core(phase="gaveup")
        self.assertEqual((self.reason(), self.core_calls("run")), (("config", words), 1))

    def test_a_start_that_never_ends_is_a_failure(self):
        # A rule set that stops halfway through its download, for example.
        del self.env["AIRBOX_START_LIMIT"]
        self.level("info")
        self.store("core", {"plans": [{"slow": [[100000, 0]]}]})
        began = float((self.proc / "uptime").read_text().split()[0])
        self.speed(5)
        self.assertEqual(self.locked("ab_start try").returncode, 0)
        self.reach("gaveup")
        self.assertEqual(self.reason(), ("try", "核心启动了 3 分钟还没完成"))
        self.assertTrue(180 <= float((self.proc / "uptime").read_text().split()[0]) - began < 280)
        self.until(lambda: not self.processes(), "the core to end")
        # Without "try" it is a failure like any other.
        self.store("core", {"plans": [{"slow": [[100000, 0]]}]})
        self.service("start")
        self.until(lambda: self.core_calls("run") == 3 and self.phase() == "running", "the next attempt")
        self.assertEqual((self.slept(), set(self.rules().values())), (["5"], {1}))

    def test_a_start_that_never_ends_keeps_no_guard_waiting(self):
        # A core that hangs in the kernel cannot be ended, and its output stays open.
        del self.env["AIRBOX_START_LIMIT"]
        self.level("info")
        self.store("core", {"plans": [{"slow": [[100000, 0]], "linger": True}]})
        self.speed(5)
        self.assertEqual(self.locked("ab_start try").returncode, 0)
        self.reach("gaveup")
        self.assertEqual(self.reason(), ("try", "核心启动了 3 分钟还没完成"))

    def test_a_core_that_hangs_and_keeps_its_output_open_is_replaced(self):
        self.store("core", {"plans": [{"hang": True, "linger": True}]})
        self.service("start")
        self.until(lambda: self.rules(), "the rules")
        pid = self.pid()
        (self.proc / "net/netfilter/nfnetlink_queue").write_text(f"  100 {pid:6}   900 2 65531     0     0     1000  1\n")
        self.service("watch")
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start", 30)

    def test_a_stop_that_leaves_rules_says_so(self):
        self.run_core({"term": False})
        net = self.load("net")
        net["rules_stay"] = True
        self.store("net", net)
        self.service("stop")
        self.assertNotIn("规则已撤掉", (self.run_dir / "log").read_text())
        # Nor does a guard that gives up.
        self.sh('ab_give_up start "start service: port taken"')
        self.assertIn("\te\t核心连续启动失败\n", (self.run_dir / "log").read_text())

    def test_a_core_waits_until_the_rules_of_the_run_before_are_gone(self):
        # They could not be told apart from its own.
        self.run_core({"term": False})
        with self.state_of("net") as net:
            net["rules_stay"] = True
        self.service("stop")
        self.assertEqual(self.locked("ab_start try").returncode, 0)
        self.reach("gaveup")
        self.assertEqual((self.reason(), self.core_calls("run")), (("try", "上次运行的规则还没能撤掉"), 1))
        with self.state_of("net") as net:
            net["rules_stay"] = False
        self.service("start")
        self.reach("running")
        self.assertEqual((self.core_calls("run"), set(self.rules().values())), (2, {1}))
        self.service("stop")
        self.assertEqual((self.rules(), (self.run_dir / "net").exists()), ({}, False))

    def test_a_minute_task_that_does_not_register_is_told(self):
        (self.dir / "cru.broken").write_text("")
        self.run_core()
        self.assertIn("\tw\t每分钟的检查没能登记，", (self.run_dir / "log").read_text())
        self.assertEqual(len([call for call in self.calls("cru") if call[0] == "a"]), 2)

    def test_the_end_of_a_core_of_another_run_counts_not(self):
        # A core that hung in the kernel ends only after the guard has gone on. The shell that waited for it had read the
        # number of its run before the next one began.
        self.store("core", {"plans": [{"slow": [[30, 0]]}]})
        self.service("start")
        self.until(lambda: self.core_calls("run") == 1, "the start")
        self.sh('read -r now <"$RUN/run"; echo 7.1 >"$RUN/run"; ab_core_ended 1 7.1; echo "$now" >"$RUN/run"')
        self.reach("running")
        self.assertEqual(self.core_calls("run"), 1)

    def test_a_core_that_is_about_to_start_is_stopped_too(self):
        # The shell has noted its number and found no stop file, but has not become the core yet. Or it has only seen that its run is
        # the present one, and would write its number over the one of the next core. This one stays a shell: where it notes its number,
        # it waits for a reader.
        (self.dir / "other").mkdir()
        os.mkfifo(self.dir / "other/core")
        (self.dir / "other/run").write_text("7.1\n")
        for noted in (True, False):
            with self.subTest(noted=noted):
                shell = self.start(f'RUN={self.dir}/other exec sh -c "$AB_LAUNCH" "$DATA/core/sing-box" 7.1')
                self.until(lambda: Path(f"/proc/{shell.pid}/cmdline").read_bytes().startswith(b"sh\0-c\0"), "the shell")
                if noted:
                    (self.run_dir / "core").write_text(f"{shell.pid}\n")
                self.service("stop")
                self.until(lambda: shell.poll() is not None, "the end of the shell", 10)

    def test_a_start_that_comes_too_late_does_nothing(self):
        # The shell that would become the core got no time until the stop was over, and until another core was running.
        self.run_core()
        pid = self.pid()
        self.assertEqual(self.sh('sh -c "$AB_LAUNCH" "$DATA/core/sing-box" 7.1; echo "$?"'), "0\n")
        self.assertEqual((self.pid(), self.core_calls("run")), (pid, 1))
        self.service("stop")
        self.assertEqual(self.sh('sh -c "$AB_LAUNCH" "$DATA/core/sing-box" 7.1; echo "$?"'), "0\n")
        self.assertEqual((self.core_calls("run"), (self.run_dir / "core").exists()), (1, False))

    def test_a_core_that_has_just_started_is_stopped_too(self):
        # It became the core after the look at all processes, and before the look at the number that it noted.
        self.run_core()
        self.assertIn(str(self.pid()), self.sh("ab_processes() { :; }; ab_cores").split())

    def unkillable(self):
        """Let no signal of the plugin's reach the core, as with one that hangs in the kernel."""
        script = self.root / "scripts/airbox_core.sh"
        script.unlink()
        script.write_text(f'. "{REPO}/plugin/scripts/airbox_core.sh"\n' + """kill() {
    local signal= pid core= rest=
    case $1 in -*) signal=$1; shift;; esac
    [ "$signal" = -0 ] || [ ! -f "$RUN/core" ] || read -r core <"$RUN/core"
    for pid; do [ "$pid" = "$core" ] || rest="$rest $pid"; done
    [ -z "$rest" ] || /opt/busybox/kill $signal $rest
}
""")

    def test_a_core_that_cannot_be_ended_is_left_behind_when_its_start_does_not_end(self):
        # Neither the core nor the shell that waits for it ends.
        self.unkillable()
        del self.env["AIRBOX_START_LIMIT"]
        self.level("info")
        self.store("core", {"plans": [{"slow": [[100000, 0]]}]})
        self.speed(5)
        self.assertEqual(self.locked("ab_start try").returncode, 0)
        self.until(lambda: self.phase() == "gaveup", "the guard to give up", 60)
        self.assertEqual(self.reason(), ("try", "核心启动了 3 分钟还没完成"))
        self.assertFalse([line for line in self.commands() if line.startswith("awk ")])

    def test_a_stuck_core_that_cannot_be_ended_is_left_behind(self):
        self.unkillable()
        self.store("core", {"plans": [{"hang": True}]})
        self.service("start")
        self.until(lambda: self.rules(), "the rules")
        pid = self.pid()
        (self.proc / "net/netfilter/nfnetlink_queue").write_text(f"  100 {pid:6}   900 2 65531     0     0     1000  1\n")
        self.service("watch")
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start", 60)
        self.assertTrue(os.path.exists(f"/proc/{pid}/exe"))
        self.assertIn("\tw\t核心结束不了，不再等它\n", (self.run_dir / "log").read_text())

    def test_a_core_that_ends_while_its_output_stays_open_is_noticed(self):
        self.run_core({"after": 0, "exit": 2, "linger": True})
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start", 60)

    def test_the_end_is_noticed_after_half_a_line(self):
        # The core was cut off while it wrote, and a process of its own keeps the output open.
        self.run_core({"after": 0, "exit": 2, "linger": True, "half": "goroutine 1 [run"})
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start", 60)
        self.assertIn("\tc\tgoroutine 1 [run\n", (self.run_dir / "log").read_text())
        self.assertNotIn("\tc\t\n", (self.run_dir / "log").read_text())

    def test_a_stop_leaves_no_logger_of_the_run_behind(self):
        # A process of the core keeps its output open. The logger would mark the start of the next run.
        self.run_core({"linger": True})
        self.service("stop")
        self.assertFalse([line for line in self.commands() if line.startswith("awk ")])

    def test_a_core_that_hangs_halfway_through_its_start_is_replaced(self):
        # It has installed its rules, so the devices wait for it.
        self.store("core", {"plans": [{"hang": True}]})
        self.service("start")
        self.until(lambda: self.rules(), "the rules")
        pid = self.pid()
        (self.proc / "net/netfilter/nfnetlink_queue").write_text(f"  100 {pid:6}   900 2 65531     0     0     1000  1\n")
        self.service("watch")
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start")
        self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))

    def test_guard_that_vanished_is_replaced(self):
        self.run_core()
        guard = int((self.run_dir / "guard").read_text())
        os.kill(guard, signal.SIGKILL)
        first = self.pid()
        self.service("watch")
        self.reach("running")
        self.assertNotEqual(self.pid(), first)
        self.assertEqual(len([line for line in self.processes() if " run --disable-color" in line]), 1)
        self.assertEqual(set(self.rules().values()), {1})

    def test_guard_that_gives_up_while_the_minute_task_looks(self):
        # It writes its last state just before its process is gone.
        self.sh("ab_phase_set retrying start no; ab_guard() { ab_phase_set gaveup start no; return 1; }; ab_watch")
        self.assertEqual((self.phase(), self.core_calls("run")), ("gaveup", 0))
        self.assertNotIn("守护脚本不见了", (self.run_dir / "log").read_text() if (self.run_dir / "log").exists() else "")

    # Waiting for the router

    def test_boot_waits_for_wan_and_clock(self):
        self.store("nvram", {"wan0_state_t": "4", "ntp_ready": "0"})
        self.service("start")
        self.until(lambda: self.phase() == "waiting" and self.reason() == ("wan", ""), "the wait for the WAN")
        self.store("nvram", {"wan0_state_t": "2", "ntp_ready": "0"})
        self.until(lambda: self.reason() == ("clock", ""), "the wait for the clock")
        self.assertEqual(self.core_calls("run"), 0)
        self.store("nvram", {"wan0_state_t": "2", "ntp_ready": "1"})
        self.reach("running")
        self.assertEqual(self.core_calls("run"), 1)

    def test_clock_that_is_never_set(self):
        self.store("nvram", {"wan0_state_t": "2", "ntp_ready": "0"})
        self.run_core()
        self.assertEqual(sum(map(int, self.slept())), 120)
        self.assertEqual(self.core_calls("run"), 1)

    def test_manual_start_does_not_wait(self):
        self.store("nvram", {"wan0_state_t": "4", "ntp_ready": "0"})
        self.assertEqual(self.locked("ab_start && ab_started").returncode, 0)
        self.assertEqual((self.phase(), self.slept()), ("running", []))

    def test_wan_event(self):
        self.run_core()
        pid = self.pid()
        self.service("start")
        self.assertEqual((self.phase(), self.pid(), self.core_calls("run")), ("running", pid, 1))
        self.service("stop")
        self.store("core", {"plans": [{"fail": "create service: no"}]})
        self.service("start")
        self.reach("gaveup")
        self.service("start")
        self.reach("running")
        self.assertEqual(self.core_calls("run"), 3)

    def test_a_wan_event_waits_for_a_long_operation(self):
        # The command line stopped the core and kept the switch on, so only an event starts it again. Meanwhile an update
        # holds the lock for longer than the firmware may wait.
        self.run_core()
        self.service("stop")
        with open(self.run_dir / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.service("start"), "")
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the start after the operation", 60)

    def test_switching_off_wins_over_a_wan_event(self):
        self.sh(":")
        with open(self.run_dir / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            event = self.start('exec "$AIRBOX_ROOT/scripts/airbox_service" start')
            self.until(lambda: "1" in self.slept(), "the event to wait for the page's action")
            self.store("dbus", {"airbox_enable": "0"})
        self.assertEqual(event.wait(60), 0)
        self.assertEqual((self.phase(), self.core_calls("run"), self.load("cru")), ("stopped", 0, {}))

    def test_other_proxy_blocks_start(self):
        (self.bin / "pidof").write_text(f'#!/opt/busybox/ash\n[ -f {self.dir}/crash ] && [ "$1" = CrashCore ] && echo 77\n')
        (self.bin / "pidof").chmod(0o755)
        for name, settings in (("fancyss", {"ss_basic_enable": "1"}), ("MC2", {"merlinclash_enable": "1"}), ("ShellCrash", {})):
            with self.subTest(name):
                self.store("dbus", {"airbox_enable": "1", **settings})
                if not settings:
                    (self.dir / "crash").write_text("")
                self.service("start")
                self.until(lambda: self.reason() == ("conflict", name), name)
                self.assertEqual((self.phase(), self.core_calls("run"), self.rules()), ("gaveup", 0, {}))

    # Switching and saving

    def test_switch(self):
        self.run_core()
        self.config("travel.json")
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        self.assertEqual((self.active(), self.phase()), ("travel.json", "running"))
        # While the plugin is off, switching only selects.
        self.service("stop")
        self.store("dbus", {"airbox_enable": "0"})
        self.assertEqual(self.locked("ab_use home.json").returncode, 0)
        self.assertEqual((self.active(), self.phase(), self.core_calls("run")), ("home.json", "stopped", 2))

    def test_switch_keeps_the_old_one_when_the_check_fails(self):
        self.run_core()
        pid = self.pid()
        self.config("travel.json", check="initialize outbound[0]: missing server")
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout), (1, "initialize outbound[0]: missing server\n"))
        self.assertEqual((self.active(), self.phase(), self.pid()), ("home.json", "running", pid))

    def test_switch_that_cannot_be_stored(self):
        self.run_core()
        pid = self.pid()
        self.config("travel.json")
        (self.root / "configs/airbox/.active.new").mkdir()
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout), (3, "no_space\n"))
        self.assertEqual((self.active(), self.phase(), self.pid()), ("home.json", "running", pid))

    def test_switch_falls_back_when_the_new_one_cannot_start(self):
        self.run_core()
        self.config("travel.json", fail="start service: bind: address already in use")
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout), (2, "start service: bind: address already in use\n"))
        self.assertEqual((self.active(), self.phase(), self.core_calls("run")), ("home.json", "running", 3))
        self.assertIn("已换回 home.json", (self.run_dir / "log").read_text())

    def test_switch_falls_back_when_the_new_one_never_gets_ready(self):
        self.run_core()
        del self.env["AIRBOX_START_LIMIT"]
        self.level("info", "travel.json", slow=[[100000, 0]])
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, "核心启动了 3 分钟还没完成\n", ""))
        self.assertEqual((self.active(), self.phase(), set(self.rules().values())), ("home.json", "running", {1}))

    def test_switch_that_cannot_go_back(self):
        # The old config went away meanwhile: the new one stays selected, and nobody claims otherwise.
        self.run_core()
        self.config("travel.json")
        stubs = ('tries=0; ab_start() { :; }; ab_stop() { :; }; ab_phase() { AB_PHASE=running; }; '
                 'ab_started() { tries=$((tries + 1)); [ $tries != 1 ] && return 0; rm -f "$CONF/home.json"; AB_TEXT="start service: port taken"; return 1; }; ')
        result = self.locked(stubs + 'ab_use travel.json; echo "$? $tries"')
        self.assertEqual(result.stdout, "start service: port taken\n2 1\n")
        self.assertEqual(self.active(), "travel.json")
        log = (self.run_dir / "log").read_text()
        self.assertNotIn("已换回", log)
        self.assertIn("没能换回 home.json", log)

    def test_a_switch_while_the_switch_cannot_be_read(self):
        # The software center's database does not answer for a moment. The core that runs is still the one that matters.
        self.run_core()
        self.config("travel.json")
        (self.bin / "dbus").write_text("#!/opt/busybox/ash\nexit 1\n")
        self.assertEqual(self.locked("ab_use travel.json").returncode, 0)
        self.assertEqual((self.active(), self.phase(), self.core_calls("run")), ("travel.json", "running", 2))

    def test_switch_does_not_go_back_to_one_that_did_not_work(self):
        self.config("home.json", fail="create service: no")
        self.run_core(phase="gaveup")
        self.config("travel.json", fail="start service: port taken")
        result = self.locked("ab_use travel.json")
        self.assertEqual((result.returncode, result.stdout), (2, "start service: port taken\n"))
        self.assertEqual(self.active(), "travel.json")

    def test_saving_the_active_one_needs_a_passing_check(self):
        self.run_core()
        pid, path, draft = self.pid(), self.root / "configs/airbox/home.json", self.dir / "draft"
        before = path.read_text()
        draft.write_text(json.dumps({"fake": {"check": "no such outbound"}}))
        result = self.locked('ab_apply home.json "$1"', str(draft))
        self.assertEqual((result.returncode, result.stdout), (1, "no such outbound\n"))
        self.assertEqual((path.read_text(), self.pid()), (before, pid))
        draft.write_text(json.dumps({"inbounds": [TUN], "note": 1}))
        self.assertEqual(self.locked('ab_apply home.json "$1"', str(draft)).returncode, 0)
        self.assertEqual((path.read_text(), self.phase()), (draft.read_text(), "running"))
        self.assertNotEqual(self.pid(), pid)

    # Keeping the rules in place

    def test_lost_rules_are_restored(self):
        self.run_core()
        pid = self.pid()
        self.lose("mangle")
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), self.pid(), self.core_calls("run")), (1, pid, 1))
        self.assertEqual(set(self.rules().values()), {1})
        self.service("watch")
        self.assertEqual(self.core_calls("SIGHUP"), 1)

    def test_rules_that_another_program_deletes_are_restored(self):
        # It has left the jumps where they are.
        self.run_core()
        pid, whole = self.pid(), self.load("net")
        with self.state_of("net") as net:
            for tool in ("iptables", "ip6tables"):
                net[tool]["mangle"]["sing-box-prerouting-prematch"].pop(0)
        for _ in range(2):
            self.service("watch")
            self.assertEqual((self.core_calls("SIGHUP"), self.pid(), self.core_calls("run")), (1, pid, 1))
        self.assertEqual({tool: self.load("net")[tool] for tool in ("iptables", "ip6tables")}, {tool: whole[tool] for tool in ("iptables", "ip6tables")})
        log = (self.run_dir / "log").read_text()
        self.assertIn("别的程序删掉了核心的一部分规则，正在补回", log)
        self.assertNotIn("固件重建了防火墙", log)

    def admitted(self):
        """The interfaces that the filter lets through, by family. All of it has to be in its place."""
        found = {}
        for tool in ("iptables", "ip6tables"):
            chains = self.load("net")[tool]["filter"]
            rules = chains.get("airbox-tun", [])
            names = [rule.split()[1] for rule in rules[::2]]
            whole = rules == [f"{way} {name} -j ACCEPT" for name in names for way in ("-i", "-o")]
            found[tool] = names if whole and all(chains[chain].count("-j airbox-tun") == 1 for chain in ("INPUT", "FORWARD")) else []
        return found

    def test_the_filter_lets_the_tun_through_while_the_core_runs(self):
        # With auto_route alone the core installs nothing in the firewall, so a rebuilt one is no reason to reload it.
        for tun, reloads in ((TUN, 1), ({"type": "tun", "auto_route": True}, 0)):
            with self.subTest(tun):
                self.level("info", tun=tun)
                before, signals = self.load("net"), self.core_calls("SIGHUP")
                self.run_core()
                self.assertEqual(self.admitted(), {"iptables": ["tun0"], "ip6tables": ["tun0"]})
                self.lose("filter")
                self.lose("filter", "ip6tables")
                self.service("start_nat")
                self.until(lambda: self.admitted() == {"iptables": ["tun0"], "ip6tables": ["tun0"]}, "the way out of the tun")
                self.until(lambda: not [line for line in self.processes() if "airbox_service recheck" in line], "the rechecks")
                self.assertEqual((self.admitted(), self.core_calls("SIGHUP") - signals), ({"iptables": ["tun0"], "ip6tables": ["tun0"]}, reloads))
                self.service("stop")
                after = self.load("net")
                for tool in ("iptables", "ip6tables"):
                    self.assertEqual((after[tool]["filter"], after[tool]["mangle"]), ({"INPUT": [], "FORWARD": [], "OUTPUT": []}, before[tool]["mangle"]))
                self.store("net", before)

    def test_a_tun_with_another_name_after_a_reload_gets_through(self):
        self.run_core({"names": ["tun0", "tun12"]})
        self.lose("nat")
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), self.admitted()), (1, {"iptables": ["tun12"], "ip6tables": ["tun12"]}))

    def test_the_old_name_of_the_tun_gets_nothing_through_during_a_reload(self):
        # The core gives it up at once, and may take a while for its rule sets. Another program may use the name by then.
        self.run_core({"slow": [[0, 0], [100000, 0]]})
        self.assertEqual(self.admitted(), {"iptables": ["tun0"], "ip6tables": ["tun0"]})
        self.lose("nat")
        self.start('exec "$AIRBOX_ROOT/scripts/airbox_service" watch')
        self.until(lambda: self.core_calls("SIGHUP") == 1, "the reload")
        self.assertEqual(self.admitted(), {"iptables": [], "ip6tables": []})

    def test_a_reload_waits_until_the_old_name_gets_nothing_through(self):
        # Another program holds the filter for longer than the plugin tries again. The core would give up its tun all the same.
        self.run_core()
        self.lose("nat")
        self.assertEqual(self.locked('ab_ipt() { case " $* " in *" filter -F "*) return 4;; esac; "$@" 2>/dev/null; }; ab_watch').returncode, 0)
        self.assertEqual(self.core_calls("SIGHUP"), 0)
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), set(self.rules().values()), self.admitted()), (1, {1}, {"iptables": ["tun0"], "ip6tables": ["tun0"]}))

    def test_a_core_that_cannot_restore_its_rules_is_restarted(self):
        self.run_core({"hup": False}, {}, {"after": 0, "exit": 1})
        self.lose("nat")
        self.service("watch")
        self.reach("running")
        self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run")), (3, 2))
        self.assertEqual(set(self.rules().values()), {1})
        self.assertNotIn("5", self.slept())

    def test_so_it_is_after_a_firewall_event(self):
        self.run_core({"hup": False})
        self.lose("nat")
        self.service("start_nat")
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "another core")
        self.assertEqual((self.core_calls("SIGHUP"), set(self.rules().values())), (3, {1}))
        self.assertIn("airbox", self.load("cru"))

    def reloads_slowly(self):
        """A core that takes 40 seconds for a reload gets a single signal, as often as it is needed."""
        self.run_core({"slow": [[0, 0], [40, 2], [40, 2]]})
        pid, hooks = self.pid(), (self.run_dir / "hooks").read_text()
        for times in (1, 2):
            self.lose("nat")
            self.service("watch")
            self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run"), self.pid()), (times, 1, pid))
            self.assertEqual((set(self.rules().values()), (self.run_dir / "hooks").read_text()), ({1}, hooks))

    def test_a_slow_reload_is_left_to_finish(self):
        self.level("info")
        self.reloads_slowly()

    def test_a_slow_reload_that_says_nothing_is_left_to_finish(self):
        self.level("warn")
        self.reloads_slowly()

    def test_a_quick_reload_that_says_nothing_is_noticed(self):
        # Its queue is back before anybody has looked. Another signal would only cut the connections again.
        self.level("warn", quick=True)
        self.run_core()
        pid = self.pid()
        for times in (1, 2):
            self.lose("nat")
            self.service("watch")
            self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run"), self.pid(), set(self.rules().values())), (times, 1, pid, {1}))

    def test_a_reload_that_never_ends_is_followed_by_a_restart(self):
        self.run_core({"slow": [[0, 0], [100000, 0]]})
        self.lose("nat")
        self.service("watch")
        self.reach("running")
        self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run"), set(self.rules().values())), (1, 2, {1}))
        # It is no failure of the core.
        self.assertNotIn("5", self.slept())

    def test_a_slow_start_is_not_over_before_the_core_says_so(self):
        self.level("info")
        self.store("core", {"plans": [{"slow": [[40, 0]]}]})
        self.service("start")
        self.reach("running")
        self.assertEqual(set(self.rules().values()), {1})
        # Where its words go elsewhere, nobody waits for them.
        for log in ({"level": "info", "disabled": True}, {"level": "info", "output": "box.log"}, {"level": "error"}):
            with self.subTest(log):
                self.service("stop")
                self.config("home.json", json.dumps({"log": log, "fake": {}}))
                self.store("core", {"plans": [{"hang": True}]})
                self.service("start")
                self.reach("running")

    def test_a_slow_reload_without_a_queue_is_left_to_finish(self):
        # With auto_route alone there are only policy rules. The firmware clears those, too.
        self.level("warn", tun={"type": "tun", "auto_route": True})
        self.run_core({"slow": [[0, 0], [22, 1]]})
        pid = self.pid()
        with self.state_of("net") as net:
            net["rules4"] = [rule for rule in net["rules4"] if rule not in network.ROUTE_ONLY]
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run"), self.pid()), (1, 1, pid))
        self.assertEqual([rule for rule in self.load("net")["rules4"] if rule in network.ROUTE_ONLY], network.ROUTE_ONLY)

    def test_firewall_event_returns_at_once_and_is_followed_up(self):
        self.run_core()
        self.lose("nat")
        began = time.monotonic()
        self.service("start_nat")
        self.assertLess(time.monotonic() - began, 2)
        self.until(lambda: self.core_calls("SIGHUP") == 1 and set(self.rules().values()) == {1}, "the rules to come back")

    def test_firewall_event_during_a_start(self):
        # The rules that the start installed may be gone before anybody has seen them.
        self.store("core", {"plans": [{"delay": 0.5}]})
        self.service("start")
        self.until(lambda: self.core_calls("run") == 1, "the core")
        self.service("start_nat")
        self.until(lambda: self.core_calls("SIGHUP") == 1 and self.phase() == "running", "the second look")
        self.until(lambda: "disturbed" not in (self.run_dir / "hooks").read_text(), "the list of the rules")

    def lost_during_the_start(self, tun, lose, there):
        """Let the firmware take rules away after the core installed them and before it says that it has started."""
        self.level("info", tun=tun, slow=[[0, 30]])
        self.service("start")
        self.until(there, "the rules")
        lose()
        self.reach("running")
        # Nobody tells the plugin, and the rules come back all the same.
        self.until(lambda: self.core_calls("SIGHUP") == 1 and "disturbed" not in (self.run_dir / "hooks").read_text(), "the second look")
        self.until(there, "the rules again")
        self.assertEqual((self.core_calls("run"), (self.run_dir / "events").exists()), (1, False))

    def test_a_table_lost_during_the_start_is_noticed(self):
        # At a boot the firmware rebuilds its firewall while the core starts, and runs the hook seconds later.
        nat = lambda: [jump for jump in self.rules() if jump[1] == "nat"]
        self.lost_during_the_start(TUN, lambda: self.lose("nat"), nat)
        self.assertIn("iptables nat -A PREROUTING -j sing-box-prerouting", (self.run_dir / "hooks").read_text().splitlines())

    def test_rules_deleted_during_the_start_are_noticed(self):
        # fancyss is still busy with its own end when the user starts Airbox.
        chain = lambda: self.load("net")["iptables"]["mangle"].get("sing-box-prerouting-prematch", [])

        def delete():
            with self.state_of("net") as net:
                net["iptables"]["mangle"]["sing-box-prerouting-prematch"].pop(0)
        self.lost_during_the_start(TUN, delete, lambda: len(chain()) == 2)

    def test_policy_rules_lost_during_the_start_are_noticed(self):
        def lose():
            with self.state_of("net") as net:
                for family in ("rules4", "rules6"):
                    net[family] = [rule for rule in net[family] if rule not in network.ROUTE_ONLY]
        self.lost_during_the_start({"type": "tun", "auto_route": True}, lose,
                                   lambda: [rule for rule in self.load("net")["rules4"] if rule in network.ROUTE_ONLY] == network.ROUTE_ONLY)

    def test_a_core_that_installs_less_is_reloaded_once_at_most(self):
        # What it installed after a quiet reload is what it installs.
        self.level("info", only=["mangle"])
        self.run_core()
        self.until(lambda: "disturbed" not in (self.run_dir / "hooks").read_text(), "a list without doubts")
        for _ in range(3):
            self.service("watch")
        self.until(lambda: not [line for line in self.processes() if "airbox_service recheck" in line], "the rechecks")
        self.assertEqual((self.core_calls("SIGHUP") <= 1, self.core_calls("run")), (True, 1))

    def test_firewall_event_during_a_switch(self):
        self.run_core()
        self.config("travel.json", delay=0.5)
        switch = self.start("ab_lock_wait 60 && ab_use travel.json")
        self.until(lambda: self.core_calls("run") == 2, "the second core")
        for _ in range(3):
            began = time.monotonic()
            self.service("start_nat")
            self.assertLess(time.monotonic() - began, 2)
        out, err = switch.communicate(timeout=60)
        self.assertEqual((switch.returncode, out, err), (0, "", ""))
        self.until(lambda: self.phase() == "running" and "disturbed" not in (self.run_dir / "hooks").read_text(), "a quiet firewall")
        self.assertEqual((self.active(), set(self.rules().values())), ("travel.json", {1}))

    def test_stuck_core_is_replaced(self):
        self.run_core()
        pid = self.pid()
        (self.proc / "net/netfilter/nfnetlink_queue").write_text(f"  100 {pid:6}   900 2 65531     0     0     1000  1\n")
        self.service("watch")
        self.until(lambda: self.core_calls("run") == 2 and self.phase() == "running", "the second start")
        self.assertEqual(self.slept(), ["3", "5"])
        self.assertEqual(set(self.rules().values()), {1})
        self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))

    def test_stuck_core_is_replaced_with_little_traffic(self):
        self.run_core()
        queue = self.proc / "net/netfilter/nfnetlink_queue"
        for number in (1, 2):
            pid = self.pid()
            queue.write_text(f"  100 {pid:6}     2 2 65531     0     0       12  1\n")
            self.service("watch")
            self.assertEqual((self.core_calls("run"), self.phase()), (number, "running"))
            self.service("watch")
            self.until(lambda: self.core_calls("run") == number + 1 and self.phase() == "running", "the next start")
            self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))

    def test_the_minute_task_stays_while_the_core_runs(self):
        # The software center's database does not answer for a moment.
        self.run_core()
        self.store("dbus", {})
        self.service("watch")
        self.assertIn("airbox", self.load("cru"))

    def test_core_start_budget(self):
        self.run_core()
        self.assertEqual((self.core_calls("run"), self.core_calls("check")), (1, 0))
        for _ in range(3):
            self.service("watch")
        self.assertEqual((self.core_calls("run"), self.core_calls("check")), (1, 0))
        self.config("travel.json")
        self.assertEqual(self.locked("ab_use travel.json").returncode, 0)
        self.assertEqual((self.core_calls("run"), self.core_calls("check")), (2, 1))


if __name__ == "__main__":
    main()
