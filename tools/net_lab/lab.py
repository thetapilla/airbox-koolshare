#!/usr/bin/env python3
"""One scenario on a router made of network namespaces: the real core, the plugin's own scripts, real packets.

    lan 192.168.50.100 --br0--\\
                               rt --eth0-- wan (the internet)
    guest 192.168.60.100 -br1-/

It runs inside the lab image; tools/smoke_net.py starts one container for each
scenario. The router has the firmware's versions of BusyBox and iptables, and
rules of the same shape as the firmware's.
"""
import base64
import collections
import contextlib
import hashlib
import http.server
import itertools
import json
import os
from pathlib import Path
import re
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests/router"))
import fakes

LAN, GUEST, ROUTER, ROUTER_GUEST = "192.168.50.100", "192.168.60.100", "192.168.50.1", "192.168.60.1"
WAN_IP, WAN_GATEWAY, PROXY = "192.0.2.2", "192.0.2.1", "198.51.100.10"
# www.example.net and its address are in no list of the example config; www.example.org and 203.0.113.50 are.
DIRECT, LISTED, LISTED_SITE, DNS = "93.184.216.34", "203.0.113.50", "142.250.1.1", "114.114.114.114"
# Fake addresses that a device brings along from a proxy of its own. Such proxies count from the first one, too.
STRAY = "198.18.0.2", "198.18.7.7"
# An address through which a device reaches itself, with the option loopback_address
LOOPBACK, LOOPBACK6 = "10.7.0.1", "fd07::1"
# The same for IPv6, which only the scenarios ipv6 and route have
LAN6, ROUTER6, WAN6, WAN_GATEWAY6 = "2600:1f00:50::100", "2600:1f00:50::1", "2600:1f00:1::2", "2600:1f00:1::1"
DIRECT6, LISTED6, REFUSED6 = "2606:2800:21f::34", "2620:0:2d0::50", "2607:f8b0:1::50"
# Where a server sends everything back
ECHO = 7
WORK, RUN, ROOT = Path("/tmp/lab"), Path("/var/run/airbox"), Path("/koolshare")
IPTABLES = "/opt/iptables/sbin"
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "AIRBOX_PATH": "/opt/firmware:/opt/busybox", "AIRBOX_FAKES": str(WORK)}
failures = []


def sh(command, ns="rt", check=True, text=None, timeout=60):
    result = subprocess.run(["ip", "netns", "exec", ns, "/bin/bash", "-c", command], env=ENV, input=text,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"[{ns}] {command}\n{result.stdout}")
    return result.stdout


def spawn(ns, *command):
    return subprocess.Popen(["ip", "netns", "exec", ns, *command], env=ENV, stdin=subprocess.DEVNULL,
                            stdout=open(WORK / f"{ns}-{Path(command[0]).name}.out", "a"), stderr=subprocess.STDOUT)


def until(condition, what, timeout=30):
    end = time.monotonic() + timeout
    while not (value := condition()):
        if time.monotonic() > end:
            raise RuntimeError(f"timed out waiting for {what}")
        time.sleep(0.1)
    return value


def expect(what, found, wanted):
    good = wanted(found) if callable(wanted) else found == wanted
    print(("ok    " if good else "FAIL  ") + what + ("" if good else f": {found!r}"), flush=True)
    if not good:
        failures.append(what)


# What runs in the peers' namespaces, as "lab.py serve ..." and so on. See HELPERS.

class Who(http.server.BaseHTTPRequestHandler):
    def body(self):
        return f"peer={self.client_address[0]}".encode()

    def do_GET(self):
        body = self.body()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Rules(Who):
    """A rule set with the listed sites. It comes as many seconds after the request as the file "delay" says."""
    def body(self):
        time.sleep(float((WORK / "delay").read_text()))
        return json.dumps({"version": 3, "rules": [{"domain_suffix": ["example.org"]}]}).encode()


def rules(port):
    socketserver.ThreadingTCPServer((PROXY, int(port)), Rules).serve_forever()


def serve(port, *addresses):
    """Tell every HTTP and UDP client which address it comes from."""
    def udp(address):
        server = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM)
        server.bind((address, int(port)))
        while True:
            _, peer = server.recvfrom(2048)
            # A packet that left the router with an address of the LAN cannot be answered.
            with contextlib.suppress(OSError):
                server.sendto(f"peer={peer[0]}".encode(), peer)
    for address in addresses:
        threading.Thread(target=udp, args=(address,), daemon=True).start()
    # http.server's own class looks its name up first, which takes long without a DNS server.
    class Server(socketserver.ThreadingTCPServer):
        address_family, allow_reuse_address = socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET, True

        def server_bind(self):
            if self.address_family == socket.AF_INET6:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            super().server_bind()
    Server(("::" if ":" in addresses[0] else "0.0.0.0", int(port)), Who).serve_forever()


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.request.sendall(f"peer={self.client_address[0]}\n".encode())
        with contextlib.suppress(OSError):
            while data := self.request.recv(2048):
                self.request.sendall(data)


def echo():
    """Tell every TCP client over both families which address it comes from, and then send back whatever it says."""
    class Server(socketserver.ThreadingTCPServer):
        address_family, allow_reuse_address, daemon_threads = socket.AF_INET6, True, True
    Server(("::", ECHO), Echo).serve_forever()


def talk(address, count):
    """Say COUNT words over one connection and print how many came back, how many of them late, and which address the server saw. One to three packets go in a row:
    with a strict change of the directions a counter in the connection's mark would show only every other value."""
    done, late, peer, end = 0, 0, "", time.monotonic() + 15
    with contextlib.suppress(OSError), socket.create_connection((address, ECHO), timeout=3) as client:
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        answers = client.makefile("rb")
        peer = answers.readline().decode().strip()
        while done < int(count) and time.monotonic() < end:
            began, words = time.monotonic(), 1 + done % 3
            for _ in range(words):
                client.sendall(b"x")
            if len(answers.read(words)) < words:
                break
            done, late = done + words, late + (time.monotonic() - began > 0.15)
    print(done, late, peer)


def volley(address, port, rounds, size):
    """Send SIZE packets in a row over one flow, ROUNDS times, and print the number of answers with each address in them."""
    client, answers = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM), collections.Counter()
    client.settimeout(1)
    for _ in range(int(rounds)):
        for _ in range(int(size)):
            client.sendto(b"x", (address, int(port)))
        with contextlib.suppress(OSError):
            for _ in range(int(size)):
                answers[client.recv(2048).decode()] += 1
    print(json.dumps(answers))


def ask(server, name, rounds, size):
    """Ask SERVER for the address of NAME over one socket, SIZE times in a row and that ROUNDS times, as resolvers do that ask for both families at once."""
    client, answers = socket.socket(socket.AF_INET6 if ":" in server else socket.AF_INET, socket.SOCK_DGRAM), collections.Counter()
    client.settimeout(1)
    client.connect((server, 53))
    question = b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + bytes([0, 0, 1, 0, 1])
    for _ in range(int(rounds)):
        for number in range(int(size)):
            client.send(bytes([0, number, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0]) + question)
        with contextlib.suppress(OSError):
            for _ in range(int(size)):
                answers["fake" if client.recv(2048)[-4:-2] == bytes([198, 19]) else "real"] += 1
    print(json.dumps(answers))


def stranger(address, port, other):
    """Answer the packets that come to ADDRESS from the address OTHER, as programs do that connect two devices."""
    asked_at, answers_from = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2))
    asked_at.bind((address, int(port)))
    answers_from.bind((other, int(port)))
    while True:
        peer = asked_at.recvfrom(2048)[1]
        answers_from.sendto(f"peer={peer[0]}".encode(), peer)


def packets(address, port, count, source):
    """Send COUNT packets over one flow, each after the answer to the one before, and print the answers."""
    client = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM)
    client.bind(("", int(source)))
    client.settimeout(1)
    answers = []
    for _ in range(int(count)):
        client.sendto(b"x", (address, int(port)))
        with contextlib.suppress(OSError):
            answers.append(client.recv(2048).decode())
    print(len(answers), *sorted(set(answers)))


