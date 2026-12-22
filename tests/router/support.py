"""A throwaway router for the tests of the router scripts.

Every test gets its own file tree, its own /proc and fake firmware commands
that record how they are called. The scripts run under BusyBox ash with
nothing else in PATH, as on the router.
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

import fakes

REPO = Path(__file__).resolve().parents[2]
BUSYBOX = Path("/opt/busybox")
# The inbound that covers the LAN, as far as the plugin and the stand-in for the core look at it.
TUN = {"type": "tun", "auto_route": True, "auto_redirect": True}
# The firmware's own commands, which are not part of BusyBox.
FAKES = ("cru", "curl", "dbus", "fsync", "ip", "ip6tables", "iptables", "logger", "modprobe", "nvram", "sync")


class Router(unittest.TestCase):
    maxDiff = None
    # Whether the code of a test finds the plugin's functions, as on a router that has the plugin.
    loads_plugin = True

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
        self.store("nvram", {"wan0_state_t": "2", "ntp_ready": "1", "ipv6_service": "disabled"})
        self.network()
        self.env = {"PATH": "/nonexistent", "AIRBOX_PATH": f"{self.bin}:{BUSYBOX}", "AIRBOX_ROOT": str(self.root),
                    "AIRBOX_RUN": str(self.run_dir), "AIRBOX_WEB": str(self.web), "AIRBOX_PROC": str(self.proc),
                    "AIRBOX_TUN": str(self.dir / "tun"), "AIRBOX_XT": str(self.dir / "xt"), "AIRBOX_FAKES": str(self.dir),
                    # Every sleep moves the virtual clock, so minutes pass while several scripts wait at the same time.
                    "AIRBOX_START_LIMIT": "100000"}
        (self.dir / "tun").write_text("")

    # The fakes keep their state in JSON files beside the file tree.
    def state_of(self, name):
        """The state NAME, to change in a "with" block. Fakes that run meanwhile wait."""
        return fakes.State(name, self.dir)

    def store(self, name, value):
        with self.state_of(name) as state:
            state.clear()
            state.update(value)

    def load(self, name):
        with self.state_of(name) as state:
            return state

    def network(self):
        """A router's firewall, policy rules and kernel parameters, with the rules of other plugins."""
        tables = {"nat": {"PREROUTING": ["-d 203.0.113.2/32 -j VSERVER"], "INPUT": [], "OUTPUT": [],
                          "POSTROUTING": ["-o ppp0 -j FULLCONENAT", "! -s 203.0.113.2/32 -o ppp0 -j MASQUERADE"],
                          "VSERVER": ["-p tcp -m tcp --dport 8443 -j DNAT --to-destination 192.168.50.1:8443"]},
                  "mangle": {"PREROUTING": ["-i br0 -j my-sing-box"], "INPUT": [], "FORWARD": [], "OUTPUT": [], "POSTROUTING": [],
                             "my-sing-box": ["-j RETURN"]},
                  "filter": {"INPUT": ["-i br0 -j ACCEPT", "-j DROP"], "FORWARD": ["-i br0 -j ACCEPT"], "OUTPUT": []}}
        rules = [[0, "from all lookup local"], [32766, "from all lookup main"], [32767, "from all lookup default"]]
        other = [[1, "from all lookup 100"], [5270, "from all lookup 52"], [9001, "from all fwmark 0x7 lookup 111"]]
        self.store("net", {"iptables": tables, "ip6tables": {name: chains for name, chains in tables.items() if name != "nat"},
                           "rules4": rules + other, "rules6": rules + other[1:], "codes": [], "missing": [], "wait": False,
                           "routes": {"52": ["100.64.0.0/10 dev tailscale0"], "100": ["default dev wgc1"], "111": ["default dev tun11"]}})
        (self.proc / "uptime").write_text("1000.00 9000.00\n")
        (self.proc / "meminfo").write_text("MemTotal:        1021196 kB\nMemFree:          200000 kB\nMemAvailable:     400000 kB\n")
        for name in ("all", "default", "br0", "ppp0"):
            self.sysctl(f"ipv4/conf/{name}/rp_filter", "-1" if name == "all" else "1")
            self.sysctl(f"ipv6/conf/{name}/accept_ra", "1")
        self.sysctl("ipv4/conf/iptv/rp_filter", "0")
        self.sysctl("ipv4/ip_forward", "1")
        self.sysctl("ipv6/conf/all/forwarding", "0")
        net = self.proc / "net"
        (net / "netfilter").mkdir(parents=True)
        (net / "ip_tables_matches").write_text("addrtype\nconntrack\nconnmark\nmark\ntcp\nudp\n")
        (net / "ip_tables_targets").write_text("NFQUEUE\nCONNMARK\nMARK\nREDIRECT\nREJECT\n")
        (net / "ip6_tables_targets").write_text("NFQUEUE\nCONNMARK\nMARK\nREJECT\nTPROXY\n")
        (net / "netfilter/nfnetlink_queue").write_text("")
        (net / "if_inet6").write_text("")

    def sysctl(self, name, value=None):
        """Read a kernel parameter below /proc/sys/net, or set it."""
        path = self.proc / "sys/net" / name
        if value is None:
            return path.read_text().strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n")

    def lose(self, table="nat", tool="iptables"):
        """Empty a table, as a firewall rebuild does."""
        with self.state_of("net") as net:
            net[tool][table] = {chain: [] for chain in net[tool][table] if not chain.startswith(("sing-box-", "airbox-"))}

    def fake(self, name):
        fakes.install(self.bin / name)

    def real(self, name):
        """Let the scripts use a command of the test image."""
        (self.bin / name).unlink(missing_ok=True)
        (self.bin / name).symlink_to(shutil.which(name))

    def calls(self, name=None):
        """The recorded calls of a fake command, or of all of them with the name first."""
        path = self.dir / "calls.jsonl"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [line for line in lines] if name is None else [line[1:] for line in lines if line[0] == name]

    # The core

    def core(self, *plans, **state):
        """Install the stand-in for the core, with a home.json that covers the LAN."""
        fakes.install(self.root / "airbox/core/sing-box", "fake_core")
        self.store("core", {"plans": list(plans), **state})
        self.config("home.json")
        (self.root / "configs/airbox/.active").write_text("home.json\n")
        self.store("dbus", {"airbox_enable": "1"})

    def config(self, name, text=None, **fake):
        """Write a config that makes the stand-in behave as FAKE says."""
        path = self.root / "configs/airbox" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text is not None else json.dumps({"inbounds": [TUN], "fake": fake}))

    def speed(self, factor):
        """Let a usleep take FACTOR times as long on the virtual clock, for waits of minutes."""
        (self.dir / "speed.new").write_text(f"{factor}\n")
        (self.dir / "speed.new").replace(self.dir / "speed")

    def virtual_time(self):
        """Let sleep and usleep move the router's clock instead of waiting. The file "slept" lists the seconds."""
        self.speed(1)
        for name in ("sleep", "usleep"):
            (self.bin / name).write_text("""#!/opt/busybox/ash
exec 8>>"$AIRBOX_FAKES/clock"
flock 8
IFS='. ' read -r seconds hundredths rest <"$AIRBOX_PROC/uptime"
case ${0##*/} in
    sleep)
        # Longer than any wait that a test looks at: this is a file's time to live.
        [ "$1" -lt 600 ] || exec /opt/busybox/sleep "$1" 8>&-
        add=$(($1 * 100))
        echo "$1" >>"$AIRBOX_FAKES/slept";;
    *)
        read -r speed <"$AIRBOX_FAKES/speed"
        add=$(($1 / 10000 * speed));;
esac
total=$((seconds * 100 + ${hundredths#0} + add))
printf '%d.%02d 0.00\\n' $((total / 100)) $((total % 100)) >"$AIRBOX_PROC/uptime.sleep"
mv -f "$AIRBOX_PROC/uptime.sleep" "$AIRBOX_PROC/uptime"
exec /opt/busybox/usleep 5000
""")
            (self.bin / name).chmod(0o755)

    def slept(self):
        path = self.dir / "slept"
        return path.read_text().split() if path.exists() else []

    def service(self, *args, **kwargs):
        """Run airbox_service as the software center and cron do."""
        return self.sh('exec "$AIRBOX_ROOT/scripts/airbox_service" "$@"', *args, **kwargs)

    def phase(self):
        path = self.run_dir / "phase"
        return path.read_text().split("|")[0] if path.exists() else "stopped"

    def reason(self):
        return tuple((self.run_dir / "phase").read_text().rstrip("\n").split("|", 3)[2:])

    def reach(self, phase):
        self.until(lambda: self.phase() == phase, f"the phase {phase}")

    def core_calls(self, what):
        return len([call for call in self.calls("core") if call[0] == what])

    def processes(self):
        """The command lines of the plugin's processes."""
        found = []
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                line = path.read_bytes().replace(b"\0", b" ").decode(errors="replace")
                if str(self.root) in line and int(path.parent.name) != os.getpid():
                    found.append(line)
        return found

    def commands(self):
        """The command lines of everything that this test has started and that still runs."""
        found = []
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                line = path.read_bytes().replace(b"\0", b" ").decode(errors="replace")
                if str(self.dir) in line and int(path.parent.name) != os.getpid():
                    found.append(line)
        return found

    def start(self, code, *args, **kwargs):
        """Start CODE in a shell that has the plugin's library loaded."""
        prologue = 'export PATH="$AIRBOX_PATH"\n' if not self.loads_plugin else (
                    'for lib in lib store net core update; do [ ! -f "$AIRBOX_ROOT/scripts/airbox_$lib.sh" ] || '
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

    def until(self, condition, message="condition", timeout=120):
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
