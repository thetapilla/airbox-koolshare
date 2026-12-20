#!/usr/bin/env python3
"""Install, use, upgrade and remove the package on the programs of real firmware.

    python3 tools/smoke_httpdb.py --firmware-root DIR [--firmware-root DIR ...] [--dist FOLDER]
    python3 tools/smoke_httpdb.py --firmware-root DIR ... --page [--shots FOLDER]

DIR is the root file system that was extracted from a firmware with the Koolshare
software center, for example .../RT-AX86U_PRO/rootfs. Firmware files do not
belong into this repository. Each one runs in a container of its own, see
tools/net_lab/firmware.py. The machine needs QEMU registered with the kernel for
32-bit ARM, as Docker Desktop has it.

With --page a browser uses the plugin instead: tests/ui/firmware.mjs opens the
page with the firmware's own styles, scripts and menu, and everything that it
does goes through the firmware's web server to a running core.
"""
import argparse
from pathlib import Path
import subprocess
import uuid

from concurrency import run_all, run_prefixed
from core_build import BUNDLED, CORES, core_id
from images import ensure

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--firmware-root", type=Path, action="append", required=True)
    parser.add_argument("--dist", type=Path, default=ROOT.parent / "dist")
    parser.add_argument("--page", action="store_true", help="open the page in a browser")
    parser.add_argument("--shots", type=Path, help="with --page: save pictures of every skin here")
    args = parser.parse_args()
    image, dist, core = ensure("lab"), args.dist.resolve(), CORES / core_id(BUNDLED["version"]) / "lite/arm64"

    def command(firmware, model, options, mode):
        return ["docker", "run", "--rm", "--init", "--platform=linux/arm64", *options, "--cap-add=NET_ADMIN", "--cap-add=SYS_ADMIN",
                "--security-opt=apparmor=unconfined", "--device=/dev/net/tun", "--env=PYTHONDONTWRITEBYTECODE=1",
                "--mount", f"type=bind,src={ROOT},dst=/repo,readonly", "--mount", f"type=bind,src={core},dst=/core,readonly",
                "--mount", f"type=bind,src={dist},dst=/dist,readonly", "--mount", f"type=bind,src={firmware},dst=/firmware,readonly", image,
                "python3", "/repo/tools/net_lab/firmware.py", model, *mode]

    def run(firmware, model):
        try:
            run_prefixed(model, command(firmware, model, ["--network=none"], []), timeout=900)
        except subprocess.CalledProcessError:
            raise RuntimeError("see the lines with FAIL above") from None

    def page(firmware, model):
        name = f"airbox-page-{uuid.uuid4().hex[:8]}"
        router = subprocess.Popen(command(firmware, model, ["--name", name, "--publish=127.0.0.1::8000"], ["pages"]),
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            words = []
            while "the pages are ready" not in (line := router.stdout.readline()):
                words.append(line)
                if not line:
                    raise RuntimeError("the router did not start\n" + "".join(words[-20:]))
            port = subprocess.check_output(["docker", "port", name, "8000"], text=True).strip().rsplit(":", 1)[1]
            run_prefixed(model, ["node", str(ROOT / "tests/ui/firmware.mjs"), f"http://127.0.0.1:{port}/", model, *([str(args.shots.resolve())] if args.shots else [])], timeout=900)
        except subprocess.CalledProcessError:
            raise RuntimeError("see the lines with FAIL above") from None
        finally:
            subprocess.run(["docker", "rm", "--force", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            router.wait()

    roots = [path.resolve() for path in args.firmware_root]
    run_all([(root.parent.name, lambda root=root: (page if args.page else run)(root, root.parent.name)) for root in roots])


if __name__ == "__main__":
    main()