def burst(address, port, count):
    """Open COUNT flows with one packet each."""
    for _ in range(int(count)):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.sendto(b"x", (address, int(port)))


# The router

def restore(table, rules):
    chains = {"nat": ["PREROUTING", "INPUT", "OUTPUT", "POSTROUTING"], "filter": ["INPUT", "FORWARD", "OUTPUT"],
              "mangle": ["PREROUTING", "INPUT", "FORWARD", "OUTPUT", "POSTROUTING"]}[table]
    text = "\n".join([f"*{table}", *(f":{chain} ACCEPT [0:0]" for chain in chains), *rules, "COMMIT", ""])
    sh(f"{IPTABLES}/iptables-restore", text=text)


def tailscale(tool="iptables"):
    """The rule that tailscaled puts first whenever it starts: the bits of a connection's mark that it takes for its own go to the packet."""
    rule = "PREROUTING {} -m conntrack --ctstate ESTABLISHED,RELATED -m connmark ! --mark 0x0/0xff0000 -j CONNMARK --restore-mark --nfmask 0xff0000 --ctmask 0xff0000"
    sh(f"{IPTABLES}/{tool} -t mangle -D {rule.format('')} 2>/dev/null; {IPTABLES}/{tool} -t mangle -I {rule.format(1)}")


# What AiProtection's engine does in this scenario: the number that it gives the flows, or 0 without it, and whether one of its features counts packets
engine = {"number": 0, "counts": True}


def engine_rules():
    """The engine, as rules for the table mangle. The mark of a forwarded connection keeps its low three bits and gets the flow's number above them. In a connection of
    the router itself the whole mark is a count: the engine looks no further at 0x14, and drops everything at 0x15. Only names that are asked at the router, and its answers,
    are looked into whatever the mark says. The number of a LAN device joins the count, and then 0x14 never comes. Without a feature that counts, it writes 0x80000014 each
    time. Rules cannot add, so a bit that is set hands the carry on to the next one."""
    if not engine["number"]:
        return []
    rules = [":ENGINE - [0:0]", f"-A FORWARD -j CONNMARK --set-xmark {engine['number'] << 3:#x}/0xfffffff8", "-A INPUT ! -i lo -j ENGINE", "-A OUTPUT ! -o lo -j ENGINE"]
    if not engine["counts"]:
        return rules + ["-A ENGINE -j CONNMARK --set-xmark 0x80000014/0xffffffff"]
    rules += [":COUNT - [0:0]", "-A ENGINE -i br+ -p udp -m udp --dport 53 -g COUNT", "-A ENGINE -o br+ -p udp -m udp --sport 53 -g COUNT",
              "-A ENGINE -m connmark --mark 0x14 -j RETURN", "-A ENGINE -m connmark --mark 0x15 -j DROP", "-A ENGINE -g COUNT",
              "-A COUNT -i br0 -j CONNMARK --set-xmark 0xc00000/0x3fc00000"]
    for number in range(22):
        bit = f"{1 << number:#x}"
        rules[0:0] = [f":SET{number} - [0:0]"]
        rules += [f"-A COUNT -m connmark --mark 0x0/{bit} -g SET{number}", f"-A COUNT -j CONNMARK --set-xmark 0x0/{bit}", f"-A SET{number} -j CONNMARK --set-xmark {bit}/{bit}"]
    return rules


def engine_first():
    """The engine sees a packet before the table does, so what the core puts first there comes second."""
    for tool in ("iptables", "ip6tables"):
        path = Path("/opt/firmware") / tool
        path.unlink()
        path.write_text(f"""#!/opt/busybox/ash
[ "$1" != -w ] || shift
case "$1 $2 $3 $4" in "-t mangle -I OUTPUT"|"-t mangle -I INPUT") chain=$4; shift 4; set -- -t mangle -I $chain 2 "$@";; esac
exec {IPTABLES}/{tool} "$@"
""")
        path.chmod(0o755)


def firewall(hook=False):
    """Rebuild the firewall as the firmware does: all of a table at once, and the plugins' hook before the last two."""
    sh("for d in /proc/sys/net/ipv4/conf/*; do case ${d##*/} in all) echo -1;; *) echo 1;; esac >$d/rp_filter; done")
    restore("nat", [":VSERVER - [0:0]", f"-A PREROUTING -d {WAN_IP}/32 -j VSERVER",
                    f"-A VSERVER -p udp -m udp --dport 5000 -j DNAT --to-destination {LAN}:5000",
                    f"-A POSTROUTING ! -s {WAN_IP}/32 -o eth0 -j MASQUERADE"])
    if hook:
        began = time.monotonic()
        sh("/koolshare/init.d/N98airbox.sh start_nat")
        expect("the firewall hook returns at once", time.monotonic() - began, lambda seconds: seconds < 1)
        time.sleep(1)
    restore("mangle", engine_rules())
    # Guests reach nothing on the router but its DNS server. The internet reaches the one service that the user has opened.
    restore("filter", ["-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT", "-A INPUT -m conntrack --ctstate INVALID -j DROP",
                       "-A INPUT -i br0 -j ACCEPT", "-A INPUT -i lo -j ACCEPT", "-A INPUT -i br1 -p udp -m udp --dport 53 -j ACCEPT",
                       f"-A INPUT -d {ROUTER}/32 -i br1 -j DROP", "-A INPUT -i br1 -m conntrack --ctstate NEW -j ACCEPT",
                       f"-A INPUT -i eth0 -p tcp -m tcp --dport {ECHO} -j ACCEPT", "-A INPUT -j DROP",
                       "-A FORWARD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT", "-A FORWARD -m conntrack --ctstate INVALID -j DROP",
                       "-A FORWARD -m conntrack --ctstate DNAT -j ACCEPT", "-A FORWARD -i br1 -o eth0 -j ACCEPT", "-A FORWARD -i br0 -j ACCEPT",
                       "-A FORWARD -j DROP"])


def flush_rules():
    """What the firmware does to the policy rules when it sets up its routes."""
    sh("ip rule flush; ip rule add from all lookup main pref 32766; ip rule add from all lookup default pref 32767")


def config(marks=True, install=True, **extra):
    """The example config, with a proxy and a DNS server that exist in the lab."""
    value = json.loads(re.sub(r"(?m)(^|\s)//.*$", "", (REPO / "tests/example.jsonc").read_text()))
    value["outbounds"][1] = {"type": "socks", "tag": "proxy", "server": PROXY, "server_port": 1080}
    value["dns"]["servers"][0] = {"type": "udp", "tag": "cn", "server": DNS}
    if not marks:
        for name in ("input", "output", "reset"):
            del value["inbounds"][0][f"auto_redirect_{name}_mark"]
    value["inbounds"][0].update(extra.get("tun", {}))
    value["inbounds"] += extra.get("inbounds", [])
    value["route"]["rules"][1:1] = extra.get("rules", [])
    value["route"]["rule_set"] += extra.get("rule_sets", [])
    if "remote" in extra:
        value["route"]["rule_set"][0] = {"type": "remote", "tag": "proxy-domains", "format": "source", "url": extra["remote"]}
        value["http_clients"], value["route"]["default_http_client"] = [{"tag": "http"}], "http"
        # Without the cache file it is fetched again with every start.
        del value["experimental"]
        value["log"]["level"] = extra["level"]
    if not install:
        return json.dumps(value, indent=1)
    folder = ROOT / "configs/airbox"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "example.jsonc").write_text(json.dumps(value, indent=1))
    (folder / ".active").write_text("example.jsonc\n")


