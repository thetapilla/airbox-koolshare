"""Stand-ins for the firmware's commands, selected by the name they run under.

Each call is appended to calls.jsonl; state lives in JSON files in the
directory that AIRBOX_FAKES names.
"""
import fcntl
import json
import os
from pathlib import Path
import resource
import sys
import time

import network

DIR = os.environ.get("AIRBOX_FAKES", "/nonexistent")


def program(module="fakes", **arguments):
    """A program that runs main() of MODULE, a file beside this one."""
    return (f"#!{sys.executable} -IS\nimport sys\nsys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
            f"sys.dont_write_bytecode = True\nimport {module}\n{module}.main(**{arguments!r})\n")


def install(path, *args, **kwargs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(program(*args, **kwargs))
    path.chmod(0o755)


def record(*call):
    # A limit for the files that a command writes is not meant for this one.
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limits[1], limits[1]))
    with open(f"{DIR}/calls.jsonl", "a") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        log.write(json.dumps(call) + "\n")
    resource.setrlimit(resource.RLIMIT_FSIZE, limits)


class State:
    """One JSON file, locked while it is used."""

    def __init__(self, name, folder=DIR):
        self.path = f"{folder}/{name}.json"

    def __enter__(self):
        self.file = open(self.path, "a+")
        fcntl.flock(self.file, fcntl.LOCK_EX)
        self.file.seek(0)
        text = self.file.read()
        self.value = json.loads(text) if text else {}
        return self.value

    def __exit__(self, *_):
        self.file.seek(0)
        self.file.truncate()
        json.dump(self.value, self.file)
        self.file.close()


def nvram(args):
    with State("nvram") as values:
        if args[0] == "get":
            print(values.get(args[1], ""))


