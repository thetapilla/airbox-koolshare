"""Installing, upgrading and removing: plugin/install.sh and plugin/uninstall.sh."""
import fcntl
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys

from cores import BETA, STABLE, CoreSource
from support import BUSYBOX, REPO, main

sys.path.insert(0, str(REPO / "tools"))
import package

NEW = "1.15.0-beta.4-r1"
LOAD = 'for lib in lib store net core; do . "$AIRBOX_ROOT/scripts/airbox_$lib.sh"; done; ab_init; '


class InstallTests(CoreSource):
    loads_plugin = False

    def setUp(self):
        super().setUp()
        self.virtual_time()
        # A router without the plugin, but with a software center and another plugin.
        shutil.rmtree(self.root)
        for name, text in {"scripts/base.sh": "#!/bin/sh\n", "scripts/other_airbox.sh": "#!/bin/sh\n", "init.d/S99other.sh": "#!/bin/sh\n",
                           "webs/Module_other.asp": "other", "res/icon-other.png": "png", "configs/other/a.json": "{}"}.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.store("dbus", {"softcenter_module_other_install": "1", "other_enable": "1"})
        self.store("nvram", {"wan0_state_t": "2", "ntp_ready": "1", "ipv6_service": "disabled", "odmpid": "RT-AX86U_PRO"})
        (self.web / "other.txt").write_text("mine")
        self.bare = self.state()

    def unpack(self, platform="hnd64", version=NEW, **arguments):
        """Put a package where the software center unpacks it, with stand-ins for its cores."""
        shutil.rmtree(self.dir / "airbox", ignore_errors=True)
        cores = {}
        for arch in package.PLATFORMS[platform][1]:
            data = self.program(version, "lite", arch, **arguments)
            core = self.dir / f"core-{arch}"
            core.write_bytes(data)
            cores[arch] = core, self.line(version, "lite", arch, data)
        package.stage(self.dir / "airbox", platform, cores)
        return self.dir / "airbox"

    def install(self, platform="hnd64", code=0, **arguments):
        """Install as the software center does, which first removes the version that is registered."""
        folder = self.unpack(platform, **arguments)
        self.sh("dbus remove softcenter_module_airbox_version")
        result = self.run_sh('exec "$1"', str(folder / "install.sh"))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        # What the software center does after exit code 1.
        if code == 1:
            self.sh("dbus remove softcenter_module_airbox_install")
        return result.stdout

    def uninstall(self):
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        return result.stdout

    def state(self, *without):
        """Everything on the router that the plugin could change."""
        files = {}
        for top in (self.root, self.web, self.run_dir.parent):
            for path in sorted(top.rglob("*")):
                name = str(path.relative_to(self.dir))
                files[name] = oct(path.stat().st_mode & 0o777) + (path.read_bytes().hex() if path.is_file() else "/")
        net = {name: value for name, value in self.load("net").items() if name in ("iptables", "ip6tables", "rules4", "rules6", "routes")}
        kernel = {str(path): path.read_text() for path in (self.proc / "sys").rglob("*") if path.is_file()}
        found = {"files": files, "dbus": self.load("dbus"), "cru": self.load("cru"), "net": net, "kernel": kernel,
                 "processes": [line for line in self.processes() if "/airbox/install.sh" not in line]}
        return {name: value for name, value in found.items() if name not in without}

    def mode(self, name):
        return (self.root / name).stat().st_mode & 0o777

    def own_files(self):
        """The script and the style sheet that the installed page asks the firmware's web server for: files that are there, without a query."""
        page = (self.root / "webs/Module_airbox.asp").read_text()
        own = re.findall(r'(?:href|src)="/(res/airbox[^"]*)"', page)
        self.assertEqual([name for name in own if not (self.root / name).is_file()], [])
        self.assertEqual(sorted(Path(name).suffix for name in own), [".css", ".js"])
        return own

    def core_info(self):
        return " ".join((self.root / "airbox/core/info").read_text().split()[1:4])

    # A fresh install

    def test_fresh_install(self):
        out = self.install()
        self.assertEqual(self.core_info(), f"{NEW} lite arm64")
        self.assertIn("Airbox 0.1.0", out)
        dbus = self.load("dbus")
        self.assertEqual({key.removeprefix("softcenter_module_airbox_"): value for key, value in dbus.items() if key.startswith("softcenter_module_airbox_")},
                         {"install": "1", "version": "0.1.0", "name": "airbox", "title": "Airbox", "author": "ThetaPilla",
                          "description": "一份 sing-box 配置决定分流，直连流量留在内核", "link": "https://github.com/thetapilla/airbox-koolshare"})
        self.assertEqual(dbus["airbox_enable"], "0")
        self.assertEqual({key: value for key, value in dbus.items() if "airbox" not in key}, self.bare["dbus"])
        for name in ("scripts/airbox_api", "scripts/airbox_service", "init.d/S98airbox.sh", "init.d/N98airbox.sh", "scripts/uninstall_airbox.sh", "airbox/core/sing-box"):
            self.assertEqual(self.mode(name), 0o755, name)
        for name in ("webs/Module_airbox.asp", *self.own_files(), "res/icon-airbox.png", "airbox/release.pem", "airbox/LICENSE", "airbox/NOTICE"):
            self.assertEqual(self.mode(name), 0o644, name)
        # Nothing runs, and nothing of the installation stays.
        self.assertEqual((self.processes(), self.load("net")["iptables"]), ([], self.bare["net"]["iptables"]))
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.startswith(".")], [])
        # And it works from here.
        self.config("home.json")
        (self.root / "configs/airbox/.active").write_text("home.json\n")
        self.store("core", {})
        self.assertEqual(self.sh('exec "$AIRBOX_ROOT/scripts/airbox_api" 0 on'), '{"ok":true,"task":"0"}\n')
        self.assertEqual(self.phase(), "running")

    def test_architecture(self):
        for machine, platform, arch in (("aarch64", "universal", "arm64"), ("armv7l", "universal", "arm"), ("aarch64", "hnd", "arm"), ("armv7l", "hnd", "arm"),
                                        ("aarch64", "hnd64", "arm64")):
            with self.subTest(f"{platform} on {machine}"):
                self.machine(machine)
                self.install(platform)
                self.assertEqual(self.core_info(), f"{NEW} lite {arch}")
                self.uninstall()
        self.machine("armv7l")
        self.store("core", {})
        before, calls = self.state(), len(self.calls("core"))
        self.assertIn("32 位", self.install("hnd64", code=1))
        self.assertEqual(self.state(), before)
        # No program of the package was run.
        self.assertEqual(len(self.calls("core")), calls)

    def test_models(self):
        for model, platform, fits in (("TX-AX6000", "mtk", True), ("TX-AX6000", "universal", True), ("RT-AX86U_PRO", "mtk", False), ("TX-AX6000", "hnd64", False),
                                      ("RT-AX89X", "qca", True), ("ZenWiFi_BD4", "ipq32", True), ("TUF_6500", "universal", False)):
            with self.subTest(f"{platform} on {model}"):
                self.store("nvram", {"odmpid": model, "ipv6_service": "disabled"})
                before = self.state()
                self.install(platform, code=0 if fits else 1)
                if fits:
                    self.uninstall()
                self.assertEqual(self.state(), before)

    def test_missing_kernel_feature_stops_the_install(self):
        (self.proc / "net/ip_tables_matches").write_text("conntrack\nconnmark\nmark\n")
        before = self.state()
        self.assertIn("addrtype", self.install(code=1))
        self.assertEqual(self.state(), before)

    def test_damaged_package_is_refused(self):
        for what in ("changed", "missing", "added"):
            with self.subTest(what):
                folder = self.unpack()
                script = folder / "scripts/airbox_net.sh"
                {"changed": lambda: script.write_text(script.read_text() + "#"), "missing": script.unlink, "added": lambda: (folder / "scripts/extra").write_text("")}[what]()
                before = self.state()
                result = self.run_sh('exec "$1"', str(folder / "install.sh"))
                self.assertEqual((result.returncode, self.state()), (1, before), result.stdout)
                self.assertIn("安装包不完整", result.stdout)

    def test_the_same_folder_installs_twice(self):
        folder = self.unpack()
        for _ in range(2):
            result = self.run_sh('exec "$1"', str(folder / "install.sh"))
            self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)

    def test_registration_and_message_use_the_installed_version(self):
        (self.bin / "mv").write_text('#!/opt/busybox/ash\n/opt/busybox/mv "$@" || exit 1\n'
                                      'case $2 in */.airbox-install/new/airbox/version) echo 9.9.9 >"$AIRBOX_FAKES/airbox/version";; esac\n')
        (self.bin / "mv").chmod(0o755)
        for _ in range(2):
            out = self.install()
            self.assertEqual((self.dir / "airbox/version").read_text(), "9.9.9\n")
            self.assertEqual(self.load("dbus")["softcenter_module_airbox_version"], package.VERSION)
            self.assertIn(f"Airbox {package.VERSION} 已安装", out)

    # An upgrade

    def test_settings_are_copied_while_the_pages_wait(self):
        # A page that changed one after the copy would see it go back after a failed upgrade.
        self.install()
        (self.dir / "note-job-lock").write_text("")
        self.install()
        seen = (self.dir / "job-lock-at-list").read_text().splitlines()
        self.assertTrue(seen and all(line.endswith(" True") for line in seen), seen)

    def test_upgrade_keeps_the_core(self):
        for name, edition, arch in (("1.15.0-alpha.9-r1", "lite", "arm64"), ("1.16.0-alpha.1-r1", "lite", "arm64"), (BETA, "full", "arm64"), (BETA, "lite", "arm")):
            with self.subTest(f"{name} {edition} {arch}"):
                self.install()
                self.have(name, edition, arch)
                self.config("home.json")
                (self.root / "configs/airbox/.active").write_text("home.json\n")
                self.store("dbus", {**self.load("dbus"), "airbox_enable": "1", "airbox_channel": "alpha"})
                self.store("core", {})
                self.service("start")
                self.reach("running")
                kept = {path: path.read_bytes() for folder in ("airbox/core", "configs/airbox") for path in (self.root / folder).iterdir()}
                # Files of the old version that the new one no longer has. The names of its script and style sheet change with their content.
                (self.root / "scripts/airbox_retired.sh").write_text("#!/bin/sh\n")
                for name in ("airbox.0123456789ab.js", "airbox.0123456789ab.css", "airbox.css"):
                    (self.root / "res" / name).write_text("old\n")
                self.install()
                self.assertEqual({path: path.read_bytes() for path in kept}, kept)
                self.assertEqual(self.phase(), "running")
                dbus = self.load("dbus")
                self.assertEqual((dbus["airbox_enable"], dbus["airbox_channel"], dbus["softcenter_module_airbox_version"]), ("1", "alpha", "0.1.0"))
                self.assertFalse((self.root / "scripts/airbox_retired.sh").exists())
                self.assertEqual(sorted(f"res/{path.name}" for path in (self.root / "res").glob("airbox.*")), sorted(self.own_files()))
                self.uninstall()
                self.store("dbus", self.bare["dbus"])

    def test_upgrade_of_a_stopped_plugin_does_not_start_it(self):
        self.install()
        self.install()
        self.assertEqual((self.phase(), self.load("dbus")["airbox_enable"], self.core_calls("run")), ("stopped", "0", 0))

    def test_broken_core_is_repaired(self):
        for what in ("missing", "does not run"):
            with self.subTest(what):
                self.install()
                self.have(STABLE, "full", "arm64")
                core = self.root / "airbox/core/sing-box"
                core.unlink() if what == "missing" else core.write_bytes(b"\x7fELF broken")
                self.install()
                self.assertEqual(self.core_info(), f"{NEW} lite arm64")
                self.assertEqual(self.sh('"$AIRBOX_ROOT/airbox/core/sing-box" version').splitlines()[0], "sing-box version 1.15.0-beta.4")
                self.uninstall()

    # Failures

    def failing(self, command):
        """Let the call of COMMAND whose number or parameter is in the file "fail" go wrong. Returns a function that counts the calls."""
        program, count, real = self.bin / command, self.dir / f"count-{command}", Path("/opt/busybox") / command
        if program.exists():
            # A stand-in knows what it is by its name.
            real = self.dir / "real" / command
            real.parent.mkdir()
            program.rename(real)
        # Both ends of a pipe may call it at the same time.
        program.write_text(f'#!/opt/busybox/ash\nexec 8>>{count}.lock; flock -x 8\nread -r n <{count}; n=$((n + 1)); echo $n >{count}\nexec 8>&-\n'
                           f'read -r fail <{self.dir}/fail\ncase " $n $* " in *" $fail "*) exit 1;; esac\nexec {real} "$@"\n')
        program.chmod(0o755)

        def calls(reset=False):
            found = int(count.read_text()) if count.exists() else 0
            if reset:
                count.write_text("0\n")
            return found
        calls(reset=True)
        (self.dir / "fail").write_text("0\n")
        return calls

    def undone(self, command, upgrade, step=1):
        """Let every call of COMMAND fail in turn, or every STEP-th. Each time everything has to be as it was."""
        if upgrade:
            self.install()
            self.config("home.json")
            (self.root / "configs/airbox/.active").write_text("home.json\n")
        calls = self.failing(command)
        before, number = self.state(), 1 - step
        while True:
            number += step
            (self.dir / "fail").write_text(f"{number}\n")
            folder = self.unpack()
            # Anything that came with the new version must be gone again.
            calls(reset=True)
            result = self.run_sh('exec "$1"', str(folder / "install.sh"))
            made = calls(reset=True)
            (self.dir / "fail").write_text("0\n")
            if made < number:
                self.assertEqual(result.returncode, 0, result.stdout)
                break
            with self.subTest(f"call {number} of {command}"):
                if result.returncode:
                    self.assertEqual((result.returncode, result.stderr), (2 if upgrade else 1, ""), result.stdout)
                    self.assertEqual(self.state(), before, result.stdout)
                else:
                    # A call that does not matter: the installation is complete.
                    if upgrade:
                        self.assertEqual(self.state(), before, result.stdout)
                    else:
                        self.uninstall()
                        self.assertEqual(self.state(), self.bare)
        self.assertGreater(number, 1)
        if command == "dbus":
            self.assertEqual("softcenter_module_airbox_install" in self.load("dbus"), True)

    def test_undo_finds_every_setting(self):
        self.failing("dbus")
        (self.dir / "fail").write_text("softcenter_module_airbox_install=1\n")
        (self.dir / "dbus-slow").touch()
        self.assertIn("登记不了", self.install(code=1))
        self.assertEqual(self.load("dbus"), self.bare["dbus"])

    def test_undo_keeps_the_backup_when_settings_cannot_be_listed(self):
        real = self.dir / "real" / "dbus"
        real.parent.mkdir()
        (self.bin / "dbus").rename(real)
        (self.bin / "dbus").write_text(f'#!/opt/busybox/ash\ncase "$*" in\n    "set softcenter_module_airbox_install=1") : >{self.dir}/armed; exit 1;;\n'
                                        f'    "list "*) [ ! -f {self.dir}/armed ] || exit 1;;\nesac\nexec {real} "$@"\n')
        (self.bin / "dbus").chmod(0o755)
        out = self.install(code=1)
        self.assertIn("软件中心登记不了插件", out)
        self.assertIn("没能全部恢复", out)
        self.assertNotIn("已恢复成安装前的样子", out)
        self.assertTrue((self.root / ".airbox-install/dbus").is_file())

    def test_undo_keeps_what_was_not_touched_yet(self):
        # A file that only the old version has is the last one to go.
        self.install()
        (self.root / "scripts/airbox_retired.sh").write_text("#!/bin/sh\n")
        self.failing("mv")
        before = self.state()
        for name in ("airbox_api", "airbox_retired.sh"):
            with self.subTest(f"stopped at {name}"):
                (self.dir / "fail").write_text(f"{self.root}/scripts/{name}\n")
                self.assertIn("换不掉", self.install(code=2))
                self.assertEqual(self.state(), before)

    def test_failed_install_is_undone_mv(self):
        self.undone("mv", upgrade=False)

    def test_failed_install_is_undone_cp(self):
        self.undone("cp", upgrade=False)

    def test_failed_install_is_undone_mkdir(self):
        self.undone("mkdir", upgrade=False)

    def test_failed_install_is_undone_dbus(self):
        self.undone("dbus", upgrade=False)

    def test_failed_upgrade_is_undone_mv(self):
        self.undone("mv", upgrade=True, step=3)

    def test_failed_upgrade_is_undone_cp(self):
        self.undone("cp", upgrade=True)

    def test_failed_upgrade_is_undone_dbus(self):
        self.undone("dbus", upgrade=True)

    def test_restore_is_incomplete_when_the_old_version_cannot_be_registered(self):
        self.install()
        self.failing("dbus")
        (self.dir / "fail").write_text(f"softcenter_module_airbox_version={package.VERSION}\n")
        out = self.install(code=2)
        self.assertIn("软件中心登记不了插件", out)
        self.assertNotIn("softcenter_module_airbox_version", self.load("dbus"))
        self.assertNotIn("已恢复成安装前的样子。", out)
        self.assertIn("文件和设置已恢复，但软件中心没能重新登记插件，请再装一次。", out)

    def test_a_version_that_cannot_be_registered_again_is_told_also_when_nothing_has_changed(self):
        # The software center has already forgotten it when the installer finds the package damaged.
        self.install()
        self.failing("dbus")
        (self.dir / "fail").write_text(f"softcenter_module_airbox_version={package.VERSION}\n")
        folder = self.unpack()
        (folder / "scripts/airbox_net.sh").unlink()
        self.sh("dbus remove softcenter_module_airbox_version")
        result = self.run_sh('exec "$1"', str(folder / "install.sh"))
        self.assertEqual((result.returncode, result.stdout.splitlines()),
                         (2, ["安装失败：安装包不完整，请重新下载", "插件没有变化，但软件中心没能重新登记它，请再装一次。"]))

    def test_restore_is_incomplete_when_the_old_core_cannot_restart(self):
        self.install_and_start()
        self.store("core", {"plans": [{"fail": "create service: new"}, {"fail": "create service: old"}]})
        out = self.install(code=2)
        self.assertIn("create service: new", out)
        self.assertEqual(self.reason(), ("config", "create service: old"))
        self.assertNotIn("已恢复成安装前的样子。", out)
        self.assertIn("已恢复成安装前的样子，但核心没能重新启动，原因见插件页面。", out)

    def test_upgrade_that_cannot_start_is_undone(self):
        self.install()
        self.config("home.json")
        (self.root / "configs/airbox/.active").write_text("home.json\n")
        self.store("dbus", {**self.load("dbus"), "airbox_enable": "1"})
        self.store("core", {"plans": [{}, {"fail": "start service: no"}]})
        self.service("start")
        self.reach("running")
        # The installer looks so seldom that it would miss a failure that the next attempt makes up for.
        usleep = self.bin / "usleep"
        usleep.write_text(usleep.read_text().replace("\n", "\ncase $(tr '\\0' ' ' </proc/$PPID/cmdline) in *airbox/install.sh*) /opt/busybox/usleep 1500000;; esac\n", 1))
        marker = self.root / "scripts/airbox_lib.sh"
        marker.write_text(marker.read_text() + "# old\n")
        self.assertIn("start service: no", self.install(code=2))
        self.assertTrue(marker.read_text().endswith("# old\n"))
        self.reach("running")
        self.assertEqual((self.core_calls("run"), self.load("dbus")["softcenter_module_airbox_version"], self.load("dbus")["softcenter_module_airbox_install"]), (3, "0.1.0", "1"))

    def test_no_space(self):
        (self.bin / "df").write_text('#!/opt/busybox/ash\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\necho "/dev/mtdblock9 47104 46000 1104 98% /jffs"\n')
        (self.bin / "df").chmod(0o755)
        before = self.state()
        self.assertIn("存储空间不够", self.install(code=1))
        self.assertEqual(self.state(), before)

    def test_space_is_checked_after_discarding_leftover_copies(self):
        stage = self.root / ".airbox-install"
        leftover = stage / "new/airbox/core/sing-box"
        leftover.parent.mkdir(parents=True)
        leftover.write_bytes(b"x" * (4 << 20))
        (stage / "old").mkdir()
        (self.bin / "df").write_text(f'#!/opt/busybox/ash\nfree=1104\n[ -d "{stage}/old" ] && [ ! -d "{stage}/new" ] && free=5200\n'
                                      'echo "/dev/mtdblock9 47104 46000 $free 98% /jffs"\n')
        (self.bin / "df").chmod(0o755)
        self.install()
        self.assertFalse(leftover.exists())

    def test_another_installation_keeps_its_files(self):
        # The software center lets two of them run at the same time.
        self.install()
        old = self.root / ".airbox-install/old/scripts/airbox_lib.sh"
        old.parent.mkdir(parents=True)
        old.write_text("old")
        with (self.run_dir / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for platform, reason in (("mtk", "不适合"), ("hnd64", "另一个操作")):
                with self.subTest(reason):
                    self.assertIn(reason, self.install(platform, code=2))
                    self.assertEqual(old.read_text(), "old")

    def test_another_first_installation_keeps_its_folder(self):
        # It has made the folder and taken the lock just after this one looked for the folder.
        date = self.bin / "date"
        date.write_text('#!/opt/busybox/ash\nexec 9>"$RUN/lock"; flock 9\n/opt/busybox/sleep 1000 </dev/null >/dev/null 2>&1 &\n'
                        'exec 9>&-\nexec /opt/busybox/date "$@"\n')
        date.chmod(0o755)
        self.assertIn("另一个操作", self.install(code=1))
        self.assertTrue((self.run_dir / "lock").exists())

    def test_an_upgrade_never_removes_the_run_directory(self):
        # After a boot it is not there yet, and the WAN event makes it while the installer looks.
        self.install()
        shutil.rmtree(self.run_dir)
        date = self.bin / "date"
        date.write_text('#!/opt/busybox/ash\n[ -f "$RUN/guard" ] || echo 4242 >"$RUN/guard"\nexec /opt/busybox/date "$@"\n')
        date.chmod(0o755)
        (self.bin / "df").write_text('#!/opt/busybox/ash\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\necho "/dev/mtdblock9 47104 46000 1104 98% /jffs"\n')
        (self.bin / "df").chmod(0o755)
        self.assertIn("存储空间不够", self.install(code=2))
        self.assertTrue((self.run_dir / "guard").exists())

    def waits_in_vain(self):
        """Install while another installer installs version 0.2.0 meanwhile and keeps the lock."""
        flock = self.bin / "flock"
        flock.write_text(f'#!/opt/busybox/ash\nmkdir -p "{self.root}/airbox"; echo 0.2.0 >"{self.root}/airbox/version"\nexit 1\n')
        flock.chmod(0o755)
        self.assertIn("另一个操作", self.install(code=2))
        self.assertEqual(self.load("dbus").get("softcenter_module_airbox_version"), "0.2.0")

    def test_an_installer_that_waits_in_vain_keeps_the_version_of_the_other(self):
        self.install()
        self.waits_in_vain()

    def test_a_first_installer_that_waits_in_vain_keeps_the_other(self):
        # Exit code 1 would have the software center take the other one off its list.
        self.waits_in_vain()

    def test_nothing_new_begins_while_the_upgrade_starts_the_core(self):
        self.install_and_start()
        self.store("core", {"plans": [{"slow": [[0, 30]]}]})
        installer = self.start('exec "$1"', str(self.unpack() / "install.sh"))
        self.until(lambda: self.core_calls("run") == 2, "the start after the upgrade")
        offline = {"AIRBOX_GITHUB": "http://127.0.0.1:9", "AIRBOX_MIRROR": "http://127.0.0.1:9"}
        self.assertEqual(self.sh('"$AIRBOX_ROOT/scripts/airbox_api" 0 core_check beta lite 2>/dev/null', env=offline), '{"ok":false,"error":"busy"}\n')
        out, err = installer.communicate(timeout=60)
        self.assertEqual((installer.returncode, err), (0, ""), out)
        self.assertEqual(self.phase(), "running")

    def test_settings_that_cannot_be_put_back_are_kept(self):
        self.install()
        self.store("dbus", {**self.load("dbus"), "airbox_channel": "alpha"})
        real = self.dir / "real" / "dbus"
        real.parent.mkdir()
        (self.bin / "dbus").rename(real)
        # The registration fails, and after that the version cannot be taken away either.
        (self.bin / "dbus").write_text(f'#!/opt/busybox/ash\ncase "$*" in\n    "set softcenter_module_airbox_install=1") : >{self.dir}/armed; exit 1;;\n'
                                        f'    "remove softcenter_module_airbox_version") [ ! -f {self.dir}/armed ] || exit 1;;\nesac\nexec {real} "$@"\n')
        (self.bin / "dbus").chmod(0o755)
        out = self.install(code=2)
        self.assertIn("没能全部恢复", out)
        self.assertNotIn("已恢复成安装前的样子", out)
        self.assertIn("airbox_channel=alpha\n", (self.root / ".airbox-install/dbus").read_text())
        # What was right stays as it was: the plugin is still on the software center's list.
        self.assertEqual(self.load("dbus").get("softcenter_module_airbox_install"), "1")

    def test_a_list_of_files_that_cannot_be_written_stops_the_install(self):
        # The storage refuses one write, and takes the next ones again.
        stage = self.root / ".airbox-install"
        (self.bin / "cp").write_text(f'#!/opt/busybox/ash\ncase $* in\n    */new/scripts/) rm -f "{stage}/files"; mkdir "{stage}/files";;\n'
                                      f'    */new/init.d/) rmdir "{stage}/files"; : >"{stage}/files";;\nesac\nexec /opt/busybox/cp "$@"\n')
        (self.bin / "cp").chmod(0o755)
        before = self.state()
        self.assertIn("写不进", self.install(code=1))
        self.assertEqual(self.state(), before)

    def test_an_unwritable_list_of_retired_files_stops_the_upgrade(self):
        self.install()
        (self.root / "scripts/airbox_old").write_text("old")
        (self.bin / "grep").write_text('#!/opt/busybox/ash\n[ "$2" != scripts/airbox_old ] || chmod 444 "$AIRBOX_ROOT/.airbox-install/retired"\n'
                                        'exec /opt/busybox/grep "$@"\n')
        (self.bin / "grep").chmod(0o755)
        before = self.state()
        self.assertIn("写不进", self.install(code=2))
        self.assertEqual(self.state(), before)

    def test_a_checked_script_that_disappears_stops_the_upgrade(self):
        self.install()
        (self.bin / "du").write_text('#!/opt/busybox/ash\nrm -f "$AIRBOX_FAKES/airbox/scripts/airbox_api"\nexec /opt/busybox/du "$@"\n')
        (self.bin / "du").chmod(0o755)
        before = self.state()
        self.assertIn("安装包在安装途中被改动了，请重新安装", self.install(code=2))
        self.assertEqual(self.state(), before)

    def test_a_package_that_changes_while_it_is_installed(self):
        # The software center unpacks another one into the same folder meanwhile.
        (self.bin / "cp").write_text('#!/opt/busybox/ash\ncase $* in */new/scripts/) for f in "$@"; do case $f in */airbox_lib.sh) echo "# changed" >>"$f";; esac; done;; esac\n'
                                      'exec /opt/busybox/cp "$@"\n')
        (self.bin / "cp").chmod(0o755)
        before = self.state()
        self.assertIn("安装包在安装途中被改动了", self.install(code=1))
        self.assertEqual(self.state(), before)

    # Removing

    def install_and_start(self):
        """Install, and start the core with a config."""
        self.install()
        self.config("home.json")
        (self.root / "configs/airbox/.active").write_text("home.json\n")
        self.store("core", {})
        self.sh('exec "$AIRBOX_ROOT/scripts/airbox_api" 0 on')
        self.assertEqual(self.phase(), "running")

    def test_uninstall_leaves_nothing(self):
        self.install_and_start()
        # The core replaced, files that the core wrote, and a config that the page is reading.
        self.have(STABLE, "full", "arm64")
        (self.root / "airbox/work/cache.db").write_text("x")
        self.sh('AIRBOX_LEND=600 "$AIRBOX_ROOT/scripts/airbox_api" 0 read aG9tZS5qc29u')
        self.sh("dbus set airbox_channel=alpha")
        (self.dir / "dbus-slow").touch()
        out = self.uninstall()
        self.assertIn("已卸载", out)
        state, bare = self.state("processes"), {name: value for name, value in self.bare.items() if name != "processes"}
        self.assertEqual(state, bare)
        # Only the timer of the lent copy is left, which has nothing to remove any more.
        self.assertEqual([line for line in self.processes() if "sleep" not in line], [])

    def downloading(self):
        """Install, and stop halfway through the download of another core."""
        self.install()
        self.trust()
        self.offer(STABLE)
        self.publish(release=STABLE)
        arrived = self.halfway()
        installed = (self.installed.parent / "info").read_text().split()[1]
        self.start(f'exec "$AIRBOX_ROOT/scripts/airbox_api" 5 core_update release lite {STABLE} {installed}')
        arrived()
        self.assertEqual(len([line for line in self.commands() if line.startswith("curl ")]), 1)

    def test_uninstall_ends_a_download(self):
        self.downloading()
        self.uninstall()
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.state(), self.bare)

    def test_upgrade_ends_a_download(self):
        self.downloading()
        self.install()
        self.assertEqual(self.commands(), [])
        self.assertEqual((self.core_info(), self.phase()), (f"{NEW} lite arm64", "stopped"))
        # Half a core would take up memory.
        self.assertEqual([path.name for path in self.run_dir.glob("new.*")], [])

    def test_nothing_new_begins_while_the_files_change(self):
        self.install()
        check = '"$AIRBOX_ROOT/scripts/airbox_api" 0 core_check beta lite 2>/dev/null'
        self.assertEqual(self.sh(f"{LOAD} ab_jobs_end; {check}; exec 8>&-", env={"AIRBOX_GITHUB": "http://127.0.0.1:9", "AIRBOX_MIRROR": "http://127.0.0.1:9"}),
                         '{"ok":false,"error":"busy"}\n')
        self.assertIn('"ok":true', self.sh(check, env={"AIRBOX_GITHUB": "http://127.0.0.1:9", "AIRBOX_MIRROR": "http://127.0.0.1:9"}))

    def test_only_the_download_is_ended(self):
        # Another request of the page is just an answer that is under way.
        self.install()
        with subprocess.Popen([BUSYBOX / "ash", "-c", "read -r line; :", self.root / "scripts/airbox_api", "5", "read", "aG9tZS5qc29u"], stdin=subprocess.PIPE) as other:
            self.sh(LOAD + "ab_jobs_end; exec 8>&-")
            self.assertIsNone(other.poll())
            other.kill()

    def wait_for_real(self):
        """The guard needs its time to clear up, which the virtual clock would not give it. The router's commands take longer here than on a router."""
        (self.bin / "usleep").write_text('#!/opt/busybox/ash\nexec /opt/busybox/usleep $(($1 * 2))\n')
        (self.bin / "usleep").chmod(0o755)

    def test_uninstall_of_a_damaged_plugin(self):
        self.install()
        (self.root / "scripts/airbox_lib.sh").unlink()
        self.uninstall()
        self.assertEqual(self.state(), self.bare)

    def test_uninstall_of_a_damaged_plugin_that_runs(self):
        self.wait_for_real()
        for what in ("as usual", "without an answer"):
            with self.subTest(what):
                self.install_and_start()
                self.assertNotEqual(self.sysctl("ipv4/conf/br0/rp_filter"), "1")
                if what != "as usual":
                    os.kill(int((self.run_dir / "core").read_text()), signal.SIGSTOP)
                (self.root / "scripts/airbox_net.sh").unlink()
                self.uninstall()
                self.assertEqual(self.state(), self.bare)

    def test_uninstall_waits_for_another_operation_even_when_files_are_missing(self):
        # An upgrade is between taking an old script away and putting the new one there.
        self.install()
        (self.root / "scripts/airbox_lib.sh").unlink()
        with (self.run_dir / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("另一个操作", result.stdout)
        self.assertTrue((self.root / "airbox/core/sing-box").exists())

    def test_uninstall_of_a_plugin_whose_scripts_are_cut_short(self):
        # A power cut has left a script empty, or half of it.
        self.wait_for_real()
        for what in ("empty", "half"):
            with self.subTest(what):
                self.install_and_start()
                script = self.root / "scripts/airbox_core.sh"
                content = script.read_text()
                script.write_text("" if what == "empty" else content[:len(content) // 2])
                self.uninstall()
                self.assertEqual(self.state(), self.bare)

    def test_uninstall_without_the_database(self):
        self.install()
        real = self.dir / "real" / "dbus"
        real.parent.mkdir()
        (self.bin / "dbus").rename(real)
        (self.bin / "dbus").write_text(f'#!/opt/busybox/ash\n[ "$1" != list ] || exit 1\nexec {real} "$@"\n')
        (self.bin / "dbus").chmod(0o755)
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("已卸载", result.stdout)
        self.assertTrue((self.root / "scripts/uninstall_airbox.sh").exists())
        (self.bin / "dbus").unlink()
        real.rename(self.bin / "dbus")
        self.uninstall()
        self.assertEqual(self.state(), self.bare)

    def test_the_uninstaller_looks_for_the_last_function_of_each_file(self):
        # A file that a power cut has cut short lacks its last function.
        script = (REPO / "plugin/uninstall.sh").read_text()
        for lib in ("lib", "store", "net", "core"):
            last = [line.split("(")[0] for line in (REPO / f"plugin/scripts/airbox_{lib}.sh").read_text().splitlines() if line.startswith("ab_") and "() " in line][-1]
            self.assertIn(last, script.split(" type ", 1)[1].split(")", 1)[0].split(), lib)

    def test_uninstall_tells_what_is_left(self):
        self.install()
        self.config("home.json")
        configs = self.root / "configs/airbox"
        configs.chmod(0o500)
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(str(configs), result.stdout)
        self.assertNotIn("已卸载", result.stdout)
        # The software center stops after code 1, so the plugin is still on its list and can be removed there again.
        self.assertEqual(self.load("dbus")["softcenter_module_airbox_install"], "1")
        configs.chmod(0o700)
        self.uninstall()
        self.assertEqual(self.state(), self.bare)

    def test_uninstall_that_cannot_remove_its_run_folder_stays_on_the_list(self):
        self.install()
        self.failing("rm")
        (self.dir / "fail").write_text(f"-rf {self.run_dir}\n")
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(str(self.run_dir), result.stdout)
        self.assertEqual(self.load("dbus").get("softcenter_module_airbox_install"), "1")
        (self.dir / "fail").write_text("0\n")
        self.uninstall()
        self.assertEqual(self.state(), self.bare)

    def test_uninstall_tells_when_it_cannot_remove_itself(self):
        self.install()
        self.failing("rm")
        (self.dir / "fail").write_text(f"-f {self.root}/scripts/uninstall_airbox.sh\n")
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("uninstall_airbox.sh", result.stdout)
        self.assertNotIn("已卸载", result.stdout)

    def test_uninstall_tells_about_settings_that_are_left(self):
        self.install()
        self.failing("dbus")
        (self.dir / "fail").write_text("remove airbox_enable\n")
        result = self.run_sh('exec "$AIRBOX_ROOT/scripts/uninstall_airbox.sh"')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("设置", result.stdout)
        self.assertNotIn("已卸载", result.stdout)
        # The plugin is still on the software center's list, so that the removal can be repeated there.
        self.assertEqual(self.load("dbus").get("softcenter_module_airbox_install"), "1")
        (self.dir / "fail").write_text("0\n")
        self.uninstall()
        self.assertEqual(self.load("dbus"), self.bare["dbus"])
        self.assertFalse((self.root / "scripts/uninstall_airbox.sh").exists())


if __name__ == "__main__":
    main()
