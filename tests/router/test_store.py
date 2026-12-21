"""The config files: plugin/scripts/airbox_store.sh."""
import os
from pathlib import Path
import time

from support import Router, main

# A name that a careless script would split, expand or run.
ODD = '家里 的$(touch x)"配置".json'


class StoreTests(Router):
    def setUp(self):
        super().setUp()
        self.conf = self.root / "configs/airbox"
        self.source = self.dir / "new config"
        self.source.write_text('{"log":{}}')

    def put(self, name, text="{}"):
        self.conf.mkdir(parents=True, exist_ok=True)
        (self.conf / name).write_text(text)

    def refused(self, code, *args):
        """The error that CODE prints when it fails."""
        result = self.run_sh(code, *args)
        self.assertEqual((result.returncode, result.stderr), (1, ""), result.stdout)
        return result.stdout.strip()

    def names(self):
        return [line.split("\t", 2)[2] for line in self.sh("ab_list").splitlines()]

    def active(self):
        return self.sh('ab_active; printf %s "$AB_ACTIVE"')

    def test_odd_names_work_everywhere(self):
        self.assertEqual(self.sh('ab_add "$1" "$2"', ODD, str(self.source)), ODD + "\n")
        self.assertEqual((self.names(), self.active()), ([ODD], ODD))
        copied = self.sh('ab_copy "$1"', ODD).rstrip("\n")
        self.assertEqual(copied, '家里 的$(touch x)"配置"-2.json')
        renamed = "-n `id` 'q' \\ 名.jsonc"
        self.sh('ab_rename "$1" "$2"', copied, renamed)
        self.assertEqual(sorted(self.names()), sorted([ODD, renamed]))
        self.assertEqual((self.conf / renamed).read_text(), '{"log":{}}')
        self.sh('ab_save "$1" "$2" && ab_lend "$1" >/dev/null && ab_remove "$1"', renamed, str(self.source))
        self.assertEqual(self.names(), [ODD])
        self.assertEqual([str(path) for path in self.dir.rglob("x")], [])

    def test_bad_names_are_refused(self):
        for name in ("../a.json", ".a.json", "a/b.json", "a.txt", "", "a" * 60 + ".json", "a\nb.json", "a\x01.json", ".json", "json"):
            with self.subTest(name=name):
                self.assertEqual(self.refused('ab_add "$1" "$2"', name, str(self.source)), "bad_name")
        self.assertFalse(self.conf.exists() and any(self.conf.iterdir()))
        self.sh('ab_add a.json "$1"', str(self.source))
        self.assertEqual(self.refused('ab_rename a.json "$1"', "../b.json"), "bad_name")
        self.assertEqual(self.names(), ["a.json"])

    def test_the_limit_counts_characters(self):
        name = "家" * 59 + ".json"
        self.assertEqual(self.sh('ab_add "$1" "$2"', name, str(self.source)), name + "\n")
        self.assertEqual(self.refused('ab_add "$1" "$2"', "家" * 60 + ".json", str(self.source)), "bad_name")

    def test_same_name_gets_a_suffix(self):
        out = self.sh('for i in 1 2 3; do ab_add a.json "$1"; done', str(self.source))
        self.assertEqual(out, "a.json\na-2.json\na-3.json\n")

    def test_first_config_is_selected(self):
        self.assertEqual(self.active(), "")
        self.sh('ab_add a.json "$1" && ab_add b.json "$1"', str(self.source))
        self.assertEqual(self.active(), "a.json")
        self.sh("ab_active_set b.json")
        self.assertEqual(self.active(), "b.json")
        self.assertEqual(self.refused("ab_active_set c.json"), "not_found")

    def test_active_follows_rename_and_stays(self):
        self.sh('ab_add a.json "$1" && ab_add b.json "$1" && ab_rename a.json home.json', str(self.source))
        self.assertEqual(self.active(), "home.json")
        self.assertEqual(self.refused("ab_remove home.json"), "in_use")
        self.sh("ab_rename b.json c.json && ab_remove c.json")
        self.assertEqual((self.active(), self.names()), ("home.json", ["home.json"]))

    def test_a_rename_that_is_cut_off_leaves_a_selection(self):
        # A power cut between the two steps must not leave the plugin without its config.
        self.sh('ab_add a.json "$1" && ab_add b.json "$1"', str(self.source))
        self.run_sh('ab_active_set() { exit 1; }; ab_rename a.json c.json')
        self.assertIn(self.active(), ("a.json", "c.json"))
        # A storage without hard links still renames.
        self.sh('ln() { return 1; }; ab_rename b.json d.json')
        self.sh('ab_active_set a.json; ln() { return 1; }; ab_rename a.json e.json')
        self.assertEqual(self.active(), "e.json")
        self.assertNotIn("a.json", self.names())

    def test_a_write_that_does_not_reach_the_storage_changes_nothing(self):
        self.sh('ab_add a.json "$1"', str(self.source))
        (self.bin / "fsync").write_text("#!/opt/busybox/ash\nexit 1\n")
        self.source.write_text("{}")
        self.assertEqual(self.refused('ab_save a.json "$1"', str(self.source)), "no_space")
        self.assertEqual(self.refused("ab_active_set a.json"), "no_space")
        self.assertEqual((self.conf / "a.json").read_text(), '{"log":{}}')
        self.assertEqual(sorted(path.name for path in self.conf.iterdir()), [".active", "a.json"])
        # Without the command, a sync does it.
        (self.bin / "fsync").unlink()
        self.sh('ab_save a.json "$1"', str(self.source))
        self.assertEqual((self.conf / "a.json").read_text(), "{}")

    def test_a_selected_config_that_was_deleted_by_hand(self):
        self.sh('ab_add a.json "$1" && ab_add b.json "$1"', str(self.source))
        (self.conf / "a.json").unlink()
        self.assertEqual(self.active(), "")
        self.sh('ab_add c.json "$1"', str(self.source))
        self.assertEqual(self.active(), "c.json")

    def test_names_that_are_taken_or_missing(self):
        self.sh('ab_add a.json "$1" && ab_add b.json "$1"', str(self.source))
        self.assertEqual(self.refused("ab_rename a.json b.json"), "exists")
        self.sh("ab_rename a.json a.json")
        for code in ("ab_rename c.json d.json", "ab_copy c.json", "ab_remove c.json", "ab_lend c.json", 'ab_save c.json "$1"'):
            self.assertEqual(self.refused(code, str(self.source)), "not_found", code)
        self.assertEqual(self.names(), ["a.json", "b.json"])

    def test_save_replaces_the_content(self):
        self.sh('ab_add a.json "$1"', str(self.source))
        self.source.write_text("{}")
        self.sh('ab_save a.json "$1"', str(self.source))
        self.assertEqual((self.conf / "a.json").read_text(), "{}")
        # Nothing but the config and the selection is left in the folder.
        self.assertEqual(sorted(path.name for path in self.conf.iterdir()), [".active", "a.json"])

    def test_the_config_in_use_that_keeps_its_old_name(self):
        # The storage does not take the old name away: the rename is undone and said to have failed.
        self.put("a.json")
        self.sh("ab_active_set a.json")
        failing = 'rm() { case $2 in */a.json) return 1;; esac; /opt/busybox/rm "$@"; }; '
        self.assertEqual(self.refused(failing + "ab_rename a.json b.json"), "no_space")
        self.assertEqual((self.names(), self.active()), (["a.json"], "a.json"))

    def test_a_copy_of_a_file_that_is_too_large(self):
        # One that was copied by hand
        self.put("big.json", " " * ((1 << 20) + 1))
        self.assertEqual(self.refused("ab_copy big.json"), "too_big")
        self.assertEqual(self.names(), ["big.json"])

    def test_limits(self):
        self.source.write_bytes(b" " * (1 << 20))
        self.sh('ab_add a.json "$1"', str(self.source))
        self.source.write_bytes(b" " * ((1 << 20) + 1))
        self.assertEqual(self.refused('ab_add b.json "$1"', str(self.source)), "too_big")
        self.assertEqual(self.refused('ab_save a.json "$1"', str(self.source)), "too_big")
        for number in range(2, 33):
            self.put(f"{number}.json")
        self.source.write_text("{}")
        self.assertEqual(self.refused('ab_add b.json "$1"', str(self.source)), "too_many")
        self.assertEqual(self.refused("ab_copy a.json"), "too_many")
        self.assertEqual(len(self.names()), 32)

    def test_a_full_disk_changes_nothing(self):
        self.sh('ab_add a.json "$1"', str(self.source))
        self.source.write_text(" " * 4096)
        self.put("b.json", " " * 4096)
        # The limit ends every write after 1 KiB, as a full disk does.
        for code in ('ab_save a.json "$1"', 'ab_add c.json "$1"', "ab_copy b.json", "ab_lend b.json"):
            self.assertEqual(self.refused("ulimit -f 2; " + code, str(self.source)), "no_space", code)
        self.assertEqual((self.conf / "a.json").read_text(), '{"log":{}}')
        self.assertEqual(sorted(path.name for path in self.conf.iterdir()), [".active", "a.json", "b.json"])
        self.assertEqual(list(self.web.iterdir()), [])

    def test_a_selection_that_cannot_be_stored_changes_nothing(self):
        # A folder in the way stands for a storage that is full to the last byte.
        self.conf.mkdir(parents=True)
        (self.conf / ".active.new").mkdir()
        self.assertEqual(self.refused('ab_add a.json "$1"', str(self.source)), "no_space")
        self.assertEqual(self.names(), [])
        (self.conf / ".active.new").rmdir()
        self.sh('ab_add a.json "$1"', str(self.source))
        (self.conf / ".active.new").mkdir()
        self.assertEqual(self.refused("ab_rename a.json b.json"), "no_space")
        self.assertEqual((self.names(), self.active()), (["a.json"], "a.json"))

    def test_content_reaches_the_storage_before_it_replaces_the_old(self):
        self.sh('ab_add a.json "$1"', str(self.source))
        # So does the note about the selected one: an empty one would keep the plugin from starting after a power cut.
        self.assertEqual([Path(call[0]).name for call in self.calls("fsync")], [".new", ".active.new"])
        # Without this, a power cut soon after saving can leave an empty file.
        (self.bin / "fsync").write_text('#!/opt/busybox/ash\ncat "$1" "${1%/*}/a.json" >"$AIRBOX_FAKES/flushed"\n')
        self.source.write_text("{}")
        self.sh('ab_save a.json "$1"', str(self.source))
        self.assertEqual((self.dir / "flushed").read_text(), '{}{"log":{}}')

    def test_files_copied_by_hand_are_listed(self):
        self.put("手.jsonc", "123")
        self.put("notes.txt")
        self.put("-l.JSON", "1")
        (self.conf / "folder.json").mkdir()
        elsewhere = self.dir / "elsewhere"
        elsewhere.write_text("12345")
        (self.conf / "link.json").symlink_to(elsewhere)
        at = 1709251198
        os.utime(self.conf / "手.jsonc", (at, at))
        rows = [line.split("\t") for line in self.sh("ab_list", env={"TZ": "CST-8"}).splitlines()]
        self.assertEqual([(row[0], row[2]) for row in rows], [("1", "-l.JSON"), ("5", "link.json"), ("3", "手.jsonc")])
        self.assertEqual(int(rows[2][1]), at)
        self.assertLess(abs(int(rows[0][1]) - time.time()), 60)

    def test_listing_keeps_the_right_sizes_when_a_config_disappears(self):
        self.put("a.json", "1")
        self.put("b.json", "22")
        self.put("c.json", "333")
        (self.bin / "ls").write_text('#!/opt/busybox/ash\nrm -f b.json\nexec /opt/busybox/ls "$@" 2>/dev/null\n')
        (self.bin / "ls").chmod(0o755)
        rows = [line.split("\t") for line in self.sh("ab_list").splitlines()]
        self.assertEqual([(row[0], row[2]) for row in rows], [("1", "a.json"), ("3", "c.json")])

    def test_listing_tries_each_file_after_two_short_listings(self):
        self.put("a.json", "1")
        self.put("b.json", "22")
        (self.bin / "ls").write_text('#!/opt/busybox/ash\necho "$#" >>"$AIRBOX_FAKES/count"\nexec /opt/busybox/ls "$1" "$2" "$3"\n')
        (self.bin / "ls").chmod(0o755)
        rows = [line.split("\t") for line in self.sh("ab_list").splitlines()]
        self.assertEqual([(row[0], row[2]) for row in rows], [("1", "a.json"), ("2", "b.json")])
        self.assertEqual((self.dir / "count").read_text().split(), ["4", "4", "3", "3"])

    def test_listing_is_cheap(self):
        for number in range(32):
            self.put(f"{number}.json")
        # One ls and one awk, however many configs there are.
        for name in ("ls", "awk"):
            (self.bin / name).write_text(f'#!/opt/busybox/ash\necho {name} >>"$AIRBOX_FAKES/used"\nexec /opt/busybox/{name} "$@"\n')
            (self.bin / name).chmod(0o755)
        self.assertEqual(len(self.sh("PATH=${PATH%%:*}; ab_list").splitlines()), 32)
        self.assertEqual(sorted((self.dir / "used").read_text().split()), ["awk", "ls"])

    def test_private(self):
        self.source.chmod(0o644)
        lent = self.sh('ab_add a.json "$1" >/dev/null && ab_lend a.json', str(self.source), env={"AIRBOX_LEND": "1"}).strip()
        self.assertRegex(lent, r"^airbox-[0-9a-z-]+\.txt$")
        copy = self.web / lent
        self.assertEqual(copy.read_text(), '{"log":{}}')
        for path in (self.conf / "a.json", copy):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, path)
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o700)
        self.until(lambda: not copy.exists(), "the lent copy to go away")

    def test_lending_returns_at_once(self):
        self.put("a.json")
        # The copy goes away later, without holding the caller's pipe or the lock.
        for code in ("ab_lock && ab_lend a.json", "ab_lock && ab_lend a.json >/dev/null"):
            began = time.monotonic()
            self.sh(code)
            self.assertLess(time.monotonic() - began, 5, code)
            self.sh("ab_lock")


if __name__ == "__main__":
    main()
