#!/usr/bin/env python3
"""Probe public India proxies for reachability to Garena login hosts."""
import concurrent.futures
import re
import sys
import urllib.request

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SOURCES = [
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/countries/IN/data.txt",
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&country=IN&timeout=5000",
]
TARGETS = [
    "https://100067.connect.garena.com/oauth/guest/token/grant",
    "https://loginbp.ppmainecoonghj.com/MajorLogin",
]


def fetch_proxies():
    out = []
    for url in SOURCES:
        try:
            text = urllib.request.urlopen(url, timeout=20).read().decode("utf-8", "replace")
        except Exception as exc:
            print("source_failed", url, type(exc).__name__)
            continue
        for line in text.splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}", raw):
                raw = "http://" + raw
            if not raw.startswith(("http://", "https://", "socks4://", "socks5://")):
                continue
            out.append(raw)
    seen = set()
    return [p for p in out if not (p in seen or seen.add(p))]


def probe(proxy):
    sess = requests.Session()
    sess.trust_env = False
    for target in TARGETS:
        try:
            r = sess.get(target, proxies={"http": proxy, "https": proxy}, timeout=6, verify=False)
            if r.status_code:
                return proxy, target, r.status_code
        except Exception:
            continue
    return None


def main():
    proxies = fetch_proxies()
    print("proxies", len(proxies))
    found = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=40) as ex:
        futs = [ex.submit(probe, p) for p in proxies[:300]]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res:
                found.append(res)
                print("reachable", res[0], res[1], res[2], flush=True)
                if len(found) >= 12:
                    break
    print("found", len(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
