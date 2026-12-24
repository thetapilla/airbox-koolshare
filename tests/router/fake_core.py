"""Stands in for the core: it installs the rules that sing-box would, prints the same messages and
reacts to the same signals.

The config decides how it behaves, in the member "fake", and so does the state "core", whose "plans"
change one run each:
    check: TEXT               the check ends with this error
    fail: TEXT                the start ends with this error; "outdated: TEXT" is an option that the core no longer takes
    after: SECONDS, exit: N   it crashes with N after that time on the router's clock
    delay: SECONDS            the start takes that long, in real time
    slow: [[A, B], ...]       the start, and then each reload, takes A seconds until the queue is there and B
                              more until the end, on the router's clock; a signal meanwhile ends the core
    quick: true               nobody gets to see it without its queue when it reloads
    hang: true                it installs its rules and never gets any further
    hup, term: false          it ignores the signal
    only: [TABLE, ...]        its auto_redirect installs jumps in these tables only
    names: [NAME, ...]        what its tun is called after the start, and then after each reload (default: tun0)
    half: TEXT                the last thing that it writes before it crashes, without the end of the line
    occupy: [PATH, ...]       these paths become folders, so that no file can be written there: as on a full storage
    linger: true              a process of its own keeps its output open after it has ended, as a core that hangs
                              in the kernel would
A config without a tun installs no rules, and one with auto_route alone only policy rules. At the log level "info" the first words come only after the rule sets,
which may take their time. Without a level there are more words, and with a higher one, or when the log is off or
goes to a file, there are none.

main() takes what is true of the program itself: its VERSION, whether it REJECTS every config, and
whether it FAILS to start.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

from fakes import DIR, State, record
import network

PROC = os.environ["AIRBOX_PROC"]


def fatal(text):
    if text.startswith("outdated: "):
        print("ERROR[0000] " + text.removeprefix("outdated: "), flush=True)
        text = "to continuing using this feature, set environment variable ENABLE_DEPRECATED_SOMETHING=true"
    print(f"FATAL[0000] {text}", flush=True)
    sys.exit(1)


def decode(path):
    with open(path) as source:
        text = source.read()
    try:
        return json.loads(text)
    except ValueError as error:
        fatal(f"decode config at {path}: {error.msg}: row {error.lineno}, column {error.colno}")


def kernel(name, text):
    with open(f"{PROC}/net/{name}.new", "w") as out:
        out.write(text)
    os.replace(f"{PROC}/net/{name}.new", f"{PROC}/net/{name}")


def queue(total=0, handled=0, pid=None):
    """The packet queue, and the sockets that listen to the kernel: the core's own for its routes stays the same."""
    inode = time.monotonic_ns() // 1000
    sockets = [(0, pid, 4711), (12, pid, inode), (12, 0, 279)] if pid else [(12, 0, 279)]
    kernel("netlink", "sk               Eth Pid        Groups   Rmem     Wmem     Dump  Locks    Drops    Inode\n" +
           "".join(f"000000002dca0dc5 {protocol:<3} {port:<10} 00000000 0        0        0     2        0        {number:<8}\n" for protocol, port, number in sockets))
    kernel("netfilter/nfnetlink_queue", f"  100 {pid:6} {total:5} 2 65531     0     0 {total + handled:8}  1\n" if pid else "")


def interfaces(*names):
    """The files that this process has open, as the kernel lists them: for a tun with its name."""
    folder = f"{PROC}/{os.getpid()}/fdinfo"
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    for number, text in enumerate(["", *(f"iff:\t{name}\n" for name in names)], 3):
        with open(f"{folder}/{number}", "w") as out:
            out.write("pos:\t0\nflags:\t0104002\nmnt_id:\t9\n" + text)


def clock():
    with open(f"{PROC}/uptime") as source:
        return float(source.read().split()[0])


def phase():
    try:
        with open(os.environ["RUN"] + "/phase") as source:
            return source.read().split("|")[0]
    except OSError:
        return ""


