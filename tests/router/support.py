"""A throwaway router for the tests of the router scripts.

Every test gets its own file tree, its own /proc and fake firmware commands
that record how they are called. The scripts run under BusyBox ash with
nothing else in PATH, as on the router.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[2]
BUSYBOX = Path("/opt/busybox")
FAKE = Path(__file__).resolve().with_name("fakes.py")
# The firmware's own commands, which are not part of BusyBox.
FAKES = ("cru", "curl", "dbus", "fsync", "logger", "modprobe", "nvram", "sync")


class Router(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="airbox-test-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.root, self.web, self.proc = self.dir / "koolshare", self.dir / "upload", self.dir / "proc"
        self.bin, self.run_dir = self.dir / "bin", self.dir / "run/airbox"
        for path in (self.root / "scripts", self.web, self.proc, self.bin, self.run_dir.parent):
            path.mkdir(parents=True)
        for script in (REPO / "plugin/scripts").iterdir():
            (self.root / "scripts" / script.name).symlink_to(script)
        for name in FAKES:
            self.fake(name)
        self.store("dbus", {})
        self.store("nvram", {"wan0_state_t": "2", "ntp_ready": "1"})
        self.env = {"PATH": "/nonexistent", "AIRBOX_PATH": f"{self.bin}:{BUSYBOX}", "AIRBOX_ROOT": str(self.root),
                    "AIRBOX_RUN": str(self.run_dir), "AIRBOX_WEB": str(self.web), "AIRBOX_PROC": str(self.proc),
                    "AIRBOX_FAKES": str(self.dir)}

    # The fakes keep their state in JSON files beside the file tree.
    def store(self, name, value):
        (self.dir / f"{name}.json").write_text(json.dumps(value))

    def load(self, name):
        with open(self.dir / f"{name}.json") as source:
            fcntl.flock(source, fcntl.LOCK_SH)
            return json.load(source)

    def fake(self, name):
        target = self.bin / name
        target.write_text(f"#!{sys.executable} -IS\nimport sys\nsys.path.insert(0, {str(FAKE.parent)!r})\n"
                          "sys.dont_write_bytecode = True\nimport fakes\nfakes.main()\n")
        target.chmod(0o755)

    def real(self, name):
        """Let the scripts use a command of the test image."""
        (self.bin / name).unlink(missing_ok=True)
        (self.bin / name).symlink_to(shutil.which(name))

    def calls(self, name=None):
        """The recorded calls of a fake command, or of all of them with the name first."""
        path = self.dir / "calls.jsonl"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [line for line in lines] if name is None else [line[1:] for line in lines if line[0] == name]

    def start(self, code, *args, **kwargs):
        """Start CODE in a shell that has the plugin's library loaded."""
        prologue = ('for lib in lib store net core update; do [ ! -f "$AIRBOX_ROOT/scripts/airbox_$lib.sh" ] || '
                    '. "$AIRBOX_ROOT/scripts/airbox_$lib.sh" || exit 98; done; ab_init || exit 99\n')
        process = subprocess.Popen([str(BUSYBOX / "ash"), "-c", prologue + code, "sh", *args], env={**self.env, **kwargs.pop("env", {})},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.dir,
                                   start_new_session=True, **kwargs)
        self.addCleanup(self.kill, process)
        return process

    def kill(self, process):
        """End a started shell together with everything it started."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate()

    def run_sh(self, code, *args, **kwargs):
        process = self.start(code, *args, **kwargs)
        out, err = process.communicate(timeout=60)
        return subprocess.CompletedProcess(code, process.returncode, out, err)

    def sh(self, code, *args, **kwargs):
        """Run CODE, require success and silence on stderr, and return its output."""
        result = self.run_sh(code, *args, **kwargs)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        return result.stdout

    def until(self, condition, message="condition", timeout=20):
        """Wait for CONDITION and return its value."""
        end = time.monotonic() + timeout
        while not (value := condition()):
            if time.monotonic() > end:
                self.fail(f"timed out waiting for {message}")
            time.sleep(0.01)
        return value


def main():
    os.chdir(REPO)
    unittest.main()