def build(dpi=0, counts=True, plugin=True):
    engine.update(number=dpi, counts=counts)
    WORK.mkdir()
    for path in ("/proc/sys",):
        subprocess.run(["mount", "-o", "remount,rw", path], check=True)
    for ns in ("lan", "guest", "rt", "wan"):
        subprocess.run(["ip", "netns", "add", ns], check=True)
        sh("ip link set lo up", ns)
    for near, far in (("br0", "lan"), ("br1", "guest"), ("eth0", "wan")):
        subprocess.run(["ip", "link", "add", near, "netns", "rt", "type", "veth", "peer", "name", "eth0", "netns", far], check=True)
    sh(f"ip addr add {LAN}/24 dev eth0; ip link set eth0 up; ip route add default via {ROUTER}", "lan")
    sh(f"ip addr add {GUEST}/24 dev eth0; ip link set eth0 up; ip route add default via {ROUTER_GUEST}", "guest")
    sh(f"ip addr add {ROUTER}/24 dev br0; ip addr add {ROUTER_GUEST}/24 dev br1; ip addr add {WAN_IP}/24 dev eth0; "
       f"for i in br0 br1 eth0; do ip link set $i up; done; ip route add default via {WAN_GATEWAY}; echo 1 >/proc/sys/net/ipv4/ip_forward; "
       "echo 0 >/proc/sys/net/ipv6/conf/all/forwarding")
    sh(f"ip addr add {WAN_GATEWAY}/24 dev eth0; ip link set eth0 up; " + "".join(f"ip addr add {a}/32 dev lo; " for a in (DIRECT, LISTED, LISTED_SITE, DNS, PROXY, *STRAY)), "wan")

    firmware = Path("/opt/firmware")
    for name in ("cru", "dbus", "logger", "modprobe", "nvram"):
        fakes.install(firmware / name)
    for name, target in (("iptables", f"{IPTABLES}/iptables"), ("ip6tables", f"{IPTABLES}/ip6tables"), ("ip", "/usr/sbin/ip"), ("curl", "/usr/bin/curl")):
        (firmware / name).symlink_to(target)
    if dpi:
        engine_first()
    (WORK / "nvram.json").write_text(json.dumps({"wan0_state_t": "2", "ntp_ready": "1", "ipv6_service": "disabled"}))
    (WORK / "dbus.json").write_text(json.dumps({"airbox_enable": "1"}))
    if plugin:
        ROOT.mkdir()
        for folder in ("scripts", "init.d"):
            (ROOT / folder).symlink_to(REPO / "plugin" / folder)
        (ROOT / "airbox/core").mkdir(parents=True)
        (ROOT / "airbox/core/sing-box").symlink_to("/core/sing-box")
    else:
        for folder in ("scripts", "init.d", "webs", "res", "configs", "bin"):
            (ROOT / folder).mkdir(parents=True)
    RUN.parent.mkdir(parents=True, exist_ok=True)

    me = [sys.executable, __file__]
    spawn("wan", *me, "serve", "80", DIRECT, LISTED)
    spawn("wan", *me, "stranger", LISTED, "9000", LISTED_SITE)
    spawn("lan", *me, "serve", "5000", LAN)
    spawn("guest", *me, "serve", "80", GUEST)
    spawn("rt", *me, "serve", "8080", ROUTER)
    for ns in ("wan", "rt"):
        spawn(ns, *me, "echo")
    spawn("wan", "dnsmasq", "-k", "--no-resolv", "--no-hosts", f"--listen-address={DNS}", "--bind-interfaces", "--user=root", "--pid-file=",
          f"--address=/www.example.net/{DIRECT}", f"--address=/www.example.org/{LISTED_SITE}")
    spawn("rt", "dnsmasq", "-k", "--no-resolv", "--no-hosts", "--interface=br0", "--interface=br1", "--cache-size=0", "--user=root", "--pid-file=", f"--server={DNS}")
    (WORK / "proxy.json").write_text(json.dumps({
        "log": {"level": "error"}, "dns": {"servers": [{"type": "hosts", "tag": "hosts", "predefined": {"www.example.org": LISTED_SITE}}]},
        "inbounds": [{"type": "mixed", "listen": PROXY, "listen_port": 1080}], "outbounds": [{"type": "direct", "inet4_bind_address": PROXY}],
        "route": {"default_domain_resolver": "hosts"}}))
    spawn("wan", "/core/sing-box", "run", "-D", str(WORK), "-c", str(WORK / "proxy.json"))
    firewall()
    if plugin:
        config()
    until(lambda: not sh("ip -6 addr show tentative"), "the IPv6 addresses")
    # All of it has to work before the core starts, so that a later failure is the plugin's.
    for what, probe in (("the internet", lambda: web("www.example.net") == "direct" and web("www.example.org", "guest") == "direct"),
                        ("UDP", lambda: flow(DIRECT) == (1, "direct") and flow(LISTED) == (1, "direct")),
                        ("the forwarded port", lambda: flow(WAN_IP, 1, "wan", 5000) == (1, f"peer={WAN_GATEWAY}")),
                        ("the router's page", lambda: tcp(ROUTER, port=8080) == f"peer={LAN}"),
                        ("the guest network", lambda: tcp(GUEST) == f"peer={LAN}"),
                        ("the proxy", lambda: "peer=" in sh(f"curl -s --max-time 1 -x socks5h://{PROXY}:1080 http://www.example.org/", "wan", check=False))):
        until(probe, what)


# What the devices see

# The kernel sends a question from a port that was used a moment ago the way of the one before, whatever the rules say now.
unused = itertools.count(10000)


def way(answer):
    # A server that serves both families sees IPv4 addresses inside of IPv6 ones.
    answer = answer.strip().replace("=::ffff:", "=")
    return {f"peer={PROXY}": "proxy", f"peer={LISTED6}": "proxy", f"peer={WAN_IP}": "direct", f"peer={LAN6}": "direct", f"peer={WAN6}": "direct"}.get(answer, answer or "nothing")


def web(name, ns="lan"):
    """Look a name up at the router and open the site, as a browser does."""
    server = {"lan": ROUTER, "guest": ROUTER_GUEST}[ns]
    address = sh(f"dig -b 0.0.0.0#{next(unused)} +short +time=1 +tries=1 @{server} {name} A | head -n 1", ns, check=False).strip()
    return way(sh(f"curl -s --max-time 3 --resolve {name}:80:{address} http://{name}/", ns, check=False)) if re.fullmatch(r"[\d.]+", address) else "no address"


def tcp(address, ns="lan", port=80):
    return way(sh(f"curl -s -g --max-time 3 http://{f'[{address}]' if ':' in address else address}:{port}/", ns, check=False))


def flow(address, count=1, ns="lan", port=80, source=0):
    """The number of answers to COUNT packets of one UDP flow, and the way that they took. With a SOURCE port it can go on later."""
    number, _, peers = sh(f"{sys.executable} {__file__} packets {address} {port} {count} {source or next(unused)}", ns).strip().partition(" ")
    return int(number), way(peers)


def lasting(address, ns="lan", count=6000):
    """Which way a long connection takes, or how it failed: this many packets make any counter in its mark go round."""
    done, late, peer = sh(f"{sys.executable} {__file__} talk {address} {count}", ns).rstrip("\n").split(" ", 2)
    return way(peer) if int(done) >= count and int(late) <= 2 else f"{way(peer)}, {done} of {count} answers, {late} of them late"


def volleys(address, ns="lan", port=80, rounds=10, size=5):
    """Which ways the packets of one flow take when several follow each other at once"""
    found = json.loads(sh(f"{sys.executable} {__file__} volley {address} {port} {rounds} {size}", ns))
    return {way(peer): number for peer, number in found.items()}


def stays_blocked(address, port, source, ns="lan"):
    """AiProtection finds something in the second packet of a flow to the router: it drops the packet, and by the mark that it writes all that follow."""
    tool = "ip6tables" if ":" in address else "iptables"
    finds = f"INPUT -p udp --dport {port} -j CONNMARK --set-xmark 0x15/0xffffffff"
    before = flow(address, 1, ns, port, source)[0]
    sh(f"{IPTABLES}/{tool} -t mangle -I {finds}")
    found = flow(address, 1, ns, port, source)[0]
    sh(f"{IPTABLES}/{tool} -t mangle -D {finds}")
    return before, found, flow(address, 3, ns, port, source)[0]


