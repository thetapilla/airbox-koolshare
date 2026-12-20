"""The documents agree with the repository: links, the example config, the packages, the build tags, the limits."""
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import package

DOCS = [ROOT / name for name in ("README.md", "CHANGELOG.md", "CONTRACT.md", "docs/USER-GUIDE.md", "docs/BUILD.md", "docs/TESTING.md")]


def anchors(path):
    """The anchors that GitHub gives to the headings of a document."""
    text = re.sub(r"```.*?```", "", path.read_text(), flags=re.S)
    return {re.sub(r"[^\w\- ]", "", heading.replace("`", "")).strip().lower().replace(" ", "-") for heading in re.findall(r"^#+ (.+)$", text, re.M)}


class DocsTests(unittest.TestCase):
    def read(self, name):
        return (ROOT / name).read_text()

    def test_links(self):
        for path in DOCS:
            for target in re.findall(r"\]\(([^)\s]+)\)", path.read_text()) + re.findall(r'(?:src|href)="([^"]+)"', path.read_text()):
                with self.subTest(f"{path.name}: {target}"):
                    if re.match(r"[a-z]+:", target):
                        self.assertTrue(target.startswith("https://"), target)
                        continue
                    name, _, anchor = target.partition("#")
                    file = (path.parent / name).resolve() if name else path
                    self.assertTrue(file.exists())
                    if anchor:
                        self.assertIn(anchor, anchors(file))

    def test_commands_name_files_that_exist(self):
        for path in DOCS:
            for name in re.findall(r"(?:python3|node) ((?:tools|tests)/\S+\.(?:py|mjs))", path.read_text()):
                self.assertTrue((ROOT / name).exists(), f"{path.name}: {name}")

    def test_the_example_is_the_tested_one(self):
        self.assertIn(self.read("tests/example.jsonc").strip(), self.read("docs/USER-GUIDE.md"))

    def test_packages(self):
        self.assertEqual(set(re.findall(r"^\| `_(\w+)` \|", self.read("README.md"), re.M)), set(package.PLATFORMS))

    def test_build_tags(self):
        recipe = json.loads(self.read("tools/core_recipe.json"))
        rows = dict(re.findall(r"^\| (lite|full) \| (.+?) \|", self.read("docs/BUILD.md"), re.M))
        self.assertEqual(re.findall(r"`(\w+)`", rows["lite"]), recipe["tags"]["lite"])
        self.assertEqual(re.findall(r"`(\w+)`", rows["full"]), recipe["tags"]["full"] + recipe["tags"]["static"])

    def test_limits(self):
        store, guide = self.read("plugin/scripts/airbox_store.sh"), self.read("docs/USER-GUIDE.md")
        self.assertIn("1048576", store)
        self.assertRegex(store, r"\b32\b")
        self.assertIn("单份最大 1 MiB，最多 32 份", guide)

    def test_hints(self):
        """Every reminder of the page has an explanation under its own words."""
        guide = self.read("docs/USER-GUIDE.md")
        for hint in re.findall(r"found\.push\('([^']+)'\)", self.read("plugin/res/airbox.js")):
            self.assertIn(hint, guide)


if __name__ == "__main__":
    unittest.main()
