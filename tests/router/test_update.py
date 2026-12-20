"""Replacing the core: plugin/scripts/airbox_update.sh."""
import base64
import contextlib
import hashlib
import http.server
import subprocess
import threading

import fakes
import network
from support import Router, main

BETA, ALPHA, STABLE = "1.15.0-beta.4-r1", "1.16.0-alpha.1-r1", "1.15.0-r1"


class Source:
    """GitHub and its mirror: one server with two folders of files."""

    def __init__(self, test):
        self.files, self.asked, self.broken = {}, [], {}
        source = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                source.asked.append(self.path)
                place = self.path.split("/")[1]
                data = source.files.get(self.path)
                if source.broken.get(place) == "missing" or data is None:
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if source.broken.get(place) == "half" and "airbox-core_" in self.path:
                    data = data[:len(data) // 2]
                with contextlib.suppress(OSError):
                    self.wfile.write(data)
                self.close_connection = True

            def log_message(self, *_):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)

    def url(self, place):
        return f"http://127.0.0.1:{self.server.server_address[1]}/{place}"


class UpdateTests(Router):
    def setUp(self):
        super().setUp()
        self.virtual_time()
        self.real("curl")
        self.real("openssl")
        self.core()
        self.source = Source(self)
        self.env.update(AIRBOX_GITHUB=self.source.url("github"), AIRBOX_MIRROR=self.source.url("mirror"))
        self.key = self.dir / "key"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.key], check=True)
        subprocess.run(["openssl", "ec", "-in", self.key, "-pubout", "-out", self.root / "airbox/release.pem"], check=True, stderr=subprocess.DEVNULL)
        self.installed = self.root / "airbox/core/sing-box"
        self.offers = {}
        self.machine("aarch64")
        self.have(BETA, "lite", "arm64")

    def machine(self, name):
        (self.bin / "uname").write_text(f"#!/opt/busybox/ash\necho {name}\n")
        (self.bin / "uname").chmod(0o755)

    def line(self, name, edition, arch, data):
        return f"core {name} {edition} {arch} {len(data)} {hashlib.sha256(data).hexdigest()}"

    def program(self, name, edition, arch, **arguments):
        """A core as a file. The comment makes every edition and build differ."""
        version = name.rsplit("-r", 1)[0]
        return (fakes.program("fake_core", version=version, **arguments) + f"# {name} {edition} {arch}\n").encode()

    def have(self, name, edition, arch, **arguments):
        """Install a core."""
        data = self.program(name, edition, arch, **arguments)
        self.installed.write_bytes(data)
        self.installed.chmod(0o755)
        (self.installed.parent / "info").write_text(self.line(name, edition, arch, data) + "\n")

    def offer(self, name, only=None, **arguments):
        """Publish a core in both editions and for both architectures."""
        for edition in ("lite", "full"):
            for arch in ("arm64", "arm"):
                data = self.program(name, edition, arch, **arguments)
                self.offers[name, edition, arch] = self.line(name, edition, arch, data)
                for place in ("github", "mirror"):
                    self.source.files[f"/{place}/core-v{name}/airbox-core_{name}_{edition}_{arch}"] = data

    def publish(self, key=None, edit=lambda text: text, places=("github", "mirror"), **channels):
        """Publish an index with these channels and every core that was offered."""
        body = "".join(["airbox-core-index 1\n", *(f"channel {name} {channels.get(name, '-')}\n" for name in ("release", "rc", "beta", "alpha")),
                        *(line + "\n" for line in sorted(self.offers.values()))])
        (self.dir / "body").write_text(body)
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key or self.key, self.dir / "body"], check=True, stdout=subprocess.PIPE).stdout
        text = edit(body + f"signature {base64.b64encode(signature).decode()}\n")
        for place in places:
            self.source.files[f"/{place}/core-feed/index.txt"] = text.encode()

    def pick(self, channel, edition="lite"):
        return self.sh('ab_index_pick "$1" "$2"', channel, edition).strip()

    def fetch(self):
        result = self.run_sh("ab_index_fetch")
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout.strip()

    def update(self, *args, code=0):
        """Replace the core, and return what was printed."""
        result = self.run_sh('ab_lock_wait 60 && ab_update "$@"', *args)
        self.assertEqual((result.returncode, result.stderr), (code, ""), result.stdout)
        return result.stdout.rstrip("\n")

    def current(self):
        """The installed core, by its info, which has to match the file."""
        words = (self.installed.parent / "info").read_text().split()
        self.assertEqual(words[5], hashlib.sha256(self.installed.read_bytes()).hexdigest())
        # Nothing of the old or an unfinished core takes up storage.
        self.assertEqual({path.name for path in self.installed.parent.iterdir()}, {"sing-box", "info"})
        return " ".join(words[1:4])

    def running(self, *plans):
        self.store("core", {"plans": list(plans)})
        self.service("start")
        self.reach("running")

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
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual(self.current(), "1.15.1-r1 lite arm64")
        self.assertEqual(len([path for path in self.source.asked if path.endswith("index.txt")]), 1)
        # Without a newer one there is no second round.
        self.have(BETA, "lite", "arm64")
        self.source.files = {path: data for path, data in self.source.files.items() if path.endswith("index.txt")}
        self.source.asked.clear()
        self.assertEqual(self.update("release", "lite", code=1), "offline")
        self.assertEqual(len([path for path in self.source.asked if path.endswith("index.txt")]), 1)

    def test_a_channel_without_a_core(self):
        self.offer(BETA)
        self.publish(beta=BETA)
        self.fetch()
        self.assertEqual(self.update("release", "lite", code=1), "none")
        self.assertEqual(self.update("beta", "lite"), "")
        self.assertEqual(self.calls("core"), [])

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

    def test_new_core_that_cannot_start_is_rolled_back(self):
        self.offer(STABLE, fails=True)
        self.publish(release=STABLE)
        self.fetch()
        self.running()
        self.assertEqual(self.update("release", "lite", code=1), "start_failed\nstart service: this core is broken")
        self.assertEqual((self.current(), self.phase()), (f"{BETA} lite arm64", "running"))
        self.assertEqual(self.update("release", "lite", "force", code=1), "start_failed\nstart service: this core is broken")
        self.assertEqual((self.current(), self.phase()), (f"{BETA} lite arm64", "running"))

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
        (self.bin / "cru").write_text(f'#!/opt/busybox/ash\n[ "$1" != a ] || ls {self.installed.parent} {self.run_dir} | grep old >>{self.dir}/kept; :\n')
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

    def test_update_while_stopped(self):
        self.store("dbus", {"airbox_enable": "0"})
        self.offer(STABLE)
        self.publish(release=STABLE)
        self.fetch()
        self.assertEqual(self.update("release", "lite"), "")
        self.assertEqual((self.current(), self.phase(), self.core_calls("run")), (f"{STABLE} lite arm64", "stopped", 0))


if __name__ == "__main__":
    main()
