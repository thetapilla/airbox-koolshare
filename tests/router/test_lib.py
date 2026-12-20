"""Paths, lock, log, JSON and state: plugin/scripts/airbox_lib.sh."""
import base64
import json
import time

from support import Router, main

ODD_TEXT = 'say "hi"\\n\ttab\nsecond line 家里 $(touch x) `id` \'q\''


class LibTests(Router):
    def log_lines(self):
        return [line.split("\t", 2) for line in (self.run_dir / "log").read_text().splitlines()]

    def test_run_dir_is_private(self):
        self.sh(":")
        self.assertEqual(self.run_dir.stat().st_mode & 0o777, 0o700)

    def test_run_dir_must_be_ours(self):
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir(mode=0o755)
        self.run_dir.symlink_to(elsewhere)
        self.assertEqual(self.run_sh(":").returncode, 99)
        self.assertEqual(elsewhere.stat().st_mode & 0o777, 0o755)

    def test_lock_excludes_second_holder(self):
        holder = self.start('ab_lock && echo held && read -r line; ab_unlock; echo free; sleep 5')
        self.assertEqual(holder.stdout.readline(), "held\n")
        # stdin is empty, so the holder has released the lock by now or soon.
        self.assertEqual(holder.stdout.readline(), "free\n")
        self.assertEqual(self.sh("ab_lock && echo taken"), "taken\n")
        second = self.start("ab_lock && echo held && sleep 5")
        self.assertEqual(second.stdout.readline(), "held\n")
        self.assertEqual(self.run_sh("ab_lock").returncode, 1)
        # A process that holds the lock may ask again.
        self.assertEqual(self.run_sh("ab_lock_wait 0").returncode, 1)
        self.kill(second)
        self.assertEqual(self.sh("ab_lock && ab_lock && echo twice"), "twice\n")

    def test_lock_wait_gets_the_lock_when_it_is_released(self):
        holder = self.start("ab_lock && echo held && sleep 1")
        self.assertEqual(holder.stdout.readline(), "held\n")
        self.assertEqual(self.sh("ab_lock_wait 20 && echo mine"), "mine\n")
        holder.communicate()

    def test_quote_round_trips(self):
        for text in (ODD_TEXT, "", "plain", "ends with newline\n", "\r\x01\x1b[31m", "back\\slash"):
            with self.subTest(text=text):
                quoted = self.sh('ab_quote "$1"', text)
                self.assertNotIn("\n", quoted)
                self.assertEqual(json.loads(quoted), text.replace("\x01", " ").replace("\x1b", " "))

    def test_reply_is_escaped_for_httpdb(self):
        self.sh('ID=42; ab_reply "{\\"text\\":$(ab_quote "$1")}"', ODD_TEXT)
        reply, = self.load("replies")["list"]
        self.assertEqual(reply["url"], "http://127.0.0.1:3030/_resp/42")
        # The software center puts the body inside a JSON string as it is.
        outer = json.loads('{"result":"' + reply["body"] + '"}')
        self.assertEqual(json.loads(outer["result"]), {"text": ODD_TEXT})

    def test_reply_without_a_request_goes_to_the_terminal(self):
        self.assertEqual(self.sh("ab_reply '{\"ok\":true}'"), '{"ok":true}\n')
        self.assertEqual(self.calls("curl"), [])

    def test_log_records_time_kind_and_text(self):
        before = int(time.time())
        self.sh('ab_log info "已启动"; ab_log warn "two\nlines"; ab_log error bad')
        rows = self.log_lines()
        self.assertEqual([row[1:] for row in rows], [["i", "已启动"], ["w", "two lines"], ["e", "bad"]])
        self.assertTrue(all(before <= int(row[0]) <= time.time() for row in rows))
        # Errors also go to the firmware's log, which outlives the run directory.
        self.assertEqual(self.calls("logger"), [["-t", "Airbox", "bad"]])

    def test_log_keeps_the_newest_lines(self):
        self.sh("ab_log info first")
        generation = int((self.run_dir / "log.gen").read_text())
        line = f"{int(time.time())}\tc\t" + "x" * 100 + "\n"
        with open(self.run_dir / "log", "a") as log:
            log.write(line * (300 * 1024 // len(line)))
        self.sh("ab_log info last")
        size = (self.run_dir / "log").stat().st_size
        self.assertLess(size, 256 * 1024)
        self.assertGreater(size, 100 * 1024)
        rows = self.log_lines()
        self.assertEqual(rows[-1][1:], ["i", "last"])
        # Whole lines only, and the page is told to read the log anew.
        self.assertEqual({len(row) for row in rows}, {3})
        self.assertEqual(int((self.run_dir / "log.gen").read_text()), generation + 1)

    def core_says(self, *lines, name="home.json", **env):
        self.sh('printf "%s\n" "$@" | (shift $#; ab_logger "$NAME")', *lines, env={"NAME": name, **env})

    def test_core_output_gets_a_time_and_loses_the_cores_own(self):
        self.core_says("+0800 2026-12-20 12:00:01 INFO network: up", "INFO[0003] tab\there", "plain", "WARN[0012] [88 5ms] x[0]")
        self.assertEqual([row[1:] for row in self.log_lines()],
                         [["c", "INFO network: up"], ["c", "INFO tab here"], ["c", "plain"], ["c", "WARN [88 5ms] x[0]"]])

    def test_core_output_is_bounded_too(self):
        self.core_says(*(f"{number:01000}" for number in range(60)), AIRBOX_LOG_MAX="20000")
        self.assertLess((self.run_dir / "log").stat().st_size, 21100)
        self.assertEqual(int(self.log_lines()[-1][2]), 59)
        self.assertGreater(int((self.run_dir / "log.gen").read_text()), time.time() - 60)

    def test_core_output_tells_how_the_start_went(self):
        self.core_says("WARN[0000] old option")
        self.assertEqual([name for name in ("talks", "started", "fatal") if (self.run_dir / name).exists()], [])
        self.core_says("INFO[0000] network: up")
        self.assertEqual([name for name in ("talks", "started", "fatal") if (self.run_dir / name).exists()], ["talks"])
        self.core_says("+0800 2026-12-20 12:00:01 INFO sing-box started (3.20s)")
        self.assertTrue((self.run_dir / "started").exists())
        # The core names the copy that it runs; the user knows the config by its name.
        odd = 'a\\n & "b".json'
        self.core_says(f"FATAL[0000] decode config at {self.run_dir}/config.json: row 3, column 7", name=odd)
        self.assertEqual((self.run_dir / "fatal").read_text(), f"decode config at {odd}: row 3, column 7\n")
        self.assertEqual(self.log_lines()[-1][2], f"FATAL decode config at {odd}: row 3, column 7")

    def test_flush_works_without_the_fsync_command(self):
        self.sh('ab_flush "$RUN/lock"')
        self.assertEqual((self.calls("fsync"), self.calls("sync")), ([[str(self.run_dir / "lock")]], []))
        (self.bin / "fsync").unlink()
        self.sh('ab_flush "$RUN/lock"')
        self.assertEqual(self.calls("sync"), [[]])

    def test_phase_round_trips(self):
        # The time since the boot, which does not jump when the router sets its clock.
        (self.proc / "uptime").write_text("1234.56 99.00\n")
        self.sh('ab_phase_set gaveup config "bad | value\nhere"')
        out = self.sh(r'ab_phase; printf "%s\n" "$AB_PHASE" "$AB_REASON" "$AB_TEXT" "$AB_SINCE"').splitlines()
        self.assertEqual(out, ["gaveup", "config", "bad | value here", "1234"])
        # Without a record the plugin is stopped.
        (self.run_dir / "phase").unlink()
        self.assertEqual(self.sh('ab_phase; echo "$AB_PHASE $AB_REASON$AB_TEXT"'), "stopped \n")

    def test_task_is_one_json_line(self):
        self.sh('AB_TASK=77; ab_task use failed "$1" "家里.json"', ODD_TEXT)
        text = (self.run_dir / "task").read_text()
        self.assertEqual(text.count("\n"), 1)
        self.assertEqual(json.loads(text), {"id": "77", "kind": "use", "state": "failed", "message": ODD_TEXT, "name": "家里.json"})
        self.sh('AB_TASK=78; ab_task core_check ok "" "" \'"relation":"newer"\'')
        self.assertEqual(json.loads((self.run_dir / "task").read_text()),
                         {"id": "78", "kind": "core_check", "state": "ok", "message": "", "name": "", "relation": "newer"})

    def test_decode(self):
        for text in ("a", "ab", "abc", "家里 的.json", '?>"$(x)~~'):
            wire = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
            self.assertEqual(self.sh('ab_decode "$1"', wire), text)
        for wire in ("a", "a b", "a=", "a'b", ""):
            self.assertNotEqual(self.run_sh('ab_decode "$1"', wire).returncode, 0, wire)

    def test_newer(self):
        versions = ["1.14.10", "1.15.0-alpha.18", "1.15.0-beta.4-r1", "1.15.0-beta.4-r2", "1.15.0-beta.4-r10", "1.15.0-beta.10-r1",
                    "1.15.0-rc.2-r1", "1.15.0-r1", "1.15.2-r1", "1.16.0-alpha.1-r1", "2.0.0-alpha.1"]
        code = 'for a in "$@"; do for b in "$@"; do ab_newer "$a" "$b" && echo "$a > $b"; done; done; :'
        expected = [f"{a} > {b}" for i, a in enumerate(versions) for b in versions[:i]]
        self.assertEqual(self.sh(code, *versions).splitlines(), expected)

    def test_wan_and_clock(self):
        code = 'ab_wan_up; echo "wan $?"; ab_clock_set; echo "clock $?"'
        self.assertEqual(self.sh(code), "wan 0\nclock 0\n")
        self.store("nvram", {"wan0_state_t": "4", "wan1_state_t": "0", "ntp_ready": "0"})
        self.assertEqual(self.sh(code), "wan 1\nclock 1\n")
        self.store("nvram", {"wan0_state_t": "4", "wan1_state_t": "2"})
        self.assertEqual(self.sh(code), "wan 0\nclock 1\n")


if __name__ == "__main__":
    main()
