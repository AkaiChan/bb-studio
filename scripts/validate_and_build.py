#!/usr/bin/env python3
"""Validate curated case JSON files and series markdown, then build the static site.

Stdlib only. Fails closed: if any case or series file is invalid, nothing is written.

Usage:
  python3 scripts/validate_and_build.py                 # validate content/, build site/
  python3 scripts/validate_and_build.py --check-only     # validate only
  python3 scripts/validate_and_build.py --check-file F   # validate a single JSON or series markdown file (no build)
  python3 scripts/validate_and_build.py --content-dir D --out-dir O
  python3 scripts/validate_and_build.py --base-url https://bb-studio-90j.pages.dev
"""
from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
SITE_NAME = "BB Studio"
SITE_TAGLINE = "AI Workflows & Small Tools"
SITE_DESCRIPTION = "Practical AI workflows, small tools, and verified field notes."
DEFAULT_BASE_URL = "https://bb-studio-90j.pages.dev"
GOOGLE_SITE_VERIFICATION = "qopIKyym69jX9Mj5Na9WCPAhgXFzcg0PZIjAp08C2c8"

REQUIRED = [
    "id", "slug", "title", "category", "one_liner", "problem", "how_it_works",
    "tools_stack", "reproducibility", "limitation", "verification_status",
    "source_url", "tags", "updated_at",
]
STRING_FIELDS = ["id", "slug", "title", "one_liner", "problem", "reproducibility", "limitation", "updated_at"]
LIST_FIELDS = ["how_it_works", "tools_stack", "tags"]
CATEGORIES = {"workflow", "tool"}
STATUSES = {"verified", "prototype"}
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SERIES_REQUIRED = ["title", "slug", "order", "summary", "updated", "series"]
SERIES_OPTIONAL = ["part"]
SERIES_INTRO = (
    "Long reads that follow stories that kept returning in the news, "
    "built only from the reports linked in each piece."
)
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
MD_H1_RE = re.compile(r"^# (.+)$")
MD_H2_RE = re.compile(r"^## (.+)$")
MD_LI_RE = re.compile(r"^- (.+)$")

# Public-safety scan: patterns that must never appear in published content.
SENSITIVE_PATTERNS = [
    (re.compile(r"ASML", re.I), "company/employer name"),
    (re.compile(r"\bNDA\b"), "NDA reference"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "email address"),
    (re.compile(r"(?<!\d)09\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)"), "phone number"),
    (re.compile(r"\b(sk|ghp|xox[bp])-[A-Za-z0-9_-]{10,}"), "API key-like token"),
    (re.compile(r"docs\.google\.com|drive\.google\.com"), "private Google link"),
    (re.compile(r"/home/box|/workspace/"), "internal file path"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "internal id"),
]


def validate_case(data, where: str) -> list[str]:
    errs: list[str] = []
    if not isinstance(data, dict):
        return [f"{where}: top-level JSON must be an object"]
    for key in REQUIRED:
        if key not in data:
            errs.append(f"{where}: missing required field '{key}'")
    for key in data:
        if key not in REQUIRED:
            errs.append(f"{where}: unknown field '{key}'")
    for key in STRING_FIELDS:
        if key in data:
            v = data[key]
            if not isinstance(v, str):
                errs.append(f"{where}: '{key}' must be a string")
            elif not v.strip():
                errs.append(f"{where}: '{key}' is empty")
    for key in LIST_FIELDS:
        if key in data:
            v = data[key]
            if not isinstance(v, list) or not v:
                errs.append(f"{where}: '{key}' must be a non-empty array")
            elif any(not isinstance(x, str) or not x.strip() for x in v):
                errs.append(f"{where}: '{key}' must contain only non-empty strings")
    if isinstance(data.get("category"), str) and data["category"] not in CATEGORIES:
        errs.append(f"{where}: 'category' must be one of {sorted(CATEGORIES)}")
    elif "category" in data and not isinstance(data["category"], str):
        errs.append(f"{where}: 'category' must be a string")
    if isinstance(data.get("verification_status"), str) and data["verification_status"] not in STATUSES:
        errs.append(f"{where}: 'verification_status' must be one of {sorted(STATUSES)}")
    elif "verification_status" in data and not isinstance(data["verification_status"], str):
        errs.append(f"{where}: 'verification_status' must be a string")
    if "source_url" in data:
        u = data["source_url"]
        if u is not None:
            if not isinstance(u, str):
                errs.append(f"{where}: 'source_url' must be a URL string or null")
            else:
                p = urlparse(u)
                if p.scheme not in ("http", "https") or not p.netloc:
                    errs.append(f"{where}: 'source_url' is not a valid http(s) URL: {u!r}")
    if isinstance(data.get("slug"), str) and data["slug"] and not SLUG_RE.match(data["slug"]):
        errs.append(f"{where}: 'slug' must be lowercase kebab-case")
    if isinstance(data.get("updated_at"), str) and data["updated_at"]:
        try:
            datetime.strptime(data["updated_at"], "%Y-%m-%d")
            if not DATE_RE.match(data["updated_at"]):
                raise ValueError
        except ValueError:
            errs.append(f"{where}: 'updated_at' must be YYYY-MM-DD")
    blob = json.dumps(data, ensure_ascii=False)
    for pat, label in SENSITIVE_PATTERNS:
        m = pat.search(blob)
        if m:
            errs.append(f"{where}: public-safety scan found {label} ({m.group(0)!r})")
    return errs


def load_cases(content_dir: Path) -> tuple[list[dict], list[str]]:
    errs: list[str] = []
    cases: list[dict] = []
    files = sorted(content_dir.glob("*.json"))
    if not files:
        return [], [f"{content_dir}: no *.json case files found"]
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            errs.append(f"{f.name}: invalid JSON ({e})")
            continue
        errs += validate_case(data, f.name)
        if isinstance(data, dict):
            if isinstance(data.get("slug"), str) and f.stem != data["slug"]:
                errs.append(f"{f.name}: file name must match slug '{data['slug']}'")
            cases.append(data)
    for key in ("id", "slug"):
        seen: dict[str, int] = {}
        for c in cases:
            v = c.get(key)
            if isinstance(v, str):
                seen[v] = seen.get(v, 0) + 1
        for v, n in seen.items():
            if n > 1:
                errs.append(f"duplicate {key} '{v}' ({n} files)")
    cases.sort(key=lambda c: str(c.get("id", "")))
    return cases, errs


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def parse_series_markdown(text: str, where: str) -> tuple[dict | None, str, list[str]]:
    errs: list[str] = []
    if not text.startswith("---\n"):
        return None, text, [f"{where}: missing YAML front matter"]
    end = text.find("\n---\n", 4)
    if end < 0:
        return None, text, [f"{where}: unclosed YAML front matter"]
    raw_fm = text[4:end]
    body = text[end + 5 :]
    data: dict = {}
    for i, line in enumerate(raw_fm.splitlines(), start=2):
        if not line.strip():
            continue
        if ":" not in line:
            errs.append(f"{where}: front matter line {i} is not 'key: value'")
            continue
        key, val = line.split(":", 1)
        key = key.strip()
        if not key:
            errs.append(f"{where}: front matter line {i} has an empty key")
            continue
        if key in data:
            errs.append(f"{where}: duplicate front matter key '{key}'")
            continue
        data[key] = _unquote(val)
    return data, body, errs


