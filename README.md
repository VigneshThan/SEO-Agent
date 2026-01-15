# Practical SEO Agent Demo (Audit → Recommend → Safe Implement → Verify)

This repo contains a small, practical "AI agent" for SEO audits with guardrails, plus an included sample static site.

## What it does
- **Audit mode**: parse pages from sitemap or crawl (remote) OR analyze a local static site folder (file mode).
- **Recommendation mode**: produces a prioritized backlog (impact/effort/confidence + proposed fix).
- **Implementation mode** (static site):
  - Update **titles/meta descriptions** (safe)
  - Add **JSON-LD schema** (safe)
  - Fix **obvious broken internal links** (safe)
- **Guardrails**
  - Only SAFE categories can be auto-applied.
  - Risky categories require explicit approval flags (not enabled by default).
  - Every change is logged with **what/where/why + unified diff**.

## One-command demo
```bash
python -m seo_agent demo
```

Artifacts appear in `./out/`:
- `SEO_PLAN_REPORT.md` (audit + prioritized backlog + implemented changes + verification summary)
- `issues.json`, `issues_after.json`
- `change_log.jsonl`

## Run on your own static site
```bash
python -m seo_agent audit --site-root /path/to/site --base-url http://localhost:8000/
# then apply SAFE fixes:
python -m seo_agent apply --site-root /path/to/site --issues-json out/issues.json --approve-safe
```

## Run on a live site (audit only)
```bash
python -m seo_agent audit --url https://your-site.com --max-pages 50
```

> Note: Live-site "apply" is intentionally NOT implemented to avoid unsafe changes without a repo/CMS integration.
