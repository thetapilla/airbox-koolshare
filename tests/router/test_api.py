"""The page's interface: plugin/scripts/airbox_api."""
import base64
import json
import os
import signal
import time

from cores import BETA, STABLE, CoreSource
import network
from support import BUSYBOX, main

ODD = '家里 的$(touch x)"配置".json'


def wire(name):
    return base64.urlsafe_b64encode(name.encode()).decode().rstrip("=")


class ApiTests(CoreSource):
    def setUp(self):
        super().setUp()
        self.virtual_time()
        self.store("dbus", {"airbox_enable": "0"})
        # The virtual clock would take a lent copy away at once.
        self.env["AIRBOX_LEND"] = "600"
        self.conf = self.root / "configs/airbox"
        self.number = 4710

    # Calls

    def call(self, *params):
        """Call the script as the software center does, and return its answer. It may go on working."""
        self.number += 1
        number = str(self.number)
        process = self.start('exec "$AIRBOX_ROOT/scripts/airbox_api" "$@"', number, *params)

        def answer():
            replies = self.load("replies").get("list", [])
            found = [reply["body"] for reply in replies if reply["url"] == f"http://127.0.0.1:3030/_resp/{number}"]
            if not found and process.poll() is not None and process.returncode:
                self.fail(f"{params}: exit code {process.returncode}\n{process.stderr.read()}")
            return found
        body = self.until(answer, f"the answer to {params}")[0]
        self.assertLessEqual(len(body.encode()), 24 << 10)
        return json.loads(json.loads(f'"{body}"'))

    def poll(self, at="0:0", full="0"):
        return self.call("poll", at, full)

    def task(self, *params):
        """Start an action that takes longer, and return its result."""
        answer = self.call(*params)
        self.assertEqual(answer, {"ok": True, "task": str(self.number)}, params)
        number = answer["task"]
        return self.until(lambda: (task := self.poll()["task"])["id"] == number and task["state"] != "running" and task, f"the end of {params}", 40)

    def upload(self, text, number="81"):
        (self.web / f"airbox-{number}.up").write_text(text)
        return number

    # Polling

    def test_poll(self):
        self.sh("ab_log info 你好; ab_phase_set gaveup config 'bad \"x\"'")
        answer = self.poll(full="1")
        info = (self.installed.parent / "info").read_text().split()
        self.assertEqual({name: answer[name] for name in ("ok", "phase", "reason", "text", "enabled", "task", "active", "channel", "dpi", "qos", "memory")},
                         {"ok": True, "phase": "gaveup", "reason": "config", "text": 'bad "x"', "enabled": False, "task": None, "active": "home.json",
                          "channel": "beta", "dpi": False, "qos": False, "memory": 0})
        self.assertEqual(answer["core"], {"id": BETA, "edition": "lite", "arch": "arm64", "size": int(info[4])})
        self.assertEqual([config["name"] for config in answer["configs"]], ["home.json"])
        self.assertLess(abs(answer["configs"][0]["time"] - time.time()), 60)
        self.assertEqual(answer["configs"][0]["size"], (self.conf / "home.json").stat().st_size)
        # Without the second part only what changes by itself.
        self.assertFalse({"configs", "core", "channel", "dpi", "qos"} & set(self.poll()))

    def test_poll_tells_how_long_the_core_runs_and_how_much_memory_it_takes(self):
        self.store("dbus", {"airbox_enable": "1"})
        self.service("start")
        self.reach("running")
        since = int((self.run_dir / "phase").read_text().split("|")[1])
        (self.proc / "uptime").write_text(f"{since + 754}.50 1.00\n")
        answer = self.poll()
        self.assertEqual((answer["phase"], answer["for"], answer["enabled"]), ("running", 754, True))
        self.assertGreater(answer["memory"], 1000)

    def test_poll_notices_ai_protection(self):
        (self.proc / "modules").write_text("tdts_udb 12345 2 - Live 0x0 (P)\ntdts 999 1 tdts_udb, Live 0x0\n")
        self.assertTrue(self.poll(full="1")["dpi"])

    def test_poll_notices_the_traditional_qos(self):
        # The other kinds do not use the marks of connections: 1 is the adaptive one, 2 limits devices, 8 is the hardware's and 9 is Cake.
        for enabled, kind, found in (("1", "0", True), ("0", "0", False), ("1", "1", False), ("1", "2", False), ("1", "8", False), ("1", "9", False), ("", "", False)):
            with self.subTest(enabled=enabled, kind=kind):
                self.store("nvram", {"qos_enable": enabled, "qos_type": kind})
                self.assertEqual(self.poll(full="1")["qos"], found)

    def test_poll_reports_rules_left_while_the_guard_waits(self):
        self.sh(': >"$RUN/net"')
        for phase, left in (("retrying", True), ("waiting", True), ("starting", False)):
            with self.subTest(phase):
                self.sh("ab_phase_set " + phase)
                self.assertIs(self.poll()["left"], left)

    def test_poll_tells_about_a_stop_that_was_cut_off(self):
        # The guard may have written its own state since. Until the stop is over, a save restarts nothing: the page has to know.
        self.sh('ab_phase_set running; : >"$RUN/stop"')
        self.assertEqual(self.poll()["phase"], "stopping")

    def test_poll_is_cheap(self):
        self.store("dbus", {"airbox_enable": "1"})
        self.service("start")
        self.reach("running")
        for number in range(31):
            (self.conf / f"{number} \"x\".json").write_text("{}")
        # Programs that are not stand-ins count too.
        counted = self.dir / "counted"
        counted.mkdir()
        for applet in BUSYBOX.iterdir():
            (counted / applet.name).write_text(f'#!/opt/busybox/ash\necho {applet.name} >>"$AIRBOX_FAKES/used"\nexec /opt/busybox/{applet.name} "$@"\n')
            (counted / applet.name).chmod(0o755)
        self.env["AIRBOX_PATH"] = f"{self.bin}:{counted}"
        # The whole answer, which the page asks for only now and then, also takes a look at the firmware's settings.
        for full, most in (("0", 7), ("1", 9)):
            before = len(self.calls())
            (self.dir / "used").write_text("")
            self.poll(full=full)
            used = [call[0] for call in self.calls()[before:]] + (self.dir / "used").read_text().split()
            self.assertNotIn("core", used)
            self.assertLessEqual(len(used), most, used)

    def test_poll_returns_only_new_log_lines(self):
        self.sh("ab_log info one")
        first = self.poll()["log"]
        self.assertTrue(first["reset"])
        self.assertEqual([line.split("\t")[1:] for line in first["text"].splitlines()], [["i", "one"]])
        self.sh('ab_log warn "two \\"2\\""')
        second = self.poll(first["at"])["log"]
        self.assertFalse(second["reset"])
        self.assertEqual([line.split("\t")[1:] for line in second["text"].splitlines()], [["w", 'two "2"']])
        self.assertEqual(self.poll(second["at"])["log"], {"at": second["at"], "reset": False, "text": ""})
        # After the log was shortened the page reads it from the start.
        self.sh("ab_log_trim")
        self.assertTrue(self.poll(second["at"])["log"]["reset"])
        self.assertEqual(self.call("log_clear"), {"ok": True})
        third = self.poll(second["at"])["log"]
        self.assertEqual((third["reset"], third["text"]), (True, ""))
        for at in ("x", "1", "1:2:3", "-1:5", "$(id):0"):
            self.assertTrue(self.poll(at)["log"]["reset"], at)

    def test_long_logs_are_cut_at_the_old_end(self):
        line = 'INFO "quoted" \\ and 中文 ' * 10
        (self.run_dir / "log").parent.mkdir(exist_ok=True)
        self.sh(":")
        (self.run_dir / "log").write_text("".join(f"1797740000\tc\t{number} {line}\n" for number in range(700)))
        for number in range(31):
            (self.conf / ("长" * 58 + f"{number:02}.json")).write_text("{}")
        for full in ("0", "1"):
            answer = self.poll(full=full)
            rows = answer["log"]["text"].splitlines()
            self.assertGreater(len(rows), 10)
            self.assertEqual([row.split("\t")[2].split()[0] for row in rows], [str(number) for number in range(700 - len(rows), 700)])
            self.assertEqual(self.poll(answer["log"]["at"])["log"]["text"], "")
        self.assertEqual(len(answer["configs"]), 32)

    # Config files

    def test_config_files(self):
        self.assertEqual(self.call("add", wire(ODD), self.upload('{"log":{}}')), {"ok": True, "name": ODD})
        self.assertEqual(self.call("copy", wire(ODD)), {"ok": True, "name": '家里 的$(touch x)"配置"-2.json'})
        self.assertEqual(self.call("rename", wire('家里 的$(touch x)"配置"-2.json'), wire("b.json")), {"ok": True})
        answer = self.call("read", wire(ODD))
        self.assertEqual((self.web / answer["file"]).read_text(), '{"log":{}}')
        self.assertEqual(self.call("remove", wire("b.json")), {"ok": True})
        self.assertEqual({config["name"] for config in self.poll(full="1")["configs"]}, {"home.json", ODD})
        self.assertEqual([str(path) for path in self.dir.rglob("x")], [])
        log = (self.run_dir / "log").read_text()
        for text in (f"已添加 {ODD}", "改名为 b.json", "已删除 b.json"):
            self.assertIn(text, log)

    def test_errors_of_config_files(self):
        self.config("b.json")
        for params, error in ((("remove", wire("home.json")), "in_use"), (("remove", wire("c.json")), "not_found"), (("rename", wire("b.json"), wire("home.json")), "exists"),
                              (("rename", wire("b.json"), wire("b.txt")), "bad_name"), (("read", wire("../b.json")), "not_found"), (("copy", "%%%"), "bad_name"),
                              (("add", wire("a/b.json"), self.upload("{}")), "bad_name"), (("add", wire("d.json"), "99"), "no_upload"),
                              (("rename", wire("b.json")), "bad_name"), (("format_disk",), "bad_request"), ((), "bad_request")):
            self.assertEqual(self.call(*params), {"ok": False, "error": error}, params)

    def test_upload_is_moved_at_once(self):
        self.assertTrue(self.call("add", wire("a.json"), self.upload("{}"))["ok"])
        self.assertFalse(self.call("add", wire("a.txt"), self.upload("{}", "82"))["ok"])
        # Nothing of it stays where the page can read it, nor in the run directory.
        self.assertEqual(list(self.web.iterdir()), [])
        self.until(lambda: not [path for path in self.run_dir.iterdir() if path.name.startswith("upload")], "the uploaded files to go")
        other = self.web / "other.txt"
        other.write_text("mine")
        for number in ("../other.txt", "x", "81 82", "*"):
            self.assertEqual(self.call("add", wire("b.json"), number), {"ok": False, "error": "no_upload"})
        self.assertEqual(other.read_text(), "mine")

    # Actions that take longer

    def test_switch_on_and_off(self):
        task = self.task("on")
        self.assertEqual((task["kind"], task["state"], task["message"]), ("on", "ok", ""))
        self.assertEqual((self.phase(), self.load("dbus")["airbox_enable"]), ("running", "1"))
        self.assertEqual(self.task("restart")["state"], "ok")
        self.assertEqual(self.core_calls("run"), 2)
        self.assertEqual(self.task("off")["state"], "ok")
        self.assertEqual((self.phase(), self.load("dbus")["airbox_enable"]), ("stopped", "0"))
        self.assertIn("已停止，规则已撤掉", (self.run_dir / "log").read_text())

    def test_rules_that_stay_are_told(self):
        # The core ends without taking its rules away, and they cannot be taken away either.
        self.store("core", {"plans": [{"term": False}]})
        self.task("on")
        net = self.load("net")
        net["rules_stay"] = True
        self.store("net", net)
        self.assertEqual(self.task("off")["state"], "ok")
        log = (self.run_dir / "log").read_text()
        self.assertNotIn("规则已撤掉", log)
        self.assertIn("有规则没能撤掉", log)
        self.assertEqual((self.poll()["phase"], self.poll()["left"]), ("stopped", True))
        net = self.load("net")
        net["rules_stay"] = False
        self.store("net", net)
        self.task("on")
        self.task("off")
        self.assertFalse(self.poll()["left"])

    def test_a_restart_from_a_page_that_has_not_heard_of_the_switch(self):
        # Another page has switched it off meanwhile.
        self.task("on")
        self.task("off")
        task = self.task("restart")
        self.assertEqual((task["state"], task.get("error"), self.poll()["phase"], self.core_calls("run")), ("failed", "off", "stopped", 1))

    def test_the_channel_waits_for_an_installation(self):
        # An installation or a removal holds this lock while it copies or clears the settings.
        other = self.start('exec 8>"$RUN/job.lock"; flock 8; echo held; sleep 600')
        self.assertEqual(other.stdout.readline(), "held\n")
        self.assertEqual(self.call("channel", "alpha"), {"ok": False, "error": "busy"})
        self.assertNotEqual(self.load("dbus").get("airbox_channel"), "alpha")
        self.kill(other)
        self.assertEqual(self.call("channel", "alpha"), {"ok": True})
        self.assertEqual(self.load("dbus").get("airbox_channel"), "alpha")

    def test_an_action_that_is_over_leaves_no_number(self):
        # The number of its process goes to another one some day, perhaps to a request of the page.
        self.task("on")
        self.assertFalse((self.run_dir / "job").exists())
        self.assertEqual(self.call("restart")["ok"], True)

    def test_a_start_that_fails(self):
        self.config("home.json", fail="create service: no such outbound")
        task = self.task("on")
        self.assertEqual((task["state"], task["error"], task["message"]), ("failed", "start_failed", "create service: no such outbound"))
        # The switch stays on: the next start may work.
        self.assertEqual(self.load("dbus")["airbox_enable"], "1")

    def test_long_actions_return_first(self):
        self.config("travel.json", delay=0.5)
        self.task("on")
        answer = self.call("use", wire("travel.json"))
        self.assertEqual((answer, self.core_calls("run")), ({"ok": True, "task": str(self.number)}, 1))
        number = answer["task"]
        self.assertEqual({name: self.poll()["task"][name] for name in ("id", "kind", "state", "name")}, {"id": number, "kind": "use", "state": "running", "name": "travel.json"})
        task = self.until(lambda: (task := self.poll()["task"])["state"] != "running" and task, "the switch")
        self.assertEqual((task["id"], task["state"], self.poll(full="1")["active"]), (number, "ok", "travel.json"))

    def test_a_switch_that_comes_back(self):
        self.config("travel.json", fail="start service: port taken")
        self.task("on")
        task = self.task("use", wire("travel.json"))
        self.assertEqual((task["state"], task["error"], task["message"], self.poll(full="1")["active"]),
                         ("failed", "start_failed", "start service: port taken", "home.json"))

    def test_second_action_is_busy(self):
        self.config("travel.json", delay=1)
        self.task("on")
        self.assertTrue(self.call("use", wire("travel.json"))["ok"])
        for params in (("restart",), ("add", wire("a.json"), self.upload("{}")), ("remove", wire("home.json")), ("core_check", "beta", "lite")):
            self.assertEqual(self.call(*params), {"ok": False, "error": "busy"}, params)
        self.assertTrue(self.poll()["ok"])
        self.until(lambda: self.poll()["task"]["state"] == "ok", "the switch")
        self.assertTrue(self.call("add", wire("a.json"), self.upload("{}"))["ok"])

    def test_two_actions_at_the_same_moment(self):
        # Both see that there is no action. A pipe in the place of the note holds whoever writes it.
        self.sh(":")
        os.mkfifo(self.run_dir / "job")
        calls = [self.start('exec "$AIRBOX_ROOT/scripts/airbox_api" 0 core_check beta lite') for _ in range(2)]
        self.until(lambda: any(call.poll() is not None for call in calls), "one of them to be refused", 10)
        refused = next(call for call in calls if call.poll() is not None)
        self.assertEqual(refused.stdout.read(), '{"ok":false,"error":"busy"}\n')
        other = next(call for call in calls if call is not refused)
        self.assertEqual((self.run_dir / "job").read_text(), f"{other.pid}\n")
        (self.run_dir / "job").unlink()
        self.assertEqual((other.communicate(timeout=60)[0], self.poll()["task"]["kind"]), ('{"ok":true,"task":"0"}\n', "core_check"))

    def test_an_action_whose_process_died(self):
        self.config("travel.json", delay=3)
        self.task("on")
        self.call("use", wire("travel.json"))
        os.kill(int((self.run_dir / "job").read_text()), signal.SIGKILL)
        task = self.poll()["task"]
        self.assertEqual((task["state"], task["message"]), ("failed", "操作意外中断"))
        self.assertTrue(self.call("rename", wire("travel.json"), wire("trip.json"))["ok"])

    def test_an_action_that_ends_while_the_page_asks(self):
        # It writes its result just before its process is gone.
        end = '{"id":"7","kind":"use","state":"ok","message":"","name":"a.json"}'
        self.sh('AB_TASK=7; ab_task use running "" a.json')
        self.assertEqual(self.sh(f"ab_job() {{ echo '{end}' >\"$RUN/task\"; return 1; }}; ab_task_get; echo \"$AB_ITEM\"").strip(), end)

    def test_errors_have_positions(self):
        self.task("on")
        self.config("draft.json", '{\n  "log": {},\n  "inbounds": [ }\n}')
        task = self.task("use", wire("draft.json"))
        self.assertEqual((task["state"], task["error"], task["row"], task["column"]), ("failed", "check_failed", 3, 17))
        self.assertTrue(task["message"].startswith("decode config at draft.json: "), task["message"])
        task = self.task("check", wire("home.json"), self.upload("[1,\n2"))
        self.assertEqual((task["state"], task["row"], task["column"]), ("failed", 2, 2))
        self.assertTrue(task["message"].startswith("decode config at home.json: "), task["message"])
        # Words without a position have none.
        self.config("draft.json", check="missing server")
        task = self.task("check", wire("draft.json"), "-")
        self.assertEqual((task["message"], "row" in task), ("missing server", False))
        self.assertEqual(self.task("check", wire("home.json"), "-")["state"], "ok")

    def test_a_name_that_looks_like_a_position(self):
        for name, place in (("row 3a, column 2.json", None), ("row 03, column 2.json", None), ("a.json", (12, 7)),
                            ("row 3, column 2, column x.json", None), ("row 3, column 2, column x-2.json", (12, 7))):
            with self.subTest(name):
                self.config(name, check=f"decode config at {name}: " + ("row 12, column 7" if place else "no such field"))
                task = self.task("check", wire(name), "-")
                self.assertEqual((task["row"], task["column"]) if "row" in task else None, place)

    def test_only_a_position_at_the_end_of_the_error_counts(self):
        words = "decode config at home.json: row 3, column 7"
        self.config("home.json", check=words + " more")
        task = self.task("check", wire("home.json"), "-")
        self.assertEqual((task["message"], "row" in task, "column" in task), (words + " more", False, False))
        self.config("home.json", check=words)
        task = self.task("check", wire("home.json"), "-")
        self.assertEqual((task["row"], task["column"]), (3, 7))

    def test_a_name_that_looks_like_a_position_without_one(self):
        # A new core that objects names the config in use, and no place in it. The action has no name to leave out.
        name = "row 3, column 2, column 03.json"
        self.config(name)
        (self.conf / ".active").write_text(name + "\n")
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        task = self.task("core_update", "release", "lite", STABLE, BETA)
        self.assertEqual((task["error"], "row" in task, "column" in task), ("rejected", False, False))
        self.assertEqual(self.poll()["task"]["error"], "rejected")

    def test_the_longest_words_of_the_core(self):
        # The answer has to fit, or the page never gets another one. call() looks at its length.
        words = "decode config at home.json: " + 'field "x" ' * 4000
        self.config("home.json", check=words)
        task = self.task("check", wire("home.json"), "-")
        self.assertEqual((task["state"], task["message"][:60]), ("failed", words[:60]))
        self.config("home.json", fail=words)
        self.task("on")
        answer = self.poll()
        self.assertEqual((answer["phase"], answer["reason"], answer["text"][:60], answer["task"]["message"][:60]), ("gaveup", "config", words[:60], words[:60]))

    def test_the_longest_answer_fits(self):
        # Thirty-two names of four-byte characters, and words of the core that are all backslashes, twice.
        for number in range(31):
            (self.conf / ("😀" * 57 + f"{number:02}.json")).write_text("{}")
        words = "decode config at home.json: " + "\\" * 3000
        self.config("home.json", fail=words)
        self.task("on")
        answer = self.poll(full="1")
        self.assertEqual((answer["phase"], len(answer["configs"]), answer["task"]["message"][:30]), ("gaveup", 32, words[:30]))
        # Files that were copied by hand may have longer names, and there may be more of them.
        for number in range(40):
            (self.conf / ("😀" * 60 + f"{number:02}.json")).write_text("{}")
        self.assertIn("home.json", [config["name"] for config in self.poll(full="1")["configs"]])

    def test_the_config_in_use_is_always_listed(self):
        # Files copied by hand fill the list's share before its turn comes.
        for number in range(40):
            (self.conf / ("a" + "😀" * 60 + f"{number:02}.json")).write_text("{}")
        (self.conf / "zz.json").write_text("{}")
        (self.conf / ".active").write_text("zz.json\n")
        configs = self.poll(full="1")["configs"]
        names = [config["name"] for config in configs]
        self.assertIn("zz.json", names)
        self.assertEqual(names, sorted(names, key=str.encode))
        self.assertLessEqual(len(json.dumps(configs, ensure_ascii=False, separators=(",", ":")).encode()), 10500)

    def test_the_whole_log(self):
        self.sh('ab_log info "第一行"; ab_log warn "第二行"')
        answer = self.call("log_read")
        self.assertEqual((self.web / answer["file"]).read_bytes(), (self.run_dir / "log").read_bytes())
        self.assertEqual((self.web / answer["file"]).stat().st_mode & 0o777, 0o600)

    def test_a_storage_that_is_full(self):
        self.config("travel.json")
        self.task("on")
        (self.conf / ".active.new").mkdir()
        task = self.task("use", wire("travel.json"))
        self.assertEqual((task["state"], task["error"], task["message"], self.poll(full="1")["active"]), ("failed", "no_space", "", "home.json"))
        (self.conf / ".active.new").rmdir()
        (self.conf / ".new").mkdir()
        task = self.task("save", wire("home.json"), self.upload('{"inbounds": []}'))
        self.assertEqual((task["state"], task["error"], task["message"], task["saved"], self.core_calls("run")), ("failed", "no_space", "", False, 1))

    def test_save(self):
        good, bad = json.dumps({"inbounds": [{"type": "tun"}], "new": 1}), json.dumps({"fake": {"check": "no outbound"}})
        # A config that is not in use is saved in any case, and the check is only told.
        self.config("draft.json")
        task = self.task("save", wire("draft.json"), self.upload(bad))
        self.assertEqual((task["state"], task["saved"], task["message"], (self.conf / "draft.json").read_text()), ("ok", True, "no outbound", bad))
        # So is the selected one while the plugin is off.
        task = self.task("save", wire("home.json"), self.upload(good))
        self.assertEqual((task["state"], task["saved"], task["message"], self.core_calls("run")), ("ok", True, "", 0))
        self.task("on")
        task = self.task("save", wire("home.json"), self.upload(bad))
        self.assertEqual((task["state"], task["saved"], task["error"], task["message"], (self.conf / "home.json").read_text()),
                         ("failed", False, "check_failed", "no outbound", good))
        self.assertEqual(self.core_calls("run"), 1)
        task = self.task("save", wire("home.json"), self.upload(good.replace("1", "2")))
        self.assertEqual((task["state"], task["saved"], self.core_calls("run"), self.phase()), ("ok", True, 2, "running"))
        # It was saved, but does not start.
        task = self.task("save", wire("home.json"), self.upload(json.dumps({"fake": {"fail": "start service: port taken"}})))
        self.assertEqual((task["state"], task["saved"], task["error"], task["message"]), ("failed", True, "start_failed", "start service: port taken"))
        self.assertEqual(self.call("save", wire("none.json"), self.upload(good)), {"ok": False, "error": "not_found"})
        self.assertEqual(self.call("save", wire("home.json"), self.upload(" " * ((1 << 20) + 1))), {"ok": False, "error": "too_big"})
        self.assertEqual(self.call("check", wire("home.json"), self.upload(" " * ((1 << 20) + 1), "82")), {"ok": False, "error": "too_big"})
        self.until(lambda: not [path for path in self.run_dir.iterdir() if path.name.startswith(("upload", "words"))], "the uploaded files to go")

    # The core

    def test_channel(self):
        self.assertEqual(self.call("channel", "rc"), {"ok": True})
        self.assertEqual(self.poll(full="1")["channel"], "rc")
        self.assertEqual(self.call("channel", "nightly"), {"ok": False, "error": "bad_request"})
        # Until somebody chooses, it is the channel that the installed core comes from.
        self.store("dbus", {})
        for name, channel in ((STABLE, "release"), ("1.15.0-rc.2-r1", "rc"), ("1.16.0-alpha.3-r2", "alpha")):
            self.have(name, "lite", "arm64")
            self.assertEqual(self.poll(full="1")["channel"], channel)

    def test_core_check_and_update(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        task = self.task("core_check", "release", "full")
        size = int(self.offers[STABLE, "full", "arm64"].split()[4])
        self.assertEqual({name: task.get(name) for name in ("state", "relation", "core", "edition", "arch", "size")},
                         {"state": "ok", "relation": "newer", "core": STABLE, "edition": "full", "arch": "arm64", "size": size})
        self.assertEqual(self.task("core_check", "rc", "lite")["relation"], "none")
        self.task("on")
        task = self.task("core_update", "release", "full", STABLE, BETA)
        self.assertEqual((task["kind"], task["state"], self.current(), self.phase()), ("core_update", "ok", f"{STABLE} full arm64", "running"))
        self.assertEqual(self.task("core_check", "release", "full")["relation"], "same")

    def test_core_check_names_the_installed_core(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.assertEqual(self.task("core_check", "release", "lite")["installed"], BETA)
        self.assertEqual(self.task("core_check", "rc", "lite")["installed"], BETA)
        self.installed.unlink()
        self.assertEqual(self.task("core_check", "release", "lite")["installed"], "-")

    def test_core_check_puts_the_old_core_back_without_the_net(self):
        # The page tells to look for an update once there is room again. The proxy may be what the router would need to reach the lists.
        self.source.files = {}
        folder = self.installed.parent
        self.installed.replace(folder / "sing-box.old")
        self.assertEqual(self.task("core_check", "release", "lite")["error"], "offline")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_core_check_repairs_an_interrupted_rename_before_comparing(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        folder = self.installed.parent
        old = (folder / "info").read_text()
        for kept in (False, True):
            with self.subTest(kept=kept):
                if kept:
                    self.have(BETA, "lite", "arm64")
                    self.installed.replace(folder / "sing-box.old")
                    (folder / "info").replace(folder / "info.old")
                self.have(STABLE, "lite", "arm64")
                (folder / "info").replace(folder / "info.new")
                new = (folder / "info.new").read_text()
                (folder / "info").write_text(old)
                task = self.task("core_check", "beta", "lite")
                self.assertEqual(task["relation"], "same" if kept else "older")
                self.assertEqual((folder / "info").read_text(), old if kept else new)
                self.assertEqual(self.current(), f"{BETA if kept else STABLE} lite arm64")
                self.assertEqual(task["installed"], BETA if kept else STABLE)

    def test_core_check_reports_a_failed_rollback_and_keeps_the_backup(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        folder = self.installed.parent
        self.installed.replace(folder / "sing-box.old")
        (folder / "info").replace(folder / "info.old")
        self.have(STABLE, "lite", "arm64")
        (self.bin / "mv").write_text('#!/opt/busybox/ash\n[ "$2" != "$DATA/core/sing-box.old" ] || exit 1\nexec /opt/busybox/mv "$@"\n')
        (self.bin / "mv").chmod(0o755)
        task = self.task("core_check", "beta", "lite")
        self.assertEqual((task["state"], task["error"]), ("failed", "lost"))
        self.assertTrue((folder / "sing-box.old").exists())
        self.assertTrue((folder / "info.old").exists())

    def test_nobody_waits_for_a_download(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.task("on")
        arrived = self.halfway()
        number = self.call("core_update", "release", "lite", STABLE, BETA)["task"]
        arrived()
        # The rules are looked after meanwhile.
        self.lose("nat")
        self.service("watch")
        self.assertEqual((self.core_calls("SIGHUP"), set(network.jumps(self.load("net")).values())), (1, {1}))
        # For the page it is still the action under way, about this core.
        task = self.poll()["task"]
        self.assertEqual((task["stage"], task.get("core")), ("download", STABLE))
        self.assertEqual(self.call("restart"), {"ok": False, "error": "busy"})
        self.source.held.set()
        task = self.until(lambda: (task := self.poll()["task"])["state"] != "running" and task, "the update")
        self.assertEqual((task["id"], task["state"], self.current(), self.phase()), (number, "ok", f"{STABLE} lite arm64", "running"))

    def test_the_core_while_something_else_holds_the_lock(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        other = self.start("ab_lock && echo held && sleep 600")
        self.assertEqual(other.stdout.readline(), "held\n")
        task = self.task("core_check", "release", "lite")
        self.assertEqual((task["state"], task["error"]), ("failed", "busy"))
        # What an update may have left comes first, and nobody can see to that now.
        self.assertEqual(self.source.asked, [])
        task = self.task("core_update", "release", "lite", STABLE, BETA)
        self.assertEqual((task["state"], task["error"], self.current()), ("failed", "busy", f"{BETA} lite arm64"))
        self.assertEqual([path.name for path in self.run_dir.glob("*.core")], [])

    def test_a_core_that_is_gone_is_not_shown(self):
        self.installed.unlink()
        self.assertEqual(self.poll(full="1")["core"]["id"], "")

    def test_errors_of_the_core(self):
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        self.task("core_check", "release", "lite")
        task = self.task("core_update", "release", "lite", STABLE, BETA)
        self.assertEqual((task["state"], task["error"], task["message"]),
                         ("failed", "rejected", "decode config at home.json: outbounds[0].old: json: unknown field"))
        self.assertEqual(self.task("core_update", "release", "lite", STABLE, BETA, "force")["state"], "ok")
        (self.bin / "df").write_text("#!/opt/busybox/ash\necho x 1 1 -90000 1 /\n")
        (self.bin / "df").chmod(0o755)
        self.have(BETA, "lite", "arm64")
        task = self.task("core_update", "release", "lite", STABLE, BETA)
        self.assertEqual((task["error"], task["message"]), ("no_space", str(91024)))
        self.source.files = {}
        self.assertEqual(self.task("core_check", "release", "lite")["error"], "offline")
        for params in (("core_check", "nightly", "lite"), ("core_update", "beta", "huge", STABLE, BETA), ("core_update", "beta"), ("core_update", "beta", "lite"),
                       ("core_update", "beta", "lite", "1.15.0;id", BETA), ("core_update", "beta", "lite", STABLE), ("core_update", "beta", "lite", STABLE, "1.15;id"),
                       ("core_update", "beta", "lite", STABLE, BETA, "now")):
            self.assertEqual(self.call(*params), {"ok": False, "error": "bad_request"}, params)

    def test_the_answer_names_the_core_that_objects(self):
        # The list offers another core by now, which objects as well. The page asks the user about that one.
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        self.task("core_check", "release", "lite")
        self.source.files, self.offers = {}, {}
        self.offer("1.15.1-r1", rejects=True)
        self.publish(release="1.15.1-r1")
        task = self.task("core_update", "release", "lite", STABLE, BETA, "force")
        self.assertEqual((task["state"], task["error"], task.get("core")), ("failed", "rejected", "1.15.1-r1"))
        task = self.task("core_update", "release", "lite", "1.15.1-r1", BETA, "force")
        self.assertEqual((task["state"], self.current()), ("ok", "1.15.1-r1 lite arm64"))

    def test_progress_of_a_download(self):
        # Any process of that name will do as the one that downloads.
        (self.dir / "airbox_api").write_text("#!/opt/busybox/ash\nsleep 600\n:\n")
        (self.dir / "airbox_api").chmod(0o755)
        self.sh("""AB_TASK=5; ab_stage download 9000000; printf 123456789 >"$RUN/new.core"; "$AIRBOX_FAKES/airbox_api" >/dev/null 2>&1 & echo $! >"$RUN/job" """)
        task = self.poll()["task"]
        self.assertEqual((task["stage"], task["size"], task["state"], task["done"]), ("download", 9000000, "running", 9))

    # What is not from the page

    def test_ids_that_are_not_numbers(self):
        for number in ("", "x", "1;id", "1234567890123456"):
            result = self.run_sh('exec "$AIRBOX_ROOT/scripts/airbox_api" "$@"', number, "off")
            self.assertNotEqual(result.returncode, 0, number)
        self.assertEqual(self.calls("curl"), [])

    def test_command_line(self):
        result = self.sh('exec "$AIRBOX_ROOT/scripts/airbox_api" 0 poll 0:0 1')
        self.assertEqual(json.loads(result)["active"], "home.json")


if __name__ == "__main__":
    main()