def _is_internal_href(href: str) -> bool:
    if href.startswith("/") and not href.startswith("//"):
        return True
    if href.startswith("./") or href.startswith("../"):
        return True
    return False


def validate_series_links(body: str, where: str) -> list[str]:
    errs: list[str] = []
    for _label, href in MD_LINK_RE.findall(body):
        href = href.strip()
        if not href:
            errs.append(f"{where}: empty link target")
            continue
        if href.startswith(("http://", "https://")):
            p = urlparse(href)
            if p.scheme not in ("http", "https") or not p.netloc:
                errs.append(f"{where}: link is not a valid http(s) URL: {href!r}")
            continue
        if _is_internal_href(href):
            if href.endswith(".md") or ".md#" in href or ".md?" in href:
                errs.append(f"{where}: internal link still points at a markdown file: {href!r}")
            continue
        errs.append(f"{where}: link must be http(s) or internal: {href!r}")
    leftover = re.findall(r"\(([^)]+\.md)\)", body)
    for href in leftover:
        if not any(href == h for _l, h in MD_LINK_RE.findall(body)):
            errs.append(f"{where}: leftover markdown file reference {href!r}")
    return errs


def validate_series(data: dict | None, body: str, where: str) -> list[str]:
    errs: list[str] = []
    if data is None:
        return [f"{where}: missing YAML front matter"]
    allowed = set(SERIES_REQUIRED) | set(SERIES_OPTIONAL)
    for key in SERIES_REQUIRED:
        if key not in data:
            errs.append(f"{where}: missing required field '{key}'")
    for key in data:
        if key not in allowed:
            errs.append(f"{where}: unknown field '{key}'")
    for key in ("title", "slug", "summary", "updated", "series"):
        if key in data:
            v = data[key]
            if not isinstance(v, str) or not v.strip():
                errs.append(f"{where}: '{key}' must be a non-empty string")
    if "part" in data:
        v = data["part"]
        if not isinstance(v, str) or not v.strip():
            errs.append(f"{where}: 'part' must be a non-empty string when present")
    if "order" in data:
        raw = str(data["order"]).strip()
        if not re.fullmatch(r"[1-9]\d*", raw):
            errs.append(f"{where}: 'order' must be a positive integer")
        else:
            data["order"] = int(raw)
    if isinstance(data.get("slug"), str) and data["slug"] and not SLUG_RE.match(data["slug"]):
        errs.append(f"{where}: 'slug' must be lowercase kebab-case")
    if isinstance(data.get("updated"), str) and data["updated"]:
        try:
            datetime.strptime(data["updated"], "%Y-%m-%d")
            if not DATE_RE.match(data["updated"]):
                raise ValueError
        except ValueError:
            errs.append(f"{where}: 'updated' must be YYYY-MM-DD")
    if not body.strip():
        errs.append(f"{where}: article body is empty")
    else:
        first = next((ln for ln in body.splitlines() if ln.strip()), "")
        m = MD_H1_RE.match(first)
        if not m:
            errs.append(f"{where}: body must start with a markdown h1 title")
        elif isinstance(data.get("title"), str) and m.group(1).strip() != data["title"].strip():
            errs.append(f"{where}: h1 title must match front matter title")
        errs += validate_series_links(body, where)
    return errs


def load_series(series_dir: Path) -> tuple[list[dict], list[str]]:
    errs: list[str] = []
    articles: list[dict] = []
    if not series_dir.is_dir():
        return [], [f"{series_dir}: series directory not found"]
    files = sorted(series_dir.glob("*.md"))
    if not files:
        return [], [f"{series_dir}: no *.md series files found"]
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            errs.append(f"{f.name}: cannot read file ({e})")
            continue
        data, body, parse_errs = parse_series_markdown(text, f.name)
        errs += parse_errs
        errs += validate_series(data, body, f.name)
        if isinstance(data, dict):
            if isinstance(data.get("slug"), str) and f.stem != data["slug"]:
                errs.append(f"{f.name}: file name must match slug '{data['slug']}'")
            article = dict(data)
            article["body"] = body
            article["source_name"] = f.name
            articles.append(article)
    for key in ("slug", "order"):
        seen: dict[str, int] = {}
        for a in articles:
            v = a.get(key)
            if v is None:
                continue
            token = str(v)
            seen[token] = seen.get(token, 0) + 1
        for v, n in seen.items():
            if n > 1:
                errs.append(f"duplicate series {key} '{v}' ({n} files)")
    known = {a.get("slug") for a in articles if isinstance(a.get("slug"), str)}
    for a in articles:
        body = a.get("body") or ""
        where = a.get("source_name", "series")
        for _label, href in MD_LINK_RE.findall(body):
            href = href.strip()
            m = re.fullmatch(r"/series/([a-z0-9]+(?:-[a-z0-9]+)*)/?", href)
            if m and m.group(1) not in known:
                errs.append(f"{where}: internal series link points at unknown slug '{m.group(1)}'")
    # Stable sorts: slug, then order ascending, then updated descending.
    articles.sort(key=lambda a: str(a.get("slug", "")))
    articles.sort(key=lambda a: int(a["order"]) if isinstance(a.get("order"), int) else 999)
    articles.sort(key=lambda a: str(a.get("updated") or ""), reverse=True)
    return articles, errs


# ---------------------------------------------------------------- rendering

def e(s) -> str:
    return html.escape(str(s), quote=True)