def asked():
    """How many packets the kernel has handed to the core for a decision."""
    rows = [line.split() for line in sh("cat /proc/net/netfilter/nfnetlink_queue").splitlines()]
    return next((int(row[7]) for row in rows if row[0] == "100"), 0)


def tunnelled():
    """How many packets the tun has seen. A page or a flow that takes it needs ten and more. The kernel sends one of its own now and then: it looks for IPv6 routers there."""
    return sum(map(int, sh("cat /sys/class/net/tun0/statistics/rx_packets /sys/class/net/tun0/statistics/tx_packets").split()))


# The plugin

def service(*args):
    return sh("/koolshare/scripts/airbox_service " + " ".join(args))


def phase():
    path = RUN / "phase"
    return path.read_text().split("|")[0] if path.exists() else "stopped"


def core():
    return int((RUN / "core").read_text())


def freeze():
    """Make the core hang. On a busy machine its threads go on for a moment after the signal."""
    os.kill(core(), signal.SIGSTOP)

    def still():
        # A thread may just have ended.
        with contextlib.suppress(OSError):
            return all(path.read_text().rsplit(") ", 1)[1][0] == "T" for path in Path(f"/proc/{core()}/task").glob("*/stat"))
    until(still, "the core to stand still")


def start():
    service("start")
    until(lambda: phase() in ("running", "gaveup"), "the start")
    expect("the core runs", phase(), "running")
    # What the wrapper has noted and what the plugin finds have to agree, or each start would be followed by a reload.
    expect("all of its rules are found", "disturbed" in (RUN / "hooks").read_text(), False)


def jumps():
    lines = [line for tool in ("iptables", "ip6tables") for table in ("nat", "mangle", "filter")
             for line in sh(f"{IPTABLES}/{tool} -t {table} -S", check=False).splitlines() if re.match(r"-A (?!sing-box).* -j sing-box-", line)]
    return lines


def processes():
    """What runs of the plugin, its core and its scripts. There is no ps in the lab."""
    lines = []
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            lines.append(path.read_bytes().replace(b"\0", b" ").decode(errors="replace").strip())
    return sorted(line for line in lines if re.search(r"/koolshare/(scripts/airbox_|airbox/core/)", line))


def state():
    """Everything in the network that a stopped plugin must leave as it was."""
    found = {f"{tool} {table}": sh(f"{IPTABLES}/{tool} -t {table} -S", check=False) for tool in ("iptables", "ip6tables") for table in ("nat", "mangle", "filter", "raw")}
    for name, command in (("rules", "ip rule"), ("rules6", "ip -6 rule"), ("routes", "ip route show table all | sort"), ("routes6", "ip -6 route show table all | sort"),
                          ("links", "ls /sys/class/net"),
                          ("parameters", "grep -H . /proc/sys/net/ipv4/ip_forward /proc/sys/net/ipv4/conf/*/rp_filter /proc/sys/net/ipv6/conf/*/{forwarding,accept_ra}")):
        found[name] = sh(command)
    if empty := [name for name, listing in found.items() if "tables" in name and "-P " not in listing]:
        raise RuntimeError(f"cannot list {empty}")
    return {**found, "processes": "\n".join(processes())}


def same_state(before, what, retrying=False):
    after = state()
    if retrying:
        # The guard waits for the next attempt. Nothing else may be there.
        before = {**before, "processes": "/bin/sh /koolshare/scripts/airbox_service run boot"}
    for name in before:
        old, new = before[name].splitlines(), after[name].splitlines()
        changes = [f"-{line}" for line in old if line not in new] + [f"+{line}" for line in new if line not in old]
        expect(f"{what}: {name} as before", changes or old == new, True)


def works(what):
    expect(f"{what}: listed sites take the proxy", (web("www.example.org"), tcp(LISTED), flow(LISTED, 5)), ("proxy", "proxy", (5, "proxy")))
    expect(f"{what}: others go direct", (web("www.example.net"), tcp(DIRECT), flow(DIRECT, 5)), ("direct", "direct", (5, "direct")))


def loaded():
    """Whether the core is done with its rules, as far as its log level lets it say so. A flow that begins before that may lose a packet."""
    return (RUN / "started").exists() or "quiet" in (RUN / "plan").read_text().split()


def recovers(what, timeout=40):
    began = time.monotonic()
    until(lambda: phase() == "running" and loaded() and web("www.example.org") == "proxy" and flow(LISTED) == (1, "proxy"), f"{what}: the proxy to come back", timeout)
    print(f"      {what}: back after {time.monotonic() - began:.1f} s", flush=True)
    works(what)


# Scenarios

def example():
    """The example config does what it says, and only for the LAN."""
    build()
    start()
    works("example")
    before = asked(), tunnelled(), (RUN / "log").read_text().count(DIRECT)
    expect("a direct site opens", tcp(DIRECT), "direct")
    expect("a direct connection asks the core once", asked() - before[0], 1)
    expect("it does not go through the tun", tunnelled() - before[1], lambda packets: packets < 5)
    expect("the core does not see the connection", (RUN / "log").read_text().count(DIRECT) - before[2], 0)
    expect("a device with a DNS server of its own gets the core's answers", sh(f"dig +short +time=2 +tries=1 @{DNS} www.example.org A", "lan", check=False).strip(), lambda found: found.startswith("198.19."))
    expect("fake addresses from another proxy are not taken for the core's own", [*map(tcp, STRAY), (RUN / "log").read_text().count("missing fakeip record")], ["direct", "direct", 0])
    expect("the guest network goes direct", (web("www.example.org", "guest"), tcp(LISTED, "guest"), flow(LISTED, ns="guest")), ("direct", "direct", (1, "direct")))
    expect("the router itself goes direct", (tcp(LISTED, "rt"), flow(LISTED, ns="rt")), ("direct", (1, "direct")))
    expect("the router's page opens", tcp(ROUTER, port=8080), f"peer={LAN}")
    expect("devices reach the other networks", tcp(GUEST), f"peer={LAN}")


def udp_flows(what):
    before = asked()
    expect(f"{what}: 20 packets of a direct flow are answered", flow(DIRECT, 20), (20, "direct"))
    expect(f"{what}: the core is asked once for them", asked() - before, 1)
    expect(f"{what}: port forwarding answers 10 of 10", flow(WAN_IP, 10, "wan", 5000), (10, f"peer={WAN_GATEWAY}"))


def start_amid_flows():
    """A start while devices have flows open: the core decides about them, too, and each one goes on. One that takes another way may lose a packet."""
    for address in (LISTED, DIRECT):
        expect(f"before the start a flow to {address} goes direct", flow(address, 5, source=4000), (5, "direct"))
    start()
    for address, ways in ((LISTED, ((4, "proxy"), (5, "proxy"))), (DIRECT, ((5, "direct"),))):
        before = asked()
        expect(f"after the start the flow to {address} goes on", flow(address, 5, source=4000), lambda found: found in ways)
        expect("the core was asked about it once or twice", asked() - before, lambda times: times in (1, 2))


def udp_direct():
    """Direct UDP stays in the kernel, and forwarded ports keep working."""
    build()
    start_amid_flows()
    udp_flows("udp")


def dpi():
    """The same with AiProtection's engine, which takes over most bits of the connection marks."""
    build(dpi=715)
    config(marks=False)
    start()
    before = asked()
    answered, lost = flow(DIRECT, 20)[0], 10 - flow(WAN_IP, 10, "wan", 5000)[0]
    expect("the lab shows the conflict without the three marks", (answered, asked() - before > 2 or lost > 0), (20, True))
    service("stop")
    config()
    start()
    udp_flows("with the three marks")
    works("with the three marks")
    expect("long connections, also to the router itself", (lasting(LISTED), lasting(DIRECT), lasting(ROUTER)), ("proxy", "direct", f"peer={LAN}"))
    expect("a flow to the router that AiProtection has blocked stays blocked", stays_blocked(ROUTER, 8080, 4500), (1, 0, 0))


