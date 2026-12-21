#!/usr/bin/env python3
"""Get the cores that the installation packages contain, as tools/bundled_core.json names them.

Cores that tools/core_build.py has built here are used as they are. Others come
from their release, where a signed list gives their sizes and hashes.
"""
import json
from pathlib import Path
import urllib.request

import core_index
from core_build import ARCHES, BUNDLED, CORES

ROOT = Path(__file__).resolve().parents[1]
RELEASES = "https://github.com/thetapilla/airbox-koolshare/releases/download"
NAME = f"{BUNDLED['version']}-r{BUNDLED['build']}"


def info(core):
    """The line that describes an installed core."""
    return f"core {core['id']} {core['edition']} {core['arch']} {core['size']} {core['sha256']}"


def intact(path, core):
    return path.is_file() and core_index.fits(core, path.read_bytes())


def built(folder):
    """The cores that were built here, by architecture, or None. A build that was cut off may have left half a description."""
    found = {}
    for arch in ARCHES:
        file, described = folder / NAME / BUNDLED["edition"] / arch / "sing-box", folder / NAME / BUNDLED["edition"] / arch / "build.json"
        try:
            core = json.loads(described.read_text())
            if not intact(file, core):
                return None
            found[arch] = file, info(core)
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return found


def released(folder, releases=RELEASES, key=core_index.PUBLIC_KEY):
    """The cores of the release, checked against its signed list."""
    def get(path):
        with urllib.request.urlopen(f"{releases}/{path}", timeout=300) as answer:
            return answer.read()
    _, cores = core_index.read(get(f"core-v{NAME}/index.txt").decode(), key)
    found = {}
    for core in cores:
        if core["id"] == NAME and core["edition"] == BUNDLED["edition"]:
            file = folder / NAME / core["edition"] / core["arch"] / "sing-box"
            if not intact(file, core):
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(get(core_index.path(core)))
            if not intact(file, core):
                raise SystemExit(f"{core_index.path(core)} is not the file that was released")
            found[core["arch"]] = file, info(core)
    if set(found) != set(ARCHES):
        raise SystemExit(f"the release of {NAME} lacks a core")
    return found


def bundled_cores():
    return built(CORES) or released(ROOT / "build/bundle")


if __name__ == "__main__":
    for path, line in bundled_cores().values():
        print(path, line)