CSS = """
:root{--bg:#FAF9F6;--card:#FFFFFF;--line:#E5E7EB;--ink:#0F172A;--muted:#475569;--faint:#64748B;--accent:#EA580C;--accent-ink:#C2410C;--accent-soft:#FFF4ED}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:16px;line-height:1.6;-webkit-font-smoothing:antialiased;overflow-wrap:break-word}
a{color:inherit}
.wrap{max-width:1080px;margin:0 auto;padding:0 32px}
.site-header{border-bottom:1px solid var(--line)}
.site-header .wrap{display:flex;align-items:center;justify-content:space-between;height:68px}
.brand{display:flex;align-items:center;gap:10px;text-decoration:none;font-weight:650;letter-spacing:-.01em}
.brand .dot{width:10px;height:10px;border-radius:50%;background:var(--accent)}
.nav{display:flex;gap:24px;font-size:14px;color:var(--muted)}
.nav a{text-decoration:none}
.nav a:hover{color:var(--ink)}
.proto{display:inline-block;font-size:12px;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:2px 10px;background:#fff}
.hero{padding:88px 0 72px}
.eyebrow{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);margin:0 0 20px}
h1{font-size:56px;line-height:1.06;letter-spacing:-.035em;font-weight:650;margin:0 0 24px;max-width:820px}
.lead{font-size:20px;line-height:1.55;color:var(--muted);max-width:640px;margin:0 0 36px}
.hero-actions{display:flex;gap:14px;align-items:center;flex-wrap:wrap}
.btn{display:inline-flex;align-items:center;justify-content:center;border-radius:10px;padding:12px 20px;font-size:15px;font-weight:600;text-decoration:none;border:1px solid transparent;cursor:pointer;font-family:inherit}
.btn-primary{background:var(--accent);color:#fff}
.btn-primary:hover{background:var(--accent-ink)}
.btn-ghost{border-color:var(--line);background:#fff;color:var(--ink)}
.hero-meta{margin:40px 0 0;display:flex;gap:28px;flex-wrap:wrap;font-size:14px;color:var(--muted)}
.hero-meta b{color:var(--ink);font-weight:600}
section{padding:64px 0}
.section-head{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;margin-bottom:28px;flex-wrap:wrap}
h2{font-size:28px;letter-spacing:-.02em;margin:0 0 6px;font-weight:650}
.section-head p{margin:0;color:var(--muted)}
.controls{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin-bottom:18px}
.search{flex:1 1 280px;position:relative}
.search input{width:100%;font:inherit;font-size:15px;padding:12px 14px;border:1px solid var(--line);border-radius:10px;background:#fff;color:var(--ink)}
.search input:focus,.nl-form input:focus{outline:2px solid var(--accent);outline-offset:1px}
.tabs{display:flex;gap:6px;background:#fff;border:1px solid var(--line);border-radius:999px;padding:4px}
.tab{font:inherit;font-size:14px;border:0;background:transparent;color:var(--muted);padding:7px 16px;border-radius:999px;cursor:pointer}
.tab[aria-selected="true"]{background:var(--accent);color:#fff;font-weight:600}
.tagbar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:28px;align-items:center}
.tagbar .tag,.tagbar .tag-more{white-space:nowrap}
.tagbar .lbl{font-size:13px;color:var(--faint);margin-right:4px}
.tag{font:inherit;font-size:13px;border:1px solid var(--line);background:#fff;color:var(--muted);border-radius:999px;padding:4px 12px;cursor:pointer}
.tag:hover{border-color:#CBD5E1;color:var(--ink)}
.tag[aria-pressed="true"]{border-color:var(--accent);color:var(--accent-ink);background:var(--accent-soft)}
.count{font-size:14px;color:var(--faint);margin:0}
.countrow{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:0 0 18px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px}
.grid{align-items:stretch}
.card{position:relative;display:flex;flex-direction:column;height:100%;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:28px 28px 24px;transition:border-color .18s,box-shadow .18s,transform .18s}
.card:hover{border-color:#D1D5DB;box-shadow:0 10px 30px rgba(15,23,42,.07);transform:translateY(-2px)}
.card-title{text-decoration:none;color:var(--ink)}
.card-title:hover{text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:4px}
.card-title:focus-visible,.more:focus-visible,.htag:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
.htag{font:inherit;font-size:13px;line-height:1.4;color:var(--muted);background:var(--bg);border:1px solid var(--line);border-radius:999px;padding:3px 11px;cursor:pointer;text-decoration:none;white-space:nowrap;transition:border-color .15s,color .15s,background .15s}
.htag:hover{border-color:#CBD5E1;color:var(--ink);background:#fff}
.htag[aria-pressed="true"]{border-color:var(--accent);color:var(--accent-ink);background:var(--accent-soft);font-weight:600}
.card-foot{margin-top:20px;padding-top:16px;border-top:1px solid #F1F0EC;display:flex;justify-content:space-between;align-items:center}
.card .more{font-size:14px;font-weight:600;color:var(--ink);text-decoration:none}
.card .more:hover{color:var(--accent-ink)}
.active-filter{display:inline-flex;align-items:center;gap:8px;font-size:14px;color:var(--muted);margin:0}
.active-filter[hidden]{display:none}
.active-filter b{color:var(--accent-ink);font-weight:600}
.active-filter button{font:inherit;font-size:13px;border:1px solid var(--line);background:#fff;border-radius:999px;padding:2px 10px;cursor:pointer;color:var(--muted)}
.card-top{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:16px}
.cat{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--faint);font-weight:600}
.status{font-size:12px;border-radius:999px;padding:2px 10px;border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.status.verified{color:var(--accent-ink);border-color:#FED7AA;background:var(--accent-soft)}
.card h3{font-size:21px;line-height:1.3;letter-spacing:-.015em;margin:0 0 10px;font-weight:650}
.card p{margin:0 0 18px;color:var(--muted);font-size:15px}
.card .tags{margin-top:auto;display:flex;gap:6px;flex-wrap:wrap}
.chip{font-size:12px;color:var(--muted);background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:1px 8px}
.card .more{margin-top:18px;font-size:14px;font-weight:600;color:var(--ink)}
.empty{padding:40px;text-align:center;color:var(--muted);border:1px dashed var(--line);border-radius:14px;background:#fff}
.sponsor{background:#fff;border:1px dashed #CBD5E1;border-radius:16px;padding:36px;display:grid;grid-template-columns:1.3fr 1fr;gap:36px;align-items:center}
.slot-label{display:inline-block;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:3px 10px;margin-bottom:16px;background:var(--bg)}
.sponsor h2{font-size:24px}
.sponsor p{color:var(--muted);margin:0 0 20px}
.sponsor ul{margin:0;padding:0;list-style:none;display:grid;gap:10px;font-size:15px}
.sponsor li{padding-left:22px;position:relative;color:var(--muted)}
.sponsor li:before{content:"";position:absolute;left:0;top:10px;width:8px;height:8px;border-radius:50%;border:1.5px solid var(--accent)}
.newsletter{background:var(--ink);color:#fff;border-radius:16px;padding:48px;display:grid;grid-template-columns:1.1fr 1fr;gap:40px;align-items:center}
.newsletter .slot-label{background:transparent;color:#CBD5E1;border-color:#334155}
.newsletter h2{color:#fff}
.newsletter p{color:#CBD5E1;margin:0}
.nl-form{display:flex;gap:10px}
.nl-form input{flex:1;min-width:0;font:inherit;font-size:15px;padding:12px 14px;border-radius:10px;border:1px solid #334155;background:#1E293B;color:#fff}
.nl-form input::placeholder{color:#94A3B8}
.nl-msg{font-size:14px;color:#CBD5E1;margin-top:12px;min-height:22px}
.newsletter .nl-trust{font-size:13px;color:#94A3B8;margin:10px 0 0}
.principles{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:28px}
.principles h3{font-size:17px;margin:0 0 6px}
.principles p{margin:0;color:var(--muted);font-size:15px}
.principles .n{font-size:13px;color:var(--accent-ink);font-weight:600;display:block;margin-bottom:10px}
footer{border-top:1px solid var(--line);padding:36px 0 48px;color:var(--muted);font-size:14px}
footer .wrap{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap}
footer a{color:var(--muted)}
/* detail */
.detail{padding:56px 0 24px}
.back{font-size:14px;color:var(--muted);text-decoration:none}
.detail .meta{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:28px 0 18px}
.detail h1{font-size:44px;max-width:860px}
.detail .lead{margin-bottom:0}
.detail-grid{display:grid;grid-template-columns:minmax(0,1fr) 280px;gap:56px;padding-top:24px}
.block{padding:32px 0;border-top:1px solid var(--line)}
.block h2{font-size:20px;margin-bottom:14px}
.block p{margin:0;color:var(--muted)}
.steps{margin:0;padding:0;list-style:none;counter-reset:s;display:grid;gap:14px}
.steps li{counter-increment:s;position:relative;padding-left:40px;color:var(--muted)}
.steps li:before{content:counter(s);position:absolute;left:0;top:1px;width:26px;height:26px;border-radius:50%;border:1px solid var(--line);background:#fff;color:var(--ink);font-size:13px;display:flex;align-items:center;justify-content:center}
.limit{background:#fff;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:12px;padding:22px 24px}
.limit h2{margin-bottom:8px}
.aside{position:sticky;top:24px;align-self:start;background:#fff;border:1px solid var(--line);border-radius:14px;padding:24px}
.aside h2{font-size:14px;letter-spacing:.06em;text-transform:uppercase;color:var(--faint);margin-bottom:12px}
.aside dl{margin:0;display:grid;gap:14px;font-size:14px}
.aside dt{color:var(--faint);font-size:12px;text-transform:uppercase;letter-spacing:.06em}
.aside dd{margin:2px 0 0;color:var(--ink)}
.stack{display:flex;flex-wrap:wrap;gap:6px}
.nonadvisory{display:inline-block;margin-top:18px;font-size:13px;font-weight:600;color:var(--accent-ink);border:1px solid #FED7AA;background:var(--accent-soft);border-radius:999px;padding:3px 12px}
.related{padding-top:8px}
/* series: quiet long-form reading */
.series-hero{padding:72px 0 28px}
.series-hero h1{font-size:44px;max-width:16ch}
.series-hero .lead{max-width:62ch;margin-bottom:0}
.series-index{padding:12px 0 88px}
.series-list{list-style:none;margin:0;padding:0}
.series-item{padding:32px 0;border-top:1px solid var(--line);max-width:70ch}
.series-kicker{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:var(--faint);margin:0 0 10px}
.series-article .series-kicker{margin-top:28px}
.series-item h2{font-size:26px;line-height:1.25;margin:0 0 10px}
.series-item h2 a{text-decoration:none;color:var(--ink)}
.series-item h2 a:hover{text-decoration:underline;text-underline-offset:4px}
.series-item p{margin:0;color:var(--muted);font-size:17px;line-height:1.6}
.series-article{padding:48px 0 96px}
.series-article .measure{max-width:70ch}
.series-article h1{font-size:40px;line-height:1.15;letter-spacing:-.03em;max-width:70ch;margin:28px 0 14px}
.series-article .series-kicker + h1{margin-top:0}
.series-meta{font-size:14px;color:var(--faint);margin:0 0 36px}
.article-body{max-width:70ch;font-size:18px;line-height:1.75;color:var(--ink)}
.article-body p{margin:0 0 1.2em}
.article-body h2{font-size:26px;line-height:1.28;letter-spacing:-.02em;margin:2.15em 0 .7em;font-weight:650;color:var(--ink)}
.article-body em{font-style:italic;color:var(--muted)}
.article-body a{color:var(--ink);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:3px}
.article-body a:hover{text-decoration-thickness:2px}
.article-body ul{margin:0 0 1.2em;padding:0 0 0 1.2em}
.article-body li{margin:0 0 .5em}
.article-body li a{overflow-wrap:anywhere}
.series-home-link{font-size:14px;font-weight:600;color:var(--ink);text-decoration:underline;text-underline-offset:3px}
@media (max-width:860px){
 .wrap{padding:0 20px}
 .hero{padding:56px 0 48px}
 h1{font-size:40px}
 .lead{font-size:18px}
 section{padding:48px 0}
 .grid,.sponsor,.newsletter,.principles,.detail-grid{grid-template-columns:minmax(0,1fr)}
 .newsletter{padding:32px 24px}
 .sponsor{padding:28px 24px}
 .aside{position:static}
 .detail h1{font-size:34px}
 .series-hero h1,.series-article h1{font-size:32px}
 .article-body{font-size:17px}
}
@media (max-width:480px){
 .nav a:not(.keep){display:none}
 h1{font-size:34px}
 .card{padding:22px 20px 20px}
 .card:hover{transform:none}
 .nl-form{flex-direction:column}
 .tabs{width:100%;justify-content:space-between}
 .tab{flex:1;padding:7px 10px}
 .hero-actions .btn{width:100%}
 .tagbar{flex-wrap:wrap;overflow-x:visible;gap:8px}
 .tagbar .lbl,.tagbar .tag-more{flex:none}
 .tagbar .tag,.tagbar .tag-more{display:inline-flex;align-items:center;min-height:40px;padding:8px 14px}
}
"""