def marks():
    """After some thousand flows AiProtection's numbers reach the bits that Tailscale uses."""
    build(dpi=11000)
    tailscale()
    start_amid_flows()
    works("started after Tailscale")
    tailscale()
    works("Tailscale started again")
    firewall(hook=True)
    tailscale()
    recovers("a rebuilt firewall")


def dual():
    """Give the lab IPv6: the router lets devices out, and lets in what is meant for one of them. The proxy, too, sends IPv6 on."""
    v6 = f"{IPTABLES}/ip6tables"
    sh(f"ip addr add {LAN6}/64 dev eth0 nodad; ip -6 route add default via {ROUTER6}", "lan")
    sh(f"ip addr add {ROUTER6}/64 dev br0 nodad; ip addr add {WAN6}/64 dev eth0 nodad; ip -6 route add default via {WAN_GATEWAY6}; echo 1 >/proc/sys/net/ipv6/conf/all/forwarding; "
       f"{v6} -P FORWARD DROP; {v6} -A FORWARD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT; {v6} -A FORWARD -m conntrack --ctstate INVALID -j DROP; "
       f"{v6} -A FORWARD -d {LAN6} -p tcp --dport 5000 -j ACCEPT; {v6} -A FORWARD -i br0 -o eth0 -j ACCEPT; {v6} -A FORWARD -j DROP; "
       f"{v6} -A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT; {v6} -A INPUT -i br0 -j ACCEPT; {v6} -A INPUT -i lo -j ACCEPT; {v6} -A INPUT -p ipv6-icmp -j ACCEPT; "
       f"{v6} -A INPUT -i eth0 -p tcp --dport {ECHO} -j ACCEPT; {v6} -A INPUT -j DROP")
    if engine["number"]:
        sh(f"{v6}-restore --noflush", text="\n".join(["*mangle", *engine_rules(), "COMMIT", ""]))
    # The kernel answers from the address that it was asked at only when the proxy has none of its own.
    sh(f"ip addr add {WAN_GATEWAY6}/64 dev eth0 nodad; ip -6 route add {LAN6}/64 via {WAN6}; " + "".join(f"ip addr add {a}/128 dev lo nodad; " for a in (DIRECT6, LISTED6, REFUSED6)), "wan")
    spawn("wan", sys.executable, __file__, "serve", "8000", DIRECT6, LISTED6, REFUSED6)
    spawn("lan", sys.executable, __file__, "serve", "5000", LAN6)
    until(lambda: all((tcp(a, port=8000), flow(a, port=8000)) == ("direct", (1, "direct")) for a in (DIRECT6, LISTED6, REFUSED6)), "IPv6 without the core")
    # The modprobe of the lab loads nothing. The kernel loads what the core will need when a rule asks for it.
    sh(f"{v6} -t mangle -N load; {v6} -t mangle -A load -p tcp -j TPROXY --on-port 1; {v6} -t mangle -F load; {v6} -t mangle -X load")


TUN6 = {"address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"]}


SPLIT6 = [{"ip_cidr": [f"{LISTED6}/48"], "outbound": "proxy"}, {"ip_cidr": [f"{REFUSED6}/48"], "action": "reject"}]


def ipv6(**options):
    """A tun with IPv6 addresses, too: some sites take the proxy, some stay direct, others are refused. Whoever connects to a device from outside
    gets its answers, and names asked at the router's IPv6 addresses get the core's."""
    build(**options)
    dual()
    before = state()
    config(tun=TUN6, rules=SPLIT6)
    start()
    works("with IPv6")
    count, through = asked(), tunnelled()
    expect("a direct site over IPv6 stays in the kernel", (tcp(DIRECT6, port=8000), flow(DIRECT6, 5, port=8000), asked() - count, tunnelled() - through < 5), ("direct", (5, "direct"), 2, True))
    expect("a listed one takes the proxy", (tcp(LISTED6, port=8000), flow(LISTED6, 5, port=8000)), ("proxy", (5, "proxy")))
    expect("a refused one is not reached", (tcp(REFUSED6, port=8000), flow(REFUSED6, port=8000)), ("nothing", (0, "nothing")))
    expect("a connection from outside gets the device's answers", sh(f"curl -s -g --max-time 3 --interface {REFUSED6} http://[{LAN6}]:5000/", "wan", check=False), f"peer={REFUSED6}")
    link_local = re.search(r"fe80[\da-f:]+", sh("ip -6 -o addr show dev br0 scope link")).group()
    for what, server in (("global", ROUTER6), ("link-local", f"{link_local}%eth0")):
        expect(f"a name asked at the router's {what} address gets the core's answer", sh(f"dig +short +time=2 +tries=1 @{server} www.example.org A", "lan", check=False).strip(),
               lambda found: found.startswith("198.19."))
    for rounds, size in ((20, 1), (10, 3)):
        expect(f"so do {size} in a row over one socket, {rounds} times", json.loads(sh(f"{sys.executable} {__file__} ask {ROUTER6} www.example.org {rounds} {size}", "lan")), {"fake": rounds * size})
    expect("long connections through the proxy and directly", (lasting(LISTED6), lasting(DIRECT6)), ("proxy", "direct"))
    # The same address as a direct site sees: the lab's IPv6 has no NAT.
    expect("long connections to the router itself, from a device and from outside", (lasting(ROUTER6), lasting(WAN6, "wan")), ("direct", f"peer={WAN_GATEWAY6}"))
    if engine["number"] and engine["counts"]:
        spawn("rt", sys.executable, __file__, "serve", "8081", ROUTER6)
        until(lambda: flow(ROUTER6, port=8081)[0], "the service of the router")
        expect("a flow to the router that AiProtection has blocked stays blocked", stays_blocked(ROUTER6, 8081, 4500), (1, 0, 0))
    # The core has a port of its own for the connections that it takes over. Nobody may use it, but a site may have the same.
    port = re.search(r"--on-port (\d+)", sh(f"{IPTABLES}/ip6tables -t mangle -S sing-box-prerouting-tproxy"))[1]
    spawn("wan", sys.executable, __file__, "serve", port, LISTED6)
    until(lambda: tcp(LISTED6, "wan", port) != "nothing", "the site with this port")
    expect("the core's own port is open for a site and closed for a device", (tcp(LISTED6, port=port), tcp(ROUTER6, port=port)), ("proxy", "nothing"))
    service("stop")
    same_state(before, "stopped")


def ipv6_dpi():
    """The same with AiProtection, which counts in the marks of all connections that end on the router: those to its own services, those that the core takes over, and DNS."""
    ipv6(dpi=715)


def ipv6_idle():
    """The same when its engine is there for something else, and counts nothing."""
    ipv6(dpi=715, counts=False)


def ipv6_off():
    """While the firmware's IPv6 is off, a tun cannot have an IPv6 address: the plugin says so and does not try. When the firmware only restarts its network, the core gets another chance."""
    build()

    def switch(off):
        sh(f"for i in all default lo; do echo {off:d} >/proc/sys/net/ipv6/conf/$i/disable_ipv6; done; "
           f"for i in INPUT OUTPUT FORWARD; do {IPTABLES}/ip6tables -P $i {'DROP' if off else 'ACCEPT'}; done")
    switch(True)
    before = state()
    config(tun=TUN6)
    service("start")
    until(lambda: phase() in ("gaveup", "retrying", "running"), "the outcome")
    expect("the reason is told", (RUN / "phase").read_text().rstrip("\n").split("|")[::2], ["gaveup", "ipv6"])
    expect("the core has not been tried", "FATAL" in (RUN / "log").read_text(), False)
    same_state(before, "given up")
    config()
    start()
    works("IPv4 alone")
    service("stop")
    same_state(before, "stopped")
    (WORK / "nvram.json").write_text(json.dumps({"wan0_state_t": "2", "ntp_ready": "1", "ipv6_service": "dhcp6"}))
    config(tun=TUN6)
    service("start")
    until(lambda: phase() in ("gaveup", "retrying", "running"), "the first attempt")
    expect("the lab shows what the kernel says then", (RUN / "phase").read_text(), lambda text: text.startswith("retrying|") and "permission denied" in text)
    switch(False)
    recovers("once IPv6 is back")
    service("stop")


