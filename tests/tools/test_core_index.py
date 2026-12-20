"""The signed list of cores: tools/core_index.py."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import core_index

CORES = [{"id": "1.15.0-beta.4-r1", "edition": edition, "arch": arch, "size": size, "sha256": f"{size:064x}"}
         for edition, arch, size in (("lite", "arm64", 9363456), ("full", "arm64", 14600000), ("lite", "arm", 9100000), ("full", "arm", 14800000))]
CHANNELS = {"release": None, "rc": None, "beta": "1.15.0-beta.4-r1", "alpha": "1.15.0-beta.4-r1"}


class CoreIndexTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.key, self.public = Path(folder.name) / "key", Path(folder.name) / "public"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.key], check=True)
        subprocess.run(["openssl", "ec", "-in", self.key, "-pubout", "-out", self.public], check=True, stderr=subprocess.DEVNULL)

    def test_the_text(self):
        self.assertEqual(core_index.render(CHANNELS, CORES).splitlines(), [
            "airbox-core-index 1", "channel release -", "channel rc -", "channel beta 1.15.0-beta.4-r1", "channel alpha 1.15.0-beta.4-r1",
            f"core 1.15.0-beta.4-r1 full arm {14800000} {14800000:064x}", f"core 1.15.0-beta.4-r1 full arm64 {14600000} {14600000:064x}",
            f"core 1.15.0-beta.4-r1 lite arm {9100000} {9100000:064x}", f"core 1.15.0-beta.4-r1 lite arm64 {9363456} {9363456:064x}"])

    def test_signing_and_reading_back(self):
        text = core_index.sign(core_index.render(CHANNELS, CORES), self.key)
        self.assertRegex(text.splitlines()[-1], r"^signature [A-Za-z0-9+/]+=*$")
        channels, cores = core_index.read(text, self.public)
        self.assertEqual(channels, CHANNELS)
        self.assertCountEqual(cores, CORES)

    def test_changed_lists_are_refused(self):
        text = core_index.sign(core_index.render(CHANNELS, CORES), self.key)
        for changed in (text.replace("9363456", "9363457"), text.replace("channel rc -\n", ""), "\n".join(text.splitlines()[:-1]) + "\n",
                        text.replace("signature ", "signature A"), text + "core x\n", ""):
            with self.assertRaises(SystemExit):
                core_index.read(changed, self.public)

    def test_every_channel_names_cores_that_are_listed(self):
        with self.assertRaises(SystemExit):
            core_index.render({**CHANNELS, "alpha": "1.16.0-alpha.1-r1"}, CORES)
        # A channel's core comes in every edition and for every architecture.
        with self.assertRaises(SystemExit):
            core_index.render(CHANNELS, CORES[1:])

    def test_file_names(self):
        self.assertEqual(core_index.path(CORES[0]), "core-v1.15.0-beta.4-r1/airbox-core_1.15.0-beta.4-r1_lite_arm64")


if __name__ == "__main__":
    unittest.main()