JS = """
(function(){
  var q=document.getElementById('q'), cards=[].slice.call(document.querySelectorAll('.card')),
      tabs=[].slice.call(document.querySelectorAll('.tab')), tags=[].slice.call(document.querySelectorAll('.tagbar .tag[data-tag]')),
      extraTags=[].slice.call(document.querySelectorAll('.tagbar .tag-extra')), moreBtn=document.getElementById('tag-more'),
      count=document.getElementById('count'), empty=document.getElementById('empty');
  var state={cat:'all',tag:null,q:''};
  function apply(){
    var n=0;
    cards.forEach(function(c){
      var okCat=state.cat==='all'||c.dataset.category===state.cat;
      var okTag=!state.tag||c.dataset.tags.split('|').indexOf(state.tag)>-1;
      var okQ=!state.q||c.dataset.search.indexOf(state.q)>-1;
      var show=okCat&&okTag&&okQ; c.hidden=!show; if(show)n++;
    });
    count.textContent=n+(n===1?' case':' cases')+' shown';
    empty.hidden=n!==0;
  }
  q.addEventListener('input',function(){state.q=q.value.trim().toLowerCase();apply();});
  tabs.forEach(function(t){t.addEventListener('click',function(){
    state.cat=t.dataset.cat; tabs.forEach(function(x){x.setAttribute('aria-selected',x===t?'true':'false');}); apply();});});
  var cardTags=[].slice.call(document.querySelectorAll('.card .htag[data-tag]')),
      activeBox=document.getElementById('active-filter'), activeTag=document.getElementById('active-tag'), clearBtn=document.getElementById('clear-tag');
  function setMore(open){
    extraTags.forEach(function(x){x.hidden=!open;});
    if(moreBtn){
      moreBtn.setAttribute('aria-expanded',open?'true':'false');
      moreBtn.textContent=open?'Less tags':'More tags (+'+extraTags.length+')';
    }
  }
  if(moreBtn){moreBtn.addEventListener('click',function(){setMore(moreBtn.getAttribute('aria-expanded')!=='true');});}
  function setTag(v){
    state.tag=(state.tag===v)?null:v;
    tags.concat(cardTags).forEach(function(x){x.setAttribute('aria-pressed',x.dataset.tag===state.tag?'true':'false');});
    if(activeBox){activeBox.hidden=!state.tag; if(state.tag) activeTag.textContent='#'+state.tag;}
    if(state.tag){
      var hit=null; tags.forEach(function(x){if(x.dataset.tag===state.tag) hit=x;});
      if(hit && hit.classList.contains('tag-extra')) setMore(true);
    }
    apply();
  }
  tags.concat(cardTags).forEach(function(t){t.addEventListener('click',function(ev){ev.preventDefault(); setTag(t.dataset.tag);});});
  if(clearBtn){clearBtn.addEventListener('click',function(){ if(state.tag) setTag(state.tag); });}
  var urlTag=new URLSearchParams(location.search).get('tag');
  if(urlTag && tags.some(function(x){return x.dataset.tag===urlTag;})) setTag(urlTag); else apply();
  var f=document.getElementById('nl-form');
  if(f){f.addEventListener('submit',function(ev){ev.preventDefault();
    var inp=document.getElementById('nl-email'), msg=document.getElementById('nl-msg'),
        hp=document.getElementById('nl-website'), btn=f.querySelector('button[type="submit"]');
    var email=(inp.value||'').trim();
    if(!email||!inp.checkValidity()){msg.textContent='Please enter a valid email address.';inp.focus();return;}
    if(btn){btn.disabled=true;}
    msg.textContent='Subscribing...';
    fetch('/api/subscribe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:email,website:hp?hp.value:'',source:'homepage'})})
      .then(function(r){return r.json().catch(function(){return {};}).then(function(data){return data||{};});})
      .then(function(data){
        msg.textContent=data.message||data.error||'Subscription is temporarily unavailable. Please try again shortly.';
        if(data.ok){inp.value='';}
      })
      .catch(function(){msg.textContent='Subscription is temporarily unavailable. Please try again shortly.';})
      .finally(function(){if(btn){btn.disabled=false;}});
  });}
})();
"""