def router(**options):
    """The core covers the router itself and the guest network, too, over both families. Nobody else's connection to or from the router suffers."""
    build(**options)
    dual()
    before = state()
    config(tun={**TUN6, "include_interface": ["br0", "br1", "lo"], "loopback_address": [LOOPBACK, LOOPBACK6]}, rules=SPLIT6)
    start()
    works("devices")
    # Out of the tun and into the router: the answers have to go back there.
    for family, address in ((4, LOOPBACK), (6, LOOPBACK6)):
        expect(f"IPv{family}: the router and a device connect to themselves", (lasting(address, "rt"), tcp(address, port=5000)), (f"peer={address}",) * 2)
    expect("guests are covered as well", (web("www.example.org", "guest"), web("www.example.net", "guest"), tcp(LISTED, "guest")), ("proxy", "direct", "proxy"))
    # Without a feature that counts, the engine writes over the marks each time, and nothing tells the router's own connection over IPv6 that the core has taken over.
    known = engine["counts"]
    for family, listed, direct, own, port in ((4, LISTED, DIRECT, ROUTER, 80), (6, LISTED6, DIRECT6, ROUTER6, 8000)):
        if known or family == 4:
            expect(f"IPv{family}: a long connection of the router takes the proxy", lasting(listed, "rt"), "proxy")
        expect(f"IPv{family}: long ones to a direct site, from the router and from a device", (lasting(direct, "rt"), lasting(direct)), ("direct", "direct"))
        expect(f"IPv{family}: one of a device through the proxy", lasting(listed), "proxy")
        expect(f"IPv{family}: long ones to the router, from a device and from outside", (lasting(own), lasting(WAN_IP if family == 4 else WAN6, "wan")),
               (f"peer={LAN}" if family == 4 else "direct", f"peer={WAN_GATEWAY if family == 4 else WAN_GATEWAY6}"))
        for ns, who in (("rt", "the router"), ("lan", "a device")):
            for address, wanted in ((listed, "proxy"), (direct, "direct")):
                count, found = asked(), volleys(address, ns, port, 40, 10)
                # The packets of the first volley may all come before the answer. Without the marks each one asks.
                expect(f"IPv{family}: 400 packets of {who} in volleys, {wanted}", (found, asked() - count <= (10 if known or ns == "lan" else 400)), ({wanted: 400}, True))
    service("stop")
    same_state(before, "stopped")


def router_dpi():
    """The same with AiProtection, whose count is in the marks of the router's own connections."""
    router(dpi=11000)


def router_idle():
    """The same when its engine counts nothing."""
    router(dpi=11000, counts=False)


def leaving():
    """No packet leaves with the core's mark: the network drivers choose the queue of the port by it. The firmware's own rules for the way out come after that."""
    build(dpi=11000)
    dual()
    for tool in ("iptables", "ip6tables"):
        tailscale(tool)
    before = state()
    config(tun=TUN6, rules=SPLIT6)
    start()

    def every():
        expect("both ways work", (tcp(DIRECT), flow(DIRECT, 20), tcp(LISTED), flow(LISTED, 20), flow(DIRECT6, 20, port=8000), flow(LISTED6, 20, port=8000), flow(WAN_IP, 20, "wan", 5000)),
               ("direct", (20, "direct"), "proxy", (20, "proxy"), (20, "direct"), (20, "proxy"), (20, f"peer={WAN_GATEWAY}")))

    def count(traffic=every):
        """Which marks the packets have at the very end"""
        for tool in ("iptables", "ip6tables"):
            sh(f"{IPTABLES}/{tool} -t mangle -N PORT; " + "; ".join(f"{IPTABLES}/{tool} -t mangle -A PORT -m mark --mark {queue}/0x7" for queue in range(8))
               + f"; {IPTABLES}/{tool} -t mangle -A POSTROUTING ! -o tun0 -j PORT")
        traffic()
        found = {queue: 0 for queue in range(8)}
        for tool in ("iptables", "ip6tables"):
            for packets, queue in re.findall(r"^ *(\d+) .* mark match 0x(\d)/0x7", sh(f"{IPTABLES}/{tool} -t mangle -nvxL PORT"), re.M):
                found[int(queue)] += int(packets)
            sh(f"{IPTABLES}/{tool} -t mangle -D POSTROUTING ! -o tun0 -j PORT; {IPTABLES}/{tool} -t mangle -F PORT; {IPTABLES}/{tool} -t mangle -X PORT")
        return {queue for queue in found if found[queue]}
    expect("every packet takes the first queue", count(), {0})
    # As when the firmware sets up a QoS of its own
    sh(f"{IPTABLES}/iptables -t mangle -F POSTROUTING")
    expect("the lab shows what the rule is for", count(), {0, 4})
    service("watch")
    expect("the minute task brings it back", count(), {0})

    def during(change):
        """Which marks the packets have while flows go on through CHANGE"""
        flows = [spawn("lan", sys.executable, __file__, "packets", address, port, "1000000", "0") for address, port in ((DIRECT, "80"), (LISTED, "80"), (DIRECT6, "8000"))]
        time.sleep(0.5)
        found = count(change)
        for each in flows:
            each.kill()
            each.wait()
        return found

    def crashes():
        os.kill(core(), signal.SIGKILL)
        until(lambda: phase() == "retrying", "the crash to be noticed")
        until(lambda: phase() == "running", "the next start")
    # The tun goes with the core. Until the rules are gone, a flow through the proxy leaves straight away, with the other mark.
    expect("direct packets take the first queue while the core crashes and starts again", during(crashes) - {3}, {0})
    expect("all packets do while it stops", during(lambda: service("stop")), {0})
    same_state(before, "stopped")
    expect("and while it starts", during(start), {0})
    service("stop")
    same_state(before, "stopped again")
    # The core's own connections have its mark over IPv6 also when the tun has no address there.
    config(inbounds=[{"type": "mixed", "listen": "127.0.0.1", "listen_port": 2080}])
    start()

    def own():
        expect("the core opens a site over IPv6 itself", way(sh(f"curl -s -g --max-time 3 -x http://127.0.0.1:2080 http://[{DIRECT6}]:8000/", check=False)), "direct")
    expect("what the core sends itself takes the first queue", count(own), {0})
    sh(f"{IPTABLES}/ip6tables -t mangle -F POSTROUTING")
    expect("the lab shows what the rule is for there", count(own), {0, 4})
    service("stop")


def qos():
    """The firmware's traditional QoS keeps a class in the low three bits of the marks. With the core's marks higher up both work."""
    build()
    classes = {8100 + number: number for number in range(1, 6)}
    # What its rc writes for a WAN with DHCP: the packet gets the class that the connection has, and a connection without one gets it now.
    rules = [":CLASSES - [0:0]", "-A CLASSES -j CONNMARK --restore-mark --mask 0x7", "-A CLASSES -m connmark ! --mark 0x0/0x10 -j RETURN",
             "-A CLASSES -s 192.168.50.0/24 -d 192.168.50.0/24 -j CONNMARK --set-mark 0x16/0x17", "-A CLASSES -s 192.168.50.0/24 -d 192.168.50.0/24 -j RETURN"]
    for port, number in classes.items():
        for protocol in ("tcp", "udp"):
            rules += [f"-A CLASSES -p {protocol} -m {protocol} --dport {port} -j {action}" for action in (f"CONNMARK --set-mark {0x10 | number:#x}/0x17", "RETURN")]
    rules += ["-A CLASSES -j CONNMARK --set-mark 0x14/0x17", "-A POSTROUTING -o br0 -j CLASSES", "-A POSTROUTING -o eth0 -j CLASSES", "-A PREROUTING -i eth0 -j CONNMARK --restore-mark --mask 0x7",
              ":COUNT - [0:0]", *(f"-A COUNT -m mark --mark {number}/0x3f" for number in range(1, 6)), "-A POSTROUTING -o eth0 -j COUNT"]
    sh(f"{IPTABLES}/iptables-restore --noflush", text="\n".join(["*mangle", *rules, "COMMIT", ""]))
    for port in classes:
        spawn("wan", sys.executable, __file__, "serve", str(port), DIRECT, LISTED)
    until(lambda: all(tcp(DIRECT, port=port) == "direct" for port in classes), "the servers")
    before = state()

    def used():
        return {int(number): int(packets) for packets, number in re.findall(r"^ *(\d+) .* mark match 0x(\d)/0x3f", sh(f"{IPTABLES}/iptables -t mangle -nvxL COUNT"), re.M)}

    def ways():
        found = {}
        for port, number in classes.items():
            others = tcp(DIRECT, port=port), tcp(LISTED, port=port), flow(LISTED, 8, port=port)
            count = used()
            # The firmware's own first packet of a flow may have no class yet.
            found[number] = (*others, flow(DIRECT, 8, port=port), used()[number] - count[number] >= 7)
        return found
    whole = {number: ("direct", "proxy", (8, "proxy"), (8, "direct"), True) for number in classes.values()}
    config()
    start()
    expect("the lab shows the conflict with the marks of the example", ways() != whole, True)
    service("stop")
    config(tun={f"auto_redirect_{name}_mark": mark for name, mark in (("input", "0x3000"), ("output", "0x4000"), ("reset", "0x5000"))})
    start()
    works("with marks higher up")
    expect("every class works and reaches the shaping", ways(), whole)
    expect("so do forwarded ports", flow(WAN_IP, 10, "wan", 5000), (10, f"peer={WAN_GATEWAY}"))
    service("stop")
    same_state(before, "stopped")


