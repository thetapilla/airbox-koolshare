#!/usr/bin/env python3
"""Run the built cores: version, build tags, the example config, and the protocols that tell the editions apart.

    python3 tools/smoke_core.py                        every core of the bundled version in build/cores
    python3 tools/smoke_core.py --edition lite --arch arm

Each core runs in a container of its architecture without network access. 32-bit
ARM needs a machine that can run it, or QEMU registered with the kernel.
"""
import argparse
import json
from pathlib import Path
import subprocess

from concurrency import run_all, say
from core_build import ARCHES, BUNDLED, CORES, EDITIONS, core_id, tags

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "debian:bookworm-slim@sha256:7b140f374b289a7c2befc338f42ebe6441b7ea838a042bbd5acbfca6ec875818"
PLATFORM = {"arm64": "linux/arm64", "arm": "linux/arm/v7"}
# What the full edition has in addition: a config with each, as far as the check gets without a server.
ONLY_FULL = {"naive": {"outbounds": [{"type": "naive", "server": "192.0.2.1", "server_port": 443, "username": "u", "password": "p",
                                      "tls": {"enabled": True, "server_name": "example.org"}}]},
             **{name: {"endpoints": [{"type": name}]} for name in ("openvpn-client", "openconnect", "ikev2-client", "sstp-client")}}


def smoke(folder, edition, arch):
    def core(*args, text=None):
        # Quiet, because the words of a download would mix with the core's.
        return subprocess.run(["docker", "run", "--quiet", "--rm", "--interactive", f"--platform={PLATFORM[arch]}", "--network=none", "--read-only",
                               "--tmpfs", "/tmp:exec", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                               "--mount", f"type=bind,src={folder},dst=/core,readonly",
                               IMAGE, "/core/sing-box", *args, "--disable-color", "-D", "/tmp"],
                              input=text, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=240)

    def expect(condition, what, result):
        if not condition:
            raise RuntimeError(f"{what}\n{result.stdout}")

    info = json.loads((folder / "build.json").read_text())
    result = core("version")
    lines = dict(line.split(": ", 1) for line in result.stdout.splitlines() if ": " in line)
    expect(result.stdout.startswith(f"sing-box version {info['version']}\n"), "another version", result)
    expect(lines.get("Tags", "").split(",") == tags(edition), "other build tags", result)
    expect(lines.get("Environment") == f"go{info['go']} linux/{arch}", "another Go version or architecture", result)
    result = core("check", "-c", "stdin", text=(ROOT / "tests/example.jsonc").read_text())
    expect(result.returncode == 0, "the example config does not pass", result)
    for name, config in ONLY_FULL.items():
        result = core("check", "-c", "stdin", text=json.dumps(config))
        expect(("is not included in this build" in result.stdout) == (edition == "lite"), f"{name} in the {edition} edition", result)
    say(f"{edition} {arch}", f"{info['id']} is fine")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", default=BUNDLED["version"])
    parser.add_argument("--edition", choices=EDITIONS)
    parser.add_argument("--arch", choices=ARCHES)
    args = parser.parse_args()
    run_all([(f"{edition} {arch}", lambda edition=edition, arch=arch: smoke(CORES / core_id(args.version) / edition / arch, edition, arch))
             for edition in EDITIONS for arch in ARCHES if args.edition in (None, edition) and args.arch in (None, arch)])


if __name__ == "__main__":
    main()