def status_label(s: str) -> str:
    return "Verified in use" if s == "verified" else "Prototype / trial"


def cat_label(c: str) -> str:
    return "Workflow" if c == "workflow" else "Tool"


def page(title: str, desc: str, canonical: str, body: str, jsonld: dict, depth: int, og_type: str = "website") -> str:
    p = "../" * depth
    ld = json.dumps(jsonld, ensure_ascii=False, indent=2).replace("</", "<" + chr(92) + "/")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="google-site-verification" content="{e(GOOGLE_SITE_VERIFICATION)}" />
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}">
<link rel="canonical" href="{e(canonical)}">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="{e(SITE_NAME)}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{e(canonical)}">
<meta name="twitter:card" content="summary">
<link rel="alternate" type="application/rss+xml" title="{e(SITE_NAME)}" href="{p}rss.xml">
<link rel="stylesheet" href="{p}styles.css">
<script type="application/ld+json">
{ld}
</script>
</head>
<body>
<header class="site-header">
  <div class="wrap">
    <a class="brand" href="{p}index.html"><span class="dot" aria-hidden="true"></span>{e(SITE_NAME)}</a>
    <nav class="nav" aria-label="Main">
      <a href="{p}index.html#cases">Cases</a>
      <a class="keep" href="{p}series/">Series</a>
      <a class="keep" href="{p}index.html#newsletter">Newsletter</a>
      <a class="keep proto" href="{p}rss.xml">RSS</a>
    </nav>
  </div>
</header>
{body}
<footer>
  <div class="wrap">
    <div>{e(SITE_NAME)} · Curated AI workflows and small tools.</div>
    <div><a href="{p}rss.xml">RSS feed</a> · <a href="{p}sitemap.xml">Sitemap</a></div>
  </div>
</footer>
</body>
</html>
"""


def render_card(c: dict, prefix: str = "", filterable: bool = True) -> str:
    """Card: title and 'Read case' link to the detail page; #hashtags filter the grid on the index."""
    search = " ".join([c["title"], c["one_liner"], c["problem"], " ".join(c["tags"]), " ".join(c["tools_stack"])]).lower()
    href = f"{prefix}cases/{e(c['slug'])}.html"
    chips = []
    for t in c["tags"][:4]:
        if filterable:
            chips.append(f'<button class="htag" type="button" data-tag="{e(t)}" aria-pressed="false" aria-label="Filter by #{e(t)}">#{e(t)}</button>')
        else:
            chips.append(f'<a class="htag" href="{prefix}index.html?tag={e(t)}#cases" aria-label="See cases tagged #{e(t)}">#{e(t)}</a>')
    return f"""<article class="card" data-category="{e(c['category'])}" data-tags="{e('|'.join(c['tags']))}" data-search="{e(search)}">
  <div class="card-top"><span class="cat">{cat_label(c['category'])}</span><span class="status {e(c['verification_status'])}">{status_label(c['verification_status'])}</span></div>
  <h3><a class="card-title" href="{href}">{e(c['title'])}</a></h3>
  <p>{e(c['one_liner'])}</p>
  <div class="tags">{''.join(chips)}</div>
  <div class="card-foot"><a class="more" href="{href}">Read case →</a></div>
</article>"""