def job_lock_held():
    """Whether somebody holds the plugin's lock for the page's actions."""
    try:
        with open(os.path.join(os.environ.get("AIRBOX_RUN", "/nonexistent"), "job.lock"), "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def dbus(args):
    if args[0] == "list" and os.path.exists(f"{DIR}/note-job-lock"):
        with open(f"{DIR}/job-lock-at-list", "a") as out:
            out.write(f"{args[1]} {job_lock_held()}\n")
    if args[0] == "list" and os.path.exists(f"{DIR}/dbus-slow"):
        # The real one sends the settings one by one, and skips one when another goes away meanwhile.
        for place in range(1 << 20):
            with State("dbus") as values:
                found = [f"{key}={values[key]}" for key in sorted(values) if key.startswith(args[1])]
            if place >= len(found):
                return
            print(found[place], flush=True)
            time.sleep(0.2)
    with State("dbus") as values:
        if args[0] == "get":
            print(values.get(args[1], ""))
        elif args[0] == "set":
            key, value = args[1].split("=", 1)
            values[key] = value
        elif args[0] == "remove":
            values.pop(args[1], None)
        elif args[0] == "list":
            print("".join(f"{key}={values[key]}\n" for key in sorted(values) if key.startswith(args[1])), end="")


def cru(args):
    with State("cru") as jobs:
        # A firmware whose task list cannot be written says nothing about it.
        if args[0] == "a" and os.path.exists(os.path.join(DIR, "cru.broken")):
            return 0
        if args[0] == "a":
            jobs[args[1]] = args[2]
        elif args[0] == "d":
            jobs.pop(args[1], None)
        elif args[0] == "l":
            print("".join(f"{line} #{name}#\n" for name, line in jobs.items()), end="")


def curl(args):
    # The reply to the software center. Anything else is a download.
    if "/_resp/" not in args[-1]:
        if "AIRBOX_OLD_CURL" in os.environ:
            # Before version 8.4 it does not look at the size of what arrives.
            at = args.index("--max-filesize")
            args = args[:at] + args[at + 2:]
        os.execv("/usr/bin/curl", ["curl", *args])
    body = sys.stdin.buffer.read().decode()
    with State("replies") as replies:
        replies.setdefault("list", []).append({"url": args[-1], "body": body})


BUILT_IN = {"nat": ["PREROUTING", "INPUT", "OUTPUT", "POSTROUTING"], "filter": ["INPUT", "FORWARD", "OUTPUT"],
            "mangle": ["PREROUTING", "INPUT", "FORWARD", "OUTPUT", "POSTROUTING"]}


def iptables(args):
    """iptables and ip6tables 1.4.15. The state "net" holds the rules; its "codes" are exit codes that
    the next calls return without doing anything, "missing" the targets without a library, "unknown" the
    matches that it does not have, and "wait" makes it a version that knows -w. "later" is [CALLS, TOOL, TABLE, CHAINS]: after so many calls another
    program writes this table back as it was when it had read it."""
    tool = os.path.basename(sys.argv[0])

    def fail(code, message):
        print(f"{tool} v1.4.15: {message}", file=sys.stderr)
        return code

    with State("net") as net:
        net["libdir"] = os.environ.get("XTABLES_LIBDIR", "")
        if net.get("later"):
            if net["later"][0]:
                net["later"][0] -= 1
            else:
                _, its_tool, its_table, its_chains = net.pop("later")
                net[its_tool][its_table] = its_chains
        if net["codes"] and (code := net["codes"].pop(0)):
            return fail(code, "Resource temporarily unavailable.")
        if args[0] == "-w":
            if not net["wait"]:
                return fail(2, 'unknown option "-w"')
            args = args[1:]
        table = "filter"
        if args[0] == "-t":
            table, args = args[1], args[2:]
        chains = net[tool].get(table)
        if chains is None:
            return fail(3, f"can't initialize {tool} table `{table}': Table does not exist")
        command, chain, rule = args[0], args[1] if len(args) > 1 else None, " ".join(args[2:])
        if command in ("-S", "-L") and chain and chain not in chains:
            return fail(1, "No chain/target/match by that name.")
        elif command == "-S":
            shown = [chain] if chain else sorted(chains, key=lambda name: (name not in BUILT_IN[table], (BUILT_IN[table] + [name]).index(name), name))
            for name in shown:
                print(f"-P {name} ACCEPT" if name in BUILT_IN[table] else f"-N {name}")
            for name in shown:
                for text in chains[name]:
                    for target in net["missing"]:
                        if text.split(" -j ")[-1].split()[0] == target:
                            sys.stdout.flush()
                            return fail(1, f"Can't find library for target `{target}'")
                    print(f"-A {name} {text}")
        elif command == "-L":
            # Unlike the other listing, this one goes on after a target without a library.
            print(f"Chain {chain} (policy ACCEPT)\nnum  target     prot opt source               destination         ")
            for number, text in enumerate(chains[chain], 1):
                target, details = text.split(" -j ")[-1].split(" ", 1)[0], ""
                if target in net["missing"]:
                    details = "[8 bytes of unknown target data] "
                elif "--restore-mark" in text:
                    details = "CONNMARK restore mask 0xff0000"
                print(f"{number:<4} {target:<10} all  --  0.0.0.0/0            0.0.0.0/0            {details}")
        elif command == "-N":
            if chain in chains:
                return fail(1, "Chain already exists.")
            chains[chain] = []
        elif chain not in chains:
            return fail(1, "No chain/target/match by that name.")
        elif command == "-A" and set(net.get("unknown", [])) & {args[at + 1] for at in range(len(args) - 1) if args[at] == "-m"}:
            return fail(2, "Couldn't load match")
        elif command == "-A":
            chains[chain].append(rule)
        elif command == "-I":
            place = 1
            if args[2].isdigit():
                place, rule = int(args[2]), " ".join(args[3:])
                if place > len(chains[chain]) + 1:
                    return fail(1, "Index of insertion too big.")
            chains[chain].insert(place - 1, rule)
        elif command == "-D":
            if rule not in chains[chain]:
                return fail(1, "Bad rule (does a matching rule exist in that chain?).")
            chains[chain].remove(rule)
        elif command == "-F":
            chains[chain] = []
        elif command == "-X":
            if chains[chain] or any(text.endswith(f"-j {chain}") for rules in chains.values() for text in rules):
                return fail(1, "Too many links.")
            del chains[chain]
        else:
            return fail(2, f"not in this stand-in: {command}")


def ip(args):
    """iproute2's policy rules and routing tables, in the state "net"."""
    family = "4"
    if args[0] in ("-4", "-6"):
        family, args = args[0][1], args[1:]
    with State("net") as net:
        # The exit codes that the next calls return without an answer
        if net.get("ip_codes") and (code := net["ip_codes"].pop(0)):
            return code
        rules, routes = net["rules" + family], net["routes"]
        what, action = args[0], args[1] if len(args) > 1 else "show"
        words = args[2:]
        if what == "rule" and action == "show":
            for priority, text in sorted(rules, key=lambda rule: rule[0]):
                print(f"{priority}:\t{text} ")
        elif what == "rule":
            priority = None
            if "pref" in words:
                at = words.index("pref")
                priority, words = int(words[at + 1]), words[:at] + words[at + 2:]
            text = " ".join(words)
            if action == "add":
                rules.append([priority, text])
                return 0
            # A rule that nothing takes away, until the router restarts
            if net.get("rules_stay"):
                print("RTNETLINK answers: Operation not permitted", file=sys.stderr)
                return 2
            found = [rule for rule in rules if rule[0] == priority and text in ("", rule[1])]
            if not found:
                print("RTNETLINK answers: No such file or directory", file=sys.stderr)
                return 2
            rules.remove(found[0])
        elif what == "route" and action == "show" and words == ["table", "all"]:
            print("".join(f"{route} table {name} scope host \n" for name, found in routes.items() for route in found), end="")
        elif what == "route" and action == "show" and words[0] == "table":
            print("".join(f"{route} \n" for route in routes.get(words[1], [])), end="")
        elif what == "route" and action == "flush" and words[0] == "table":
            if not routes.pop(words[1], None):
                print("Flush terminated", file=sys.stderr)
                return 2
        else:
            print(f"not in this stand-in: {args}", file=sys.stderr)
            return 1


def main():
    name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
    record(name, *args)
    handler = {"nvram": nvram, "dbus": dbus, "cru": cru, "curl": curl, "iptables": iptables, "ip6tables": iptables, "ip": ip}.get(name)
    code = handler(args) if handler else 0
    if handler is iptables:
        with State("net") as net:
            if found := network.leaking(net):
                record("leak", *found)
    sys.exit(code)
