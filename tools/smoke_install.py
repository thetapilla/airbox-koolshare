#!/usr/bin/env python3
"""Install, use, upgrade and remove every package of tools/package.py, with its real cores.

    python3 tools/smoke_install.py [--dist FOLDER]        default: ../dist

Each package goes onto a router of its own, as in tools/smoke_net.py. Packages
with a 64-bit core also send traffic. 32-bit cores need a machine that can run
them, or QEMU registered with the kernel, and only check a config.
"""
import argparse
from pathlib import Path
import subprocess

from concurrency import run_all, run_prefixed
from core_build import BUNDLED, CORES, core_id
from images import ensure
from package import VERSION

ROOT = Path(__file__).resolve().parents[1]
# (package, model, machine): every package on a model that it is for, and the one for all on both kinds of kernel
CASES = [("hnd", "RT-AX86U_PRO", "armv7l"), ("hnd64", "RT-AX86U_PRO", "aarch64"), ("mtk", "TX-AX6000", "aarch64"), ("qca", "RT-AX89X", "armv7l"),
         ("ipq32", "ZenWiFi_BD4", "armv7l"), ("universal", "RT-AX86U_PRO", "aarch64"), ("universal", "RT-AX86U_PRO", "armv7l")]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dist", type=Path, default=ROOT.parent / "dist")
    args = parser.parse_args()
    image, dist = ensure("lab"), args.dist.resolve()
    # The proxy on the other side of the lab
    core = CORES / core_id(BUNDLED["version"]) / "lite/arm64"

    def run(platform, model, machine):
        try:
            run_prefixed(f"{platform} {machine}", [
                "docker", "run", "--rm", "--init", "--platform=linux/arm64", "--network=none", "--cap-add=NET_ADMIN", "--cap-add=SYS_ADMIN",
                "--security-opt=apparmor=unconfined", "--device=/dev/net/tun", "--env=PYTHONDONTWRITEBYTECODE=1",
                "--mount", f"type=bind,src={ROOT},dst=/repo,readonly", "--mount", f"type=bind,src={core},dst=/core,readonly",
                "--mount", f"type=bind,src={dist},dst=/dist,readonly", image,
                "python3", "/repo/tools/net_lab/lab.py", "package", f"/dist/airbox_{VERSION}_{platform}.tar.gz", model, machine], timeout=420)
        except subprocess.CalledProcessError:
            raise RuntimeError("see the lines with FAIL above") from None

    run_all([(f"{platform} {machine}", lambda case=(platform, model, machine): run(*case)) for platform, model, machine in CASES])


if __name__ == "__main__":
    main()
