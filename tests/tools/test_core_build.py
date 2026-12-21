"""The build of the cores: tools/core_build.py."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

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
        # Upstream builds go on: somebody decides later whether the tag is wanted. What --resolve prints stays a plan.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            core_build.report(changes, github=True)
        self.assertEqual((out.getvalue(), err.getvalue().splitlines()[1]), ("", "::warning title=Core build tags::upstream has a new build tag: with_x"))

    def test_size_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "sing-box"
            file.write_bytes(b"\0" * core_build.RECIPE["max_size"]["lite"])
            core_build.check_size(file, "lite")
            file.write_bytes(b"\0" * (core_build.RECIPE["max_size"]["lite"] + 1))
            with self.assertRaises(SystemExit):
                core_build.check_size(file, "lite")
            core_build.check_size(file, "full")

    def test_a_broken_plan_is_resolved_again(self):
        plan = {"version": "1.15.0-beta.4", "commit": "c" * 40, "go": "1.27.5"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(core_build, "CORES", Path(folder)):
            saved = Path(folder) / core_build.core_id(plan["version"]) / "plan.json"
            saved.parent.mkdir()
            tree = Path(folder) / "source"
            (tree / "release").mkdir(parents=True)
            (tree / ".github/workflows").mkdir(parents=True)
            tags = core_build.RECIPE["tags"]
            (tree / "release/DEFAULT_BUILD_TAGS").write_text(",".join(tags["lite"] + tags["full"] + tags["unused"]))
            (tree / ".github/workflows/build.yml").write_text(WORKFLOW.format(plan["go"], plan["go"]))
            with mock.patch.object(core_build, "commit_of", return_value=plan["commit"]), mock.patch.object(core_build, "source", return_value=tree):
                for broken in ("{", "[]", *(json.dumps({k: v for k, v in plan.items() if k != key}) for key in plan)):
                    with self.subTest(broken=broken):
                        saved.write_text(broken)
                        with saved.open() as old:
                            self.assertEqual(core_build.resolve(plan["version"]), plan)
                            self.assertEqual(old.read(), broken)
                        self.assertEqual(json.loads(saved.read_text()), plan)

    def test_a_core_from_before_has_to_fit_as_well(self):
        plan = {"version": "1.15.0-beta.4", "commit": "c" * 40, "go": "1.27.5"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(core_build, "CORES", Path(folder)):
            target = Path(folder) / core_build.core_id(plan["version"]) / "lite/arm64"
            target.mkdir(parents=True)
            (target / "sing-box").write_bytes(b"core")
            info = {"recipe": core_build.fingerprint(plan, "lite"), "sha256": hashlib.sha256(b"core").hexdigest()}
            (target / "build.json").write_text(json.dumps(info))
            self.assertEqual(core_build.build(plan, "lite", "arm64"), info)
            # The recipe allows less now.
            with mock.patch.dict(core_build.RECIPE["max_size"], lite=3), self.assertRaises(SystemExit):
                core_build.build(plan, "lite", "arm64")

    def test_a_core_from_before_without_its_file_is_built_again(self):
        plan = {"version": "1.15.0-beta.4", "commit": "c" * 40, "go": "1.27.5"}

        class Rebuild(Exception):
            pass
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(core_build, "CORES", Path(folder)):
            target = Path(folder) / core_build.core_id(plan["version"]) / "lite/arm64"
            target.mkdir(parents=True)
            (target / "build.json").write_text(json.dumps({"recipe": core_build.fingerprint(plan, "lite"), "sha256": "0" * 64}))
            with mock.patch.object(core_build.shutil, "rmtree", side_effect=Rebuild), self.assertRaises(Rebuild):
                core_build.build(plan, "lite", "arm64")
            (target / "build.json").write_text("{")
            with mock.patch.object(core_build.shutil, "rmtree", side_effect=Rebuild), self.assertRaises(Rebuild):
                core_build.build(plan, "lite", "arm64")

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
