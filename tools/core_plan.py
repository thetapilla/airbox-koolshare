#!/usr/bin/env python3
"""Decide which cores the update channels should offer, and which of them have to be built.

    python3 tools/core_plan.py [--output FILE]

Every channel offers the newest version of its kinds: release has final
versions, rc adds release candidates, beta and alpha add theirs. Older upstream
series than 1.15 are not offered. In a GitHub workflow the plan also sets the
outputs "build", "publish", "cores", "versions" and "feed".
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re

import core_index
from core_build import ARCHES, EDITIONS, UPSTREAM, VERSION, core_id, git

MINIMUM = (1, 15)
STAGES = {"alpha": 0, "beta": 1, "rc": 2, "release": 3}


def key(version):
    """Orders versions: 1.15.0-alpha.18 < 1.15.0-beta.4 < 1.15.0-rc.1 < 1.15.0."""
    number, _, suffix = version.partition("-")
    stage, _, count = suffix.partition(".")
    return (*map(int, number.split(".")), STAGES[stage or "release"], int(count or 0))


def versions(refs):
    """The versions among the tags that "git ls-remote" lists."""
    names = [line.split("refs/tags/v", 1)[1] for line in refs.splitlines() if "refs/tags/v" in line]
    return [name for name in names if VERSION.fullmatch(name)]


def picks(found):
    """The version that each channel should offer, or None."""
    found = [version for version in found if key(version)[:2] >= MINIMUM]
    return {channel: max((version for version in found if key(version)[3] >= STAGES[channel]), key=key, default=None) for channel in core_index.CHANNELS}


def plan(found, github, public=core_index.PUBLIC_KEY):
    """What the channels should offer, the versions without a release, whether there is anything to publish, and the hash of the
    list of cores that the plan was made from."""
    chosen = picks(found)
    channels = {name: version and core_id(version) for name, version in chosen.items()}
    wanted = sorted({version for version in chosen.values() if version}, key=key)

    def released(version):
        release = github.release(f"core-v{core_id(version)}")
        return release is not None and not release["isDraft"]
    build = [version for version in wanted if not released(version)]
    feed = github.fetch("core-feed/index.txt", missing=True)
    return {"channels": channels, "build": build, "publish": bool(build) or feed is None or core_index.read(feed.decode(), public)[0] != channels,
            "feed": feed and hashlib.sha256(feed).hexdigest()}


def main():
    from core_release import GitHub
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=Path("build/release-plan.json"))
    args = parser.parse_args()
    found = plan(versions(git("ls-remote", "--tags", "--refs", UPSTREAM, "refs/tags/v*")), GitHub())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(found, indent=1) + "\n")
    print(json.dumps(found))
    if output := os.environ.get("GITHUB_OUTPUT"):
        cores = [{"version": version, "edition": edition, "arch": arch} for version in found["build"] for edition in EDITIONS for arch in ARCHES]
        with open(output, "a") as lines:
            lines.write(f"build={json.dumps(bool(cores))}\npublish={json.dumps(found['publish'])}\ncores={json.dumps(cores)}\nversions={json.dumps(found['build'])}\n"
                        f"feed={found['feed'] or ''}\n")


if __name__ == "__main__":
    main()
