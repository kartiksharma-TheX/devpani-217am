#!/usr/bin/env python3
"""Stdlib-only SHA256-verified Google Drive part fetcher for 2:17 AM: Devpani HQ packs (no OAuth, no secrets, public links only).

Usage:
    python3 Tools/fetch_drive_parts.py --index Devpani_Drive_Parts_Index.json --parts-dir .
    python3 Devpani_217AM/Tools/fetch_drive_parts.py --parts-dir . --jobs 3

Guards:
  * Index schema check: unique safe ZIP filenames, positive byte sizes, 64-hex SHA256, valid public Drive file IDs
  * Existing local parts are SHA256-verified and skipped only on exact match (resume-safe across CI reruns / local retries)
  * Streams to <name>.parttmp; checks ZIP magic PK\\x03\\x04 + rejects text/html (Drive quota / virus / sign-in interstitials)
  * Exact byte count + full SHA256 required before atomic os.replace; partial downloads never pose as valid parts
"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import html
import json
import os
from pathlib import Path
import re
import socket
import time
import urllib.error
import urllib.request
import zipfile
import zlib

MIB = 1024 * 1024
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 DevpaniHQFetch/2.0"


class FetchError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_index(explicit: str, parts_dir: Path) -> Path:
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise FetchError(f"Index not found: {p}")
        return p
    for cand in (parts_dir / "Devpani_Drive_Parts_Index.json",
                 Path("Devpani_Drive_Parts_Index.json"),
                 Path(__file__).resolve().parent / "drive_parts_index.json",
                 parts_dir / "Devpani_217AM/Tools/drive_parts_index.json"):
        if cand.is_file():
            return cand
    raise FetchError("Devpani_Drive_Parts_Index.json not found (pass --index /path/to/Devpani_Drive_Parts_Index.json).")


def load_index(path: Path) -> tuple[dict, list[dict]]:
    idx = json.loads(path.read_text(encoding="utf-8"))
    files = idx.get("files")
    if not isinstance(files, list) or not files:
        raise FetchError("Index has no files[]")
    seen: set[str] = set()
    total_bytes = 0
    for f in files:
        name = f.get("name", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.(?:zip|txt|json|md|yml)", name) or name.startswith("."):
            raise FetchError(f"Unsafe index filename: {name!r}")
        if name in seen:
            raise FetchError(f"Duplicate index filename: {name}")
        seen.add(name)
        size = f.get("bytes")
        sha = str(f.get("sha256", "")).lower()
        fid = str(f.get("file_id", "")).strip()
        if not isinstance(size, int) or size <= 0 or size > 100 * MIB:
            raise FetchError(f"{name}: invalid bytes {size!r} (must be 1..100 MiB)")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise FetchError(f"{name}: invalid sha256")
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,}", fid):
            raise FetchError(f"{name}: missing/invalid public Drive file_id — fill file_id from the upload receipt first.")
        f["sha256"] = sha
        f["file_id"] = fid
        total_bytes += size
    if idx.get("totalZipBytes") is not None:
        zip_sum = sum(f["bytes"] for f in files if f["name"].endswith(".zip"))
        if zip_sum != idx["totalZipBytes"]:
            raise FetchError(f"Index totalZipBytes {idx['totalZipBytes']} != sum of ZIP bytes {zip_sum}")
    return idx, files


def html_reason(head: bytes, source: str) -> str:
    text = head.decode("utf-8", errors="replace")
    m = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", m.group(1)).strip()) if m else "HTML interstitial"
    low = text.lower()
    if "quota" in low or "too many users" in low or "download limit" in low:
        return f"{source} download-quota page ({title}); no quota retry/copy loop was attempted."
    if "sign in" in low or "accounts.google.com" in low:
        return f"{source} sign-in page ({title}) — resource is not public to anonymous readers."
    if "virus" in low or "can't scan" in low or "cannot scan" in low:
        return f"{source} virus-scan confirmation page ({title})."
    return f"Expected ZIP bytes from {source}, got HTML ({title})"


def fetch_one(f: dict, parts_dir: Path, retries: int, timeout: float, release_base_url: str = "") -> str:
    name, size, sha, fid = f["name"], f["bytes"], f["sha256"], f["file_id"]
    out = parts_dir / name
    if out.is_file() and out.stat().st_size == size and sha256_file(out) == sha:
        return f"  [SKIP verified] {name} · {size/MIB:.2f} MiB · sha256 {sha[:16]}…"
    tmp = parts_dir / (name + ".parttmp")
    sources: list[tuple[str, str, int]] = []
    if release_base_url and re.fullmatch(r"Devpani_Phone_Part(?:0[2-9]|[12][0-9]|3[0-3])\.zip", name):
        sources.append(("GitHub Release", f"{release_base_url.rstrip('/')}/{name}", max(0, retries)))
    sources.append(("Drive fallback", f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t", 0))
    failures: list[str] = []
    for source, url, source_retries in sources:
        source_error = "unknown"
        for attempt in range(1, source_retries + 2):
            try:
                tmp.unlink(missing_ok=True)
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"})
                h = hashlib.sha256()
                got = 0
                head = b""
                with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as dst:
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype or "application/xhtml" in ctype:
                        peek = resp.read(8192)
                        raise FetchError(f"{name}: {html_reason(peek, source)}")
                    magic_checked = not name.endswith(".zip")
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        if len(head) < 8192:
                            head += chunk[:8192-len(head)]
                        if not magic_checked and (len(head) >= 4 or b"<" in head[:16]):
                            magic_checked = True
                            if head[:4] not in (b"PK\x03\x04", b"PK\x05\x06") or b"<html" in head[:256].lower() or b"<!doctype" in head[:256].lower():
                                raise FetchError(f"{name}: {html_reason(head, source)}")
                        h.update(chunk); got += len(chunk); dst.write(chunk)
                    if not magic_checked and head[:4] not in (b"PK\x03\x04", b"PK\x05\x06"):
                        raise FetchError(f"{name}: {html_reason(head, source)}")
                if got != size:
                    raise FetchError(f"{name}: {source} downloaded {got} B != expected {size} B")
                digest = h.hexdigest()
                if digest != sha:
                    raise FetchError(f"{name}: {source} SHA256 {digest[:16]}… != index {sha[:16]}…")
                if name.endswith(".zip"):
                    try:
                        with zipfile.ZipFile(tmp, "r") as zf:
                            bad = zf.testzip()
                    except (zlib.error, zipfile.BadZipFile, EOFError) as zexc:
                        raise FetchError(f"{name}: {source} ZIP decompression/CRC failure ({type(zexc).__name__}: {zexc})") from zexc
                    if bad is not None:
                        raise FetchError(f"{name}: {source} ZIP CRC failure at {bad}")
                os.replace(tmp, out)
                return f"  [OK {source}] {name} · {size/MIB:.2f} MiB · sha256 {sha[:16]}… · attempt {attempt}"
            except (FetchError, urllib.error.URLError, urllib.error.HTTPError, socket.timeout, TimeoutError, OSError, zipfile.BadZipFile, zlib.error) as exc:
                source_error = str(exc)[:300]
                tmp.unlink(missing_ok=True)
                if source == "Drive fallback":
                    # Drive quota/sign-in and all other fallback errors are reported once; no retry/copy loop.
                    raise FetchError(f"{name} failed via Drive fallback after release-first attempt(s): {source_error}") from exc
                if attempt <= source_retries:
                    time.sleep(min(8.0, 1.5 * (2 ** (attempt-1))))
        failures.append(f"{source}: {source_error}")
    tmp.unlink(missing_ok=True)
    raise FetchError(f"{name}: release source unavailable/invalid and Drive fallback failed: {'; '.join(failures)}")



def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--index", default="", help="Path to Devpani_Drive_Parts_Index.json")
    ap.add_argument("--parts-dir", default=".", help="Destination folder for verified parts (default: repo root)")
    ap.add_argument("--jobs", type=int, default=3, help="Concurrent downloads (default 3; keep polite to Drive)")
    ap.add_argument("--retries", type=int, default=2, help="Network retries per part (default 2 = up to 3 attempts)")
    ap.add_argument("--timeout", type=float, default=90.0, help="Per-read socket timeout seconds")
    ap.add_argument("--release-base-url", default="https://github.com/kartiksharma-TheX/devpani-217am/releases/download/assets-v1", help="Public immutable GitHub Release asset directory; only Parts02–33 are requested here")
    ap.add_argument("--verify-local-only", action="store_true", help="Only verify local parts against index; no network")
    args = ap.parse_args()

    try:
        idx_path = find_index(args.index, Path(args.parts_dir))
        idx, files = load_index(idx_path)
    except (FetchError, json.JSONDecodeError) as exc:
        print(f"::error::{exc}", flush=True)
        return 1

    parts_dir = Path(args.parts_dir).resolve()
    parts_dir.mkdir(parents=True, exist_ok=True)
    print(f"Asset source order: GitHub Release assets-v1 (Parts02–33), then Drive fallback · PENDING_DRIVE_QUOTA_RESET is informational, not a CI gate", flush=True)
    print(f"Drive index: {idx_path} · {len(files)} file(s) · {sum(f['bytes'] for f in files)/MIB:.2f} MiB · HD sets {idx.get('hdSets', 0)}"
          + (f" · CC0 models {idx.get('modelSets', 0)} ({idx.get('modelFiles', 0)} files)" if idx.get("modelSets") else "")
          + (f" · CC0 character files {idx.get('characterFiles', 0)}" if idx.get("characterFiles") else "")
          + (f" · CC0/PD real foley {idx.get('realFoleyFiles', 0)} WAVs" if idx.get("realFoleyFiles") else ""), flush=True)

    if args.verify_local_only:
        bad = []
        for f in files:
            p = parts_dir / f["name"]
            if not p.is_file() or p.stat().st_size != f["bytes"] or sha256_file(p) != f["sha256"]:
                bad.append(f["name"])
            else:
                print(f"  [LOCAL OK] {f['name']} · {f['bytes']/MIB:.2f} MiB", flush=True)
        if bad:
            print(f"::error::Local verification failed for {len(bad)} file(s): {bad[:4]}", flush=True)
            return 1
        print(f"DRIVE LOCAL VERIFY PASS · {len(files)}/{len(files)} SHA256-matched", flush=True)
        return 0

    errors: list[str] = []
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(6, args.jobs))) as pool:
        futs = {pool.submit(fetch_one, f, parts_dir, max(0, args.retries), args.timeout, args.release_base_url): f["name"] for f in files}
        for fut in as_completed(futs):
            try:
                print(fut.result(), flush=True)
                done += 1
            except FetchError as exc:
                errors.append(str(exc))
                print(f"::error::{exc}", flush=True)
    if errors:
        print(f"DRIVE FETCH FAIL · {done}/{len(files)} verified · {len(errors)} failed", flush=True)
        return 1
    print(f"DRIVE FETCH PASS · {done}/{len(files)} verified · {sum(f['bytes'] for f in files)/MIB:.2f} MiB · 0 unverified bytes", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