def render_index(cases: list[dict], base: str, series: list[dict] | None = None) -> str:
    n_w = sum(c["category"] == "workflow" for c in cases)
    n_t = sum(c["category"] == "tool" for c in cases)
    tag_freq: dict[str, int] = {}
    for c in cases:
        for t in c["tags"]:
            tag_freq[t] = tag_freq.get(t, 0) + 1
    all_tags = sorted(tag_freq, key=lambda t: (-tag_freq[t], t))
    visible_n = 8
    hidden_n = max(0, len(all_tags) - visible_n)
    tag_parts = []
    for i, t in enumerate(all_tags):
        extra = i >= visible_n
        cls = "tag tag-extra" if extra else "tag"
        hid = " hidden" if extra else ""
        tag_parts.append(f'<button class="{cls}" type="button" data-tag="{e(t)}" aria-pressed="false"{hid}>#{e(t)}</button>')
    if hidden_n:
        tag_parts.append(f'<button class="tag tag-more" type="button" id="tag-more" aria-expanded="false">More tags (+{hidden_n})</button>')
    tag_buttons = "".join(tag_parts)
    cards = "\n".join(render_card(c) for c in sorted(cases, key=lambda x: (x["updated_at"], x["id"]), reverse=True))
    series = series or []
    series_home = ""
    if series:
        items = []
        for a in series:
            kicker = f'<p class="series-kicker">{e(a["part"])}</p>' if a.get("part") else ""
            items.append(
                f'<li class="series-item">{kicker}'
                f'<h2><a href="series/{e(a["slug"])}/">{e(a["title"])}</a></h2>'
                f'<p>{e(a["summary"])}</p></li>'
            )
        series_home = f"""
<section id="series" aria-labelledby="series-h">
  <div class="wrap">
    <div class="section-head"><div><h2 id="series-h">Series</h2><p>{e(SERIES_INTRO)}</p></div><a class="series-home-link" href="series/">All series →</a></div>
    <ul class="series-list">
{''.join(items)}
    </ul>
  </div>
</section>
"""
    body = f"""<main>
<section class="hero">
  <div class="wrap">
    <p class="eyebrow">Field notes from a working multi-AI setup</p>
    <h1>Real AI workflows and small tools, with their limits written down.</h1>
    <p class="lead">A curated index for builders who ship with AI agents: how multi-agent work is handed off, checked and maintained, plus the small scripts and templates that keep it honest.</p>
    <div class="hero-actions">
      <a class="btn btn-primary" href="#cases">Browse the cases</a>
      <a class="btn btn-ghost" href="#newsletter">Join field notes list</a>
    </div>
    <p class="hero-meta"><span><b>{len(cases)}</b> curated cases</span><span><b>{n_w}</b> workflows</span><span><b>{n_t}</b> tools</span><span>Every case lists <b>a known limitation</b></span></p>
  </div>
</section>

<section id="cases" aria-labelledby="cases-h">
  <div class="wrap">
    <div class="section-head"><div><h2 id="cases-h">The cases</h2><p>Filter by type or tag, or search by keyword.</p></div></div>
    <div class="controls">
      <div class="search"><label for="q" hidden>Search cases</label><input id="q" type="search" placeholder="Search cases, tools or tags…" autocomplete="off"></div>
      <div class="tabs" role="tablist" aria-label="Category">
        <button class="tab" type="button" role="tab" data-cat="all" aria-selected="true">All</button>
        <button class="tab" type="button" role="tab" data-cat="workflow" aria-selected="false">Workflows</button>
        <button class="tab" type="button" role="tab" data-cat="tool" aria-selected="false">Tools</button>
      </div>
    </div>
    <div class="tagbar" aria-label="Tag filters"><span class="lbl">Tags</span>{tag_buttons}</div>
    <div class="countrow"><p class="count" id="count" aria-live="polite"></p><span class="active-filter" id="active-filter" hidden>Filtered by <b id="active-tag"></b><button type="button" id="clear-tag">Clear</button></span></div>
    <div class="grid" id="grid">
{cards}
    </div>
    <p class="empty" id="empty" hidden>No cases match these filters.</p>
  </div>
</section>
{series_home}
<section id="principles" aria-labelledby="principles-h">
  <div class="wrap">
    <div class="section-head"><div><h2 id="principles-h">How cases are curated</h2></div></div>
    <div class="principles">
      <div><span class="n">01</span><h3>Real, used setups</h3><p>Each case comes from a workflow or tool that actually exists, and says whether it runs in daily use or is still a trial.</p></div>
      <div><span class="n">02</span><h3>Limits are required</h3><p>A case without a written limitation is rejected at build time. Knowing where something breaks is part of the write-up.</p></div>
      <div><span class="n">03</span><h3>Repeatable steps</h3><p>Each case lists the steps, the stack and what it would take to reproduce it, so you can adapt it to your own setup.</p></div>
    </div>
  </div>
</section>

<section id="sponsor" aria-labelledby="sponsor-h">
  <div class="wrap">
    <aside class="sponsor" aria-label="Sponsor placement">
      <div>
        <span class="slot-label">Open Sponsor Slot · Example</span>
        <h2 id="sponsor-h">Your tool, in front of builders shipping AI workflows</h2>
        <p>This is a placeholder showing what a featured sponsor placement would look like. No sponsor is booked.</p>
        <button class="btn btn-ghost" type="button" disabled>Sponsor slots not open yet</button>
      </div>
      <ul>
        <li>One clearly labeled featured card on the index page</li>
        <li>A short description and link, reviewed before publishing</li>
        <li>Optional mention in one issue of the weekly notes</li>
      </ul>
    </aside>
  </div>
</section>

<section id="newsletter" aria-labelledby="nl-h">
  <div class="wrap">
    <div class="newsletter">
      <div>
        <span class="slot-label">Field Notes · Early List</span>
        <h2 id="nl-h">BB Studio field notes</h2>
        <p>Tested AI workflows and real failure modes. Join the early list — we'll email when regular dispatches start.</p>
      </div>
      <div>
        <form class="nl-form" id="nl-form" novalidate>
          <label for="nl-email" hidden>Email address</label>
          <input id="nl-email" type="email" placeholder="you@example.com" autocomplete="off" required>
          <input id="nl-website" name="website" type="text" tabindex="-1" autocomplete="off" aria-hidden="true" style="position:absolute;left:-10000px;top:auto;width:1px;height:1px;overflow:hidden">
          <button class="btn btn-primary" type="submit">Subscribe</button>
        </form>
        <p class="nl-trust">No spam, never shared, unsubscribe anytime.</p>
        <p class="nl-msg" id="nl-msg" aria-live="polite"></p>
      </div>
    </div>
  </div>
</section>
</main>
<noscript><p class="wrap">Filters need JavaScript; all cases are listed above.</p></noscript>
<script>
{JS}
</script>"""
    jsonld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": SITE_NAME,
        "description": SITE_DESCRIPTION,
        "url": f"{base}/",
        "mainEntity": {
            "@type": "ItemList",
            "numberOfItems": len(cases),
            "itemListElement": [
                {"@type": "ListItem", "position": i + 1, "name": c["title"], "url": f"{base}/cases/{c['slug']}.html"}
                for i, c in enumerate(cases)
            ],
        },
    }
    return page(f"{SITE_NAME} — {SITE_TAGLINE}", SITE_DESCRIPTION, f"{base}/", body, jsonld, 0)