def out_of_the_tun():
    """The two ways in which the core sends a device something that no flow of it has asked for."""
    return flow(LISTED, 3, port=9000), tcp(LOOPBACK, port=5000)


def forward():
    """The firmware drops new flows that it does not know. What the core sends to a device passes all the same, and what the firmware forbids stays forbidden."""
    build(dpi=11000)
    tailscale()
    before = state()
    config(tun={"loopback_address": LOOPBACK})
    start()
    works("forward")
    passes = (3, "proxy"), f"peer={LOOPBACK}"
    expect("answers from an address that nobody asked, and a device that connects to itself", out_of_the_tun(), passes)
    # As when a device's access is blocked on the firmware's page
    blocked = f"{IPTABLES}/iptables {{}} FORWARD -s {LAN} -p udp -j DROP"
    sh(blocked.format("-I"))
    expect("a blocked device stays blocked", flow(LISTED), (0, "nothing"))
    sh(blocked.format("-D"))
    firewall(hook=True)
    tailscale()
    recovers("a rebuilt firewall")
    expect("both pass again", out_of_the_tun(), passes)
    service("stop")
    same_state(before, "stopped")


def route():
    """With auto_route alone the core leaves the firewall as it is. Everything passes the tun, also with the stack that has the router's kernel handle TCP."""
    build()
    dual()
    before = state()
    config(marks=False, tun={**TUN6, "auto_redirect": False, "stack": "system"}, rules=[{"ip_cidr": [f"{LISTED6}/48"], "outbound": "proxy"}])
    start()

    def ways():
        return [(tcp(a, port=port), flow(a, 5, port=port)) for a, port in ((LISTED, 80), (DIRECT, 80), (LISTED6, 8000), (DIRECT6, 8000))]
    whole = [("proxy", (5, "proxy")), ("direct", (5, "direct"))] * 2
    expect("listed and other sites, over IPv4 and IPv6", ways(), whole)
    expect("answers from an address that nobody asked", flow(LISTED, 3, port=9000), (3, "proxy"))
    pid = core()
    firewall(hook=True)
    until(lambda: ways() == whole, "a rebuilt firewall to let the tun through again")
    time.sleep(10)
    expect("the core went on meanwhile", (core(), (RUN / "log").read_text().count("sing-box started")), (pid, 1))
    service("stop")
    same_state(before, "stopped")


def trespass():
    """Another plugin takes rules of the core along when it is switched off or removed: fancyss deletes every rule of the mangle tables that has 0x7 anywhere in it."""
    build(dpi=11000)
    tailscale()
    start()
    works("before")

    def rules():
        return [line for line in sh(f"{IPTABLES}/iptables -t mangle -S").splitlines() if "sing-box" in line]

    def busy():
        before = asked()
        time.sleep(1)
        return asked() - before
    whole = rules()
    for line in [line for line in whole if "0x7" in line]:
        sh(f"{IPTABLES}/iptables -t mangle -D {line.removeprefix('-A ')}")
    expect("the lab shows the damage", (len(rules()) < len(whole), flow(LISTED, 5)[0] < 5, busy() > 1000), (True, True, True))
    service("watch")
    recovers("the deleted rules")
    expect("all of them are back, and the core is at rest", (rules(), busy() < 10), (whole, True))


def crash():
    """A core that crashes cuts nobody off, and comes back."""
    build()
    before = state()
    start()
    works("before")
    os.kill(core(), signal.SIGKILL)
    began = time.monotonic()
    until(lambda: tcp(DIRECT) == "direct", "direct traffic", 10)
    print(f"      direct traffic is back after {time.monotonic() - began:.1f} s", flush=True)
    until(lambda: phase() == "retrying", "the rules to go", 10)
    same_state(before, "between the attempts", retrying=True)
    expect("listed sites go direct meanwhile", (tcp(LISTED), phase()), ("direct", "retrying"))
    recovers("after the crash")


def hang():
    """A core that hangs is replaced by the minute task."""
    build()
    start()
    freeze()
    sh(f"{sys.executable} {__file__} burst {DIRECT} 80 200", "lan")
    expect("the device is cut off", tcp(DIRECT), "nothing")
    stopped = core()
    service("watch")
    recovers("after the hang")
    expect("another core runs", core() != stopped, True)
    # With little traffic only the next look, a minute later, can tell.
    freeze()
    expect("the device is cut off again", tcp(DIRECT), "nothing")
    stopped = core()
    service("watch")
    expect("a few packets that wait say nothing yet", core(), stopped)
    service("watch")
    recovers("after the hang with little traffic")
    expect("another core runs again", core() != stopped, True)


def rebuild():
    """The firmware rebuilds its firewall, once and three times in a row."""
    build()
    start()
    whole = sorted(jumps())
    firewall(hook=True)
    recovers("after a rebuild")
    for _ in range(3):
        firewall(hook=True)
    time.sleep(11)
    until(lambda: sorted(jumps()) == whole, "every rule, once", 60)
    recovers("after three rebuilds")
    expect("each rule is there once", sorted(jumps()), whole)


def rule_flush():
    """The firmware clears the policy rules."""
    build()
    before = state()
    start()
    flush_rules()
    expect("UDP to a listed address leaves the proxy", flow(LISTED)[1], lambda found: found != "proxy")
    service("watch")
    recovers("after the rules were cleared")
    # Now the core ends before it can make up for it, so no rule names its routing table any more.
    flush_rules()
    os.kill(core(), signal.SIGKILL)
    until(lambda: phase() == "retrying", "the crash to be noticed")
    service("stop")
    same_state(before, "cleared rules, a crash and a stop")


def stop():
    """Stopping leaves the network as it was."""
    build()
    before = state()
    start()
    works("running")
    # Each part by name: one that always looks the same would never show what is left.
    same = {name for name, value in state().items() if value == before[name]}
    expect("all of this is different while the core runs", same & {"iptables nat", "iptables mangle", "iptables filter", "rules", "routes", "links", "parameters", "processes"}, set())
    service("stop")
    same_state(before, "stopped")
    expect("everything goes direct", (tcp(LISTED), tcp(DIRECT), web("www.example.org")), ("direct", "direct", "direct"))


