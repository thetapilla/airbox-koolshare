#!/usr/bin/env python3
"""The container images that the tests and the builds run in.

An image is named after the content of its directory below tools/images, so a
checkout always finds the image that belongs to it. "ensure" pulls the image
from the GitHub container registry and builds it here when it is not there
yet; the workflow images.yml pushes new ones.

    python3 tools/images.py ensure router
    python3 tools/images.py name router
"""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "ghcr.io/thetapilla"
# image: (directory below tools/images, build target)
IMAGES = {"router": ("test", "router"), "lab": ("test", "lab"), "builder": ("builder", "builder")}


def name(image):
    directory, target = IMAGES[image]
    digest = hashlib.sha256(target.encode())
    for path in sorted((ROOT / "tools/images" / directory).rglob("*")):
        if path.is_file():
            digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return f"{REGISTRY}/airbox-{image}:{digest.hexdigest()[:16]}"


def quiet(*command):
    return subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def build(image):
    directory, target = IMAGES[image]
    result = subprocess.run(["docker", "build", "--progress=plain", "--target", target, "--tag", name(image),
                             str(ROOT / "tools/images" / directory)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode:
        raise SystemExit("\n".join(result.stdout.splitlines()[-60:]) + f"\nCould not build {name(image)}")


def ensure(image):
    """Make the image available here and return its name."""
    reference = name(image)
    if not quiet("docker", "image", "inspect", reference) and not quiet("docker", "pull", reference):
        print(f"Building {reference}", file=sys.stderr, flush=True)
        build(image)
    return reference


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("ensure", "name", "build"))
    parser.add_argument("image", choices=sorted(IMAGES))
    args = parser.parse_args()
    if args.action == "build":
        build(args.image)
    print(ensure(args.image) if args.action == "ensure" else name(args.image))


if __name__ == "__main__":
    main()
