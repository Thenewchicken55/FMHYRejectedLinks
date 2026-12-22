#!/usr/bin/env python3
"""Recheck existing links and enrich metadata.

This mode re-fetches URLs already present in rejected_sites.csv/progress.json,
updates status/metadata, and writes results back atomically. It is resumable
via a separate checkpoint file so full runs can be chunked across runs.

Usage:
  python3 recheck_links.py --limit 1000
  python3 recheck_links.py --only-alive --max-age-days 30
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlparse

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    sys.exit("Missing dependencies. Run: pip install -r requirements.txt")

INPUT_CSV = "rejected_sites.csv"
PROGRESS_JSON = "progress.json"
RECHECK_STATE = "recheck_state.json"
OUTPUT_CSV = "rejected_sites.csv"
LOG_PREFIX = "recheck"

BATCH_SIZE = 200
MAX_WORKERS = 15
FETCH_TIMEOUT = 12
BATCH_PAUSE = 1
RETRIES = 2
RETRY_BACKOFF = 2.0

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

JUNK_TITLE_PATTERNS = [
    "account suspended", "just a moment", "attention required", "403 forbidden",
    "domain for sale", "this domain is for sale", "parked domain", "buy this domain",
]

shutdown_requested = False


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"[{ts}] {msg}"
    print(line, flush=True)


def handle_signal(sig, frame):
    global shutdown_requested
    shutdown_requested = True
    log("Shutdown requested - finishing current batch...")


signal.signal(signal.SIGINT, handle_signal)
signal.signal(signal.SIGTERM, handle_signal)


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    text = text.replace("\x00", "")
    # cheap tag/entity cleanup without adding deps
    import re, html
    text = re.sub(r"<[^>]*>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def norm_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = urlparse(u)
        scheme = (p.scheme or "https").lower()
        host = (p.hostname or "").lower()
        if not host:
            return u.rstrip("/")
        port = f":{p.port}" if p.port and not ((scheme == "http" and p.port == 80) or (scheme == "https" and p.port == 443)) else ""
        path = p.path or "/"
        if path != "/" and path.endswith("/"):
            path = path[:-1]
        query = f"?{p.query}" if p.query else ""
        return f"{scheme}://{host}{port}{path}{query}"
    except Exception:
        return u.rstrip("/")


def is_private_host(hostname: str | None) -> bool:
    if not hostname:
        return True
    h = hostname.lower()
    if h in {"localhost", "localhost.localdomain"} or h.endswith(".local") or h.endswith(".internal"):
        return True
    # Literal IP checks
    import ipaddress
    try:
        ip = ipaddress.ip_address(h)
        return (
            ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.is_unspecified
        )
    except ValueError:
        return False


def fetch_one(url: str, timeout: int = FETCH_TIMEOUT) -> dict:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or is_private_host(parsed.hostname):
        return {
            "status": 0, "final_url": url, "title": "", "description": "", "body": "",
            "content_type": "", "response_ms": 0, "error": "Blocked URL (unsupported scheme or private host)",
        }

    last_error = ""
    for attempt in range(RETRIES + 1):
        started = time.time()
        try:
            resp = requests.get(
                url,
                headers=HEADERS,
                timeout=timeout,
                allow_redirects=True,
                stream=True,
            )
            elapsed_ms = int((time.time() - started) * 1000)
            status = resp.status_code
            final_url = resp.url
            ct = resp.headers.get("Content-Type", "")
            # Read limited body for HTML only
            body_text = ""
            title = ""
            desc = ""
            if "text/html" in ct.lower() or "application/xhtml" in ct.lower() or ct == "":
                content = b""
                limit = 512_000
                for chunk in resp.iter_content(chunk_size=8192):
                    if not chunk:
                        break
                    content += chunk
                    if len(content) >= limit:
                        break
                resp.close()
                encoding = resp.encoding or "utf-8"
                html = content.decode(encoding, errors="replace")
                soup = BeautifulSoup(html, "html.parser")
                title = ""
                if soup.title and soup.title.string:
                    title = clean_text(soup.title.string)[:300]
                ogt = soup.find("meta", property="og:title")
                if ogt and ogt.get("content"):
                    title = clean_text(ogt.get("content"))[:300] or title
                md = soup.find("meta", attrs={"name": "description"})
                if md and md.get("content"):
                    desc = clean_text(md.get("content"))[:500]
                ogd = soup.find("meta", property="og:description")
                if ogd and ogd.get("content"):
                    desc = clean_text(ogd.get("content"))[:500] or desc
                for t in soup(["script", "style", "noscript"]):
                    t.decompose()
                body_text = clean_text(soup.get_text(" ", strip=True))[:1000]
            else:
                resp.close()

            error = "" if 200 <= status < 400 else f"HTTP {status}"
            return {
                "status": status,
                "final_url": final_url,
                "title": title,
                "description": desc,
                "body": body_text,
                "content_type": ct[:120],
                "response_ms": elapsed_ms,
                "error": error,
            }
        except requests.exceptions.Timeout:
            last_error = "Timeout"
        except requests.exceptions.SSLError as e:
            last_error = f"SSL Error: {str(e)[:100]}"
            break
        except requests.exceptions.ConnectionError as e:
            last_error = f"ConnectionError: {str(e)[:120]}"
        except Exception as e:
            last_error = str(e)[:160]
            break
        if attempt < RETRIES:
            time.sleep(RETRY_BACKOFF * (attempt + 1))
    return {"status": 0, "final_url": url, "title": "", "description": "", "body": "", "content_type": "", "response_ms": 0, "error": last_error}


def classify(status: int, error: str) -> str:
    if status == 200:
        return "alive"
    if status in {401, 403, 429} or status >= 500 or status == 0:
        # 0 includes timeout/conn errors; conservative: uncertain/retryable
        return "uncertain"
    if status in {404, 410}:
        return "dead"
    if 400 <= status < 500:
        return "dead"
    return "uncertain"


def generate_summary(row: dict) -> str:
    import re
    title = clean_text(row.get("title", ""))
    desc = clean_text(row.get("description", ""))
    body = clean_text(row.get("body", ""))
    parts = []
    if title:
        parts.append(title)
    if desc and desc.lower() != title.lower():
        first = re.split(r"(?<=[.!?])\s", desc)
        if first and first[0]:
            parts.append(first[0][:220])
    if not parts and body:
        parts.append(body[:220])
    if not parts:
        parts.append(f"Site: {urlparse(row.get('final_url') or row.get('url','')).hostname or row.get('url','')}")
    out = " — ".join(parts)
    return out[:500] + ("..." if len(out) > 500 else "")


def read_csv_rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
        content = f.read().replace("\x00", "")
    return list(csv.DictReader(io.StringIO(content)))


def write_csv_rows(path: str, rows: list[dict], fieldnames: list[str]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (r.get(k, "") if r.get(k, "") is not None else "") for k in fieldnames})
    os.replace(tmp, path)


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {"checked": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"checked": {}}


def save_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=INPUT_CSV)
    ap.add_argument("--output", default=OUTPUT_CSV)
    ap.add_argument("--state", default=RECHECK_STATE)
    ap.add_argument("--limit", type=int, default=0, help="Max URLs to recheck this run (0 = all due)")
    ap.add_argument("--only-alive", action="store_true", help="Only recheck rows currently status=200")
    ap.add_argument("--max-age-days", type=int, default=30, help="Only recheck rows older than this many days")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    ap.add_argument("--workers", type=int, default=MAX_WORKERS)
    ap.add_argument("--timeout", type=int, default=FETCH_TIMEOUT)
    args = ap.parse_args()

    rows = read_csv_rows(args.input)
    if not rows:
        log(f"No rows found in {args.input}")
        return 1

    state = load_state(args.state)
    checked = state.setdefault("checked", {})
    now = datetime.now(timezone.utc)
    max_age = args.max_age_days * 86400

    # choose due rows
    candidates = []
    for idx, row in enumerate(rows):
        url = (row.get("url") or "").strip()
        if not url:
            continue
        status = str(row.get("status") or "").strip()
        if args.only_alive and status != "200":
            continue
        last_checked = row.get("last_checked") or checked.get(url, {}).get("last_checked")
        ts = parse_ts(last_checked)
        age_ok = ts is None or (now - ts).total_seconds() >= max_age
        if not age_ok:
            continue
        candidates.append((idx, url))

    if args.limit and args.limit > 0:
        candidates = candidates[:args.limit]

    log(f"Loaded {len(rows)} rows; {len(candidates)} due for recheck")

    by_url = {}
    for idx, row in enumerate(rows):
        url = (row.get("url") or "").strip()
        if url and url not in by_url:
            by_url[url] = idx

    processed = 0
    for start in range(0, len(candidates), args.batch_size):
        if shutdown_requested:
            break
        batch = candidates[start:start + args.batch_size]
        log(f"Batch {start // args.batch_size + 1}: checking {len(batch)} URLs")
        results = {}
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(fetch_one, url, args.timeout): (idx, url) for idx, url in batch}
            for fut in as_completed(futs):
                idx, url = futs[fut]
                try:
                    results[url] = fut.result()
                except Exception as e:
                    results[url] = {"status": 0, "final_url": url, "title": "", "description": "", "body": "", "content_type": "", "response_ms": 0, "error": str(e)[:160]}

        checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for _, url in batch:
            res = results.get(url)
            if not res:
                continue
            row_idx = by_url.get(url)
            if row_idx is None:
                continue
            row = rows[row_idx]
            old_status = str(row.get("status") or "")
            status = int(res.get("status") or 0)
            row["status"] = str(status)
            row["final_url"] = res.get("final_url") or row.get("final_url") or url
            row["title"] = clean_text(res.get("title")) or row.get("title", "")
            row["description"] = clean_text(res.get("description")) or row.get("description", "")
            row["body"] = clean_text(res.get("body")) or row.get("body", "")
            row["error"] = res.get("error", "")
            row["content_type"] = res.get("content_type", "")
            row["response_ms"] = str(res.get("response_ms", 0))
            row["last_checked"] = checked_at
            row["status_class"] = classify(status, row["error"])
            prev_fail = int(row.get("fail_count") or "0")
            row["fail_count"] = "0" if row["status_class"] == "alive" else str(prev_fail + 1)
            row["summary"] = generate_summary(row)
            checked[url] = {
                "last_checked": checked_at,
                "status": row["status"],
                "status_class": row["status_class"],
                "error": row["error"],
            }
            processed += 1

        # atomic checkpoint + CSV
        fieldnames = list(rows[0].keys())
        for col in ["content_type", "response_ms", "last_checked", "status_class", "fail_count", "summary"]:
            if col not in fieldnames:
                fieldnames.append(col)
        write_csv_rows(args.output, rows, fieldnames)
        state["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state["processed"] = processed
        save_state(args.state, state)
        log(f"Saved progress: {processed}/{len(candidates)}")
        time.sleep(BATCH_PAUSE)

    log(f"Done. processed={processed} shutdown={shutdown_requested}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
