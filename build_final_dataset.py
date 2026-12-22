#!/usr/bin/env python3
"""
Build the final deduplicated, alive-only link dataset for the website.

Reads rejected_sites.csv (master dataset from the overnight fetcher),
keeps only links that returned HTTP 200, merges duplicate URLs (keeping
the richest summary), fills in any missing summaries, and writes:
  - final_links.csv   (spreadsheet-friendly)
  - final_links.json  (site-ready)
  - dead_links.csv    (archive of everything excluded, for reference)
"""

import csv
import io
import json
import os
import re
from urllib.parse import urlparse

INPUT = "rejected_sites.csv"
OUT_CSV = "final_links.csv"
OUT_JSON = "final_links.json"
OUT_DEAD = "dead_links.csv"


def clean_text(text):
    if not text:
        return ""
    text = text.replace('\x00', '')
    text = re.sub(r'<[^>]*>', ' ', text)
    text = re.sub(r'<[^>]*$', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def generate_summary(row):
    title = clean_text(row.get("title", ""))
    desc = clean_text(row.get("description", ""))
    body = clean_text(row.get("body", ""))

    parts = []
    if title:
        parts.append(title)
    if desc and desc.lower() != title.lower():
        first_sent = re.split(r'(?<=[.!?])\s', desc)
        if first_sent and first_sent[0].strip():
            parts.append(first_sent[0][:220])
    if not parts and body:
        snippet = body[:220].strip()
        if snippet:
            parts.append(snippet)
    if not parts:
        parsed = urlparse(row.get("final_url") or row.get("url", ""))
        domain = parsed.hostname or row.get("url", "")
        parts.append(f"Site: {domain}")

    summary = " — ".join(parts)
    if len(summary) > 500:
        summary = summary[:497] + "..."
    return summary


JUNK_PATTERNS = [
    "account suspended", "loading...", "just a moment", "attention required",
    "403 forbidden", "domain for sale", "this domain is for sale",
    "parked domain", "buy this domain", "under construction", "coming soon",
]


def is_junk(row):
    text = f"{row.get('title', '')} {row.get('summary', '')}".strip().lower()
    return any(p in text for p in JUNK_PATTERNS)


def norm_url(u):
    u = (u or "").strip()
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
        # fragment intentionally dropped
        return f"{scheme}://{host}{port}{path}{query}"
    except Exception:
        return u.rstrip("/")


def score(row):
    return (1 if row.get("summary", "").strip() else 0, len(row.get("summary", "") or ""))


def domain_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def pick_best(existing: dict, candidate: dict) -> dict:
    # Prefer richer summary, then newer last_checked, then alive-ish status.
    e_score = score(existing)
    c_score = score(candidate)
    e_ts = (existing.get("last_checked") or "")
    c_ts = (candidate.get("last_checked") or "")
    if c_score != e_score:
        return candidate if c_score > e_score else existing
    if c_ts != e_ts:
        return candidate if c_ts > e_ts else existing
    return existing


def main():
    with open(INPUT, "r", encoding="utf-8", errors="replace") as f:
        content = f.read().replace('\x00', '')
    rows = list(csv.DictReader(io.StringIO(content)))
    print(f"Read {len(rows)} rows from {INPUT}")

    # Consider alive as HTTP 200. Keep uncertain/dead separately.
    alive = []
    dead = []
    for r in rows:
        status = str(r.get("status", "")).strip()
        if status == "200":
            alive.append(r)
        else:
            dead.append(r)
    print(f"Alive (200): {len(alive)}  |  Dead/other: {len(dead)}")

    by_url = {}
    for row in alive:
        summary = (row.get("summary") or "").strip()
        if not summary:
            summary = generate_summary(row)
        row["summary"] = clean_text(summary)
        row["title"] = clean_text(row.get("title", ""))
        row["description"] = clean_text(row.get("description", ""))
        row["domain"] = domain_of(row.get("final_url") or row.get("url") or "")
        row["status_class"] = row.get("status_class") or "alive"
        row["last_checked"] = (row.get("last_checked") or "").strip()

        key = norm_url(row.get("url", ""))
        if not key:
            continue
        if key not in by_url:
            by_url[key] = row
        else:
            by_url[key] = pick_best(by_url[key], row)

    deduped = list(by_url.values())
    final_rows = sorted(
        (r for r in deduped if not is_junk(r)),
        key=lambda r: (r.get("domain") or "", (r.get("url") or "").lower()),
    )
    junk_removed = len(deduped) - len(final_rows)
    print(f"Final deduplicated alive links: {len(final_rows)} (removed {junk_removed} junk entries)")

    fields = ["url", "title", "summary", "final_url", "author", "also_mentioned_by", "domain", "status", "status_class", "last_checked", "content_type", "response_ms"]
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in final_rows:
            row_out = {}
            for k in fields:
                v = r.get(k, "")
                if k == "url":
                    row_out[k] = (v or "").strip()
                else:
                    row_out[k] = clean_text(v) if isinstance(v, str) else v
            w.writerow(row_out)
    print(f"Wrote {OUT_CSV}")

    json_data = [
        {
            "url": r.get("url", ""),
            "title": clean_text(r.get("title", "")) or None,
            "summary": clean_text(r.get("summary", "")),
            "domain": r.get("domain") or domain_of(r.get("url", "")),
            "final_url": r.get("final_url") or r.get("url", ""),
            "status": int(r.get("status") or 200),
            "last_checked": r.get("last_checked") or None,
        }
        for r in final_rows
    ]
    payload = {
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(json_data),
        "items": json_data,
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {OUT_JSON}")

    with open(OUT_DEAD, "w", newline="", encoding="utf-8") as f:
        fields_dead = ["url", "status", "error", "author", "last_checked", "status_class", "fail_count"]
        w = csv.DictWriter(f, fieldnames=fields_dead, extrasaction="ignore")
        w.writeheader()
        for r in dead:
            w.writerow({k: r.get(k, "") for k in fields_dead})
    print(f"Wrote {OUT_DEAD} ({len(dead)} rows, archived for reference)")


if __name__ == "__main__":
    main()
