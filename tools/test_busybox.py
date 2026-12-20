#!/usr/bin/env python3
"""Run the tests of the router scripts under the firmware's shell.

They run in a container with BusyBox 1.25.1, without network access and with
the repository mounted read-only. Arguments after the options go to
tools/run_tests.py:

    python3 tools/test_busybox.py
    python3 tools/test_busybox.py test_lib.LibTests.test_newer
    python3 tools/test_busybox.py --shard 1/3
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from images import ensure

ROOT = Path(__file__).resolve().parents[1]
SYNTAX = r"""
for file in $(find /repo/plugin -type f \( -path '*/scripts/*' -o -name '*.sh' \)); do
    /opt/busybox/ash -n "$file" || exit 1
done
exec "$@"
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--shard", help="K/N: run only this slice of the tests")
    args, rest = parser.parse_known_args()
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    runner = ["python3", "/repo/tools/run_tests.py", "-s", "/repo/tests/router", "--profile", "router",
              # The runner of a CI job has the table, and its container cannot write here.
              "--durations", "" if os.environ.get("GITHUB_ACTIONS") == "true" else "/out/test-durations-router.json", *rest]
    if args.shard:
        runner += ["--shard", args.shard]
    result = subprocess.run(["docker", "run", "--rm", "--init", "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                             "--env", "PYTHONDONTWRITEBYTECODE=1",
                             "--mount", f"type=bind,src={ROOT},dst=/repo,readonly", "--mount", f"type=bind,src={build},dst=/out",
                             ensure("router"), "sh", "-c", SYNTAX, "sh", *runner])
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