def run(path, rejects, fails):
    with State("core") as core:
        plan = core["plans"].pop(0) if core.get("plans") else {}
    with State("net") as net:
        leftovers = bool(network.jumps(net))
    record("core", "run", leftovers)
    config = decode(path)
    if rejects:
        fatal(f"decode config at {path}: outbounds[0].old: json: unknown field")
    plan = {**config.get("fake", {}), **({"fail": "start service: this core is broken"} if fails else {}), **plan}
    log = config.get("log", {})
    level = "none" if log.get("disabled") or log.get("output") else log.get("level", "trace")
    tun = [inbound for inbound in config.get("inbounds", []) if inbound["type"] == "tun" and inbound.get("auto_route")]
    redirects = any(inbound.get("auto_redirect") for inbound in tun)

    def say(text):
        if level in ("trace", "debug", "info"):
            print(f"INFO[0000] {text}", flush=True)

    for path in plan.get("occupy", []):
        os.makedirs(path, exist_ok=True)
    if "fail" in plan:
        fatal(plan["fail"])
    if plan.get("linger"):
        subprocess.Popen(["sleep", "600"])
    numbers = {"redirect": str(100000 + os.getpid())}
    received, loads, names = [], list(plan.get("slow", [])), list(plan.get("names", []))

    def load(seconds):
        end = clock() + seconds
        while clock() < end:
            if received:
                for number in received:
                    record("core", signal.Signals(number).name)
                fatal("start service: initialize rule-set[0]: context canceled")
            time.sleep(0.005)

    def begin():
        if level == "trace":
            print("TRACE[0000] initialize cache-file completed (0.01s)", flush=True)
        time.sleep(plan.get("delay", 0))
        before, after = loads.pop(0) if loads else (0, 0)
        load(before)
        say("network: updated default interface ppp0, index 28")
        name = names.pop(0) if names else "tun0"
        interfaces(*[name] if tun else [])
        if tun and not redirects:
            with State("net") as net:
                network.install_routes(net, name)
        if redirects:
            if os.environ.get("DISABLE_NFTABLES") != "1" or subprocess.run(["iptables", "-w", "-t", "nat", "-S"], stdout=subprocess.DEVNULL).returncode:
                fatal("start service: start inbound/tun[tun-in]: iptables nat table is required")
            queue(pid=os.getpid())
            with State("net") as net:
                network.install(net, tables=plan.get("only"), tun=name, **numbers)
                if found := network.leaking(net):
                    record("leak", *found)
                # The wrapper of iptables notes the same.
                with open(os.environ["RUN"] + "/made", "a") as made:
                    made.writelines(f"{tool} -t {table} -A {chain} {rule}\n" for tool in ("iptables", "ip6tables") for table, chains in net[tool].items()
                                    for chain, rules in chains.items() if chain.startswith("sing-box-") and "-local-" not in chain for rule in rules)
                    made.writelines(f"{tool} -t {table} -I {chain} {rule}\n" for tool, table, chain, rule in network.jumps(net))
            for name in os.listdir(f"{PROC}/sys/net/ipv4/conf"):
                with open(f"{PROC}/sys/net/ipv4/conf/{name}/rp_filter", "w") as out:
                    out.write("0\n")
        load(after)
        if not plan.get("hang"):
            say("sing-box started (0.10s)")

    def end(quick=False):
        interfaces()
        with State("net") as net:
            network.remove(net, **numbers)
        if not quick:
            queue()

    for number in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, lambda number, _: received.append(number))
    begin()
    while True:
        if "exit" in plan and phase() == "running":
            with open(f"{PROC}/uptime.new", "w") as out:
                out.write(f"{clock() + plan['after']:.2f} 0.00\n")
            os.replace(f"{PROC}/uptime.new", f"{PROC}/uptime")
            # The kernel closes the queue of a process that has ended. Its rules stay.
            queue()
            sys.stdout.write(plan.get("half", ""))
            sys.stdout.flush()
            sys.exit(plan["exit"])
        while received:
            number = received.pop(0)
            record("core", signal.Signals(number).name)
            if number == signal.SIGHUP and plan.get("hup", True):
                end(plan.get("quick"))
                begin()
            elif number == signal.SIGTERM and plan.get("term", True):
                end()
                sys.exit(0)
        time.sleep(0.01)


def main(version="1.15.0-beta.4", rejects=False, fails=False):
    command, args = sys.argv[1], sys.argv[2:]
    if command == "run":
        run(args[args.index("-c") + 1], rejects, fails)
    elif command == "check":
        record("core", "check")
        path = args[args.index("-c") + 1]
        error = decode(path).get("fake", {}).get("check")
        if rejects:
            error = f"decode config at {path}: outbounds[0].old: json: unknown field"
        if error:
            fatal(error)
    elif command == "version":
        record("core", "version")
        print(f"sing-box version {version}\n\nEnvironment: go1.27.5 linux/arm64\nTags: with_quic\nCGO: disabled")
