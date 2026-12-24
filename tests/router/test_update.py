"""Replacing the core: plugin/scripts/airbox_update.sh."""
import os
from pathlib import Path
import subprocess

from cores import ALPHA, BETA, STABLE, CoreSource
import network
from support import main


class UpdateTests(CoreSource):
    def setUp(self):
        super().setUp()
        self.virtual_time()

    # The index

    def test_index_must_be_signed(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        self.assertEqual(self.fetch(), (0, ""))
        good = (self.run_dir / "index").read_text()
        other = self.dir / "other"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", other], check=True)
        for what, kwargs in {"another key": {"key": other}, "changed": {"edit": lambda text: text.replace("channel rc -", f"channel rc {BETA}")},
                             "cut off": {"edit": lambda text: text[:len(text) // 2]}, "no signature": {"edit": lambda text: "\n".join(text.splitlines()[:-1]) + "\n"},
                             "something appended": {"edit": lambda text: text + "channel release 9.9.9-r1\n"}, "empty": {"edit": lambda text: ""}}.items():
            with self.subTest(what):
                self.publish(beta=BETA, **kwargs)
                self.assertEqual(self.fetch(), (1, "bad_signature"))
                # The index from before is still the one in use.
                self.assertEqual((self.run_dir / "index").read_text(), good)

    def test_a_mirror_with_a_good_index_makes_up_for_a_bad_one(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        self.publish(beta=BETA, places=("github",), edit=lambda text: text.replace("beta", "alpha"))
        self.assertEqual(self.fetch(), (0, ""))
        self.assertTrue(self.pick("beta", "full").startswith("different 1.15.0-beta.4-r1 full arm64"))

    def test_update_rechecks_the_index_with_the_current_key(self):
        self.offer(BETA)
        self.publish(release=BETA)
        self.assertEqual(self.fetch(), (0, ""))
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.key], check=True)
        self.trust()
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.source.asked.clear()
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual([path for path in self.source.asked if path.endswith("index.txt")], ["/github/core-feed/index.txt"])
        self.assertEqual(self.current(), f"{STABLE} lite arm64")
        self.source.asked.clear()
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.source.asked, [])

    def test_pick(self):
        for name in (STABLE, "1.15.1-rc.1-r1", "1.16.0-beta.2-r1", "1.16.0-alpha.9-r1"):
            self.offer(name)
        self.publish(release=STABLE, rc="1.15.1-rc.1-r1", beta="1.16.0-beta.2-r1", alpha="1.16.0-beta.2-r1")
        self.fetch()
        for channel, name in (("release", STABLE), ("rc", "1.15.1-rc.1-r1"), ("beta", "1.16.0-beta.2-r1"), ("alpha", "1.16.0-beta.2-r1")):
            for edition in ("lite", "full"):
                self.assertEqual(self.pick(channel, edition), "newer " + self.offers[name, edition, "arm64"].removeprefix("core "))
        self.machine("armv7l")
        self.assertEqual(self.pick("release"), "newer " + self.offers[STABLE, "lite", "arm"].removeprefix("core "))
        self.publish(beta="1.16.0-beta.2-r1")
        self.fetch()
        self.assertEqual(self.pick("release"), "none")
        self.assertEqual(self.pick("nightly"), "none")

    def test_any_difference_can_be_replaced(self):
        self.offer(BETA)
        self.offer("1.15.0-beta.4-r2")
        self.publish(beta=BETA, alpha="1.15.0-beta.4-r2")
        self.fetch()
        self.assertEqual(self.pick("beta").split()[0], "same")
        self.assertEqual(self.pick("alpha").split()[0], "newer")
        self.assertEqual(self.pick("beta", "full").split()[0], "different")
        for what, core in {"version": ("1.15.0-beta.3-r1", "lite", "arm64"), "edition": (BETA, "full", "arm64"), "architecture": (BETA, "lite", "arm")}.items():
            with self.subTest(what):
                self.have(*core)
                self.assertNotEqual(self.pick("beta").split()[0], "same")
                self.assertEqual(self.update("beta", "lite"), "")
                self.assertEqual(self.current(), f"{BETA} lite arm64")
        # The same name with another content.
        self.have(BETA, "lite", "arm64", fails=True)
        self.assertEqual(self.pick("beta").split()[0], "different")
        self.assertEqual(self.update("beta", "lite"), "")
        self.assertEqual(self.pick("beta").split()[0], "same")

    def test_older_core_is_marked(self):
        self.offer(STABLE)
        self.offer(BETA)
        self.publish(release=STABLE, beta=BETA)
        self.fetch()
        for installed, channel, wanted in ((ALPHA, "release", STABLE), ("1.15.0-beta.4-r2", "beta", BETA)):
            with self.subTest(installed):
                self.have(installed, "lite", "arm64")
                self.assertEqual(self.pick(channel).split()[0], "older")
                self.assertEqual(self.update(channel, "lite"), "")
                self.assertEqual(self.current(), f"{wanted} lite arm64")

    # Downloading

    def test_mirror_is_used_when_github_fails(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        for how in ("missing", "half"):
            with self.subTest(how):
                self.have(BETA, "lite", "arm64")
                self.source.broken = {"github": how}
                self.source.asked.clear()
                self.assertEqual(self.update("release", "lite"), "")
                self.assertEqual(self.current(), f"{STABLE} lite arm64")
                self.assertEqual([path.split("/")[1] for path in self.source.asked], ["github", "mirror"])
        # A router that cannot reach GitHub at all.
        self.have(BETA, "lite", "arm64")
        self.env["AIRBOX_GITHUB"] = "http://127.0.0.1:9"
        self.source.broken = {}
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")
        # And nothing at all: the old core stays.
        self.have(BETA, "lite", "arm64")
        self.source.broken = {"mirror": "missing"}
        self.assertEqual(self.update("release", "lite", code=1), "offline")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_line_that_cuts_off_ipv6(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.source.cut_off_ipv6()
        # The name has an address of both kinds, and GitHub is out of reach.
        self.env.update(AIRBOX_GITHUB="http://127.0.0.1:9", AIRBOX_MIRROR=self.source.url("mirror", "localhost"))
        self.assertEqual(self.fetch(), (0, ""))
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")
        # What only answers over IPv6 is found too.
        self.env["AIRBOX_MIRROR"] = self.source.url_ipv6("mirror")
        self.assertEqual(self.fetch(), (0, ""))
        # An answer that says no is not asked for again.
        self.env["AIRBOX_MIRROR"] = self.source.url("mirror", "localhost")
        self.source.broken, self.source.asked[:] = {"mirror": "missing"}, []
        self.assertEqual(self.fetch(), (1, "offline"))
        self.assertEqual(self.source.asked, ["/mirror/core-feed/index.txt"])

    def test_a_server_that_does_not_stop_sending(self):
        # An old curl would fill the router's memory with it.
        self.env["AIRBOX_OLD_CURL"] = "1"
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.source.broken = {"github": "endless"}
        self.assertEqual(self.fetch(), (0, ""))
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")
        # What is under way between the two ends counts too.
        self.assertLess(self.source.sent, 48 << 20)

    def test_a_core_must_be_the_one_in_the_index(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        for place in ("github", "mirror"):
            path = f"/{place}/core-v{STABLE}/airbox-core_{STABLE}_lite_arm64"
            self.source.files[path] = self.source.files[path].replace(b"version", b"Version")
        self.assertEqual(self.update("release", "lite", code=1), "bad_signature")
        self.assertEqual((self.current(), self.calls("core")), (f"{BETA} lite arm64", []))

    def test_pruned_core_refreshes_the_index_once(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        # Meanwhile a newer one has taken its place.
        self.source.files = {}
        self.offers = {}
        self.offer("1.15.1-r1")
        self.publish(release="1.15.1-r1")
        self.source.asked.clear()
        self.assertEqual(self.update("release", "lite", core=STABLE), "")
        self.assertEqual(self.current(), "1.15.1-r1 lite arm64")
        self.assertEqual(len([path for path in self.source.asked if path.endswith("index.txt")]), 1)
        # Without a newer one there is no second round.
        self.have(BETA, "lite", "arm64")
        self.source.files = {path: data for path, data in self.source.files.items() if path.endswith("index.txt")}
        self.source.asked.clear()
        self.assertEqual(self.update("release", "lite", core=STABLE, code=1), "offline")
        self.assertEqual(len([path for path in self.source.asked if path.endswith("index.txt")]), 1)

    def test_a_channel_without_a_core(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        self.fetch()
        self.assertEqual(self.update("release", "lite", code=1), "none")
        self.assertEqual(self.update("beta", "lite"), "")
        self.assertEqual(self.calls("core"), [])

    def test_a_lost_core_can_be_had_again(self):
        # As after a power cut on a router whose storage has no room for two.
        self.offer(BETA)
        self.publish(beta=BETA)
        self.fetch()
        self.installed.unlink()
        self.assertEqual(self.pick("beta").split()[0], "different")
        self.assertEqual(self.update("beta", "lite"), "")
        self.assertEqual((self.current(), self.phase()), (f"{BETA} lite arm64", "running"))

    # Replacing

    def test_running_core_is_replaced(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.running()
        before = (self.run_dir / "core").read_text()
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual((self.current(), self.phase()), (f"{STABLE} lite arm64", "running"))
        self.assertNotEqual((self.run_dir / "core").read_text(), before)
        self.assertFalse([path.name for path in self.run_dir.iterdir() if path.name.startswith("new")])
        self.assertEqual((self.core_calls("version"), self.core_calls("check"), self.core_calls("run")), (1, 1, 2))

    def test_rejected_config_needs_a_confirmation(self):
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        self.fetch()
        self.running()
        pid = (self.run_dir / "core").read_text()
        self.assertEqual(self.update("release", "lite", code=1), "rejected\ndecode config at home.json: outbounds[0].old: json: unknown field")
        self.assertEqual((self.current(), self.phase(), (self.run_dir / "core").read_text()), (f"{BETA} lite arm64", "running", pid))
        # The confirmation does not download it again.
        self.source.asked.clear()
        self.assertEqual(self.update("release", "lite", "force"), "")
        self.assertEqual((self.source.asked, self.current()), ([], f"{STABLE} lite arm64"))
        self.assertEqual((self.phase(), self.reason()[0]), ("gaveup", "config"))
        self.assertEqual(network.jumps(self.load("net")), {})

    def test_a_kept_core_goes_away_without_harm(self):
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        self.fetch()
        # Its time is over when the test says so.
        sleep = self.bin / "sleep"
        sleep.write_text(sleep.read_text().replace('exec /opt/busybox/sleep "$1" 8>&-',
                                                   '{ exec 8>&-; until [ -f "$AIRBOX_FAKES/over" ]; do /opt/busybox/usleep 10000; done; exit; }'))
        self.assertEqual(self.update("release", "lite", code=1).splitlines()[0], "rejected")
        # Meanwhile the user decides for another one.
        self.offers = {}
        self.offer("1.15.1-r1")
        self.publish(release="1.15.1-r1")
        self.fetch()
        self.env["AIRBOX_GITHUB"] = "http://127.0.0.1:9"
        arrived = self.halfway()
        update = self.start("ab_update release lite 1.15.1-r1")
        arrived()
        (self.dir / "over").touch()
        self.until(lambda: not [line for line in self.commands() if "rm -f" in line], "the end of its time")
        self.source.held.set()
        out, err = update.communicate(timeout=60)
        self.assertEqual((update.returncode, out, err), (0, "", ""))
        self.assertEqual(self.current(), "1.15.1-r1 lite arm64")
        self.assertEqual([path.name for path in self.run_dir.glob("*.core")], [])

    def test_a_kept_core_needs_no_second_place_in_memory(self):
        self.big(rejects=True)
        self.storage(20000)
        self.memory((48 << 10) + (9 << 10) + 500)
        self.assertEqual(self.update("release", "lite", code=1).splitlines()[0], "rejected")
        # It lies there now.
        self.memory((48 << 10) + 500)
        self.assertEqual(self.update("release", "lite", "force"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")

    def test_new_core_that_cannot_start_is_rolled_back(self):
        self.offer(STABLE, fails=True)
        self.publish(release=STABLE)
        self.fetch()
        self.running()
        self.assertEqual(self.update("release", "lite", code=1), "start_failed\nstart service: this core is broken")
        self.assertEqual((self.current(), self.phase()), (f"{BETA} lite arm64", "running"))
        self.assertEqual(self.update("release", "lite", "force", code=1), "start_failed\nstart service: this core is broken")
        self.assertEqual((self.current(), self.phase()), (f"{BETA} lite arm64", "running"))

    def fail_rename_once(self, source, target):
        move = self.bin / "mv"
        move.write_text(f"""#!/opt/busybox/ash
if [ "$2" = "$DATA/core/{source}" ] && [ "$3" = "$DATA/core/{target}" ] && [ ! -f "$AIRBOX_FAKES/failed" ]; then
    : >"$AIRBOX_FAKES/failed"
    exit 1
fi
exec /opt/busybox/mv "$@"
""")
        move.chmod(0o755)

    def test_a_failed_rollback_is_retried_before_the_next_update(self):
        self.storage(20000)
        self.offer(STABLE, fails=True)
        self.publish(release=STABLE)
        self.running()
        folder = self.installed.parent
        old, line = self.installed.read_bytes(), (folder / "info").read_text()
        self.fail_rename_once("sing-box.old", "sing-box")
        self.assertEqual(self.update("release", "lite", code=1), "lost")
        self.assertEqual((folder / "sing-box.old").read_bytes(), old)
        self.assertEqual((folder / "info.old").read_text(), line)
        self.assertEqual(self.update("beta", "lite", code=1), "none")
        self.assertEqual((self.installed.read_bytes(), (folder / "info").read_text()), (old, line))
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_an_interrupted_trial_brings_the_old_core_back(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        self.fetch()
        folder = self.installed.parent
        for kept in (folder / "sing-box.old", self.run_dir / "core.old"):
            with self.subTest(kept):
                self.have(BETA, "lite", "arm64")
                self.installed.replace(kept)
                (folder / "info").replace(folder / "info.old")
                self.have(STABLE, "lite", "arm64")
                self.assertEqual(self.update("beta", "lite", "", BETA), "")
                self.assertEqual(self.current(), f"{BETA} lite arm64")
                self.assertFalse(kept.exists())

    def test_an_exchange_that_was_cut_off_at_its_first_step_changes_nothing(self):
        # The note had its second name already, and half of the core had a copy in memory. The core itself was still in its place.
        self.sh(":")
        folder = self.installed.parent
        old, line = self.installed.read_bytes(), (folder / "info").read_text()
        os.link(folder / "info", folder / "info.old")
        (self.run_dir / "core.old").write_bytes(old[:len(old) // 2])
        self.sh("ab_core_left")
        self.assertEqual((self.installed.read_bytes(), (folder / "info").read_text()), (old, line))
        self.assertEqual(self.current(), f"{BETA} lite arm64")
        self.assertFalse((self.run_dir / "core.old").exists())

    def cut_off(self, kept=None):
        """An exchange whose action was ended before the old core was given up. It waits at KEPT, or beside the new one."""
        folder = self.installed.parent
        self.have(BETA, "lite", "arm64")
        self.installed.replace(kept or folder / "sing-box.old")
        (folder / "info").replace(folder / "info.old")
        self.have(STABLE, "lite", "arm64")

    def test_a_new_core_that_works_stays(self):
        # Going back would only cut the connections, and what runs keeps its place on a storage that has no room for both.
        for kept in (self.installed.parent / "sing-box.old", self.run_dir / "core.old"):
            with self.subTest(kept):
                self.sh(":")
                self.cut_off(kept)
                before = self.core_calls("run")
                self.running()
                pid = (self.run_dir / "core").read_text()
                self.sh("ab_core_left")
                self.assertEqual((self.current(), self.phase(), self.core_calls("run") - before, (self.run_dir / "core").read_text(), kept.exists()),
                                 (f"{STABLE} lite arm64", "running", 1, pid, False))
                self.service("stop")

    def test_a_new_core_that_is_still_starting_shows_which_one_stays(self):
        self.env["AIRBOX_START_LIMIT"] = "60"
        self.config("home.json", '{ "log": { "level": "info" }, "fake": {} }')
        for seconds, stays, phase in ((20, STABLE, "running"), (100000, BETA, "gaveup")):
            with self.subTest(phase):
                self.sh(":")
                self.cut_off()
                self.store("core", {"plans": [{"slow": [[seconds, 0]]}]})
                self.assertEqual(self.run_sh("ab_lock_wait 60 && ab_start try && ab_core_left").returncode, 0)
                self.assertEqual((self.current(), self.phase()), (f"{stays} lite arm64", phase))
                self.service("stop")

    def test_an_old_core_that_comes_back_takes_the_place_of_the_one_that_runs(self):
        # That one does not work, and what runs keeps its place on the storage: it ends before the old one is written.
        for state, runs in (("retrying", 2), ("stopping", 1)):
            with self.subTest(state):
                self.store("core", {})
                self.sh(":")
                self.cut_off(self.run_dir / "core.old")
                before = self.core_calls("run")
                self.running()
                if state == "stopping":
                    # Switched off, and the stop was cut off
                    self.store("dbus", {"airbox_enable": "0"})
                    (self.run_dir / "stop").write_text("")
                stub = 'cat() { case $1 in *core.old) ! ab_core || echo "it still runs";; esac; /opt/busybox/cat "$@"; }; '
                self.assertEqual(self.sh(stub + f"ab_lock_wait 60; ab_phase_set {state}; ab_core_left; ! ab_wanted || ab_started"), "")
                self.assertEqual((self.current(), self.phase(), self.core_calls("run") - before), (f"{BETA} lite arm64", "running" if runs == 2 else "stopped", runs))
                self.service("stop")
                self.store("dbus", {"airbox_enable": "1"})

    def test_a_copy_in_memory_counts_only_when_it_is_whole(self):
        # The action was ended halfway through it. The core has not left its place, but its broken note cannot tell that.
        self.big()
        self.storage(4000)
        self.memory(400000)
        self.store("dbus", {"airbox_enable": "0"})
        old = self.installed.read_bytes()
        (self.installed.parent / "info").write_text("core 1.15")
        stub = 'cat() { case $1 in */core/sing-box) head -c 1000 "$1"; exit 3;; esac; /opt/busybox/cat "$@"; }; '
        self.assertEqual(self.run_sh(stub + f"ab_update release lite {STABLE}").returncode, 3)
        self.sh("ab_core_left")
        self.assertEqual(self.installed.read_bytes(), old)
        self.assertEqual([path.name for path in self.run_dir.glob("core.old*")], [])

    def test_a_note_that_cannot_be_put_back_is_tried_again(self):
        self.sh(":")
        folder = self.installed.parent
        self.installed.replace(folder / "sing-box.old")
        (folder / "info").replace(folder / "info.old")
        self.have(STABLE, "lite", "arm64")
        stub = 'mv() { case $2 in */info.old|*/info.new) return 1;; esac; /opt/busybox/mv "$@"; }; '
        self.assertEqual(self.run_sh(stub + "ab_core_left").returncode, 1)
        self.assertTrue((folder / "info.old").exists())
        self.sh("ab_core_left")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_an_old_core_without_a_note_of_its_own_is_tried_again(self):
        # The storage was so full that its note got no second name, and it cannot be written back yet either.
        self.sh(":")
        self.installed.replace(self.run_dir / "core.old")
        stub = 'cat() { case $1 in *core.old) return 1;; esac; /opt/busybox/cat "$@"; }; '
        self.assertEqual(self.run_sh(stub + "ab_core_left").returncode, 1)
        self.assertTrue((self.run_dir / "core.old").exists())
        self.sh("ab_core_left")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_failed_exchange_keeps_the_note_if_rollback_fails(self):
        self.store("dbus", {"airbox_enable": "0"})
        self.offer(STABLE)
        self.publish(release=STABLE)
        folder = self.installed.parent
        line = (folder / "info").read_text()
        stub = 'mv() { case $2 in */info.new|*/sing-box.old) return 1;; esac; /opt/busybox/mv "$@"; }; '
        result = self.run_sh(stub + f"ab_update release lite {STABLE}")
        self.assertEqual((result.returncode, result.stdout), (1, "lost\n"))
        self.assertEqual((folder / "info.old").read_text(), line)
        self.assertEqual(self.update("beta", "lite", code=1), "none")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_core_that_cannot_be_moved_into_place_is_removed(self):
        self.store("dbus", {"airbox_enable": "0"})
        self.offer(STABLE)
        self.publish(release=STABLE)
        old = self.installed.read_bytes()
        self.fail_rename_once("sing-box.new", "sing-box")
        self.assertEqual(self.update("release", "lite", code=1), "no_space 0")
        self.assertEqual(self.installed.read_bytes(), old)
        self.assertFalse((self.installed.parent / "sing-box.new").exists())

    def test_a_core_that_did_not_run_does_not_come_back(self):
        # The config is what fails, with any core.
        self.config("home.json", fail="start service: port taken")
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.service("start")
        self.reach("gaveup")
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual((self.current(), self.phase(), self.reason()[1]), (f"{STABLE} lite arm64", "gaveup", "start service: port taken"))

    def test_a_core_that_had_failed_does_not_come_back(self):
        # It waits for another try: going back would bring back a core that does not run either.
        self.config("home.json", fail="start service: port taken")
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.service("start")
        self.reach("gaveup")
        self.sh("ab_phase_set retrying")
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual((self.current(), self.phase(), self.reason()[1]), (f"{STABLE} lite arm64", "gaveup", "start service: port taken"))

    def test_a_file_that_is_no_core_for_this_router(self):
        for what, data in {"does not run": b"\x7fELF not really", "another version": self.program(BETA, "lite", "arm64") + b"#"}.items():
            with self.subTest(what):
                self.offers = {(STABLE, "lite", "arm64"): self.line(STABLE, "lite", "arm64", data)}
                self.source.files[f"/github/core-v{STABLE}/airbox-core_{STABLE}_lite_arm64"] = data
                self.publish(release=STABLE)
                self.fetch()
                self.assertEqual(self.update("release", "lite", code=1), "cannot_run")
                self.assertEqual(self.current(), f"{BETA} lite arm64")

    def storage(self, free):
        (self.bin / "df").write_text('#!/opt/busybox/ash\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
                                     f'echo "/dev/mtdblock9 47104 40000 {free} 90% /jffs"\n')
        (self.bin / "df").chmod(0o755)

    def big(self, **arguments):
        """Publish and install cores with a real one's size, 9 MiB."""
        padding = b"#" * (9 << 20)
        new, old = self.program(STABLE, "lite", "arm64", **arguments) + padding, self.program(BETA, "lite", "arm64") + padding
        self.offers = {(STABLE, "lite", "arm64"): self.line(STABLE, "lite", "arm64", new)}
        self.source.files[f"/github/core-v{STABLE}/airbox-core_{STABLE}_lite_arm64"] = new
        self.publish(release=STABLE)
        self.fetch()
        self.installed.write_bytes(old)
        (self.installed.parent / "info").write_text(self.line(BETA, "lite", "arm64", old) + "\n")

    def memory(self, free):
        (self.proc / "meminfo").write_text(f"MemTotal: 1021196 kB\nMemAvailable: {free} kB\n")

    def test_low_space(self):
        def copies():
            """Where the old core was kept while the new one was tried."""
            return (self.dir / "kept").read_text().split()
        # The stand-in for the start shows which files there are.
        (self.bin / "cru").write_text(f'#!/opt/busybox/ash\n[ "$1" != a ] || ls {self.installed.parent} {self.run_dir} | grep -E "^(sing-box|core)\\.old$" >>{self.dir}/kept\n'
                                       '[ "$1" != l ] || echo "* * * * * watch #airbox#"; :\n')
        for name, free, available, where in (("both fit", 20000, 400000, "sing-box.old"), ("one in memory", 4000, 400000, "core.old")):
            with self.subTest(name):
                self.big()
                (self.dir / "kept").write_text("")
                self.storage(free)
                self.memory(available)
                self.assertEqual(self.update("release", "lite"), "")
                self.assertEqual((self.current(), copies()), (f"{STABLE} lite arm64", [where]))
                self.service("stop")
        self.big()
        self.source.asked.clear()
        # Neither: it says how much is missing, before it downloads anything.
        self.storage(4000)
        self.memory(60000)
        self.assertRegex(self.update("release", "lite", code=1), r"^no_memory \d+$")
        self.memory(400000)
        self.storage(0)
        self.assertRegex(self.update("release", "lite", code=1), r"^no_space \d+$")
        self.assertEqual((self.source.asked, self.current()), ([], f"{BETA} lite arm64"))

    def test_rollback_from_memory(self):
        self.big(fails=True)
        self.storage(4000)
        self.memory(400000)
        self.running()
        self.assertEqual(self.update("release", "lite", code=1).splitlines()[0], "start_failed")
        self.assertEqual((self.current(), self.phase()), (f"{BETA} lite arm64", "running"))

    def test_what_an_interrupted_update_left_goes_away(self):
        for name in ("sing-box.old", "sing-box.new"):
            (self.installed.parent / name).write_text("half")
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")

    def test_a_new_core_is_tried_only_when_it_is_there(self):
        # What an update that was ended left in memory is no core to try, whatever it says about itself.
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.run_dir.mkdir(exist_ok=True)
        stale = self.run_dir / "try.core"
        stale.write_bytes(self.program(STABLE, "full", "arm64"))
        stale.chmod(0o755)
        result = self.run_sh('mv() { case $2 in *new.core) return 1;; *) /opt/busybox/mv "$@";; esac; }; ab_update release lite')
        self.assertEqual((result.returncode, result.stdout, self.calls("core")), (1, "offline\n", []))
        self.assertEqual((self.current(), stale.exists()), (f"{BETA} lite arm64", False))

    def test_without_a_place_for_the_old_core_it_stays(self):
        self.offer(STABLE, fails=True)
        self.publish(release=STABLE)
        self.fetch()
        self.running()
        result = self.run_sh('ln() { return 1; }; mv() { case $3 in *sing-box.old) return 1;; *) /opt/busybox/mv "$@";; esac; }; ab_update release lite')
        self.assertEqual((result.returncode, result.stdout), (1, "no_space 0\n"))
        self.assertEqual(self.current(), f"{BETA} lite arm64")
        self.reach("running")

    def test_the_note_about_the_core_is_whole_or_the_old_one(self):
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.assertEqual(self.update("release", "lite"), "")
        self.assertIn("info.new", [Path(call[0]).name for call in self.calls("fsync")])
        # One that a power cut has shortened is no note. The core can be had again then.
        note = self.installed.parent / "info"
        whole = note.read_text()
        for length in (0, 4, 20, 34, 42):
            with self.subTest(whole[:length]):
                note.write_text(whole[:length])
                self.assertEqual(self.sh('ab_core_info; echo "$AB_ID/$AB_SIZE"'), "/0\n")
                self.assertEqual(self.pick("release").split()[0], "different")
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")

    def test_a_confirmation_is_for_one_core(self):
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        self.fetch()
        # Meanwhile another one has taken its place. The user has not heard that it objects, too.
        self.source.files, self.offers = {}, {}
        self.offer("1.15.1-r1", rejects=True)
        self.publish(release="1.15.1-r1")
        self.assertEqual(self.update("release", "lite", "force", core=STABLE, code=1).splitlines()[0], "rejected")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_confirmation_is_for_the_core_that_was_offered(self):
        # Another page has read a list with another core meanwhile.
        self.offer(STABLE, rejects=True)
        self.publish(release=STABLE)
        self.fetch()
        self.assertEqual(self.update("release", "lite", code=1).splitlines()[0], "rejected")
        self.offers = {}
        self.offer("1.15.1-r1", rejects=True)
        self.publish(release="1.15.1-r1")
        self.fetch()
        self.assertEqual(self.update("release", "lite", "force", core=STABLE, code=1).splitlines()[0], "rejected")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_core_that_became_older_is_offered_again(self):
        # The one that the user agreed to has gone, and the list offers one that is older than what runs.
        self.have(ALPHA, "lite", "arm64")
        self.offer("1.16.0-alpha.2-r1")
        self.publish(alpha="1.16.0-alpha.2-r1")
        self.fetch()
        self.source.files, self.offers = {}, {}
        self.offer(STABLE)
        self.publish(alpha=STABLE)
        self.assertEqual(self.update("alpha", "lite", core="1.16.0-alpha.2-r1", code=1), "changed")
        self.assertEqual(self.current(), f"{ALPHA} lite arm64")
        # Asked again, it is replaced.
        self.assertEqual(self.update("alpha", "lite", core=STABLE), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")

    def test_the_core_that_is_tried_is_the_one_that_was_checked(self):
        # A download that was cut off has left a process behind, which writes another file meanwhile.
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        other = self.dir / "other"
        other.write_bytes(self.program(STABLE, "full", "arm64"))
        result = self.run_sh(f'ab_lock_wait() {{ cat "{other}" >"$RUN/new.core"; ab_lock; }}; ab_update release lite {STABLE}')
        self.assertEqual((result.returncode, result.stdout), (1, "bad_signature\n"))
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_the_note_is_ready_before_the_core_takes_its_place(self):
        # A power cut between the two must not leave a new core with the old note.
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        stub = 'mv() { [ "$3" != "$DATA/core/sing-box" ] || cp "$DATA/core/info.new" "$AIRBOX_FAKES/note"; /opt/busybox/mv "$@"; }; '
        self.sh(stub + f"ab_update release lite {STABLE}")
        self.assertEqual((self.dir / "note").read_text().split()[1], STABLE)

    def test_an_old_core_that_cannot_be_put_back_is_kept(self):
        # Something else filled the storage while the new core was tried.
        self.big(fails=True)
        self.storage(4000)
        self.memory(400000)
        self.running()
        stubs = ('mv() { case $2 in *core.old) return 1;; esac; /opt/busybox/mv "$@"; }; '
                 'cat() { case $1 in *core.old) return 1;; esac; /opt/busybox/cat "$@"; }; ')
        result = self.run_sh(stubs + f"ab_update release lite {STABLE}")
        self.assertEqual((result.returncode, result.stdout.splitlines()[:1]), (1, ["lost"]))
        self.assertTrue((self.run_dir / "core.old").exists())
        self.assertTrue((self.installed.parent / "info.old").exists())
        self.assertNotIn("已换回原来的核心", (self.run_dir / "log").read_text())
        # Once it can be written, it is back before anything else happens.
        self.source.files = {}
        self.assertEqual(self.update("release", "lite", code=1), "offline")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_an_old_core_beside_the_new_one_comes_back_on_a_full_storage(self):
        # The new one does not start, and meanwhile the storage has filled up: bringing the old one back takes no space.
        self.offer(STABLE, fails=True)
        self.publish(release=STABLE)
        self.fetch()
        occupied = self.installed.parent / "info.new"
        self.running({}, {"occupy": [str(occupied)]})
        self.assertEqual(self.update("release", "lite", code=1), "start_failed\nstart service: this core is broken")
        self.assertEqual(self.phase(), "running")
        occupied.rmdir()
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_replacement_cut_off_between_its_two_steps_is_finished(self):
        # The new core had taken its place, and the note about it had not yet.
        data = self.program(STABLE, "lite", "arm64")
        self.installed.write_bytes(data)
        (self.installed.parent / "info.new").write_text(self.line(STABLE, "lite", "arm64", data) + "\n")
        self.sh("ab_core_left")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")

    def test_a_matching_note_that_cannot_be_moved_stops_the_update(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        folder = self.installed.parent
        old = (folder / "info").read_text()
        data = self.program(STABLE, "lite", "arm64")
        self.installed.write_bytes(data)
        new = self.line(STABLE, "lite", "arm64", data) + "\n"
        (folder / "info.new").write_text(new)
        self.fail_rename_once("info.new", "info")
        self.assertEqual(self.update("beta", "lite", code=1), "lost")
        self.assertEqual(((folder / "info.new").read_text(), (folder / "info").read_text()), (new, old))

    def test_what_an_update_left_waits_for_the_lock(self):
        # An installation, which decides about the core, holds it meanwhile.
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.installed.replace(self.installed.parent / "sing-box.old")
        other = self.start("ab_lock && echo held && sleep 600")
        self.assertEqual(other.stdout.readline(), "held\n")
        self.assertEqual(self.update("release", "lite", code=1), "busy")
        self.assertEqual(sorted(path.name for path in self.installed.parent.iterdir()), ["info", "sing-box.old"])
        self.kill(other)
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")

    def test_a_download_left_behind_is_cleared_before_the_room_is_counted(self):
        # The process that had downloaded it was ended before its turn came.
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        (self.run_dir / "new.core").write_bytes(b"x" * 100000)
        self.memory(1000)
        self.assertRegex(self.update("release", "lite", code=1), r"^no_memory \d+$")
        self.assertFalse((self.run_dir / "new.core").exists())

    def test_a_core_that_was_replaced_meanwhile_is_offered_again(self):
        # Another page has installed a newer one since this one looked: what it offers would be older now.
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.have(ALPHA, "lite", "arm64")
        self.assertEqual(self.update("release", "lite", "", BETA, core=STABLE, code=1), "changed")
        self.assertEqual(self.current(), f"{ALPHA} lite arm64")
        self.assertEqual(self.update("release", "lite", "", ALPHA, core=STABLE), "")
        self.assertEqual(self.current(), f"{STABLE} lite arm64")
        # Without a core, the page says "-".
        self.installed.unlink()
        self.assertEqual(self.update("release", "lite", "", "-", core=STABLE), "")

    def test_a_list_that_another_fetch_writes_is_left_alone(self):
        # A fetch whose action was ended may still be at work.
        self.sh(":")
        (self.run_dir / "new.index").write_text("airbox-core-index 1\n")
        self.source.files = {}
        self.assertEqual(self.fetch(), (1, "offline"))
        self.assertEqual((self.run_dir / "new.index").read_text(), "airbox-core-index 1\n")

    def test_a_core_that_was_starting_comes_back(self):
        # It had not failed yet: the new one that does not start is no better.
        self.offer(STABLE, fails=True)
        self.publish(release=STABLE)
        self.fetch()
        self.store("core", {"plans": [{"slow": [[100000, 0]]}]})
        self.service("start")
        self.until(lambda: self.core_calls("run") == 1, "the start")
        self.assertEqual(self.phase(), "starting")
        self.assertEqual(self.update("release", "lite", code=1), "start_failed\nstart service: this core is broken")
        self.assertEqual(self.current(), f"{BETA} lite arm64")

    def test_a_refreshed_list_shares_the_time_of_the_download(self):
        self.virtual_time()
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        # Every attempt takes 400 seconds and comes to nothing. The limit for the size of the file applies to the note, too.
        (self.bin / "curl").write_text("""#!/opt/busybox/ash
for word; do [ -z "$next" ] || echo "$word" >>"$AIRBOX_FAKES/attempts"; next=; [ "$word" != --max-time ] || next=1; done
IFS=. read -r seconds _ <"$AIRBOX_PROC/uptime"
echo "$((seconds + 400)).00 0.00" >"$AIRBOX_PROC/uptime"
exit 28
""")
        self.assertEqual(self.update("release", "lite", code=1), "offline")
        self.assertEqual((self.dir / "attempts").read_text().split(), ["900", "500", "100"])

    def test_all_attempts_share_a_quarter_of_an_hour(self):
        self.virtual_time()
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        # Every attempt takes 400 seconds and comes to nothing.
        (self.bin / "curl").write_text("""#!/opt/busybox/ash
echo "$@" >>"$AIRBOX_FAKES/attempts"
IFS=. read -r seconds _ <"$AIRBOX_PROC/uptime"
echo "$((seconds + 400)).00 0.00" >"$AIRBOX_PROC/uptime"
exit 28
""")
        self.assertEqual(self.run_sh("ab_core_get a/b 9 c").stdout, "offline\n")
        limits = [line.split("--max-time ")[1].split()[0] for line in (self.dir / "attempts").read_text().splitlines()]
        self.assertEqual(limits, ["900", "500", "100"])

    def test_the_full_edition_needs_more_memory(self):
        self.storage(20000)
        self.memory((48 << 10) + (9 << 10))
        self.assertEqual(self.sh(f"ab_core_room {9 << 20} lite"), "")
        self.assertEqual(self.run_sh(f"ab_core_room {9 << 20} full").stdout, f"no_memory {18 << 10}\n")

    def test_update_while_stopped(self):
        self.store("dbus", {"airbox_enable": "0"})
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual((self.current(), self.phase(), self.core_calls("run")), (f"{STABLE} lite arm64", "stopped", 0))


if __name__ == "__main__":
    main()
