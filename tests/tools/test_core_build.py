"""The build of the cores: tools/core_build.py."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import core_build

WORKFLOW = """
      - name: Setup Go
        uses: actions/setup-go@v5
        with:
          go-version: {}
      - name: Setup Go again
        with:
          go-version: {}
"""


class CoreBuildTests(unittest.TestCase):
    def test_go_version_comes_from_upstream(self):
        self.assertEqual(core_build.go_version(WORKFLOW.format("1.27.5", "~1.27.5")), "1.27.5")
        self.assertEqual(core_build.go_version(WORKFLOW.format("'1.28.0'", '"^1.28.0"')), "1.28.0")
        for text in (WORKFLOW.format("1.27.5", "1.26.11"), "jobs: {}", WORKFLOW.format("stable", "stable")):
            with self.assertRaises(SystemExit):
                core_build.go_version(text)

    def test_editions(self):
        lite = ["with_quic", "with_dhcp", "with_wireguard", "with_utls", "with_clash_api", "badlinkname", "tfogo_checklinkname0"]
        self.assertEqual(core_build.tags("lite"), lite)
        self.assertEqual(core_build.tags("full"), lite + ["with_naive_outbound", "with_openvpn", "with_openconnect", "with_ikev2", "with_sstp", "with_musl"])

    def test_new_upstream_tag_is_reported(self):
        recipe = core_build.RECIPE["tags"]
        upstream = ",".join(recipe["lite"] + recipe["full"] + recipe["unused"])
        self.assertEqual(core_build.tag_changes(upstream), [])
        changes = core_build.tag_changes(upstream.replace("with_quic", "with_quic3") + ",with_x\n")
        self.assertEqual(changes, ["upstream has a new build tag: with_quic3", "upstream has a new build tag: with_x",
                                   "upstream no longer builds with: with_quic"])
        # Upstream builds go on: somebody decides later whether the tag is wanted.
        out = io.StringIO()
        with redirect_stdout(out):
            core_build.report(changes, github=True)
        self.assertEqual(out.getvalue().splitlines()[1], "::warning title=Core build tags::upstream has a new build tag: with_x")

    def test_size_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "sing-box"
            file.write_bytes(b"\0" * core_build.RECIPE["max_size"]["lite"])
            core_build.check_size(file, "lite")
            file.write_bytes(b"\0" * (core_build.RECIPE["max_size"]["lite"] + 1))
            with self.assertRaises(SystemExit):
                core_build.check_size(file, "lite")
            core_build.check_size(file, "full")

    def test_core_id_names_version_and_build(self):
        self.assertEqual(core_build.core_id("1.15.0-beta.4"), f"1.15.0-beta.4-r{core_build.RECIPE['build']}")
        for version in ("v1.15.0", "1.15", "1.15.0-beta", "1.15.0-beta.4-r1", "1.15.0;id", "../1.15.0"):
            with self.assertRaises(SystemExit):
                core_build.core_id(version)

    def test_bundled_core_is_one_that_the_recipe_builds(self):
        bundled = json.loads((ROOT / "tools/bundled_core.json").read_text())
        self.assertEqual(core_build.core_id(bundled["version"]), f"{bundled['version']}-r{bundled['build']}")
        self.assertIn(bundled["edition"], core_build.EDITIONS)


if __name__ == "__main__":
    unittest.main()