def giveup():
    """So does giving up."""
    build()
    # The waits between the attempts are tested elsewhere.
    (Path("/opt/firmware") / "sleep").write_text('#!/opt/busybox/ash\n[ "$1" -le 1 ] || set -- 1\nexec /opt/busybox/sleep "$1"\n')
    (Path("/opt/firmware") / "sleep").chmod(0o755)
    before = state()
    config(inbounds=[{"type": "mixed", "listen": "0.0.0.0", "listen_port": 8080}])
    service("start")
    until(lambda: phase() == "gaveup", "the plugin to give up", 120)
    expect("the reason is the core's", (RUN / "phase").read_text(), lambda text: "|start|start service: " in text and "address already in use" in text)
    expect("after five attempts", (RUN / "log").read_text().count("FATAL start service"), 5)
    same_state(before, "given up")
    expect("everything goes direct", (tcp(LISTED), tcp(DIRECT)), ("direct", "direct"))
    # An option from older versions, which only shows at the start.
    config(rule_sets=[{"type": "remote", "tag": "old", "format": "source", "url": f"http://{PROXY}:8081/rules.json", "download_detour": "direct"}])
    service("start")
    until(lambda: "|config|" in (RUN / "phase").read_text(), "the plugin to give up", 60)
    expect("an outdated option is named", (RUN / "phase").read_text(), lambda text: "`download_detour`" in text and "deprecated" in text)
    expect("and not tried again", (RUN / "log").read_text().count("this feature, set environment variable"), 1)


def slow(level="info"):
    """A core that waits for a rule set is left alone, at the start and when it reloads. One that waits forever is ended."""
    build()
    (WORK / "delay").write_text("22")
    spawn("wan", sys.executable, __file__, "rules", "8081")
    config(remote=f"http://{PROXY}:8081/rules.json", level=level)
    before = state()
    service("start")
    until(lambda: phase() == "running", "the first start", 60)
    expect("it does not count as running before it works", web("www.example.org"), "proxy")
    works("after a slow start")
    service("watch")
    whole, first = sorted(jumps()), core()
    firewall(hook=True)
    expect("the rebuild took rules along", len(jumps()) < len(whole), True)
    recovers("after a slow reload", 90)
    expect("every rule is there, once", sorted(jumps()), whole)
    expect("it is the same core", core(), first)
    signals = lambda: (RUN / "log").read_text().count("固件重建了防火墙")
    expect("it got one signal", signals(), 1)
    # Without anything to wait for, its queue is back within a blink. One signal does here, too.
    (WORK / "delay").write_text("0")
    firewall(hook=True)
    recovers("after a quick reload", 90)
    until(lambda: not any("recheck" in line for line in processes()), "the end of the second look", 120)
    expect("every rule is there, once, again", sorted(jumps()), whole)
    expect("it is still the same core", core(), first)
    expect("it got one more signal", signals(), 2)
    service("stop")
    same_state(before, "stopped")
    (WORK / "delay").write_text("1000")
    ENV["AIRBOX_START_LIMIT"] = "25"
    service("start")
    until(lambda: phase() not in ("waiting", "starting"), "the end of its patience", 60)
    expect("it counts as a failed start", (RUN / "phase").read_text().rstrip("\n").split("|")[::2], ["retrying", "start"])
    expect("and says why", (RUN / "phase").read_text().rstrip("\n").split("|")[3], "核心启动了 3 分钟还没完成")
    same_state(before, "after a start without an end", retrying=True)


def quiet():
    """The same when the log level hides what the core says about its start."""
    slow("warn")


# A real package. tools/smoke_install.py runs this one.

def api(*params):
    return json.loads(sh("/koolshare/scripts/airbox_api 0 " + " ".join(params)))


def task():
    return json.loads((RUN / "task").read_text())


def files():
    """Every file that the software center or the plugin keeps, with its mode and content."""
    return "\n".join(f"{path} {path.stat().st_mode & 0o777:o} " + (hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "")
                     for top in (ROOT, Path("/tmp/upload"), RUN) for path in [top, *sorted(top.rglob("*"))] if path.exists())


def install(package):
    """What the software center does with an uploaded package."""
    sh(f"cd /tmp && PATH=$AIRBOX_PATH tar -zxf {package}")
    valid = {"RT-AX86U_PRO": "hnd", "TX-AX6000": "mtk", "RT-AX89X": "qca", "ZenWiFi_BD4": "ipq32"}[json.loads((WORK / "nvram.json").read_text())["odmpid"]]
    # It compares whole words, and counts hnd_v7 and hnd_v8 as hnd.
    words = re.split(r"[\s,;|]+", Path("/tmp/airbox/.valid").read_text())
    expect("the software center accepts it", valid in {"hnd" if word in ("hnd_v7", "hnd_v8") else word for word in words}, True)
    sh("PATH=$AIRBOX_PATH dbus remove softcenter_module_airbox_version")
    print("      " + sh("/tmp/airbox/install.sh").strip().replace("\n", "\n      "), flush=True)
    sh("rm -rf /tmp/airbox")


def package(file, model, machine):
    """Install a package, use the plugin through the page's interface, upgrade it while it runs, and remove it."""
    arch, native = {"aarch64": "arm64", "armv7l": "arm"}[machine], machine == "aarch64" and not file.endswith("_hnd.tar.gz")
    build(plugin=False)
    Path("/tmp/upload").mkdir()
    (WORK / "dbus.json").write_text("{}")
    (WORK / "nvram.json").write_text(json.dumps({"wan0_state_t": "2", "ntp_ready": "1", "ipv6_service": "disabled", "odmpid": model}))
    (Path("/opt/firmware") / "uname").write_text(f"#!/opt/busybox/ash\necho {machine}\n")
    (Path("/opt/firmware") / "uname").chmod(0o755)
    (Path("/opt/firmware") / "openssl").symlink_to("/usr/bin/openssl")
    before, files_before, dbus_before = state(), files(), json.loads((WORK / "dbus.json").read_text())
    install(file)
    info = (ROOT / "airbox/core/info").read_text().split()
    expect("the core is lite and fits the kernel", info[2:4], ["lite", arch if "_hnd.tar" not in file else "arm"])
    expect("nothing runs after the installation", phase(), "stopped")
    Path("/tmp/upload/airbox-1.up").write_text(config(install=False))
    name = base64.urlsafe_b64encode("家里 的.json".encode()).decode().rstrip("=")
    expect("a config is added", api("add", name, "1"), {"ok": True, "name": "家里 的.json"})
    api("check", name, "-")
    expect("the core accepts it", (task()["state"], task()["message"]), ("ok", ""))
    if native:
        api("on")
        expect("switched on", (task()["state"], phase()), ("ok", "running"))
        works("installed")
        install(file)
        expect("it runs after an upgrade", phase(), "running")
        works("upgraded")
        api("off")
        same_state(before, "switched off")
    sh("/koolshare/scripts/uninstall_airbox.sh")
    same_state(before, "removed")
    expect("removed: files as before", files(), files_before)
    expect("removed: settings as before", json.loads((WORK / "dbus.json").read_text()), dbus_before)


HELPERS = {"serve": serve, "echo": echo, "talk": talk, "volley": volley, "ask": ask, "stranger": stranger, "packets": packets, "burst": burst, "rules": rules}
SCENARIOS = {"example": example, "udp": udp_direct, "dpi": dpi, "marks": marks, "ipv6": ipv6, "ipv6_dpi": ipv6_dpi, "ipv6_idle": ipv6_idle, "ipv6_off": ipv6_off, "router": router,
             "router_dpi": router_dpi, "router_idle": router_idle, "leaving": leaving, "qos": qos, "forward": forward, "route": route, "crash": crash, "hang": hang, "rebuild": rebuild, "trespass": trespass, "rule_flush": rule_flush, "stop": stop, "giveup": giveup, "slow": slow, "quiet": quiet}


def main():
    if sys.argv[1] in HELPERS:
        return HELPERS[sys.argv[1]](*sys.argv[2:])
    try:
        {**SCENARIOS, "package": package}[sys.argv[1]](*sys.argv[2:])
    except Exception as error:
        failures.append(str(error))
        print(f"FAIL  {error}", flush=True)
    if failures:
        with contextlib.suppress(OSError):
            print("--- log\n" + "\n".join((RUN / "log").read_text().splitlines()[-40:]), flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
