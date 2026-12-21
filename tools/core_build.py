#!/usr/bin/env python3
"""Build the core: upstream's sing-box with the build tags of tools/core_recipe.json.

    python3 tools/core_build.py                                     all four cores of the bundled version
    python3 tools/core_build.py --version 1.15.0-beta.4 --edition lite --arch arm64

Upstream's commit fixes the source, its build workflow the Go version, and the
builder image everything else. Each core goes to build/cores/ID/EDITION/ARCH
with a build.json that describes it. A core that the same recipe has built
before is kept.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading

import images

ROOT = Path(__file__).resolve().parents[1]
RECIPE = json.loads((ROOT / "tools/core_recipe.json").read_text())
BUNDLED = json.loads((ROOT / "tools/bundled_core.json").read_text())
CORES = ROOT / "build/cores"
CACHE = ROOT / ".cache"
UPSTREAM = "https://github.com/SagerNet/sing-box"
EDITIONS, ARCHES = ("lite", "full"), ("arm64", "arm")
VERSION = re.compile(r"\d+\.\d+\.\d+(-(alpha|beta|rc)\.\d+)?")


def core_id(version):
    """The name of the core that this recipe makes of an upstream version."""
    if not VERSION.fullmatch(version):
        raise SystemExit(f"not a sing-box version: {version}")
    return f"{version}-r{RECIPE['build']}"


def tags(edition):
    groups = RECIPE["tags"]
    return groups["lite"] if edition == "lite" else groups["lite"] + groups["full"] + groups["static"]


def go_version(workflow):
    """The one Go version that upstream's build workflow uses."""
    found = set(re.findall(r"""go-version:\s*['"]?[~^]?(\S+?)['"]?\s*$""", workflow, re.M))
    if len(found) != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", min(found)):
        raise SystemExit(f"cannot tell upstream's Go version: {sorted(found) or 'none named'}")
    return found.pop()


def tag_changes(upstream):
    """What changed in upstream's default build tags since the recipe was written."""
    groups = RECIPE["tags"]
    now, known = [tag for tag in upstream.strip().split(",") if tag], groups["lite"] + groups["full"] + groups["unused"]
    return ([f"upstream has a new build tag: {tag}" for tag in now if tag not in known]
            + [f"upstream no longer builds with: {tag}" for tag in known if tag not in now])


def report(changes, github=os.environ.get("GITHUB_ACTIONS") == "true"):
    """Warnings go to standard error: --resolve prints a plan on standard output."""
    for change in changes:
        print(("::warning title=Core build tags::" if github else "Warning: ") + change, file=sys.stderr, flush=True)


def check_size(path, edition):
    size, limit = path.stat().st_size, RECIPE["max_size"][edition]
    if size > limit:
        raise SystemExit(f"{path}: {size} bytes, more than the {limit} that the {edition} edition may have")


def git(*args, **kwargs):
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE, text=True, **kwargs).stdout


def commit_of(version):
    """The commit that upstream's tag names."""
    refs = dict(line.split("\t")[::-1] for line in git("ls-remote", UPSTREAM, f"refs/tags/v{version}", f"refs/tags/v{version}^{{}}").splitlines())
    commit = refs.get(f"refs/tags/v{version}^{{}}") or refs.get(f"refs/tags/v{version}")
    if not commit:
        raise SystemExit(f"upstream has no version {version}")
    return commit


def source(commit):
    """Upstream's files at COMMIT. Git checks them against the commit's own hash."""
    target = CACHE / "source" / commit
    if not (target / ".complete").exists():
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        git("init", "-q", cwd=target)
        git("fetch", "-q", "--depth=1", UPSTREAM, commit, cwd=target)
        git("-c", "advice.detachedHead=false", "checkout", "-q", commit, cwd=target)
        (target / ".complete").touch()
    return target


def builder():
    """The image that builds: the one that the recipe pins, or the one of this checkout."""
    image = RECIPE["builder"]
    if image is None:
        return images.ensure("builder")
    if not images.quiet("docker", "image", "inspect", image):
        subprocess.run(["docker", "pull", "-q", image], check=True, stdout=sys.stderr)
    return image


