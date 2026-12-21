"""The installation packages: tools/package.py."""
import hashlib
import io
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import package


class PackageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.cores = {}
        for arch in ("arm64", "arm"):
            (self.dir / arch).write_bytes(f"core {arch}".encode() * 100)
            self.cores[arch] = self.dir / arch, f"core 1.15.0-beta.4-r1 lite {arch} 900 {'0' * 64}"

    def build(self, name):
        out = self.dir / name
        package.build(out, self.cores)
        return out

    def test_packages(self):
        out = self.build("a")
        names = [f"airbox_0.1.0_{platform}.tar.gz" for platform in ("hnd", "hnd64", "ipq32", "mtk", "qca", "universal")]
        self.assertEqual(sorted(path.name for path in out.iterdir()), ["SHA256SUMS", *names])
        self.assertEqual((out / "SHA256SUMS").read_text(), "".join(f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n" for name in names))
        # The same input gives the same bytes.
        again = self.build("b")
        for name in names:
            self.assertEqual((out / name).read_bytes(), (again / name).read_bytes(), name)

    def test_content(self):
        out = self.build("a")
        valid = {"hnd": "hnd", "hnd64": "hnd", "mtk": "mtk", "ipq32": "ipq32", "qca": "qca", "universal": "hnd\nmtk\nipq32\nqca"}
        arches = {"hnd": ["arm"], "hnd64": ["arm64"], "mtk": ["arm64"], "ipq32": ["arm"], "qca": ["arm"], "universal": ["arm", "arm64"]}
        for platform in valid:
            with self.subTest(platform), tarfile.open(out / f"airbox_0.1.0_{platform}.tar.gz") as tar:
                files = {member.name.removeprefix("airbox/"): member for member in tar.getmembers() if member.isfile()}
                text = {name: tar.extractfile(member).read() for name, member in files.items()}
                self.assertEqual({member.name.split("/")[0] for member in tar.getmembers()}, {"airbox"})
                self.assertEqual(text[".valid"].decode(), valid[platform] + "\n")
                self.assertEqual(sorted(name.split("/")[1] for name in files if name.startswith("core/") and name.endswith("sing-box")), arches[platform])
                # Every file is in the list, with its hash.
                self.assertEqual(text["manifest"].decode(), "".join(f"{hashlib.sha256(text[name]).hexdigest()}  ./{name}\n" for name in sorted(files) if name != "manifest"))
                # What the software center looks for
                self.assertIn("webs/Module_airbox.asp", files)
                self.assertNotRegex(text["install.sh"], rb"detect_package|ks_tar_install")
                body = [line for line in text["webs/Module_airbox.asp"].decode().splitlines() if "body" in line and "app" in line and "onload" in line and "skin" in line]
                self.assertEqual(len(body), 1)
                for name, member in files.items():
                    program = name in ("install.sh", "uninstall.sh") or name.startswith(("scripts/", "init.d/")) or name.endswith("/sing-box")
                    self.assertEqual(member.mode, 0o755 if program else 0o644, name)
                # Only what belongs to the plugin, and nothing secret
                allowed = r"(\.valid|LICENSE|NOTICE|version|manifest|release\.pem|(un)?install\.sh|scripts/airbox_\w+(\.sh)?|init\.d/[SN]98airbox\.sh|webs/Module_airbox\.asp|res/(airbox\.[0-9a-f]{12}\.(js|css)|icon-airbox\.png)|core/arm(64)?/(sing-box|info))"
                self.assertEqual([name for name in files if not re.fullmatch(allowed, name)], [])
                self.assertEqual([name for name, data in text.items() if b"PRIVATE KEY" in data], [])

    def test_the_software_center_takes_every_package(self):
        # It compares whole words of .valid with the platform of the router, and counts hnd_v7 and hnd_v8 as hnd.
        out = self.build("a")
        routers = {"hnd": {"hnd"}, "hnd64": {"hnd"}, "mtk": {"mtk"}, "ipq32": {"ipq32"}, "qca": {"qca"}, "universal": {"hnd", "mtk", "ipq32", "qca"}}
        for platform, tags in routers.items():
            with self.subTest(platform), tarfile.open(out / f"airbox_0.1.0_{platform}.tar.gz") as tar:
                words = re.split(r"[\s,;|]+", tar.extractfile("airbox/.valid").read().decode())
                self.assertEqual({"hnd" if word in ("hnd_v7", "hnd_v8") else word for word in words if word}, tags)

    def test_the_page_loads_the_files_of_this_package(self):
        # The firmware's web server finds a style sheet only without a query, and lets browsers keep it for an hour.
        # The version stays the same while a package is replaced, so the names of the files say what is in them.
        out = self.build("a")
        for platform in package.PLATFORMS:
            with self.subTest(platform), tarfile.open(out / f"airbox_0.1.0_{platform}.tar.gz") as tar:
                page = tar.extractfile("airbox/webs/Module_airbox.asp").read().decode()
                own = re.findall(r'(?:href|src)="(/res/airbox[^"]*)"', page)
                self.assertEqual(sorted(re.sub(r"[0-9a-f]{12}", "HASH", address) for address in own), ["/res/airbox.HASH.css", "/res/airbox.HASH.js"])
                for address in own:
                    data = tar.extractfile(f"airbox{address}").read()
                    self.assertIn(f".{hashlib.sha256(data).hexdigest()[:12]}.", address)

    def test_scripts_are_valid(self):
        for path in sorted((ROOT / "plugin").rglob("*")):
            if path.suffix == ".sh" or path.parent.name == "scripts":
                self.assertEqual(subprocess.run(["sh", "-n", path]).returncode, 0, path)


if __name__ == "__main__":
    unittest.main()
