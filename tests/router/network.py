"""The rules that sing-box installs for a tun that covers br0: with auto_redirect, or with auto_route alone."""

CHAINS = {"nat": ["prerouting", "cont-6", "local-7"], "mangle": ["prerouting-prematch", "prerouting-mark", "include-3", "cont-1", "local-2"],
          "filter": ["input", "reset"]}
JUMPS = {"nat": [("PREROUTING", "-j sing-box-prerouting")],
         "mangle": [("PREROUTING", "-j sing-box-prerouting-prematch"), ("PREROUTING", "-p udp -j sing-box-prerouting-mark"),
                    ("PREROUTING", "-p icmp -j sing-box-prerouting-mark")],
         "filter": [("INPUT", "-j sing-box-input"), ("INPUT", "-j sing-box-reset"), ("OUTPUT", "-j sing-box-reset"), ("FORWARD", "-j sing-box-reset")]}
REDIRECT_TABLE, TUN_TABLE = "734512", "2022"


def policy(start=9000, fallback=32768, redirect=REDIRECT_TABLE):
    return [[1, f"from all lookup {redirect}"], [start, f"from all fwmark 0x2024/0x2025 goto {start + 2}"],
            [start + 1, f"from all fwmark 0x2023 lookup {TUN_TABLE}"], [start + 2, "from all nop"],
            [fallback, f"not from all fwmark 0x2024/0x2025 lookup {TUN_TABLE}"]]


ROUTE_ONLY = [[9000, f"from all to 172.19.0.0/30 lookup {TUN_TABLE}"], [9001, "from all lookup main suppress_prefixlength 0"],
              [9002, f"not from all dport 53 lookup {TUN_TABLE}"], [9010, "from all nop"]]


def install_routes(net, tun="tun0"):
    for family in "46":
        net["rules" + family] += ROUTE_ONLY
    net["routes"][TUN_TABLE] = [f"default via 172.19.0.2 dev {tun}"]


def install(net, tables=None, tun="tun0", **numbers):
    """Add the rules to the state "net" of the stand-ins, in all tables or in TABLES."""
    for tool, found in (("iptables", CHAINS), ("ip6tables", {name: CHAINS[name] for name in ("mangle", "filter")})):
        for table, chains in found.items():
            if tables is not None and table not in tables:
                continue
            for chain in chains:
                net[tool][table]["sing-box-" + chain] = ["-i lo -j RETURN"]
            net[tool][table]["sing-box-" + chains[0]].append(f"-j sing-box-{chains[-1]}")
            for chain, rule in reversed(JUMPS[table]):
                net[tool][table][chain].insert(0, rule)
    for family in "46":
        net["rules" + family] += policy(**numbers)
    net["routes"][numbers.get("redirect", REDIRECT_TABLE)] = ["local 127.0.0.1 dev br0"]
    net["routes"][TUN_TABLE] = [f"default via 172.19.0.2 dev {tun}"]


def remove(net, **numbers):
    """Take them away again, as far as they are there."""
    for tool in ("iptables", "ip6tables"):
        for chains in net[tool].values():
            for chain in [name for name in chains if name.startswith("sing-box-")]:
                del chains[chain]
            for chain, rules in chains.items():
                chains[chain] = [rule for rule in rules if " -j sing-box-" not in " " + rule]
    for family in "46":
        net["rules" + family] = [rule for rule in net["rules" + family] if rule not in policy(**numbers) + ROUTE_ONLY]
    for table in (numbers.get("redirect", REDIRECT_TABLE), TUN_TABLE):
        net["routes"].pop(table, None)


def leaking(net):
    """The tools with whose rules packets leave with the core's mark: its own give them one, and none takes it off again on the way out."""
    return [tool for tool in ("iptables", "ip6tables") if any(jump[:2] == (tool, "mangle") for jump in jumps(net))
            and not any("-j MARK --set-xmark 0x0/" in rule for rule in net[tool]["mangle"]["POSTROUTING"])]


def jumps(net):
    """Every jump into the core's chains, with the number of times that it is there."""
    found = [(tool, table, chain, rule) for tool in ("iptables", "ip6tables") for table, chains in net[tool].items()
             for chain, rules in chains.items() if not chain.startswith("sing-box-") for rule in rules if " -j sing-box-" in " " + rule]
    return {jump: found.count(jump) for jump in found}