def render_detail(c: dict, cases: list[dict], base: str) -> str:
    steps = "".join(f"<li>{e(s)}</li>" for s in c["how_it_works"])
    stack = "".join(f'<span class="chip">{e(t)}</span>' for t in c["tools_stack"])
    tags = "".join(f'<span class="chip">{e(t)}</span>' for t in c["tags"])
    src = (f'<a href="{e(c["source_url"])}" rel="noopener">{e(c["source_url"])}</a>' if c["source_url"] else "Not public yet")
    nonadv = '<span class="nonadvisory">For reference only · not investment advice</span>' if "non-advisory" in c["tags"] else ""
    related = [x for x in cases if x["slug"] != c["slug"] and (x["category"] == c["category"] or set(x["tags"]) & set(c["tags"]))][:2]
    rel_html = ""
    if related:
        rel_cards = "\n".join(render_card(r, prefix="../", filterable=False) for r in related)
        rel_html = f"""<section class="related" aria-labelledby="rel-h"><div class="wrap"><div class="section-head"><h2 id="rel-h">Related cases</h2></div><div class="grid">{rel_cards}</div></div></section>"""
    body = f"""<main>
<article class="detail">
  <div class="wrap">
    <a class="back" href="../index.html#cases">← All cases</a>
    <div class="meta"><span class="cat">{cat_label(c['category'])}</span><span class="status {e(c['verification_status'])}">{status_label(c['verification_status'])}</span></div>
    <h1>{e(c['title'])}</h1>
    <p class="lead">{e(c['one_liner'])}</p>
    {nonadv}
  </div>
</article>
<div class="wrap detail-grid">
  <div>
    <section class="block"><h2>The problem</h2><p>{e(c['problem'])}</p></section>
    <section class="block"><h2>How it works</h2><ol class="steps">{steps}</ol></section>
    <section class="block"><h2>Reproducibility</h2><p>{e(c['reproducibility'])}</p></section>
    <section class="block limit"><h2>Known limitation</h2><p>{e(c['limitation'])}</p></section>
  </div>
  <aside class="aside" aria-label="Case facts">
    <dl>
      <div><dt>Type</dt><dd>{cat_label(c['category'])}</dd></div>
      <div><dt>Status</dt><dd>{status_label(c['verification_status'])}</dd></div>
      <div><dt>Stack</dt><dd><div class="stack">{stack}</div></dd></div>
      <div><dt>Tags</dt><dd><div class="stack">{tags}</div></dd></div>
      <div><dt>Source</dt><dd>{src}</dd></div>
      <div><dt>Updated</dt><dd><time datetime="{e(c['updated_at'])}">{e(c['updated_at'])}</time></dd></div>
    </dl>
  </aside>
</div>
{rel_html}
</main>"""
    url = f"{base}/cases/{c['slug']}.html"
    jsonld = {
        "@context": "https://schema.org",
        "@type": "TechArticle",
        "headline": c["title"],
        "description": c["one_liner"],
        "dateModified": c["updated_at"],
        "url": url,
        "keywords": ", ".join(c["tags"]),
        "articleSection": cat_label(c["category"]),
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": f"{base}/"},
    }
    if c["source_url"]:
        jsonld["sameAs"] = c["source_url"]
    return page(f"{c['title']} — {SITE_NAME}", c["one_liner"], url, body, jsonld, 1, "article")


def _render_italics_escaped(text: str) -> str:
    out: list[str] = []
    pos = 0
    for m in re.finditer(r"\*([^*]+)\*", text):
        out.append(e(text[pos:m.start()]))
        out.append(f"<em>{e(m.group(1))}</em>")
        pos = m.end()
    out.append(e(text[pos:]))
    return "".join(out)


def render_inline(text: str) -> str:
    parts: list[str] = []
    pos = 0
    for m in MD_LINK_RE.finditer(text):
        parts.append(_render_italics_escaped(text[pos:m.start()]))
        label, href = m.group(1), m.group(2).strip()
        extra = ' rel="noopener"' if href.startswith(("http://", "https://")) else ""
        parts.append(f'<a href="{e(href)}"{extra}>{_render_italics_escaped(label)}</a>')
        pos = m.end()
    parts.append(_render_italics_escaped(text[pos:]))
    return "".join(parts)


def render_markdown(body: str, skip_h1: bool = True) -> str:
    html_parts: list[str] = []
    para: list[str] = []
    items: list[str] = []
    skipped_h1 = False

    def flush_para() -> None:
        nonlocal para
        if para:
            html_parts.append("<p>" + render_inline(" ".join(para)) + "</p>")
            para = []

    def flush_list() -> None:
        nonlocal items
        if items:
            html_parts.append("<ul>" + "".join(f"<li>{render_inline(x)}</li>" for x in items) + "</ul>")
            items = []

    for line in body.splitlines():
        if not line.strip():
            flush_para()
            flush_list()
            continue
        if skip_h1 and not skipped_h1 and MD_H1_RE.match(line):
            skipped_h1 = True
            continue
        h2 = MD_H2_RE.match(line)
        if h2:
            flush_para()
            flush_list()
            html_parts.append(f"<h2>{render_inline(h2.group(1))}</h2>")
            continue
        li = MD_LI_RE.match(line)
        if li:
            flush_para()
            items.append(li.group(1))
            continue
        flush_list()
        para.append(line.strip())
    flush_para()
    flush_list()
    return "\n".join(html_parts)


def _series_kicker_html(a: dict) -> str:
    if a.get("part"):
        return f'<p class="series-kicker">{e(a["part"])}</p>'
    return ""


def render_series_index(series: list[dict], base: str) -> str:
    items = []
    for a in series:
        items.append(
            f'<li class="series-item">{_series_kicker_html(a)}'
            f'<h2><a href="{e(a["slug"])}/">{e(a["title"])}</a></h2>'
            f'<p>{e(a["summary"])}</p></li>'
        )
    body = f"""<main>
<section class="series-hero">
  <div class="wrap">
    <p class="eyebrow">Series</p>
    <h1>Series</h1>
    <p class="lead">{e(SERIES_INTRO)}</p>
  </div>
</section>
<section class="series-index">
  <div class="wrap">
    <ul class="series-list">
{''.join(items)}
    </ul>
  </div>
</section>
</main>"""
    jsonld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": "Series — " + SITE_NAME,
        "description": SERIES_INTRO,
        "url": f"{base}/series/",
        "mainEntity": {
            "@type": "ItemList",
            "numberOfItems": len(series),
            "itemListElement": [
                {"@type": "ListItem", "position": i + 1, "name": a["title"], "url": f"{base}/series/{a['slug']}/"}
                for i, a in enumerate(series)
            ],
        },
    }
    return page(f"Series — {SITE_NAME}", SERIES_INTRO, f"{base}/series/", body, jsonld, 1)