def resolve(version):
    """Everything that a build of VERSION depends on, so that several machines can build the same."""
    saved = CORES / core_id(version) / "plan.json"
    try:
        plan = json.loads(saved.read_text())
        if isinstance(plan, dict) and {"version", "commit", "go"} <= plan.keys():
            return plan
    except (FileNotFoundError, ValueError):
        pass
    commit = commit_of(version)
    tree = source(commit)
    report(tag_changes((tree / "release/DEFAULT_BUILD_TAGS").read_text()))
    plan = {"version": version, "commit": commit, "go": go_version((tree / ".github/workflows/build.yml").read_text())}
    saved.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=saved.parent, prefix="plan.", suffix=".new")
    try:
        with os.fdopen(descriptor, "w") as output:
            output.write(json.dumps(plan) + "\n")
        os.replace(temporary, saved)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return plan


_fetching = threading.Lock()


def fingerprint(plan, edition):
    """Stands for everything that decides what a build produces."""
    recipe = {"build": RECIPE["build"], "tags": tags(edition), "script": (ROOT / "tools/core_build.sh").read_text(),
              "builder": RECIPE["builder"] or images.name("builder"), **plan}
    return hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()


def kept(target, digest):
    """The description of a core that the recipe DIGEST built before, while its file is the one described."""
    try:
        info = json.loads((target / "build.json").read_text())
        if info["recipe"] == digest and hashlib.sha256((target / "sing-box").read_bytes()).hexdigest() == info["sha256"]:
            return info
    except (OSError, ValueError, KeyError):
        pass
    return None


def build(plan, edition, arch):
    """Build one core and return its description."""
    name, target = core_id(plan["version"]), CORES / core_id(plan["version"]) / edition / arch
    digest, described = fingerprint(plan, edition), target / "build.json"
    if info := kept(target, digest):
        check_size(target / "sing-box", edition)
        return info
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    (CACHE / "go-mod").mkdir(parents=True, exist_ok=True)
    (CACHE / "go-build").mkdir(parents=True, exist_ok=True)
    with _fetching:
        image, tree = builder(), source(plan["commit"])
    result = subprocess.run(
        ["docker", "run", "--rm", "--platform=linux/arm64", "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--env", f"VERSION={plan['version']}", "--env", f"GO={plan['go']}", "--env", f"GOARCH={arch}",
         "--env", "TAGS=" + ",".join(tags(edition)), "--mount", f"type=bind,src={tree},dst=/src,readonly",
         "--mount", f"type=bind,src={CACHE / 'go-mod'},dst=/cache/go-mod", "--mount", f"type=bind,src={CACHE / 'go-build'},dst=/cache/go-build",
         "--mount", f"type=bind,src={target},dst=/out", "--mount", f"type=bind,src={ROOT / 'tools/core_build.sh'},dst=/core_build.sh,readonly",
         image, "sh", "/core_build.sh"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode:
        raise SystemExit(f"{name} {edition} {arch}: the build failed\n" + "\n".join(result.stdout.splitlines()[-40:]))
    file, raw = target / "sing-box", target / "sing-box.raw"
    check_size(file, edition)
    file.chmod(0o755)
    info = {"id": name, "version": plan["version"], "build": RECIPE["build"], "edition": edition, "arch": arch, "commit": plan["commit"],
            "go": (target / "go").read_text().strip().removeprefix("go"), "tags": tags(edition), "raw_size": raw.stat().st_size,
            "size": file.stat().st_size, "sha256": hashlib.sha256(file.read_bytes()).hexdigest(), "recipe": digest}
    raw.unlink()
    (target / "go").unlink()
    described.write_text(json.dumps(info, indent=1) + "\n")
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", default=BUNDLED["version"], help="upstream version without the v (default: the bundled one)")
    parser.add_argument("--edition", choices=EDITIONS, help="build only this edition")
    parser.add_argument("--arch", choices=ARCHES, help="build only for this architecture")
    parser.add_argument("--plan", type=Path, help="a file with version, commit and Go version, as --resolve prints them")
    parser.add_argument("--resolve", action="store_true", help="print the plan for the version and stop")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text()) if args.plan else resolve(args.version)
    if args.resolve:
        print(json.dumps(plan))
        return
    wanted = [(edition, arch) for edition in EDITIONS for arch in ARCHES
              if args.edition in (None, edition) and args.arch in (None, arch)]
    with concurrent.futures.ThreadPoolExecutor(len(wanted)) as pool:
        for info in pool.map(lambda core: build(plan, *core), wanted):
            print(f"{info['id']} {info['edition']} {info['arch']}: {info['size'] / 2**20:.1f} MiB "
                  f"({info['raw_size'] / 2**20:.1f} unpacked), Go {info['go']}, sha256 {info['sha256']}", flush=True)


if __name__ == "__main__":
    main()
