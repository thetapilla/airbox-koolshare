#!/usr/bin/env python3
"""Install, use, upgrade and remove the package on the programs of real firmware.

    python3 tools/smoke_httpdb.py --firmware-root DIR [--firmware-root DIR ...] [--dist FOLDER]

DIR is the root file system that was extracted from a firmware with the Koolshare
software center, for example .../RT-AX86U_PRO/rootfs. Firmware files do not
belong into this repository. Each one runs in a container of its own, see
tools/net_lab/firmware.py. The machine needs QEMU registered with the kernel for
32-bit ARM, as Docker Desktop has it.
"""
import argparse
from pathlib import Path
import subprocess

from concurrency import run_all, run_prefixed
from core_build import BUNDLED, CORES, core_id
from images import ensure

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--firmware-root", type=Path, action="append", required=True)
    parser.add_argument("--dist", type=Path, default=ROOT.parent / "dist")
    args = parser.parse_args()
    image, dist, core = ensure("lab"), args.dist.resolve(), CORES / core_id(BUNDLED["version"]) / "lite/arm64"

    def run(firmware, model):
        try:
            run_prefixed(model, [
                "docker", "run", "--rm", "--init", "--platform=linux/arm64", "--network=none", "--cap-add=NET_ADMIN", "--cap-add=SYS_ADMIN",
                "--security-opt=apparmor=unconfined", "--device=/dev/net/tun", "--env=PYTHONDONTWRITEBYTECODE=1",
                "--mount", f"type=bind,src={ROOT},dst=/repo,readonly", "--mount", f"type=bind,src={core},dst=/core,readonly",
                "--mount", f"type=bind,src={dist},dst=/dist,readonly", "--mount", f"type=bind,src={firmware},dst=/firmware,readonly", image,
                "python3", "/repo/tools/net_lab/firmware.py", model], timeout=900)
        except subprocess.CalledProcessError:
            raise RuntimeError("see the lines with FAIL above") from None

    roots = [path.resolve() for path in args.firmware_root]
    run_all([(root.parent.name, lambda root=root: run(root, root.parent.name)) for root in roots])


if __name__ == "__main__":
    main()
