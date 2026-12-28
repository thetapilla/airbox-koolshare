"""Planning, publishing and mirroring cores: tools/core_plan.py, core_release.py and core_mirror.py."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import core_index
import core_mirror
import core_plan
import core_release
import prepare_bundle

# Upstream's tags in December 2026, newest part.
TAGS = ["1.12.13", "1.13.0-rc.4", "1.13.0", "1.13.2", "1.14.0-alpha.34", "1.14.0-beta.1", "1.14.0-rc.2", "1.14.0", "1.14.9", "1.14.10",
        "1.15.0-alpha.1", "1.15.0-alpha.9", "1.15.0-alpha.17", "1.15.0-alpha.18", "1.15.0-beta.1", "1.15.0-beta.2", "1.15.0-beta.3", "1.15.0-beta.4"]


def beta():
    """The version that is bundled here, under the build number of the recipe"""
    return core_release.core_id("1.15.0-beta.4")


class Broken(Exception):
    pass


class GitHub:
    """The releases of a repository. "log" lists what changed, and the change number "fail" goes wrong. For the next "late"
    looks at a file that was replaced, the public address still gives the one from before."""

    def __init__(self):
        self.releases, self.log, self.fail, self.replaced, self.late = {}, [], None, {}, 0

    def change(self, *what):
        if self.fail is not None and len(self.log) == self.fail:
            raise Broken(what)
        self.log.append(what)

    def release(self, tag):
        found = self.releases.get(tag)
        return found and {"isDraft": found["draft"]}

    def create(self, tag, title, notes, files, target, draft):
        self.change("create", tag)
        self.releases[tag] = {"draft": draft, "files": {file.name: file.read_bytes() for file in files}, "title": title, "notes": notes}

    def delete(self, tag):
        assert self.releases[tag]["draft"], "a public release is never deleted"
        self.change("delete", tag)
        del self.releases[tag]

    def download(self, tag, folder):
        for name, data in self.releases[tag]["files"].items():
            (folder / name).write_bytes(data)

    def publish(self, tag):
        self.change("publish", tag)
        self.releases[tag]["draft"] = False

    def upload(self, tag, file):
        self.change("upload", tag, file.name)
        self.replaced[f"{tag}/{file.name}"] = self.releases[tag]["files"].get(file.name)
        self.releases[tag]["files"][file.name] = file.read_bytes()

    def fetch(self, path, missing=False):
        if self.late and path in self.replaced:
            self.late -= 1
            return self.replaced[path]
        tag, name = path.split("/")
        release = self.releases.get(tag)
        if release and not release["draft"] and name in release["files"]:
            return release["files"][name]
        if missing:
            return None
        raise Broken(path)


class Bucket:
    def __init__(self):
        self.files, self.log, self.fail = {}, [], None

    def change(self, *what):
        if self.fail is not None and len(self.log) == self.fail:
            raise Broken(what)
        self.log.append(what)

    def list(self):
        return {key: len(data) for key, data in self.files.items()}

    def get(self, key):
        return self.files.get(key)

    def put(self, key, data, cache, kind):
        self.change("put", key)
        self.files[key] = data

    def delete(self, key):
        self.change("delete", key)
        del self.files[key]


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.key, self.public = self.dir / "key", self.dir / "public"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.key], check=True)
        subprocess.run(["openssl", "ec", "-in", self.key, "-pubout", "-out", self.public], check=True, stderr=subprocess.DEVNULL)
        self.github, self.bucket = GitHub(), Bucket()
        # The packages have another core by and by, and these tests always the same.
        for patch in (mock.patch.dict(prepare_bundle.BUNDLED, version="1.15.0-beta.4", build=int(beta().rsplit("-r", 1)[1])), mock.patch.object(prepare_bundle, "NAME", beta())):
            patch.start()
            self.addCleanup(patch.stop)

    def built(self, version, text="core", build=None):
        """The four cores of VERSION as tools/core_build.py leaves them, with the build number of the recipe unless named."""
        build = build or core_release.core_id.__globals__["RECIPE"]["build"]
        name = f"{version}-r{build}"
        for edition in ("lite", "full"):
            for arch in ("arm64", "arm"):
                target = self.dir / "cores" / name / edition / arch
                target.mkdir(parents=True, exist_ok=True)
                data = f"{text} {name} {edition} {arch}".encode()
                (target / "sing-box").write_bytes(data)
                (target / "build.json").write_text(json.dumps({"id": name, "version": version, "build": build, "edition": edition, "arch": arch, "commit": "c" * 40, "go": "1.27.5",
                                                               "tags": ["with_quic"], "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}))

    def plan(self, tags):
        return core_plan.plan(tags, self.github, self.public)

    def publish(self, plan):
        changed, self.expected = core_release.publish(self.github, plan, self.dir / "cores", self.key, self.public, "main")
        return changed

    def feed(self):
        return core_index.read(self.github.fetch("core-feed/index.txt").decode(), self.public)

    def mirror(self, pause=None):
        with contextlib.redirect_stdout(io.StringIO()):
            return core_mirror.mirror(self.bucket, self.github.fetch, self.expected, self.public, pause)

    # What each channel offers

    def test_channel_picks(self):
        beta = "1.15.0-beta.4"
        self.assertEqual(core_plan.picks(TAGS), {"release": None, "rc": None, "beta": beta, "alpha": beta})
        self.assertEqual(core_plan.picks([*TAGS, "1.15.0-rc.1"]), {"release": None, "rc": "1.15.0-rc.1", "beta": "1.15.0-rc.1", "alpha": "1.15.0-rc.1"})
        later = [*TAGS, "1.15.0-rc.1", "1.15.0", "1.15.1", "1.14.12", "1.16.0-alpha.2", "1.16.0-alpha.10"]
        self.assertEqual(core_plan.picks(later), {"release": "1.15.1", "rc": "1.15.1", "beta": "1.15.1", "alpha": "1.16.0-alpha.10"})
        self.assertEqual(core_plan.picks([*later, "1.16.0-beta.1"])["beta"], "1.16.0-beta.1")
        self.assertEqual(core_plan.picks([]), dict.fromkeys(("release", "rc", "beta", "alpha")))

    def test_upstream_names_that_are_no_versions(self):
        self.assertEqual(core_plan.versions("a\trefs/tags/v1.15.0-beta.4\nb\trefs/tags/v1.15.0-beta.4-openwrt\nc\trefs/tags/v1.15\nd\trefs/tags/naive-1.15.0\n"), ["1.15.0-beta.4"])

    def test_plan(self):
        plan = self.plan(TAGS)
        self.assertEqual(plan, {"channels": {"release": None, "rc": None, "beta": beta(), "alpha": beta()}, "build": ["1.15.0-beta.4"], "publish": True, "feed": None})
        self.built("1.15.0-beta.4")
        self.publish(plan)
        feed = hashlib.sha256(self.github.fetch("core-feed/index.txt")).hexdigest()
        self.assertEqual(self.plan(TAGS), {**plan, "build": [], "publish": False, "feed": feed})
        self.assertEqual(self.expected, feed)
        # A new alpha is built alone.
        plan = self.plan([*TAGS, "1.16.0-alpha.1"])
        self.assertEqual((plan["build"], plan["channels"]["alpha"], plan["channels"]["beta"]), (["1.16.0-alpha.1"], core_release.core_id("1.16.0-alpha.1"), beta()))

    def test_a_release_that_is_gone_is_made_again(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        feed = self.github.fetch("core-feed/index.txt")
        del self.github.releases[f"core-v{beta()}"]
        # The list that routers and the mirror have still names its files: another build of the same name may not take their place.
        self.built("1.15.0-beta.4", "once more")
        plan = self.plan(TAGS)
        self.assertEqual((plan["build"], plan["publish"]), (["1.15.0-beta.4"], True))
        with self.assertRaises(SystemExit) as refused:
            self.publish(plan)
        self.assertIn("build number", str(refused.exception))
        self.assertEqual((f"core-v{beta()}" in self.github.releases, self.github.fetch("core-feed/index.txt")), (False, feed))
        # The same build again, as the recipe makes it, is published once more.
        self.built("1.15.0-beta.4")
        self.publish(plan)
        for core in self.feed()[1]:
            self.assertEqual(hashlib.sha256(self.github.fetch(core_index.path(core))).hexdigest(), core["sha256"])

    def test_a_feed_that_was_left_as_a_draft_is_published(self):
        # An earlier run made the release and stopped before it was public.
        self.built("1.15.0-beta.4")
        self.github.releases["core-feed"] = {"draft": True, "files": {}, "title": "Core feed", "notes": ""}
        self.assertTrue(self.publish(self.plan(TAGS)))
        self.assertEqual(self.feed()[0]["beta"], beta())

    def test_a_new_key(self):
        # The steps of docs/BUILD.md: a new key pair, a higher build number, and no list from before.
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        self.key, self.public = self.dir / "key2", self.dir / "public2"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.key], check=True)
        subprocess.run(["openssl", "ec", "-in", self.key, "-pubout", "-out", self.public], check=True, stderr=subprocess.DEVNULL)
        with self.assertRaises(SystemExit):
            self.plan(TAGS)
        del self.github.releases["core-feed"]
        recipe = core_release.core_id.__globals__["RECIPE"]
        with mock.patch.dict(recipe, build=recipe["build"] + 1):
            self.built("1.15.0-beta.4")
            plan, name = self.plan(TAGS), beta()
            self.assertEqual((plan["build"], plan["channels"]["beta"]), (["1.15.0-beta.4"], name))
            self.publish(plan)
        channels, cores = self.feed()
        self.assertEqual((channels["beta"], {core["id"] for core in cores}), (name, {name}))

    # Publishing

    def test_release(self):
        self.built("1.15.0-beta.4")
        self.assertTrue(self.publish(self.plan(TAGS)))
        self.assertEqual(self.github.log, [("create", f"core-v{beta()}"), ("publish", f"core-v{beta()}"), ("create", "core-feed")])
        release = self.github.releases[f"core-v{beta()}"]
        names = [f"airbox-core_{beta()}_{edition}_{arch}" for edition in ("full", "lite") for arch in ("arm", "arm64")]
        self.assertEqual(sorted(release["files"]), sorted([*names, "SHA256SUMS", "build-metadata.json", "index.txt"]))
        self.assertEqual(release["title"], f"core-{beta()}")
        self.assertIn("https://github.com/SagerNet/sing-box/commit/" + "c" * 40, release["notes"])
        for name in names:
            self.assertIn(f"{hashlib.sha256(release['files'][name]).hexdigest()}  {name}\n", release["files"]["SHA256SUMS"].decode())
        channels, cores = self.feed()
        self.assertEqual((channels["beta"], channels["release"], len(cores)), (beta(), None, 4))
        for core in cores:
            self.assertEqual(hashlib.sha256(self.github.fetch(core_index.path(core))).hexdigest(), core["sha256"])

    def test_a_core_carries_no_mark(self):
        calls = []

        class Recorder(core_release.GitHub):
            def gh(self, *args, missing=False):
                calls.append(args)
        github = Recorder()
        github.create("core-feed", "Core feed", "", [], "main", draft=False)
        github.create(f"core-v{beta()}", f"core-{beta()}", "", [], "main", draft=True)
        github.publish(f"core-v{beta()}")
        for call in calls:
            self.assertIn("--latest=false", call)
            self.assertNotIn("--prerelease", call)
        self.assertEqual(["--draft" in call for call in calls], [False, True, False])

    def test_a_channel_keeps_its_core_when_another_moves_on(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        self.built("1.16.0-alpha.1")
        self.publish(self.plan([*TAGS, "1.16.0-alpha.1"]))
        channels, cores = self.feed()
        self.assertEqual((channels["beta"], channels["alpha"], len(cores)), (beta(), core_release.core_id("1.16.0-alpha.1"), 8))

    def test_published_cores_never_change(self):
        self.built("1.15.0-beta.4")
        plan = self.plan(TAGS)
        self.publish(plan)
        before = json.dumps({tag: sorted(release["files"]) for tag, release in self.github.releases.items()}), list(self.github.log)
        self.built("1.15.0-beta.4", "another")
        with self.assertRaises(SystemExit) as refused:
            self.publish(plan)
        self.assertIn("build number", str(refused.exception))
        self.assertEqual((json.dumps({tag: sorted(release["files"]) for tag, release in self.github.releases.items()}), self.github.log), before)

    def test_index_moves_last(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        feed = self.github.fetch("core-feed/index.txt")
        tags = [*TAGS, "1.15.0-beta.5"]
        self.built("1.15.0-beta.5")
        steps = 0
        while True:
            # Let every change go wrong once. Until the last one, routers see the old list, and it works.
            self.github.fail = len(self.github.log) + steps
            try:
                self.publish(self.plan(tags))
                break
            except Broken:
                self.assertEqual(self.github.fetch("core-feed/index.txt"), feed)
                for core in self.feed()[1]:
                    self.github.fetch(core_index.path(core))
            # The next run makes up for it.
            steps += 1
            self.assertLess(steps, 10)
        self.assertGreater(steps, 0)
        self.assertEqual(self.feed()[0]["beta"], core_release.core_id("1.15.0-beta.5"))
        self.assertEqual(self.github.log[-1], ("upload", "core-feed", "index.txt"))

    def test_a_damaged_upload_is_not_published(self):
        self.built("1.15.0-beta.4")
        create = self.github.create

        def damaged(tag, *args, **kwargs):
            create(tag, *args, **kwargs)
            files = self.github.releases[tag]["files"]
            name = next(name for name in files if name.endswith("lite_arm"))
            files[name] = files[name][:-1]
        self.github.create = damaged
        with self.assertRaises(SystemExit):
            self.publish(self.plan(TAGS))
        self.assertTrue(self.github.releases[f"core-v{beta()}"]["draft"])
        self.assertNotIn("core-feed", self.github.releases)

    def test_a_key_that_the_plugin_does_not_know_publishes_nothing(self):
        other = self.dir / "other"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", other], check=True)
        self.built("1.15.0-beta.4")
        with self.assertRaises(SystemExit):
            core_release.publish(self.github, self.plan(TAGS), self.dir / "cores", other, self.public, "main")
        self.assertEqual((self.github.log, self.github.releases), ([], {}))
        # Nor does the list change when the cores themselves are already public.
        self.publish(self.plan(TAGS))
        feed, done = self.github.fetch("core-feed/index.txt"), list(self.github.log)
        with self.assertRaises(SystemExit):
            core_release.publish(self.github, {"channels": {**self.plan(TAGS)["channels"], "alpha": None}, "build": []}, self.dir / "cores", other, self.public, "main")
        self.assertEqual((self.github.fetch("core-feed/index.txt"), self.github.log), (feed, done))

    def test_the_four_cores_have_one_source(self):
        for what, other in {"commit": "d" * 40, "go": "1.27.6"}.items():
            with self.subTest(what):
                self.built("1.15.0-beta.4")
                described = self.dir / "cores" / beta() / "full/arm/build.json"
                described.write_text(json.dumps({**json.loads(described.read_text()), what: other}))
                with self.assertRaises(SystemExit) as refused:
                    self.publish(self.plan(TAGS))
                self.assertIn("the same source", str(refused.exception))
                self.assertEqual(self.github.log, [])

    def test_the_list_names_only_public_files_that_are_whole(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        feed = self.github.fetch("core-feed/index.txt")
        files = self.github.releases[f"core-v{beta()}"]["files"]
        name = f"airbox-core_{beta()}_full_arm"
        # What the public address delivers is damaged, and an earlier run has stopped at that.
        files[name] = files[name][::-1]
        self.built("1.16.0-alpha.1")
        with self.assertRaises(SystemExit) as refused:
            self.publish(self.plan([*TAGS, "1.16.0-alpha.1"]))
        self.assertIn(name, str(refused.exception))
        self.assertEqual(self.github.fetch("core-feed/index.txt"), feed)

    def test_nothing_to_do(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        self.mirror()
        self.github.log.clear()
        self.bucket.log.clear()
        plan = self.plan(TAGS)
        self.assertEqual((plan["build"], plan["publish"]), ([], False))
        self.assertFalse(self.publish(plan))
        self.assertEqual((self.mirror(), self.github.log, self.bucket.log), ([], [], []))
        # A file that the mirror has lost is the only thing that comes back.
        del self.bucket.files[f"core-v{beta()}/airbox-core_{beta()}_lite_arm"]
        self.assertEqual(self.mirror(), [f"core-v{beta()}/airbox-core_{beta()}_lite_arm"])
        self.assertEqual(self.github.log, [])
        # So is one with another content of the same size, which every router would refuse.
        damaged = f"core-v{beta()}/airbox-core_{beta()}_full_arm64"
        self.bucket.files[damaged] = self.bucket.files[damaged][::-1]
        self.assertEqual(self.mirror(), [damaged])
        self.assertEqual(self.bucket.files[damaged], self.github.fetch(damaged))

    # The mirror

    def test_mirror_order_and_pruning(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        self.mirror()
        self.assertEqual([what for what, _ in self.bucket.log], ["put"] * 5)
        self.assertEqual(self.bucket.log[-1], ("put", "core-feed/index.txt"))
        self.built("1.15.0-beta.5")
        self.publish(self.plan([*TAGS, "1.15.0-beta.5"]))
        steps, old = 0, dict(self.bucket.files)
        while True:
            self.bucket.files, self.bucket.log, self.bucket.fail = dict(old), [], steps
            try:
                self.mirror()
                break
            except Broken:
                # Whatever list the mirror has, everything that it names is there.
                for core in core_index.read(self.bucket.files["core-feed/index.txt"].decode(), self.public)[1]:
                    self.assertIn(core_index.path(core), self.bucket.files)
            steps += 1
        self.assertEqual([what for what, _ in self.bucket.log], ["put"] * 5 + ["delete"] * 4)
        self.assertEqual(self.bucket.log[4], ("put", "core-feed/index.txt"))
        self.assertEqual(set(self.bucket.files), {"core-feed/index.txt", *(core_index.path(core) for core in self.feed()[1])})

    def test_mirror_takes_only_what_is_signed(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        name = f"airbox-core_{beta()}_lite_arm"
        files = self.github.releases[f"core-v{beta()}"]["files"]
        files[name] = files[name][::-1]
        with self.assertRaises(SystemExit):
            self.mirror()
        self.assertNotIn("core-feed/index.txt", self.bucket.files)

    def test_mirror_waits_for_the_new_list(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        self.mirror()
        self.built("1.15.0-beta.5")
        self.publish(self.plan([*TAGS, "1.15.0-beta.5"]))
        self.github.late, pauses = 3, []
        self.assertEqual(len(self.mirror(pauses.append)), 4 + 1 + 4)
        self.assertEqual(self.bucket.files["core-feed/index.txt"], self.github.fetch("core-feed/index.txt"))
        self.assertEqual(pauses, [core_mirror.PAUSE] * 3)

    def test_mirror_is_not_taken_back_to_an_old_list(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        self.built("1.15.0-beta.5")
        self.publish(self.plan([*TAGS, "1.15.0-beta.5"]))
        self.mirror()
        files = dict(self.bucket.files)
        self.bucket.log.clear()
        self.github.late, pauses = 1000, []
        with self.assertRaises(SystemExit) as refused:
            self.mirror(pauses.append)
        self.assertIn("the mirror stays as it is", str(refused.exception))
        self.assertEqual((self.bucket.log, self.bucket.files), ([], files))
        self.assertEqual(sum(pauses), core_mirror.PATIENCE)

    def test_the_jobs_hand_over_the_hash_of_the_list(self):
        plan, output, feed = self.dir / "plan.json", self.dir / "output", hashlib.sha256(b"list").hexdigest()

        def run(module, *args):
            output.write_text("")
            with mock.patch.object(sys, "argv", [module.__name__, *map(str, args)]), mock.patch.dict(os.environ, GITHUB_OUTPUT=str(output)), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                module.main()
            return dict(line.split("=", 1) for line in output.read_text().splitlines())
        found = {"channels": {}, "build": [], "publish": False, "feed": feed}
        with mock.patch.object(core_plan, "git", return_value=""), mock.patch.object(core_plan, "plan", return_value=found):
            self.assertEqual(run(core_plan, "--output", plan)["feed"], feed)
            # Before the first publication there is no list.
            found["feed"] = None
            self.assertEqual(run(core_plan, "--output", plan)["feed"], "")
        for changed in (True, False):
            with mock.patch.object(core_release, "publish", return_value=(changed, feed)):
                self.assertEqual(run(core_release, "--plan", plan, "--key", self.key), {"feed": feed})
        with mock.patch.object(core_mirror, "mirror", return_value=[]) as mirror, mock.patch.dict(os.environ, R2_ACCOUNT_ID="a", R2_ACCESS_KEY_ID="b", R2_SECRET_ACCESS_KEY="c"):
            run(core_mirror, "--feed", feed)
            self.assertEqual(mirror.call_args.args[2], feed)
            # A hash that got lost between the jobs must not pass for any list.
            for args in ((), ("--feed", ""), ("--feed", feed[:-1])):
                with self.subTest(args), self.assertRaises(SystemExit):
                    run(core_mirror, *args)
            self.assertEqual(mirror.call_count, 1)

    def test_request_signature(self):
        # The example "GET Bucket (List Objects)" of Amazon's documentation for Signature Version 4.
        self.assertEqual(core_mirror.authorization("GET", "examplebucket.s3.amazonaws.com", "/", {"max-keys": "2", "prefix": "J"}, {}, hashlib.sha256(b"").hexdigest(), "us-east-1",
                                                   "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "20130524T000000Z"),
                         "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
                         "Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7")

    # The packages take their core from the release when it was not built here.

    def test_a_plan_that_a_newer_one_has_overtaken_is_not_carried_out(self):
        # A run that is started again later carries out its old plan.
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        old = self.plan([*TAGS, "1.16.0-alpha.1"])
        self.built("1.16.0-alpha.1")
        self.built("1.16.0-alpha.2")
        newer = self.plan([*TAGS, "1.16.0-alpha.1", "1.16.0-alpha.2"])
        self.publish(newer)
        feed, releases = self.github.fetch("core-feed/index.txt"), set(self.github.releases)
        with self.assertRaises(SystemExit):
            self.publish(old)
        self.assertEqual((self.github.fetch("core-feed/index.txt"), set(self.github.releases)), (feed, releases))
        # One that has been carried out already may run again: it finds nothing to do.
        self.assertFalse(self.publish(newer))

    def test_a_plan_from_an_older_recipe_does_not_take_a_channel_back(self):
        # A run of an older commit, started again after the build number has gone up: its recipe has the old number.
        recipe = core_release.core_id.__globals__["RECIPE"]
        for build in (1, 2):
            with mock.patch.dict(recipe, build=build):
                self.built("1.15.0-beta.4")
                self.publish(self.plan(TAGS))
        feed, releases = self.github.fetch("core-feed/index.txt"), set(self.github.releases)
        with mock.patch.dict(recipe, build=1), self.assertRaises(SystemExit):
            self.publish(self.plan(TAGS))
        self.assertEqual((self.github.fetch("core-feed/index.txt"), set(self.github.releases)), (feed, releases))

    def test_a_build_that_was_cut_off_is_no_bundle(self):
        self.built("1.15.0-beta.4")
        (self.dir / "cores" / prepare_bundle.NAME / "lite" / "arm64" / "build.json").write_text('{"id": ')
        self.assertIsNone(prepare_bundle.built(self.dir / "cores"))

    def test_bundled_core_from_the_release(self):
        self.built("1.15.0-beta.4")
        self.publish(self.plan(TAGS))
        releases = self.dir / "releases"
        for tag, release in self.github.releases.items():
            (releases / tag).mkdir(parents=True)
            for name, data in release["files"].items():
                (releases / tag / name).write_bytes(data)
        found = prepare_bundle.released(self.dir / "bundle", releases.as_uri(), self.public)
        self.assertEqual({arch: file.read_bytes() for arch, (file, _) in found.items()}, {arch: f"core {beta()} lite {arch}".encode() for arch in ("arm64", "arm")})
        self.assertEqual(found, prepare_bundle.built(self.dir / "cores") and {arch: (self.dir / "bundle" / beta() / "lite" / arch / "sing-box", line)
                                                                             for arch, (_, line) in prepare_bundle.built(self.dir / "cores").items()})
        (releases / f"core-v{beta()}" / f"airbox-core_{beta()}_lite_arm").write_text("x")
        with self.assertRaises(SystemExit):
            prepare_bundle.released(self.dir / "bundle2", releases.as_uri(), self.public)


class ReleaseTestsWithAnotherBuild(ReleaseTests):
    """The same after the build number has gone up, in the recipe and for the bundled core, as after a new signing key."""

    def setUp(self):
        patch = mock.patch.dict(core_release.core_id.__globals__["RECIPE"], build=7)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()


if __name__ == "__main__":
    unittest.main()
