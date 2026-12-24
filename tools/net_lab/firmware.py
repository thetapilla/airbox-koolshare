#!/usr/bin/env python3
"""The package on a real firmware, in the network of lab.py.

tools/smoke_httpdb.py starts it in the lab image, with the extracted firmware at
/firmware and the packages at /dist. The firmware's own shell, commands, database,
web server and software center run in a copy of its file system. Its 32-bit
programs need an emulator, and that does not pass every call on to the kernel, so
iptables and ip are this machine's. nvram is a few files.
"""
import base64
import contextlib
import http.client
import http.server
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.parse

import lab
from lab import expect, until

FW, PACKAGES = Path("/fw"), sorted(Path("/dist").glob("airbox_*.tar.gz"))
# These firmwares are for HND models, and the lab's kernel has 64 bits.
PACKAGE = next(path for path in PACKAGES if "hnd64" in path.name)
ENV = "env -i PATH=/bin:/usr/bin:/sbin:/usr/sbin HOME=/root"
NVRAM = {"wan0_state_t": "2", "ntp_ready": "1", "ipv6_service": "disabled", "http_username": "admin", "http_lanport": "80", "lan_ifname": "br0",
         "lan_ipaddr": lab.ROUTER, "lan_netmask": "255.255.255.0", "preferred_lang": "CN", "sw_mode": "1", "wans_dualwan": "wan none", "firmver": "3.0.0.6", "buildno": "102.4", "extendno": "0"}
# What the firmware's own programs leave: the software center's logs and database, the list of timers, and on some models a list of curl's calls
THEIRS = re.compile(r"tmp/upload/soft_(install_)?log|jffs/db/|jffs/curllst|var/spool/cron/crontabs/")


def run(command, check=True, timeout=60):
    """Run a command with the firmware's shell."""
    return lab.sh(f"{ENV} chroot {FW} /bin/sh -c {shlex.quote(command)}", check=check, timeout=timeout)


def program(path, text):
    """Put a script in the place of a firmware program."""
    path.unlink(missing_ok=True)
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)


def native(path, source):
    """Put this machine's program SOURCE in the place of a firmware program, with the libraries that it needs."""
    libraries = [Path(found) for found in re.findall(r"(/\S+)", subprocess.check_output(["ldd", source], text=True))]
    for library in libraries:
        shutil.copy(library, FW / "lab/lib" / library.name)
    shutil.copy(source, FW / "lab/bin" / path.name)
    loader = next(library.name for library in libraries if library.name.startswith("ld-linux"))
    program(path, f'exec /lab/lib/{loader} --library-path /lab/lib /lab/bin/{path.name} "$@"\n')


