
from __future__ import annotations

import argparse
import os
import json
from pathlib import Path

from .core import (
    audit_remote, audit_files, analyze, prioritize,
    apply_safe_changes, render_report_md
)

def main():
    p = argparse.ArgumentParser(prog="seo-agent", description="Practical SEO auditing agent (demo).")
    sub = p.add_subparsers(dest="cmd", required=True)

    demo = sub.add_parser("demo", help="Run demo on the included sample_site (audit → recommend → apply safe → verify).")
    demo.add_argument("--apply-safe", action="store_true", help="Apply safe changes automatically (default: on for demo).")
    demo.add_argument("--no-apply", action="store_true", help="Do not apply changes.")
    demo.add_argument("--out", default="out", help="Output directory (default: out).")

    audit = sub.add_parser("audit", help="Audit a site (remote URL or local static site).")
    audit.add_argument("--url", help="Start URL (remote mode).")
    audit.add_argument("--site-root", help="Local static site root (file mode).")
    audit.add_argument("--base-url", default="http://localhost:8000/", help="Base URL used for file mode mapping.")
    audit.add_argument("--max-pages", type=int, default=50)
    audit.add_argument(
        "--render",
        choices=["none", "js"],
        default="none",
        help="Use JS rendering (Playwright) for modern SPA sites."
    )

    apply_ = sub.add_parser("apply", help="Apply SAFE changes to a local static site from an audit run.")
    apply_.add_argument("--site-root", required=True)
    apply_.add_argument("--base-url", default="http://localhost:8000/")
    apply_.add_argument("--issues-json", required=True, help="Path to issues.json from an audit run.")
    apply_.add_argument("--out", default="out")
    apply_.add_argument("--approve-safe", action="store_true", help="Approve safe categories (default: true).")

    args = p.parse_args()
    root = Path(os.getcwd())

    if args.cmd == "demo":
        project_root = Path(__file__).resolve().parents[1]
        site_root = project_root / "sample_site"
        out = root / args.out
        out.mkdir(parents=True, exist_ok=True)
        log_path = out / "change_log.jsonl"

        pages, meta = audit_files(str(site_root), base_url="http://localhost:8000/")
        issues = prioritize(analyze(pages, mode="files", site_root=str(site_root), base_url="http://localhost:8000/"))

        # Save audit artifacts
        (out / "audit_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        (out / "issues.json").write_text(json.dumps([i.__dict__ for i in issues], indent=2), encoding="utf-8")

        apply_safe = args.apply_safe or (not args.no_apply)
        changes = []
        if apply_safe:
            approvals = {"meta_title_description": True, "jsonld_schema": True, "fix_obvious_broken_internal_links": True}
            changes = apply_safe_changes(issues, str(site_root), "http://localhost:8000/", approvals, str(log_path))

        # Verify by re-auditing files
        pages2, meta2 = audit_files(str(site_root), base_url="http://localhost:8000/")
        issues2 = prioritize(analyze(pages2, mode="files", site_root=str(site_root), base_url="http://localhost:8000/"))

        (out / "issues_after.json").write_text(json.dumps([i.__dict__ for i in issues2], indent=2), encoding="utf-8")

        report = render_report_md(meta, issues, changes, verify_meta={"issues_before": len(issues), "issues_after": len(issues2)})
        (out / "SEO_PLAN_REPORT.md").write_text(report, encoding="utf-8")
        print(f"\n✅ Demo complete.\n- Report: {out / 'SEO_PLAN_REPORT.md'}\n- Change log: {log_path}\n")

    elif args.cmd == "audit":
        out = root / "out"
        out.mkdir(parents=True, exist_ok=True)

        if args.site_root:
            pages, meta = audit_files(args.site_root, base_url=args.base_url)
            issues = prioritize(analyze(pages, mode="files", site_root=args.site_root, base_url=args.base_url))
        elif args.url:
            pages, meta = audit_remote(args.url, max_pages=args.max_pages, render_js=(args.render == "js"))
            issues = prioritize(analyze(pages, mode="remote", base_url=args.url))
        else:
            raise SystemExit("Provide either --url or --site-root")

        (out / "audit_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        (out / "issues.json").write_text(json.dumps([i.__dict__ for i in issues], indent=2), encoding="utf-8")
        (out / "backlog.md").write_text("## Prioritized Backlog\n\n" + render_backlog_only(issues), encoding="utf-8")
        print(f"✅ Audit complete. See {out}/issues.json and {out}/backlog.md")

    elif args.cmd == "apply":
        out = root / args.out
        out.mkdir(parents=True, exist_ok=True)
        log_path = out / "change_log.jsonl"
        issues = json.loads(Path(args.issues_json).read_text(encoding="utf-8"))

        # approvals: safe categories default to true if flag given, else false
        approvals = {
            "meta_title_description": bool(args.approve_safe),
            "jsonld_schema": bool(args.approve_safe),
            "fix_obvious_broken_internal_links": bool(args.approve_safe),
        }

        # Rehydrate minimal objects expected by core (dict works because apply reads dict fields via Issue dataclass in demo,
        # but here we'll import Issue and construct properly)
        from .core import Issue
        issue_objs = [Issue(**i) for i in issues]

        changes = apply_safe_changes(issue_objs, args.site_root, args.base_url, approvals, str(log_path))
        report = f"Applied {len(changes)} change(s). Log: {log_path}\n"
        (out / "apply_summary.txt").write_text(report, encoding="utf-8")
        print(report)

def render_backlog_only(issues):
    lines = []
    lines.append("| Priority | Page | Issue | Impact | Effort | Confidence | Proposed fix | Category |")
    lines.append("|---:|---|---|---|---|---|---|---|")
    for idx, i in enumerate(issues, start=1):
        lines.append(
            f"| {idx} | {i.page} | {i.kind}: {i.message} | {i.impact} | {i.effort} | {i.confidence} | {i.recommendation} | {i.category} |"
        )
    return "\n".join(lines)

if __name__ == "__main__":
    main()
