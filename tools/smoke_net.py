#!/usr/bin/env python3
"""Send real traffic through the plugin on a router made of network namespaces.

    python3 tools/smoke_net.py                 every scenario of tools/net_lab/lab.py at the same time
    python3 tools/smoke_net.py crash rebuild

Each scenario has a container of its own. The core is the lite edition for
64-bit ARM, from tools/core_build.py.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

from concurrency import run_all, run_prefixed
from core_build import BUNDLED, CORES, core_id
from images import ensure

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = re.findall(r'"(\w+)": \w+', re.search(r"SCENARIOS = \{(.*?)\}", (ROOT / "tools/net_lab/lab.py").read_text(), re.S).group(1))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="*", metavar="SCENARIO", help=", ".join(SCENARIOS))
    parser.add_argument("--version", default=BUNDLED["version"], help="upstream version of the core (default: the bundled one)")
    args = parser.parse_args()
    if unknown := set(args.scenarios) - set(SCENARIOS):
        parser.error(f"unknown scenario: {', '.join(sorted(unknown))}")
    core = CORES / core_id(args.version) / "lite/arm64"
    if not (core / "sing-box").exists():
        sys.exit(f"{core} is missing: run tools/core_build.py --edition lite --arch arm64")
    image = ensure("lab")

    def run(scenario):
        try:
            start(scenario)
        except subprocess.CalledProcessError:
            raise RuntimeError("see the lines with FAIL above") from None

    def start(scenario):
        # The namespaces of the devices need the right to create and enter namespaces; the container has a network of its own.
        run_prefixed(scenario, ["docker", "run", "--rm", "--init", "--platform=linux/arm64", "--network=none", "--cap-add=NET_ADMIN", "--cap-add=SYS_ADMIN",
                                "--security-opt=apparmor=unconfined", "--device=/dev/net/tun", "--env=PYTHONDONTWRITEBYTECODE=1",
                                "--mount", f"type=bind,src={ROOT},dst=/repo,readonly", "--mount", f"type=bind,src={core},dst=/core,readonly",
                                image, "python3", "/repo/tools/net_lab/lab.py", scenario], timeout=420)

    run_all([(scenario, lambda scenario=scenario: run(scenario)) for scenario in args.scenarios or SCENARIOS])


if __name__ == "__main__":
    main()