def boot(model):
    """Set the firmware up as its start scripts do, with a /jffs of the usual size, and start the software center."""
    own = Path("/var/firmware")
    own.mkdir()
    FW.mkdir()
    for command in (f"mount -t tmpfs tmpfs {own}", f"mkdir {own}/files {own}/work",
                    f"mount -t overlay overlay -o lowerdir=/firmware,upperdir={own}/files,workdir={own}/work {FW}",
                    f"mount --rbind /proc {FW}/proc", f"mount --rbind /dev {FW}/dev", f"mount -t tmpfs tmpfs {FW}/tmp",
                    f"mount -t tmpfs tmpfs {FW}/var", f"mount -t tmpfs -o size=48m tmpfs {FW}/jffs"):
        subprocess.run(command, shell=True, check=True)
    for folder in ("var/run", "var/lock", "var/log", "var/spool/cron/crontabs", "tmp/etc", "tmp/home/root", "tmp/opt/iptables", "lab/bin", "lab/lib", "lab/nvram"):
        (FW / folder).mkdir(parents=True)
    subprocess.run(f"cp -a {FW}/rom/etc/. {FW}/tmp/etc/ && rm -rf {FW}/tmp/etc/koolshare && mount --bind /opt/iptables {FW}/tmp/opt/iptables", shell=True, check=True)
    for name, value in {**NVRAM, "odmpid": model, "productid": model}.items():
        (FW / "lab/nvram" / name).write_text(value + "\n")
    program(FW / "bin/nvram", 'case $1 in get) cat "/lab/nvram/$2" 2>/dev/null;; set) printf "%s\\n" "${2#*=}" >"/lab/nvram/${2%%=*}";; esac\n')
    # The emulator would say that the kernel is a 32-bit one.
    program(FW / "bin/uname", '[ "$*" = -m ] && echo aarch64 || exec busybox uname "$@"\n')
    for path, source in (("usr/sbin/iptables", f"{lab.IPTABLES}/iptables"), ("usr/sbin/ip6tables", f"{lab.IPTABLES}/ip6tables"), ("usr/sbin/ip", "/usr/sbin/ip")):
        native(FW / path, source)
    run("jffsinit.sh")
    lab.spawn("rt", *f"{ENV} chroot {FW} /usr/bin/skipd".split())
    until(lambda: run("dbus set lab_ready=1; dbus get lab_ready", check=False).strip() == "1", "the firmware's database")
    run("dbus remove lab_ready")
    run("/koolshare/perp/perp.sh start >/dev/null 2>&1 </dev/null")
    until(lambda: run("netstat -ltn", check=False).count(":3030 "), "the firmware's web server")
    # A newer software center notes where it downloads from when the router starts.
    run("[ ! -x /koolshare/bin/sc-endpoint ] || { /koolshare/bin/sc-endpoint init >/dev/null && /koolshare/bin/sc-endpoint notify; }")
    # From here on this program talks to the router from inside.
    os.setns(os.open("/var/run/netns/rt", os.O_RDONLY), os.CLONE_NEWNET)


# The router as a browser sees it

number = 20_000_000


def request(path, data=None, kind="application/json"):
    # The web server wants the names of the headers spelled as browsers do.
    connection = http.client.HTTPConnection("127.0.0.1", 3030, timeout=60)
    try:
        connection.request("POST" if data else "GET", path, data, {"Content-Type": kind} if data else {})
        answer = connection.getresponse()
        body = answer.read()
        if answer.status != 200:
            raise RuntimeError(f"{path}: {answer.status} {body[:200]!r}")
        return body
    finally:
        connection.close()


def call(method, params=(), fields=None):
    """Let the web server run a script. Returns the request's number, as a script gets it, and the script's answer."""
    global number
    number += 1
    body = {"id": number, "method": method, "params": list(params), "fields": fields or {}}
    return str(number), json.loads(request("/_api/", json.dumps(body).encode()))["result"]


def upload(name, data):
    # As a browser does it: the web server saves the file under the name of the form's field.
    edge = "----WebKitFormBoundary7MA4YWxkTrZu0gW"
    head = f'--{edge}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
    request("/_upload", head.encode() + data + f"\r\n--{edge}--\r\n".encode(), f"multipart/form-data; boundary={edge}")


def wire(name):
    return base64.urlsafe_b64encode(name.encode()).decode().rstrip("=")


def api(*params):
    return json.loads(call("airbox_api", params)[1])


def poll():
    return api("poll", "0:0", "1")


def job(*params, timeout=300, meanwhile=lambda: None):
    """Start an action that takes longer, and return how it ended. A start takes a minute in the emulator, and more on a busy machine."""
    answer = api(*params)
    if not answer.get("task"):
        raise RuntimeError(f"{params}: {answer}")
    meanwhile()
    return until(lambda: (task := api("poll", "0:0", "0")["task"])["id"] == answer["task"] and task["state"] != "running" and task, f"the end of {params}", timeout)


def by_its_path():
    """install.sh and uninstall.sh find what the page has started by the path of the script."""
    def scripts():
        found = []
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                found.append(path.read_bytes().replace(b"\0", b" ").decode(errors="replace"))
        return [line for line in found if "airbox_api" in line]
    expect("the web server starts a script by its path", [line for line in until(scripts, "the script of an action") if "/koolshare/scripts/airbox_api " not in line], [])


def send(text):
    """Upload the text of a config, and return its number."""
    global number
    number += 1
    upload(f"airbox-{number}.up", text.encode())
    return str(number)


def center(script, params, log, **fields):
    """Let the software center install or remove something, and return its log."""
    asked, answer = call(script, params, fields)
    expect(f"{script} answers", answer, asked)
    return until(lambda: "XU6J03M6" in (text := request(f"/_temp/{log}").decode()) and text, f"the end of {script}", 120)


