#!/usr/bin/env python3
"""Bring the mirror in line with the list of cores on GitHub.

    python3 tools/core_mirror.py --feed SHA256

The mirror is a Cloudflare R2 bucket for routers that cannot reach GitHub. It
has the cores that the list names and nothing else: new cores first, then the
list, and only then older cores go. Routers check the signature and the hashes
themselves, so they take nothing from a mirror that was not published here. An
older list is published too: with one, a mirror could hide a newer core, or
offer an older one, which the page marks as such.

For a while after a change, GitHub's public address may still give the list from
before. So the plan or the publication tells the hash of the list to mirror.

The credentials come from R2_ACCOUNT_ID, R2_ACCESS_KEY_ID and
R2_SECRET_ACCESS_KEY.
"""
import argparse
import datetime
import hashlib
import hmac
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree

import core_index
from core_release import GitHub

BUCKET = "airbox-core"
FEED = "core-feed/index.txt"
NAMESPACE = "{http://s3.amazonaws.com/doc/2006-03-01/}"
# Seconds between two looks at GitHub's list, and how long the right one may take.
PAUSE, PATIENCE = 10, 600


def authorization(method, host, path, query, headers, payload, region, key_id, secret, stamp):
    """The Authorization header of AWS Signature Version 4."""
    def quote(text):
        return urllib.parse.quote(text, safe="-_.~")
    signed = {**{name.lower(): value for name, value in headers.items()}, "host": host, "x-amz-content-sha256": payload, "x-amz-date": stamp}
    names = ";".join(sorted(signed))
    request = "\n".join([method, urllib.parse.quote(path, safe="/-_.~"), "&".join(f"{quote(name)}={quote(query[name])}" for name in sorted(query)),
                         "".join(f"{name}:{signed[name]}\n" for name in sorted(signed)), names, payload])
    scope = f"{stamp[:8]}/{region}/s3/aws4_request"
    text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(request.encode()).hexdigest()])
    key = ("AWS4" + secret).encode()
    for part in (stamp[:8], region, "s3", "aws4_request", text):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={names}, Signature={key.hex()}"


class Bucket:
    """The R2 bucket, through its S3 interface."""

    def __init__(self, account, key_id, secret):
        self.host, self.key_id, self.secret = f"{account}.r2.cloudflarestorage.com", key_id, secret

    def call(self, method, key="", query=None, body=b"", headers=None):
        path, headers, query = f"/{BUCKET}/{key}" if key else f"/{BUCKET}", headers or {}, query or {}
        payload = hashlib.sha256(body).hexdigest()
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        sign = authorization(method, self.host, path, query, headers, payload, "auto", self.key_id, self.secret, stamp)
        url = f"https://{self.host}{path}" + ("?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote) if query else "")
        request = urllib.request.Request(url, data=body or None, method=method,
                                         headers={**headers, "Authorization": sign, "x-amz-content-sha256": payload, "x-amz-date": stamp})
        with urllib.request.urlopen(request, timeout=300) as answer:
            return answer.read()

    def list(self):
        """The size of every file, by its key."""
        found, query = {}, {"list-type": "2"}
        while True:
            answer = xml.etree.ElementTree.fromstring(self.call("GET", query=query))
            for entry in answer.iter(NAMESPACE + "Contents"):
                found[entry.findtext(NAMESPACE + "Key")] = int(entry.findtext(NAMESPACE + "Size"))
            if answer.findtext(NAMESPACE + "IsTruncated") != "true":
                return found
            query["continuation-token"] = answer.findtext(NAMESPACE + "NextContinuationToken")

    def get(self, key):
        try:
            return self.call("GET", key)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 404:
                return None
            raise

    def put(self, key, data, cache, kind):
        self.call("PUT", key, body=data, headers={"cache-control": cache, "content-type": kind})

    def delete(self, key):
        self.call("DELETE", key)


def current(fetch, expected, pause):
    """The list on GitHub, once it is the one with the hash EXPECTED."""
    for waited in range(0, PATIENCE + 1, PAUSE):
        if waited:
            pause(PAUSE)
        feed = fetch(FEED)
        found = hashlib.sha256(feed).hexdigest()
        if found == expected:
            return feed
        print(f"after {waited} s GitHub gives the list {found[:12]} and not yet {expected[:12]}", flush=True)
    raise SystemExit("GitHub does not give the list that this run is about, and the mirror stays as it is. Run the workflow again")


def mirror(bucket, fetch, expected, public=core_index.PUBLIC_KEY, pause=time.sleep):
    """Mirror the list with the hash EXPECTED. Returns the keys that were uploaded or deleted."""
    feed = current(fetch, expected, pause)
    wanted = {core_index.path(core): core for core in core_index.read(feed.decode(), public)[1]}
    present, changed = bucket.list(), []
    for key, core in sorted(wanted.items()):
        # The listing tells the size. Only a file of the right size is worth a look at its content.
        if present.get(key) == core["size"] and core_index.fits(core, bucket.get(key) or b""):
            continue
        data = fetch(key)
        if not core_index.fits(core, data):
            raise SystemExit(f"{key} is not the file that the list describes")
        bucket.put(key, data, "public, max-age=31536000, immutable", "application/octet-stream")
        changed.append(key)
    if bucket.get(FEED) != feed:
        bucket.put(FEED, feed, "no-cache", "text/plain; charset=utf-8")
        changed.append(FEED)
    for key in sorted(set(present) - set(wanted) - {FEED}):
        bucket.delete(key)
        changed.append(key)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--feed", required=True, help="the SHA-256 of the list to mirror")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{64}", args.feed):
        parser.error("--feed is not a SHA-256")
    account, key_id, secret = (os.environ.get(name, "") for name in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"))
    if not (account and key_id and secret):
        raise SystemExit("the credentials of the mirror are not set")
    changed = mirror(Bucket(account, key_id, secret), GitHub().fetch, args.feed)
    print("\n".join(changed) if changed else "the mirror is up to date")


if __name__ == "__main__":
    main()
