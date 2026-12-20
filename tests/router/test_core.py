"""Starting, stopping, switching and recovering: plugin/scripts/airbox_core.sh and airbox_service."""
import json
import os
import signal
import time

import network
from support import Router, main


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

    def level(self, name, config="home.json", **fake):
        """Give a config a log level. The stand-in for the core says what they hide."""
        self.config(config, json.dumps({"log": {"level": name}, "inbounds": [{"type": "tun"}], "fake": fake}))

    def kernel(self):
        return {str(path): path.read_text() for path in (self.proc / "sys").rglob("*") if path.is_file()}

    # Start and stop

    def test_stop_leaves_nothing_behind(self):
        net, kernel = self.load("net"), self.kernel()
        self.run_core()
        self.assertTrue(self.rules())
        self.assertNotEqual(self.kernel(), kernel)
        self.assertEqual(self.calls("cru")[-1][:2], ["a", "airbox"])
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
        self.service("stop")
        self.assertEqual(self.phase(), "stopped")

    def test_core_that_ignores_the_stop_is_ended(self):
        self.run_core({"term": False})
        pid = self.pid()
        self.service("stop")
        self.assertFalse(os.path.exists(f"/proc/{pid}/exe"))
        self.assertEqual((self.rules(), self.processes()), ({}, []))

    def test_switched_off_means_off(self):
        self.store("dbus", {"airbox_enable": "0"})
        self.service("start")
        self.assertEqual((self.phase(), self.core_calls("run")), ("stopped", 0))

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
        began = float((self.proc / "uptime").read_text().split()[0])
        self.run_core()
        self.assertGreaterEqual(float((self.proc / "uptime").read_text().split()[0]) - began, 19)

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
        self.run_core(phase="gaveup")
        self.assertEqual(self.core_calls("run"), 5)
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
        draft.write_text(json.dumps({"inbounds": [{"type": "tun"}], "note": 1}))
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

    def test_rules_that_come_late_are_looked_after_too(self):
        # Without a word from the core 20 seconds count as started, before it has installed anything.
        self.level("warn")
        self.run_core({"slow": [[40, 0]]})
        self.assertEqual(self.rules(), {})
        self.sh("sleep 30")
        self.until(lambda: self.rules(), "the rules")
        self.service("watch")
        self.lose("nat")
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), self.core_calls("run"), set(self.rules().values())), (1, 1, {1}))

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
