# BB Studio

English static directory of practical AI workflows, small tools, and verified field notes.

## Local build and validation

Requires Python 3 (stdlib only):

```bash
python3 scripts/validate_and_build.py
```

This validates every JSON file in `content/cases/` and, if all cases pass, writes the static site to `site/`. The default base URL is `https://bb-studio-90j.pages.dev`. Override it with `--base-url` when needed:

```bash
python3 scripts/validate_and_build.py --base-url https://bb-studio-90j.pages.dev
```

Validate without writing output:

```bash
python3 scripts/validate_and_build.py --check-only
python3 scripts/validate_and_build.py --check-file content/cases/bb-loop-second-brain-starter.json
```

## Cloudflare Pages

| Setting | Value |
| --- | --- |
| Build command | `python3 scripts/validate_and_build.py --base-url https://bb-studio-90j.pages.dev` |
| Build output directory | `site` |

Canonical links, `sitemap.xml`, `rss.xml`, and `robots.txt` are generated from that base URL.

## Content and de-sensitization gate

The build fails closed: if any case is invalid, nothing is written. Each case must include the required fields (including a non-empty `limitation`), use the allowed category and status values, and match its filename slug.

A public-safety scan also rejects private or sensitive patterns, including employer names, NDA references, email addresses, phone numbers, API key-like tokens, private Google links, internal file paths, and internal IDs. Keep published cases de-sensitized before committing them.
