#!/usr/bin/env python3
"""Publish the cores of a plan on GitHub, then the list that routers read.

    python3 tools/core_release.py --plan build/release-plan.json --cores build/cores --key FILE

A core's release never changes once it is public: it starts as a draft, its
files are compared, it is published, and the public files are compared again.
The signed list in the release "core-feed" moves last, and names a core only
after its public files were looked at, so that a router never sees a core that
cannot be downloaded. In a GitHub workflow its hash becomes the output "feed".
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

import core_index
from core_build import ARCHES, EDITIONS, ROOT, core_id

REPO = "thetapilla/airbox-koolshare"
NONE = dict.fromkeys(core_index.CHANNELS)
FEED_NOTES = "供插件页面「检查更新」读取的签名索引。核心在各自的发行版里。\n"


class GitHub:
    """The releases of the repository, through the gh command and the public addresses."""

    def gh(self, *args, missing=False):
        result = subprocess.run(["gh", *map(str, args), "--repo", REPO], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode:
            if missing and "release not found" in result.stderr:
                return None
            raise SystemExit(f"gh {' '.join(map(str, args[:3]))}: {result.stderr.strip()}")
        return result.stdout

    def release(self, tag):
        """Whether the release TAG is a draft, or None when there is none."""
        found = self.gh("release", "view", tag, "--json", "isDraft", missing=True)
        return found and json.loads(found)

    def create(self, tag, title, notes, files, target, draft):
        # "Latest" is for the plugin's own packages.
        self.gh("release", "create", tag, *files, "--title", title, "--notes", notes, "--target", target, "--latest=false",
                *(["--draft"] if draft else []))

    def delete(self, tag):
        self.gh("release", "delete", tag, "--yes")

    def download(self, tag, folder):
        self.gh("release", "download", tag, "--dir", folder)

    def publish(self, tag):
        self.gh("release", "edit", tag, "--draft=false", "--latest=false")

    def upload(self, tag, file):
        self.gh("release", "upload", tag, file, "--clobber")

    def fetch(self, path, missing=False):
        """A public file, as a router gets it. A new one may take a moment to appear."""
        for attempt in range(1 if missing else 6):
            try:
                with urllib.request.urlopen(f"https://github.com/{REPO}/releases/download/{path}", timeout=300) as answer:
                    return answer.read()
            except urllib.error.HTTPError as error:
                error.close()
                if error.code == 404 and missing:
                    return None
                if error.code not in (404, 500, 502, 503, 504):
                    raise
                problem = error
            time.sleep(5)
        raise SystemExit(f"cannot download {path}: {problem}")


def notes(version, core):
    """What a core's release says."""
    commit = core["commit"]
    return f"""## 更新内容

- 用 sing-box {version} 的官方源码编译，源码没有改动，构建编号为 `r{core['build']}`。
- 32 位和 64 位 ARM 各有 lite 和 full 两个版本。full 在 lite 之外加上 NaiveProxy、OpenVPN、OpenConnect、IKEv2 和 SSTP。
- 上游变更见 [sing-box 更新日志](https://sing-box.sagernet.org/changelog/)。

## 使用方式

在插件页面的「核心」一栏点「检查更新」，再点「下载并更换」。

## 来源与校验

[官方源码提交](https://github.com/SagerNet/sing-box/commit/{commit})，用 Go {core['go']} 编译；编译配方见仓库里的 `tools/core_recipe.json`。签名索引、SHA-256 校验值和构建信息见附件。

sing-box 以 GPL-3.0 或更新版本发布，版权归其作者所有。Airbox 与 sing-box 官方没有关联。
"""


def same_files(files, get, tag):
    """Stop unless GET returns every file as it is here."""
    for file in files:
        if hashlib.sha256(get(file.name)).digest() != hashlib.sha256(file.read_bytes()).digest():
            raise SystemExit(f"{tag}: {file.name} differs from the file that was built")


def signed(text, key, public):
    """TEXT with a signature that the plugin accepts."""
    result = core_index.sign(text, key)
    core_index.read(result, public)
    return result


def published(github, name, public):
    """The descriptions of a public core's four files, after a look at the files themselves."""
    cores = core_index.read(github.fetch(f"core-v{name}/index.txt").decode(), public)[1]
    for core in cores:
        if not core_index.fits(core, github.fetch(core_index.path(core))):
            raise SystemExit(f"{core_index.path(core)} is not the file that its release describes. Delete that release, and the next run makes it again")
    return cores


