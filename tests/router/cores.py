"""GitHub and its mirror for the tests that replace the core."""
import base64
import contextlib
import hashlib
import http.server
import socket
import struct
import subprocess
import threading

import fakes
from support import Router

BETA, ALPHA, STABLE = "1.15.0-beta.4-r1", "1.16.0-alpha.1-r1", "1.15.0-r1"


class Source:
    """GitHub and its mirror: one server with two folders of files."""

    def __init__(self, test):
        # HELD is an event that a core waits for halfway through its download, WAITING counts those that do,
        # and SENT the bytes of an answer without an end.
        self.files, self.asked, self.broken, self.held, self.waiting, self.sent = {}, [], {}, None, 0, 0
        source = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                source.asked.append(self.path)
                place = self.path.split("/")[1]
                data = source.files.get(self.path)
                if source.broken.get(place) == "missing" or data is None:
                    return self.send_error(404)
                self.send_response(200)
                if source.broken.get(place) == "endless":
                    self.end_headers()
                    with contextlib.suppress(OSError):
                        while source.sent < 64 << 20:
                            source.sent += self.wfile.write(b"#" * 65536)
                    return None
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                half = len(data) // 2 if "airbox-core_" in self.path else len(data)
                with contextlib.suppress(OSError):
                    self.wfile.write(data[:half])
                    if source.held and half < len(data):
                        source.waiting += 1
                        source.held.wait(60)
                    if source.broken.get(place) != "half":
                        self.wfile.write(data[half:])
                self.close_connection = True

            def log_message(self, *_):
                pass
        self.handler, self.test = Handler, test
        self.server = self.serve(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler))

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.test.addCleanup(server.server_close)
        self.test.addCleanup(server.shutdown)
        return server

    def url(self, place, host="127.0.0.1"):
        return f"http://{host}:{self.server.server_address[1]}/{place}"

    def url_ipv6(self, place):
        """The same files on an address that only IPv6 reaches."""
        class Server(http.server.ThreadingHTTPServer):
            address_family = socket.AF_INET6
        return f"http://[::1]:{self.serve(Server(('::1', 0), self.handler)).server_address[1]}/{place}"

    def cut_off_ipv6(self):
        """Let every connection to the same port over IPv6 break as soon as it is there."""
        listener = socket.create_server(("::1", self.server.server_address[1]), family=socket.AF_INET6)
        self.test.addCleanup(listener.close)

        def serve():
            with contextlib.suppress(OSError):
                while True:
                    connection, _ = listener.accept()
                    self.asked.append("ipv6")
                    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    connection.close()
        threading.Thread(target=serve, daemon=True).start()


class CoreSource(Router):
    def setUp(self):
        super().setUp()
        self.real("openssl")
        self.core()
        self.source = Source(self)
        self.env.update(AIRBOX_GITHUB=self.source.url("github"), AIRBOX_MIRROR=self.source.url("mirror"))
        self.key = self.dir / "key"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.key], check=True)
        self.trust()
        self.installed = self.root / "airbox/core/sing-box"
        self.offers = {}
        self.machine("aarch64")
        self.have(BETA, "lite", "arm64")

    def trust(self):
        """Let the plugin accept what this test signs."""
        subprocess.run(["openssl", "ec", "-in", self.key, "-pubout", "-out", self.root / "airbox/release.pem"], check=True, stderr=subprocess.DEVNULL)

    def machine(self, name):
        (self.bin / "uname").write_text(f"#!/opt/busybox/ash\necho {name}\n")
        (self.bin / "uname").chmod(0o755)

    def line(self, name, edition, arch, data):
        return f"core {name} {edition} {arch} {len(data)} {hashlib.sha256(data).hexdigest()}"

    def program(self, name, edition, arch, **arguments):
        """A core as a file. The comment makes every edition and build differ."""
        version = name.rsplit("-r", 1)[0]
        return (fakes.program("fake_core", version=version, **arguments) + f"# {name} {edition} {arch}\n").encode()

    def have(self, name, edition, arch, **arguments):
        """Install a core."""
        data = self.program(name, edition, arch, **arguments)
        self.installed.write_bytes(data)
        self.installed.chmod(0o755)
        (self.installed.parent / "info").write_text(self.line(name, edition, arch, data) + "\n")

    def offer(self, name, only=None, **arguments):
        """Publish a core in both editions and for both architectures."""
        for edition in ("lite", "full"):
            for arch in ("arm64", "arm"):
                data = self.program(name, edition, arch, **arguments)
                self.offers[name, edition, arch] = self.line(name, edition, arch, data)
                for place in ("github", "mirror"):
                    self.source.files[f"/{place}/core-v{name}/airbox-core_{name}_{edition}_{arch}"] = data

    def publish(self, key=None, edit=lambda text: text, places=("github", "mirror"), **channels):
        """Publish an index with these channels and every core that was offered."""
        body = "".join(["airbox-core-index 1\n", *(f"channel {name} {channels.get(name, '-')}\n" for name in ("release", "rc", "beta", "alpha")),
                        *(line + "\n" for line in sorted(self.offers.values()))])
        self.channels = channels
        (self.dir / "body").write_text(body)
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key or self.key, self.dir / "body"], check=True, stdout=subprocess.PIPE).stdout
        text = edit(body + f"signature {base64.b64encode(signature).decode()}\n")
        for place in places:
            self.source.files[f"/{place}/core-feed/index.txt"] = text.encode()

    def pick(self, channel, edition="lite"):
        return self.sh('ab_index_pick "$1" "$2"', channel, edition).strip()

    def fetch(self):
        result = self.run_sh("ab_index_fetch")
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout.strip()

    def update(self, channel, edition, *force, core=None, code=0):
        """Replace the core, and return what was printed. CORE is the one that the user was shown: the one that the
        published list offers, unless named."""
        result = self.run_sh('ab_update "$@"', channel, edition, core or getattr(self, "channels", {}).get(channel) or "1.0.0-r1", *force)
        self.assertEqual((result.returncode, result.stderr), (code, ""), result.stdout)
        return result.stdout.rstrip("\n")

    def current(self):
        """The installed core, by its info, which has to match the file."""
        words = (self.installed.parent / "info").read_text().split()
        self.assertEqual(words[5], hashlib.sha256(self.installed.read_bytes()).hexdigest())
        # Nothing of the old or an unfinished core takes up storage.
        self.assertEqual({path.name for path in self.installed.parent.iterdir()}, {"sing-box", "info"})
        return " ".join(words[1:4])

    def halfway(self):
        """Hold the next downloads of a core halfway. Returns a function that waits until one is there."""
        self.source.held, self.source.waiting = threading.Event(), 0
        self.addCleanup(self.source.held.set)
        return lambda: self.until(lambda: self.source.waiting and (self.run_dir / "new.core").exists(), "half of a core")

    def running(self, *plans):
        self.store("core", {"plans": list(plans)})
        self.service("start")
        self.reach("running")
