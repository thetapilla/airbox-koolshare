"""Stand-ins for the firmware's commands, selected by the name they run under.

Each call is appended to calls.jsonl; state lives in JSON files in the
directory that AIRBOX_FAKES names.
"""
import fcntl
import json
import os
import sys

DIR = os.environ["AIRBOX_FAKES"]


def record(*call):
    with open(f"{DIR}/calls.jsonl", "a") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        log.write(json.dumps(call) + "\n")


class State:
    """One JSON file, locked while it is used."""

    def __init__(self, name):
        self.path = f"{DIR}/{name}.json"

    def __enter__(self):
        self.file = open(self.path, "a+")
        fcntl.flock(self.file, fcntl.LOCK_EX)
        self.file.seek(0)
        text = self.file.read()
        self.value = json.loads(text) if text else {}
        return self.value

    def __exit__(self, *_):
        self.file.seek(0)
        self.file.truncate()
        json.dump(self.value, self.file)
        self.file.close()


def nvram(args):
    with State("nvram") as values:
        if args[0] == "get":
            print(values.get(args[1], ""))


def dbus(args):
    with State("dbus") as values:
        if args[0] == "get":
            print(values.get(args[1], ""))
        elif args[0] == "set":
            key, value = args[1].split("=", 1)
            values[key] = value
        elif args[0] == "remove":
            values.pop(args[1], None)
        elif args[0] == "list":
            print("".join(f"{key}={values[key]}\n" for key in sorted(values) if key.startswith(args[1])), end="")


def curl(args):
    # The reply to the software center; a test that downloads uses the real curl.
    body = sys.stdin.buffer.read().decode() if "@-" in args else None
    with State("replies") as replies:
        replies.setdefault("list", []).append({"url": args[-1], "body": body})


def main():
    name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
    record(name, *args)
    handler = {"nvram": nvram, "dbus": dbus, "curl": curl}.get(name)
    sys.exit(handler(args) if handler else 0)