def render_series_article(a: dict, base: str) -> str:
    article_html = render_markdown(a["body"], skip_h1=True)
    body = f"""<main>
<article class="series-article">
  <div class="wrap">
    <div class="measure">
      <a class="back" href="../">← Series</a>
      {_series_kicker_html(a) + chr(10) + "      " if a.get("part") else ""}<h1>{e(a["title"])}</h1>
      <p class="series-meta">Updated <time datetime="{e(a["updated"])}">{e(a["updated"])}</time></p>
      <div class="article-body">
{article_html}
      </div>
    </div>
  </div>
</article>
</main>"""
    url = f"{base}/series/{a['slug']}/"
    jsonld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": a["title"],
        "description": a["summary"],
        "dateModified": a["updated"],
        "url": url,
        "articleSection": "Series",
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": f"{base}/"},
    }
    return page(f"{a['title']} — {SITE_NAME}", a["summary"], url, body, jsonld, 2, "article")


def render_sitemap(cases: list[dict], base: str, series: list[dict] | None = None) -> str:
    series = series or []
    dates = [c["updated_at"] for c in cases] + [a["updated"] for a in series]
    latest = max(dates)
    urls = [f"  <url><loc>{e(base)}/</loc><lastmod>{latest}</lastmod></url>"]
    urls += [f"  <url><loc>{e(base)}/cases/{e(c['slug'])}.html</loc><lastmod>{e(c['updated_at'])}</lastmod></url>" for c in cases]
    if series:
        series_latest = max(a["updated"] for a in series)
        urls.append(f"  <url><loc>{e(base)}/series/</loc><lastmod>{e(series_latest)}</lastmod></url>")
        urls += [f"  <url><loc>{e(base)}/series/{e(a['slug'])}/</loc><lastmod>{e(a['updated'])}</lastmod></url>" for a in series]
    return '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "\n".join(urls) + "\n</urlset>\n"


def render_rss(cases: list[dict], base: str) -> str:
    items = []
    for c in sorted(cases, key=lambda x: (x["updated_at"], x["id"]), reverse=True):
        d = datetime.strptime(c["updated_at"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        link = f"{base}/cases/{c['slug']}.html"
        desc = f"{c['one_liner']} Known limitation: {c['limitation']}"
        items.append(f"""    <item>
      <title>{e(c['title'])}</title>
      <link>{e(link)}</link>
      <guid isPermaLink="true">{e(link)}</guid>
      <category>{e(cat_label(c['category']))}</category>
      <pubDate>{format_datetime(d)}</pubDate>
      <description>{e(desc)}</description>
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{e(SITE_NAME)}</title>
    <link>{e(base)}/</link>
    <description>{e(SITE_DESCRIPTION)}</description>
    <language>en</language>
    <atom:link href="{e(base)}/rss.xml" rel="self" type="application/rss+xml"/>
{chr(10).join(items)}
  </channel>
</rss>
"""


def render_robots(base: str) -> str:
    return f"User-agent: *\nAllow: /\n\nSitemap: {base}/sitemap.xml\n"


def build(cases: list[dict], out: Path, base: str, series: list[dict] | None = None) -> list[Path]:
    series = series or []
    if out.name in {"dist", "build", "out", "coverage", "target"}:
        raise SystemExit(f"refusing to write generated HTML into '{out.name}/'")
    tmp = out.parent / (out.name + ".tmp-build")
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "cases").mkdir(parents=True)
    (tmp / "styles.css").write_text(CSS.strip() + "\n", encoding="utf-8")
    (tmp / "index.html").write_text(render_index(cases, base, series), encoding="utf-8")
    for c in cases:
        (tmp / "cases" / f"{c['slug']}.html").write_text(render_detail(c, cases, base), encoding="utf-8")
    if series:
        (tmp / "series").mkdir(parents=True)
        (tmp / "series" / "index.html").write_text(render_series_index(series, base), encoding="utf-8")
        for a in series:
            dest = tmp / "series" / a["slug"]
            dest.mkdir(parents=True)
            (dest / "index.html").write_text(render_series_article(a, base), encoding="utf-8")
    (tmp / "sitemap.xml").write_text(render_sitemap(cases, base, series), encoding="utf-8")
    (tmp / "rss.xml").write_text(render_rss(cases, base), encoding="utf-8")
    (tmp / "robots.txt").write_text(render_robots(base), encoding="utf-8")
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    return sorted(p for p in out.rglob("*") if p.is_file())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--content-dir", type=Path, default=ROOT / "content" / "cases")
    ap.add_argument("--series-dir", type=Path, default=None)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "site")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--check-file", type=Path)
    a = ap.parse_args()
    series_dir = a.series_dir or (a.content_dir.parent / "series")

    if a.check_file:
        if a.check_file.suffix == ".md":
            try:
                text = a.check_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as ex:
                print(f"FAIL {a.check_file}: {ex}")
                return 1
            data, body, errs = parse_series_markdown(text, a.check_file.name)
            errs += validate_series(data, body, a.check_file.name)
            if isinstance(data, dict) and isinstance(data.get("slug"), str) and a.check_file.stem != data["slug"]:
                errs.append(f"{a.check_file.name}: file name must match slug '{data['slug']}'")
            if errs:
                print("FAIL\n  " + "\n  ".join(errs))
                return 1
            print(f"PASS {a.check_file.name}")
            return 0
        try:
            data = json.loads(a.check_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as ex:
            print(f"FAIL {a.check_file}: {ex}")
            return 1
        errs = validate_case(data, a.check_file.name)
        if isinstance(data, dict) and isinstance(data.get("slug"), str) and a.check_file.stem != data["slug"]:
            errs.append(f"{a.check_file.name}: file name must match slug '{data['slug']}'")
        if errs:
            print("FAIL\n  " + "\n  ".join(errs))
            return 1
        print(f"PASS {a.check_file.name}")
        return 0

    cases, errs = load_cases(a.content_dir)
    series, series_errs = load_series(series_dir)
    errs += series_errs
    if errs:
        print(f"VALIDATION FAILED ({len(errs)} error(s)); nothing was built.")
        for x in errs:
            print("  - " + x)
        return 1
    print(f"VALIDATION PASSED: {len(cases)} case(s)")
    for c in cases:
        print(f"  - {c['id']} {c['slug']} [{c['category']}, {c['verification_status']}]")
    print(f"VALIDATION PASSED: {len(series)} series article(s)")
    for art in series:
        part = f", {art['part']}" if art.get("part") else ""
        print(f"  - {art['slug']} [{art['series']}{part}]")
    if a.check_only:
        return 0
    files = build(cases, a.out_dir, a.base_url.rstrip("/"), series)
    print(f"BUILT {len(files)} file(s) in {a.out_dir}")
    for f in files:
        print("  - " + str(f.relative_to(a.out_dir)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