def release_core(github, version, folder, key, public, target, listed=()):
    """Make a public release of the four cores of VERSION and return their descriptions. LISTED are the cores of the list
    that routers and the mirror have now."""
    name = core_id(version)
    tag = f"core-v{name}"
    cores = [json.loads((folder / name / edition / arch / "build.json").read_text()) for edition in EDITIONS for arch in ARCHES]
    # Each was built on a machine of its own, which asked upstream for the version itself.
    if len({(core["commit"], core["go"]) for core in cores}) != 1:
        raise SystemExit(f"{tag}: the four cores were not built from the same source. Run the workflow again")
    # A release that is gone may still be named by that list. Other files must not take the place of its files.
    named = {core_index.path(core): core["sha256"] for core in listed if core["id"] == name}
    if named and named != {core_index.path(core): core["sha256"] for core in cores}:
        raise SystemExit(f"{tag}: the published list names other files. Raise the build number in tools/core_recipe.json")
    existing = github.release(tag)
    if existing is not None and not existing["isDraft"]:
        listed = published(github, name, public)
        if {core_index.path(core): core["sha256"] for core in listed} != {core_index.path(core): core["sha256"] for core in cores}:
            raise SystemExit(f"{tag} is public with other files. Raise the build number in tools/core_recipe.json")
        return listed
    if existing is not None:
        # A draft that an earlier run could not finish. Nobody has seen it.
        github.delete(tag)
    with tempfile.TemporaryDirectory() as temporary:
        stage, files = Path(temporary) / "files", []
        stage.mkdir()
        for core in cores:
            file = stage / core_index.path(core).split("/")[1]
            file.write_bytes((folder / name / core["edition"] / core["arch"] / "sing-box").read_bytes())
            if not core_index.fits(core, file.read_bytes()):
                raise SystemExit(f"{file.name} is not the file that was built")
            files.append(file)
        sums = "".join(f"{core['sha256']}  {file.name}\n" for core, file in sorted(zip(cores, files), key=lambda pair: pair[1].name))
        for extra, text in (("SHA256SUMS", sums), ("build-metadata.json", json.dumps(cores, indent=1) + "\n"),
                            ("index.txt", signed(core_index.render(NONE, cores), key, public))):
            (stage / extra).write_text(text)
            files.append(stage / extra)
        github.create(tag, f"core-{name}", notes(version, cores[0]), files, target, draft=True)
        back = Path(temporary) / "back"
        back.mkdir()
        github.download(tag, back)
        same_files(files, lambda file: (back / file).read_bytes(), tag)
        github.publish(tag)
        same_files(files, lambda file: github.fetch(f"{tag}/{file}"), tag)
    return cores


def earlier_build(name, current):
    """Whether the core NAME is the version of the core CURRENT under a lower build number."""
    if not name or not current:
        return False
    (version, _, build), (now, _, now_build) = name.rpartition("-r"), current.rpartition("-r")
    return version == now and int(build) < int(now_build)


def publish(github, plan, folder, key, public=core_index.PUBLIC_KEY, target="main"):
    """Carry out a plan of tools/core_plan.py. Returns whether the list of cores has changed, and the hash of the list that
    is public now."""
    current = github.fetch("core-feed/index.txt", missing=True)
    listed = core_index.read(current.decode(), public) if current is not None else (NONE, [])
    # A plan that a newer one has overtaken would take the channels back. One that has been carried out already may run again.
    if "feed" in plan and plan["feed"] != (current and hashlib.sha256(current).hexdigest()) and listed[0] != plan["channels"]:
        raise SystemExit("the list of cores has changed since this plan was made: a new run makes a new one")
    # A run of an older commit, started again, has the build number of an older recipe.
    if back := sorted(channel for channel, name in plan["channels"].items() if earlier_build(name, listed[0].get(channel))):
        raise SystemExit(f"this plan takes {', '.join(back)} back to an earlier build of the same version: it comes from an older recipe")
    cores = {}
    for version in plan["build"]:
        cores[core_id(version)] = release_core(github, version, folder, key, public, target, listed[1])
    for name in sorted({name for name in plan["channels"].values() if name} - set(cores)):
        cores[name] = published(github, name, public)
    offered = [core for name, found in cores.items() if name in plan["channels"].values() for core in found]
    text = core_index.render(plan["channels"], offered)
    if current is not None and core_index.render(*listed) == text:
        return False, hashlib.sha256(current).hexdigest()
    with tempfile.TemporaryDirectory() as temporary:
        index = Path(temporary) / "index.txt"
        index.write_text(signed(text, key, public))
        feed = github.release("core-feed")
        if feed is None:
            github.create("core-feed", "Core feed", FEED_NOTES, [index], target, draft=False)
        else:
            github.upload("core-feed", index)
            # An earlier run may have stopped before the release was public.
            if feed["isDraft"]:
                github.publish("core-feed")
        return True, hashlib.sha256(index.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plan", type=Path, default=ROOT / "build/release-plan.json")
    parser.add_argument("--cores", type=Path, default=ROOT / "build/cores")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--target", default="main", help="the commit that the releases name")
    args = parser.parse_args()
    changed, feed = publish(GitHub(), json.loads(args.plan.read_text()), args.cores, args.key, target=args.target)
    print("the list of cores has changed" if changed else "the list of cores is up to date")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a") as lines:
            lines.write(f"feed={feed}\n")


if __name__ == "__main__":
    main()
