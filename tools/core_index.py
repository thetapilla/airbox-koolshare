#!/usr/bin/env python3
"""The list of cores that the plugin reads: what each update channel offers, and the size and hash of every core.

It is a text file that the router's awk can read, with a signature over
everything before its last line:

    airbox-core-index 1
    channel release -
    channel rc -
    channel beta 1.15.0-beta.4-r1
    channel alpha 1.15.0-beta.4-r1
    core 1.15.0-beta.4-r1 lite arm64 9363456 SHA256
    signature BASE64

    python3 tools/core_index.py index.txt          check a list and print what it says
"""
import argparse
import base64
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_KEY = ROOT / "plugin/release.pem"
CHANNELS = ("release", "rc", "beta", "alpha")
FIRST = "airbox-core-index 1"
ID = r"\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?-r\d+"


def path(core):
    """Where a core lies below the releases of the repository, and below the mirror."""
    return f"core-v{core['id']}/airbox-core_{core['id']}_{core['edition']}_{core['arch']}"


def fits(core, data):
    """Whether DATA is the file that a list describes."""
    return (len(data), hashlib.sha256(data).hexdigest()) == (core["size"], core["sha256"])


def render(channels, cores):
    """The text of the list, without its signature."""
    for name in CHANNELS:
        offered = {(core["edition"], core["arch"]) for core in cores if core["id"] == channels[name]}
        if channels[name] and offered != {(edition, arch) for edition in ("lite", "full") for arch in ("arm64", "arm")}:
            raise SystemExit(f"the {name} channel offers {channels[name]}, but not every core of it is there")
    lines = [FIRST, *(f"channel {name} {channels[name] or '-'}" for name in CHANNELS),
             *sorted(f"core {core['id']} {core['edition']} {core['arch']} {core['size']} {core['sha256']}" for core in cores)]
    return "\n".join(lines) + "\n"


def openssl(*args, text=None):
    return subprocess.run(["openssl", *map(str, args)], input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def sign(text, key):
    result = openssl("dgst", "-sha256", "-sign", key, text=text.encode())
    if result.returncode:
        raise SystemExit("cannot sign the list")
    return text + f"signature {base64.b64encode(result.stdout).decode()}\n"


def read(text, key=PUBLIC_KEY):
    """The channels and the cores of a signed list."""
    body, _, last = text.rstrip("\n").rpartition("\n")
    body += "\n"
    if not last.startswith("signature ") or not body.startswith(FIRST + "\n") or text != body + last + "\n":
        raise SystemExit("not a list of cores")
    with tempfile.NamedTemporaryFile() as signature:
        try:
            signature.write(base64.b64decode(last.removeprefix("signature "), validate=True))
        except ValueError:
            raise SystemExit("the signature is not valid")
        signature.flush()
        if openssl("dgst", "-sha256", "-verify", key, "-signature", signature.name, text=body.encode()).returncode:
            raise SystemExit("the signature is not valid")
    channels = {name: None if offered == "-" else offered for name, offered in re.findall(rf"^channel (\w+) (-|{ID})$", body, re.M)}
    cores = [{"id": name, "edition": edition, "arch": arch, "size": int(size), "sha256": digest}
             for name, edition, arch, size, digest in re.findall(rf"^core ({ID}) (lite|full) (arm64|arm) (\d+) ([0-9a-f]{{64}})$", body, re.M)]
    return channels, cores


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("index", type=Path)
    parser.add_argument("--key", type=Path, default=PUBLIC_KEY)
    args = parser.parse_args()
    channels, cores = read(args.index.read_text(), args.key)
    print(render(channels, cores), end="")


if __name__ == "__main__":
    main()
