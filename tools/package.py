#!/usr/bin/env python3
"""Build the installation packages: one for each platform of the software center, and one for all of them.

    python3 tools/package.py [--output FOLDER]        default: ../dist

They contain the core that tools/bundled_core.json names, for a fresh
installation: from build/cores when tools/core_build.py has built it here, else
from its release. The same input gives the same bytes.
"""
import argparse
import concurrent.futures
import gzip
import hashlib
import io
from pathlib import Path
import shutil
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MODULE = "airbox"
VERSION = (ROOT / "VERSION").read_text().strip()
# platform: (the lines of .valid, the architectures of the cores inside). The
# software center compares .valid with the platform of the router, which says
# nothing about the kernel. The installer looks at that.
PLATFORMS = {"hnd": (("hnd",), ("arm",)), "hnd64": (("hnd",), ("arm64",)), "ipq32": (("ipq32",), ("arm",)), "mtk": (("mtk",), ("arm64",)),
             "qca": (("qca",), ("arm",)), "universal": (("hnd", "mtk", "ipq32", "qca"), ("arm64", "arm"))}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stage(target, platform, cores):
    """Write the content of a package to TARGET. CORES has (file, info line) for each architecture."""
    valid, arches = PLATFORMS[platform]
    shutil.copytree(ROOT / "plugin", target, ignore=shutil.ignore_patterns(".DS_Store"))
    for name in ("LICENSE", "NOTICE"):
        shutil.copyfile(ROOT / name, target / name)
    (target / "version").write_text(VERSION + "\n")
    (target / ".valid").write_text("\n".join(valid) + "\n")
    for arch in arches:
        file, info = cores[arch]
        (target / "core" / arch).mkdir(parents=True)
        shutil.copyfile(file, target / "core" / arch / "sing-box")
        (target / "core" / arch / "info").write_text(info + "\n")
    # A package may be replaced without a new version, and browsers keep a style
    # sheet for an hour. So the name of each file says what is in it. A query
    # would not do: the firmware's web server finds a style sheet only without one.
    page = target / "webs/Module_airbox.asp"
    text = page.read_text()
    for name in ("airbox.js", "airbox.css"):
        if text.count(f'"/res/{name}"') != 1:
            raise SystemExit(f"the page has to load {name} once")
        file = target / "res" / name
        named = f"{file.stem}.{sha256(file)[:12]}{file.suffix}"
        text = text.replace(f'"/res/{name}"', f'"/res/{named}"')
        file.rename(file.with_name(named))
    page.write_text(text)
    files = sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file())
    for name in files:
        program = name in ("install.sh", "uninstall.sh") or name.startswith(("scripts/", "init.d/")) or name.endswith("/sing-box")
        (target / name).chmod(0o755 if program else 0o644)
    (target / "manifest").write_text("".join(f"{sha256(target / name)}  ./{name}\n" for name in files))
    (target / "manifest").chmod(0o644)


def archive(source, output):
    """Pack the folder SOURCE as MODULE, without anything that depends on the time or the machine."""
    with output.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as packed, \
            tarfile.open(fileobj=packed, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path in [source, *sorted(source.rglob("*"))]:
            entry = tarfile.TarInfo((Path(MODULE) / path.relative_to(source)).as_posix())
            entry.uname = entry.gname = "root"
            if path.is_dir():
                entry.type, entry.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(entry)
            else:
                data = path.read_bytes()
                entry.mode, entry.size = path.stat().st_mode & 0o777, len(data)
                tar.addfile(entry, io.BytesIO(data))


def build(output, cores):
    output.mkdir(parents=True, exist_ok=True)

    def one(platform):
        with tempfile.TemporaryDirectory() as folder:
            stage(Path(folder) / MODULE, platform, cores)
            file = output / f"{MODULE}_{VERSION}_{platform}.tar.gz"
            archive(Path(folder) / MODULE, file)
            return file
    with concurrent.futures.ThreadPoolExecutor() as pool:
        files = sorted(pool.map(one, PLATFORMS))
    (output / "SHA256SUMS").write_text("".join(f"{sha256(file)}  {file.name}\n" for file in files))
    return files


def main():
    from prepare_bundle import bundled_cores
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "dist")
    args = parser.parse_args()
    for file in build(args.output, bundled_cores()):
        print(f"{file} {file.stat().st_size / 2**20:.1f} MiB")


if __name__ == "__main__":
    main()