def install():
    upload(PACKAGE.name, PACKAGE.read_bytes())
    log = center("ks_tar_install.sh", [], "soft_log.txt", soft_name=PACKAGE.name)
    expect("the software center has installed the package", "离线安装插件成功" in log or log, True)
    return log


def remove():
    return center("ks_app_remove.sh", ["ks_app_remove"], "soft_install_log.txt", softcenter_installing_todo="airbox", softcenter_installing_title="Airbox")


# The scenario

def left():
    """Every file of the software center and the plugin, with its mode and size, and every setting."""
    files = sorted(f"{path.relative_to(FW)} {path.lstat().st_mode:o} {path.lstat().st_size if path.is_file() else ''}" for top in ("jffs", "tmp/upload", "var/run", "var/spool")
                   for path in (FW / top).rglob("*") if not THEIRS.match(str(path.relative_to(FW))))
    return files, sorted(line for line in run("dbus list ''").splitlines() if not line.startswith("softcenter_installing_")), run("cru l").splitlines()


def scenario(model):
    lab.build(plugin=False)
    boot(model)
    lab.RUN, lab.ROOT = FW / "var/run/airbox", FW / "jffs/.koolshare"
    network, before = lab.state(), left()
    for package in PACKAGES:
        upload(package.name, package.read_bytes())
        saved = FW / "tmp/upload" / package.name
        expect(f"{package.name} arrives as it is", saved.read_bytes() == package.read_bytes(), True)
        saved.unlink()

    install()
    answer = poll()
    expect("the page finds it stopped, with the lite core", (answer["phase"], answer["enabled"], answer["core"]["edition"], answer["core"]["arch"], answer["configs"]), ("stopped", False, "lite", "arm64", []))

    # Configs
    big = "{\n" + "".join(f'  // 第 {line} 行 "引号" \\ 反斜杠 \t 制表符 <script>&amp;%41+\n' for line in range(1 << 15))
    big = big.encode()[:(1 << 20) - 4].decode(errors="ignore") + "\n}\n"
    expect("a config of 1 MiB is added", api("add", wire("大 $(x) '配置'.jsonc"), send(big)), {"ok": True, "name": "大 $(x) '配置'.jsonc"})
    expect("and comes back as it was", request("/_temp/" + api("read", wire("大 $(x) '配置'.jsonc"))["file"]).decode() == big, True)
    home = lab.config(install=False)
    expect("a config is added", api("add", wire("home.json"), send(home))["name"], "home.json")
    expect("a second one gets a number", api("add", wire("home.json"), send(home))["name"], "home-2.json")
    expect("a config that is too big is refused", api("add", wire("huge.json"), send(big + " " * 64)), {"ok": False, "error": "too_big"})
    expect("a copy", api("copy", wire("home.json")), {"ok": True, "name": "home-3.json"})
    expect("a new name", api("rename", wire("home-3.json"), wire("旅行.json")), {"ok": True})
    expect("the list", sorted(item["name"] for item in poll()["configs"]), sorted(["大 $(x) '配置'.jsonc", "home.json", "home-2.json", "旅行.json"]))
    expect("the check passes", job("check", wire("home.json"), "-")["state"], "ok")
    broken = job("check", wire("home.json"), send(home.replace('"auto_route": true,', '"auto_route": true')))
    expect("the check finds a missing comma", (broken["state"], broken["error"], broken["row"] > 1), ("failed", "check_failed", True))

    # Running
    expect("the chosen config is the first one", poll()["active"], "大 $(x) '配置'.jsonc")
    expect("another one is chosen", (job("use", wire("home.json"))["state"], poll()["active"]), ("ok", "home.json"))
    expect("the config in use stays", api("remove", wire("home.json")), {"ok": False, "error": "in_use"})
    expect("a config is deleted", (api("remove", wire("大 $(x) '配置'.jsonc")), len(poll()["configs"])), ({"ok": True}, 3))
    expect("switched on", (job("on", meanwhile=by_its_path)["state"], poll()["phase"], poll()["enabled"]), ("ok", "running", True))
    lab.works("on")
    expect("the firmware's timer has the check of every minute", "airbox_service watch #airbox#" in run("cru l"), True)
    expect("switched to another config", (job("use", wire("旅行.json"))["state"], poll()["active"]), ("ok", "旅行.json"))
    saved = job("save", wire("旅行.json"), send(home.replace("{", "{ // 改过\n", 1)))
    expect("the config in use is saved", (saved["state"], saved["saved"], "改过" in request("/_temp/" + api("read", wire("旅行.json"))["file"]).decode()), ("ok", True, True))
    expect("restarted", (job("restart")["state"], poll()["phase"]), ("ok", "running"))
    lab.works("after all that")

    # What the firmware does
    core = lab.core()
    run("/koolshare/bin/ks-wan-start.sh start")
    expect("the WAN's event leaves a running core alone", (lab.phase(), lab.core()), ("running", core))
    lab.firewall()
    began = time.monotonic()
    run("/koolshare/bin/ks-nat-start.sh start_nat")
    print(f"      the event of a rebuilt firewall returns after {time.monotonic() - began:.1f} s", flush=True)
    lab.recovers("a rebuilt firewall")
    print("      every iptables call goes through the emulated shell here:\n" + run("tail -n 8 /var/run/airbox/log"), flush=True)
    run("/koolshare/scripts/airbox_service stop")
    expect("stopped from the command line", (lab.phase(), poll()["enabled"]), ("stopped", True))
    run("/koolshare/bin/ks-wan-start.sh start")
    until(lambda: lab.phase() == "running", "the start with the WAN", 60)
    lab.works("started with the WAN")

    # An upgrade while it runs, and what the software center asks of an update
    log = install()
    expect("the upgrade keeps the core and the configs", "核心和配置保持不变" in log or log, True)
    expect("and it runs again", (lab.phase(), poll()["active"], len(poll()["configs"])), ("running", "旅行.json", 3))
    lab.works("upgraded")
    expect("a channel", (api("channel", "alpha"), poll()["channel"]), ({"ok": True}, "alpha"))
    for params in (("core_check", "alpha", "full"), ("core_update", "alpha", "full", "1.15.0-r1", poll()["core"]["id"] or "-")):
        expect(f"{params[0]} without the internet", job(*params)["error"], "offline")

    # A long log
    with open(lab.RUN / "log", "a") as log:
        log.writelines(f'{int(time.time())}\tc\tINFO "第 {line} 行" \\ <b>&\n' for line in range(2000))
    raw = request("/_api/", json.dumps({"id": number + 1000, "method": "airbox_api", "params": ["poll", "0:0", "1"], "fields": {}}).encode())
    text = json.loads(json.loads(raw)["result"])["log"]["text"]
    expect("a long log comes with its newest lines", (text.splitlines()[-1].split("\t")[2], 12 << 10 < len(raw) <= 24 << 10), ('INFO "第 1999 行" \\ <b>&', True))
    print(f"      the longest answer has {len(raw)} bytes", flush=True)
    expect("the log is cleared", (api("log_clear"), poll()["log"]["text"]), ({"ok": True}, ""))

    # The end
    expect("files, settings and timers are different while it is on", [new != old for old, new in zip(before, left())], [True, True, True])
    expect("the software center does not remove it while it is on", "无法卸载" in remove() and lab.phase(), "running")
    expect("switched off", (job("off")["state"], poll()["phase"], poll()["enabled"]), ("ok", "stopped", False))
    lab.same_state(network, "off")
    expect("the software center removes it", "卸载成功" in remove(), True)
    lab.same_state(network, "removed")
    after = left()
    for what, old, new in zip(("files", "settings", "timers"), before, after):
        expect(f"removed: {what} as before", [f"-{line}" for line in old if line not in new] + [f"+{line}" for line in new if line not in old], [])


# The pages, as the firmware's other web server gives them to a browser. Files
# whose tags it fills in come with or without a query, all others only without.

TYPES = {".asp": "text/html; charset=utf-8", ".xml": "text/xml; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".png": "image/png", ".gif": "image/gif", ".svg": "image/svg+xml"}
# What that server puts in the place of its tags, as far as the frame around a plugin's page needs it
TAGS = {"get_header_info": f'{{"host": "{lab.ROUTER}", "current_page": "Module_airbox.asp"}}', "uptime": "Sun, 20 Dec 2026 12:00:00 +0800(86400 secs since boot)",
        **dict.fromkeys(("networkmap_page", "rel_index_page", "abs_index_page"), "index.asp"), **dict.fromkeys(("check_pw", "get_wan_unit"), "0"),
        **dict.fromkeys(("wan_ipv6_network", "get_wl_channel_list_5g"), "{}"), **dict.fromkeys(("wl_get_guestnetwork", "wl_control_channel", "wl_extent_channel"), "[]"), "wl_auth_list": "",
        "shown_language_css": '<li><dl><a href="#"><dt id="selected_lang"></dt></a></dl></li>'}


def nvram(name):
    path = FW / "lab/nvram" / name
    return path.read_text().strip() if path.is_file() else ""


def render(text, words):
    def tag(match):
        name, arguments = match[1], re.findall(r'"([^"]*)"', match[2])
        if name.startswith("nvram_"):
            value = nvram(arguments[-1])
            return urllib.parse.quote(value) if name == "nvram_char_to_ascii" else value
        # Between quotes nothing, elsewhere an object, so that the script stays one.
        return TAGS.get(name, "" if text[match.start() - 1] in "'\"`" or name.startswith("get_") and "parameter" in name else "{}")
    text = re.sub(r"<%\s*(\w+)\((.*?)\);?\s*%>", tag, text, flags=re.S)
    return re.sub(r"<#(\d+)#>", lambda match: words[int(match[1])], text)


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path, _, query = self.path.partition("?")
        path = posixpath.normpath(path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            if path.startswith(("/_api", "/_upload", "/_temp/")):
                answer, kind = request(self.path, body, self.headers["Content-Type"]), "application/json"
            elif path == "/lab/config":
                answer, kind = lab.config(install=False).encode(), "application/json"
            elif path == "/lab/ways":
                answer, kind = json.dumps([lab.web("www.example.org"), lab.web("www.example.net")]).encode(), "application/json"
            elif path == "/lab/skin":
                (FW / "lab/nvram/sc_skin").write_text(query + "\n")
                answer, kind = b"", "text/plain"
            elif query and not path.endswith((".asp", ".js", ".xml", ".htm", ".html", ".json")):
                raise StopIteration
            else:
                file = next(found for found in (FW / "jffs/.koolshare" / path[1:], FW / "jffs/.koolshare/webs" / path[1:], FW / "www" / path[1:]) if found.is_file())
                answer, kind = file.read_bytes(), TYPES.get(file.suffix, "application/octet-stream")
                if "charset" in kind:
                    answer = render(answer.decode(errors="replace"), self.server.words).encode()
            self.send_response(200)
        except StopIteration:
            self.send_response(404)
            answer, kind = b"<HTML>404 Not Found</HTML>", "text/html"
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    do_POST = do_GET

    def log_message(self, *_):
        pass


def pages(model, server):
    """Install the package and serve its page, until the container ends."""
    lab.build(plugin=False)
    boot(model)
    lab.RUN, lab.ROOT = FW / "var/run/airbox", FW / "jffs/.koolshare"
    install()
    server.words = (FW / "www/CN.dict").read_text(encoding="utf-8-sig", errors="replace").split("\n")
    print("the pages are ready", flush=True)
    server.serve_forever()


def main():
    try:
        if sys.argv[2:] == ["pages"]:
            # It listens outside of the lab's networks, where the container's port leads.
            pages(sys.argv[1], http.server.ThreadingHTTPServer(("0.0.0.0", 8000), Pages))
        else:
            scenario(sys.argv[1])
    except Exception as error:
        lab.failures.append(str(error))
        print(f"FAIL  {type(error).__name__}: {error}", flush=True)
    if lab.failures:
        for path in (lab.RUN / "log", FW / "tmp/upload/soft_log.txt"):
            if path.exists():
                print(f"--- {path.name}\n" + "\n".join(path.read_text(errors="replace").splitlines()[-25:]), flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
