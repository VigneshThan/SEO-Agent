
from __future__ import annotations

import os
import re
import json
import difflib
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse, urljoin

import requests
from bs4 import BeautifulSoup


SAFE_CHANGE_CATEGORIES = {
    "meta_title_description",
    "jsonld_schema",
    "fix_obvious_broken_internal_links",
}

RISKY_CHANGE_CATEGORIES = {
    "redirect_rules",
    "robots_txt",
    "delete_pages",
    "large_content_rewrite",
}


@dataclass
class PageData:
    url: str
    status_code: int
    final_url: str
    title: str
    meta_description: str
    canonical: str
    h1_count: int
    headings: List[Tuple[str, str]]  # (tag, text)
    word_count: int
    links: List[str]  # raw hrefs resolved to absolute where possible


@dataclass
class Issue:
    page: str
    kind: str
    message: str
    evidence: Dict
    impact: str
    effort: str
    confidence: str
    recommendation: str
    proposed_fix: Dict
    category: str  # safe/risky bucket


@dataclass
class ChangeLogEntry:
    ts: str
    category: str
    target: str
    why: str
    before: str
    after: str
    diff: str


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def normalize_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def fetch_url(url: str, timeout: int = 20) -> Tuple[int, str, str]:
    """Return (status_code, final_url, html_text)."""
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "seo-agent-demo/0.1"})
    return r.status_code, str(r.url), r.text

def fetch_url_rendered(url: str, timeout: int = 30000) -> Tuple[int, str, str]:
    """
    Fetch fully rendered HTML using Playwright (Chromium).
    Use this for JS-heavy sites like Lovable / React SPAs.
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent="seo-agent-demo/0.1")
        response = page.goto(url, wait_until="networkidle", timeout=timeout)
        html = page.content()
        final_url = page.url
        status = response.status if response else 200
        browser.close()
        return status, final_url, html


def parse_html(url: str, status_code: int, final_url: str, html: str) -> PageData:
    soup = BeautifulSoup(html, "html.parser")
    title = normalize_ws(soup.title.text) if soup.title and soup.title.text else ""
    desc_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    meta_description = normalize_ws(desc_tag.get("content", "")) if desc_tag else ""
    canon_tag = soup.find("link", attrs={"rel": re.compile("^canonical$", re.I)})
    canonical = normalize_ws(canon_tag.get("href", "")) if canon_tag else ""
    headings = []
    for level in ["h1","h2","h3","h4","h5","h6"]:
        for h in soup.find_all(level):
            headings.append((level, normalize_ws(h.get_text(" "))))
    h1_count = sum(1 for t,_ in headings if t=="h1")
    # rough word count: visible text
    text = normalize_ws(soup.get_text(" "))
    word_count = 0 if not text else len([w for w in re.split(r"\s+", text) if w])
    links = []
    for a in soup.find_all("a", href=True):
        href = a.get("href", "").strip()
        if not href:
            continue
        # resolve relative links where possible
        absu = urljoin(final_url or url, href)
        links.append(absu)
    return PageData(
        url=url,
        status_code=status_code,
        final_url=final_url,
        title=title,
        meta_description=meta_description,
        canonical=canonical,
        h1_count=h1_count,
        headings=headings,
        word_count=word_count,
        links=links,
    )


def load_sitemap_urls(start_url: str) -> List[str]:
    """Try {start}/sitemap.xml, else {origin}/sitemap.xml. Return list or empty."""
    parsed = urlparse(start_url)
    candidates = []
    if start_url.endswith("/"):
        candidates.append(urljoin(start_url, "sitemap.xml"))
    else:
        candidates.append(urljoin(start_url + "/", "sitemap.xml"))
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    candidates.append(urljoin(origin, "sitemap.xml"))

    for sm in candidates:
        try:
            sc, final, xml = fetch_url(sm)
            if sc >= 400 or "<urlset" not in xml:
                continue
            soup = BeautifulSoup(xml, "xml")
            locs = [normalize_ws(x.get_text()) for x in soup.find_all("loc")]
            # basic filter to same host
            locs = [u for u in locs if urlparse(u).netloc == parsed.netloc]
            return list(dict.fromkeys(locs))
        except Exception:
            continue
    return []


def crawl(start_url: str, max_pages: int = 50) -> List[str]:
    """Simple BFS crawl limited to same host."""
    parsed = urlparse(start_url)
    host = parsed.netloc
    q = [start_url]
    seen = set()
    out = []
    while q and len(out) < max_pages:
        u = q.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            sc, final, html = fetch_url(u)
            out.append(u)
            if sc >= 400:
                continue
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a.get("href", "").strip()
                if not href:
                    continue
                nu = urljoin(final or u, href)
                if urlparse(nu).netloc != host:
                    continue
                if nu not in seen and nu not in q and len(out) + len(q) < max_pages:
                    q.append(nu)
        except Exception:
            out.append(u)
            continue
    return out


def audit_remote(start_url: str, max_pages: int = 50, render_js: bool = False) -> Tuple[List[PageData], Dict]:
    urls = load_sitemap_urls(start_url)
    crawl_source = "sitemap" if urls else "crawl"
    if not urls:
        urls = crawl(start_url, max_pages=max_pages)
    urls = urls[:max_pages]
    pages: List[PageData] = []
    fetch_errors = 0
    for u in urls:
        try:
            if render_js:
                sc, final, html = fetch_url_rendered(u)
            else:
                sc, final, html = fetch_url(u)

            pages.append(parse_html(u, sc, final, html))

        except Exception:
            fetch_errors += 1
            pages.append(PageData(
                url=u, status_code=0, final_url=u, title="", meta_description="",
                canonical="", h1_count=0, headings=[], word_count=0, links=[]
            ))

    meta = {"source": crawl_source, "start_url": start_url, "pages_attempted": len(urls), "fetch_errors": fetch_errors}
    return pages, meta


def iter_html_files(site_root: str) -> List[str]:
    root = Path(site_root)
    files = []
    for p in root.rglob("*.html"):
        files.append(str(p))
    return sorted(files)


def file_url_for_path(site_root: str, path: str, base_url: str = "http://localhost:8000/") -> str:
    root = Path(site_root).resolve()
    p = Path(path).resolve()
    rel = p.relative_to(root).as_posix()
    if rel == "index.html":
        return base_url
    return urljoin(base_url, rel)


def read_file(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def audit_files(site_root: str, base_url: str = "http://localhost:8000/") -> Tuple[List[PageData], Dict]:
    files = iter_html_files(site_root)
    pages: List[PageData] = []
    for fp in files:
        html = read_file(fp)
        url = file_url_for_path(site_root, fp, base_url=base_url)
        pages.append(parse_html(url, 200, url, html))
    meta = {"source": "files", "site_root": site_root, "base_url": base_url, "pages": len(pages)}
    return pages, meta


def detect_redirect_chain(p: PageData) -> Optional[Dict]:
    if p.final_url and p.final_url != p.url:
        return {"from": p.url, "to": p.final_url}
    return None


def analyze(pages: List[PageData], mode: str, site_root: Optional[str] = None, base_url: str = "http://localhost:8000/") -> List[Issue]:
    issues: List[Issue] = []

    # Index by title/desc to find duplicates
    title_map: Dict[str, List[str]] = {}
    desc_map: Dict[str, List[str]] = {}
    for p in pages:
        if p.title:
            title_map.setdefault(p.title.lower(), []).append(p.url)
        if p.meta_description:
            desc_map.setdefault(p.meta_description.lower(), []).append(p.url)

    # For file mode internal link existence
    file_index = set()
    if mode == "files" and site_root:
        root = Path(site_root).resolve()
        for fp in iter_html_files(site_root):
            rel = Path(fp).resolve().relative_to(root).as_posix()
            if rel == "index.html":
                file_index.add("/")
            file_index.add("/" + rel)

    def classify_impact(kind: str) -> str:
        if kind in {"missing_title", "missing_meta_description", "broken_internal_link", "duplicate_title"}:
            return "High"
        if kind in {"missing_h1", "heading_structure", "thin_page", "duplicate_meta_description"}:
            return "Med"
        return "Low"

    def classify_effort(kind: str) -> str:
        if kind in {"missing_title", "missing_meta_description", "duplicate_title", "duplicate_meta_description", "missing_h1"}:
            return "Low"
        if kind in {"broken_internal_link", "heading_structure", "thin_page", "jsonld_opportunity"}:
            return "Med"
        return "High"

    def classify_confidence(kind: str, p: PageData) -> str:
        if kind in {"missing_title", "missing_meta_description", "missing_h1"}:
            return "High"
        if kind in {"duplicate_title", "duplicate_meta_description"}:
            return "High" if (p.title or p.meta_description) else "Med"
        if kind in {"broken_internal_link"}:
            return "High"
        if kind in {"thin_page"}:
            return "Med"
        if kind in {"heading_structure"}:
            return "Med"
        if kind in {"jsonld_opportunity"}:
            return "Med"
        return "Low"

    def safe_category(kind: str) -> str:
        if kind in {"missing_title", "missing_meta_description", "duplicate_title", "duplicate_meta_description"}:
            return "meta_title_description"
        if kind in {"jsonld_opportunity"}:
            return "jsonld_schema"
        if kind in {"broken_internal_link"}:
            return "fix_obvious_broken_internal_links"
        return "large_content_rewrite"

    # Broken internal link detection (basic)
    def is_internal(link: str) -> bool:
        try:
            return urlparse(link).netloc == urlparse(base_url).netloc
        except Exception:
            return False

    # Build known paths for file mode
    def internal_path_from_url(u: str) -> str:
        pu = urlparse(u)
        path = pu.path or "/"
        return path

    for p in pages:
        # status issues
        if p.status_code and p.status_code >= 400:
            issues.append(Issue(
                page=p.url,
                kind="http_error",
                message=f"Page returned HTTP {p.status_code}",
                evidence={"status_code": p.status_code},
                impact="High",
                effort="Med",
                confidence="High",
                recommendation="Fix the page response (restore, redirect properly, or remove from sitemap).",
                proposed_fix={"action": "investigate_http_error"},
                category="redirect_rules",
            ))
            continue

        # Missing / duplicate titles
        if not p.title:
            issues.append(Issue(
                page=p.url, kind="missing_title",
                message="Missing <title> tag.",
                evidence={"title": p.title},
                impact=classify_impact("missing_title"),
                effort=classify_effort("missing_title"),
                confidence=classify_confidence("missing_title", p),
                recommendation="Add a unique, descriptive title (50–60 chars) including primary keyword + brand.",
                proposed_fix={"action": "set_title", "suggested": suggest_title(p)},
                category=safe_category("missing_title"),
            ))
        else:
            if len(title_map.get(p.title.lower(), [])) > 1:
                issues.append(Issue(
                    page=p.url, kind="duplicate_title",
                    message="Duplicate title across multiple pages.",
                    evidence={"title": p.title, "also_on": [u for u in title_map[p.title.lower()] if u != p.url]},
                    impact=classify_impact("duplicate_title"),
                    effort=classify_effort("duplicate_title"),
                    confidence=classify_confidence("duplicate_title", p),
                    recommendation="Make the title unique by incorporating page-specific intent (e.g., 'About', 'Menu').",
                    proposed_fix={"action": "set_title", "suggested": suggest_title(p, unique_hint=True)},
                    category=safe_category("duplicate_title"),
                ))

        # Missing/empty meta description
        if not p.meta_description:
            issues.append(Issue(
                page=p.url, kind="missing_meta_description",
                message="Missing or empty meta description.",
                evidence={"meta_description": p.meta_description},
                impact=classify_impact("missing_meta_description"),
                effort=classify_effort("missing_meta_description"),
                confidence=classify_confidence("missing_meta_description", p),
                recommendation="Add a compelling meta description (120–160 chars) that matches the page content.",
                proposed_fix={"action": "set_meta_description", "suggested": suggest_description(p)},
                category=safe_category("missing_meta_description"),
            ))
        else:
            if len(desc_map.get(p.meta_description.lower(), [])) > 1:
                issues.append(Issue(
                    page=p.url, kind="duplicate_meta_description",
                    message="Duplicate meta description across multiple pages.",
                    evidence={"meta_description": p.meta_description, "also_on": [u for u in desc_map[p.meta_description.lower()] if u != p.url]},
                    impact=classify_impact("duplicate_meta_description"),
                    effort=classify_effort("duplicate_meta_description"),
                    confidence=classify_confidence("duplicate_meta_description", p),
                    recommendation="Rewrite meta descriptions so each page has a unique snippet aligned to search intent.",
                    proposed_fix={"action": "set_meta_description", "suggested": suggest_description(p, unique_hint=True)},
                    category=safe_category("duplicate_meta_description"),
                ))

        # H1 / headings
        if p.h1_count == 0:
            issues.append(Issue(
                page=p.url, kind="missing_h1",
                message="Missing H1.",
                evidence={"headings": p.headings[:6]},
                impact=classify_impact("missing_h1"),
                effort=classify_effort("missing_h1"),
                confidence=classify_confidence("missing_h1", p),
                recommendation="Add a single H1 that matches the page topic.",
                proposed_fix={"action": "add_h1", "suggested": suggest_h1(p)},
                category="large_content_rewrite",  # treat as risky to auto-edit headings
            ))
        else:
            # heading structure issue: jump from h1 to h3 without h2
            levels = [int(t[1]) for t in [(h[0], h[0][1:]) for h in p.headings] if t[0].startswith("h")]
            if levels:
                for i in range(1, len(levels)):
                    if levels[i] - levels[i-1] > 1:
                        issues.append(Issue(
                            page=p.url, kind="heading_structure",
                            message="Heading levels jump (e.g., H1 → H3).",
                            evidence={"headings": p.headings[:10]},
                            impact=classify_impact("heading_structure"),
                            effort=classify_effort("heading_structure"),
                            confidence=classify_confidence("heading_structure", p),
                            recommendation="Use headings in order (H1 then H2s then H3s) to improve structure and accessibility.",
                            proposed_fix={"action": "review_headings"},
                            category="large_content_rewrite",
                        ))
                        break

        # Thin page
        if p.word_count and p.word_count < 80:
            issues.append(Issue(
                page=p.url, kind="thin_page",
                message=f"Thin content (~{p.word_count} words).",
                evidence={"word_count": p.word_count},
                impact=classify_impact("thin_page"),
                effort=classify_effort("thin_page"),
                confidence=classify_confidence("thin_page", p),
                recommendation="Expand content with helpful details, FAQs, or add supporting sections. Avoid fluff.",
                proposed_fix={"action": "expand_content_options", "options": ["add_faq", "add_details", "merge_pages_if_duplicate"]},
                category="large_content_rewrite",
            ))

        # Canonical
        if p.canonical:
            # if canonical points to different host or different page, flag
            if urlparse(p.canonical).netloc and urlparse(p.canonical).netloc != urlparse(p.url).netloc:
                issues.append(Issue(
                    page=p.url, kind="canonical_mismatch",
                    message="Canonical points to a different domain.",
                    evidence={"canonical": p.canonical},
                    impact="Med", effort="Low", confidence="Med",
                    recommendation="Ensure canonical URLs point to the preferred version of the same content on your domain.",
                    proposed_fix={"action": "review_canonical"},
                    category="redirect_rules",
                ))

        # JSON-LD opportunity (very basic)
        # If page looks like a business/contact page, suggest LocalBusiness schema
        if any(k in (p.url.lower()) for k in ["contact", "about"]) and "application/ld+json" not in (p.title.lower() + p.meta_description.lower()):
            issues.append(Issue(
                page=p.url, kind="jsonld_opportunity",
                message="Opportunity to add JSON-LD schema (LocalBusiness/Organization).",
                evidence={"url": p.url},
                impact="Low", effort="Low", confidence=classify_confidence("jsonld_opportunity", p),
                recommendation="Add a minimal JSON-LD snippet to help search engines understand the business entity.",
                proposed_fix={"action": "add_jsonld_person", "suggested": make_person_schema(p)},

                category=safe_category("jsonld_opportunity"),
            ))

        # Broken internal links (file mode checks existence; remote mode does HEAD checks for same host)
        broken = []
        for link in p.links:
            if not is_internal(link):
                continue
            path = internal_path_from_url(link)
            if mode == "files":
                if path not in file_index:
                    broken.append({"href": link, "path": path})
            else:
                # remote check (lightweight) - we won't call it too aggressively
                try:
                    r = requests.head(link, timeout=10, allow_redirects=True, headers={"User-Agent": "seo-agent-demo/0.1"})
                    if r.status_code >= 400:
                        broken.append({"href": link, "status": r.status_code})
                except Exception:
                    broken.append({"href": link, "status": "error"})
            if len(broken) >= 5:
                break

        for b in broken:
            issues.append(Issue(
                page=p.url, kind="broken_internal_link",
                message="Broken internal link found.",
                evidence=b,
                impact=classify_impact("broken_internal_link"),
                effort=classify_effort("broken_internal_link"),
                confidence=classify_confidence("broken_internal_link", p),
                recommendation="Fix or remove broken internal links to improve crawlability and user experience.",
                proposed_fix={"action": "fix_link", "broken": b},
                category=safe_category("broken_internal_link"),
            ))

    return issues


def suggest_title(p: PageData, unique_hint: bool = False) -> str:
    # Simple heuristics: use H1 if exists; else URL path
    h1 = next((txt for tag, txt in p.headings if tag == "h1" and txt), "")
    base = h1 or Path(urlparse(p.url).path).stem.replace("-", " ").replace("_", " ").title() or "Page"
    if base.lower() in {"", "index", "home"}:
        base = "Home"
    if unique_hint and base.lower() == "home":
        base = "About" if "about" in p.url.lower() else ("Menu" if "menu" in p.url.lower() else base)
    brand = "Vignesh Portfolio"
    title = f"{base} | {brand}"
    return title[:60]



def suggest_description(p: PageData, unique_hint: bool = False) -> str:
    path = urlparse(p.url).path.lower()

    if path in ("/", "/index.html"):
        return "Portfolio of Vignesh Thangellapally—Full-Stack Engineer & Cloud Architect. Projects, skills, and contact information."[:160]

    if "about" in path:
        return "Learn about Vignesh Thangellapally—Full-Stack Engineer focused on scalable systems, cloud automation, and clean UX."[:160]

    if "projects" in path and "secure-text-transfer" not in path:
        return "Explore projects by Vignesh Thangellapally, including full-stack applications, cloud automation, and practical engineering work."[:160]

    if "secure-text-transfer" in path:
        return "Secure Text Transfer Platform: a lightweight app for safely sending messages, built using modern web and cloud best practices."[:160]

    if "contact" in path:
        return "Contact Vignesh for roles, collaborations, or project discussions. Reach out via email and connect professionally."[:160]

    return "Vignesh Thangellapally’s portfolio—projects, experience, and ways to get in touch."[:160]


def suggest_h1(p: PageData) -> str:
    path = urlparse(p.url).path.lower()
    stem = Path(path).stem

    if stem in {"", "index"}:
        return "Vignesh Thangellapally"
    if "about" in stem:
        return "About Vignesh"
    if "projects" in stem:
        return "Projects"
    if "contact" in stem:
        return "Contact"
    if "secure-text-transfer" in stem:
        return "Secure Text Transfer Platform"

    return stem.replace("-", " ").replace("_", " ").title()


def make_person_schema(p: PageData) -> Dict:
    # Portfolio-friendly schema
    return {
        "@context": "https://schema.org",
        "@type": "Person",
        "name": "Vignesh Thangellapally",
        "jobTitle": "Full-Stack Engineer & Cloud Architect",
        "url": p.url,
        "description": p.meta_description or "Portfolio site for Vignesh Thangellapally."
    }



def prioritize(issues: List[Issue]) -> List[Issue]:
    impact_w = {"High": 3, "Med": 2, "Low": 1}
    effort_w = {"Low": 1, "Med": 2, "High": 3}
    conf_w = {"High": 3, "Med": 2, "Low": 1}

    def score(i: Issue) -> float:
        return (impact_w.get(i.impact, 1) * conf_w.get(i.confidence, 1)) / effort_w.get(i.effort, 3)

    return sorted(issues, key=lambda x: (score(x), x.impact, x.confidence), reverse=True)


def map_url_to_file(site_root: str, page_url: str, base_url: str) -> Optional[Path]:
    """Map URL to a local file for static sites."""
    root = Path(site_root).resolve()
    pu = urlparse(page_url)
    bu = urlparse(base_url)
    # only map same host
    if pu.netloc and bu.netloc and pu.netloc != bu.netloc:
        return None
    path = pu.path or "/"
    if path == "/" or path.endswith("/"):
        fp = root / "index.html"
    else:
        fp = root / path.lstrip("/")
    if fp.exists() and fp.is_file():
        return fp
    # also try adding .html
    if not fp.suffix:
        fp2 = Path(str(fp) + ".html")
        if fp2.exists():
            return fp2
    return None


def apply_safe_changes(
    issues: List[Issue],
    site_root: str,
    base_url: str,
    approvals: Dict[str, bool],
    log_path: str,
    max_changes: int = 25,
) -> List[ChangeLogEntry]:
    """
    Apply safe changes to a static site directory:
    - meta title/description updates
    - add JSON-LD LocalBusiness schema
    - fix obvious broken internal links (string replace to closest match by filename)
    """
    changes: List[ChangeLogEntry] = []
    applied = 0

    def log_change(category: str, target: str, why: str, before: str, after: str):
        nonlocal changes
        diff = "\n".join(difflib.unified_diff(
            before.splitlines(), after.splitlines(),
            fromfile="before", tofile="after", lineterm=""
        ))
        entry = ChangeLogEntry(ts=now_iso(), category=category, target=target, why=why, before=before, after=after, diff=diff)
        changes.append(entry)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")

    # Build list of existing html paths for link fixing
    root = Path(site_root).resolve()
    html_paths = [p.relative_to(root).as_posix() for p in root.rglob("*.html")]
    candidates = set("/" + p for p in html_paths)
    candidates.add("/")  # index

    def closest_internal_path(broken_path: str) -> Optional[str]:
        # compare basename similarity
        b = Path(broken_path.strip("/")).name
        if not b:
            return None
        names = [Path(p.strip("/")).name for p in candidates if p != "/"]
        if not names:
            return None
        match = difflib.get_close_matches(b, names, n=1, cutoff=0.6)
        if not match:
            return None
        best_name = match[0]
        # find the first candidate with that name
        for p in sorted(candidates):
            if p != "/" and Path(p.strip("/")).name == best_name:
                return p
        return None

    for iss in issues:
        if applied >= max_changes:
            break

        # Approval gate
        if iss.category in SAFE_CHANGE_CATEGORIES:
            if not approvals.get(iss.category, True):
                continue
        else:
            # risky requires explicit approval
            if not approvals.get(iss.category, False):
                continue

        fp = map_url_to_file(site_root, iss.page, base_url=base_url)
        if not fp:
            continue

        before = fp.read_text(encoding="utf-8")
        soup = BeautifulSoup(before, "html.parser")
        changed = False
        why = iss.message

        if iss.category == "meta_title_description":
            if iss.proposed_fix.get("action") == "set_title":
                title = iss.proposed_fix.get("suggested", "")
                if title:
                    if soup.title:
                        if soup.title.text.strip() != title:
                            soup.title.string = title
                            changed = True
                    else:
                        head = soup.find("head")
                        if head:
                            t = soup.new_tag("title")
                            t.string = title
                            head.insert(0, t)
                            changed = True

            if iss.proposed_fix.get("action") == "set_meta_description":
                desc = iss.proposed_fix.get("suggested", "")
                if desc:
                    tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
                    if tag:
                        if (tag.get("content","").strip() != desc):
                            tag["content"] = desc
                            changed = True
                    else:
                        head = soup.find("head")
                        if head:
                            m = soup.new_tag("meta")
                            m.attrs["name"] = "description"
                            m.attrs["content"] = desc
                            # place after title if possible
                            if soup.title:
                                soup.title.insert_after(m)
                            else:
                                head.insert(0, m)
                            changed = True

            if changed:
                after = str(soup)
                fp.write_text(after, encoding="utf-8")
                log_change("meta_title_description", str(fp), why, before, after)
                applied += 1

        elif iss.category == "jsonld_schema":
            # add JSON-LD if not present
            head = soup.find("head")
            if not head:
                continue
            has_jsonld = any(s.get("type","").lower() == "application/ld+json" for s in head.find_all("script"))
            if not has_jsonld:
                schema_obj = iss.proposed_fix.get("suggested")
                if isinstance(schema_obj, dict):
                    script = soup.new_tag("script")
                    script.attrs["type"] = "application/ld+json"
                    script.string = json.dumps(schema_obj, ensure_ascii=False, indent=2)
                    head.append(script)
                    changed = True

            if changed:
                after = str(soup)
                fp.write_text(after, encoding="utf-8")
                log_change("jsonld_schema", str(fp), why, before, after)
                applied += 1

        elif iss.category == "fix_obvious_broken_internal_links":
            b = iss.proposed_fix.get("broken", {})
            broken_path = b.get("path") or urlparse(b.get("href","")).path
            if not broken_path:
                continue
            replacement = closest_internal_path(broken_path)
            if not replacement:
                continue
            # only replace internal href occurrences that match the broken path (relative or absolute)
            after_html = before
            # replace absolute path occurrences
            after_html = after_html.replace(f'href="{broken_path}"', f'href="{replacement}"')
            after_html = after_html.replace(f"href='{broken_path}'", f"href='{replacement}'")
            # replace full URL occurrences
            full = urljoin(base_url, broken_path.lstrip("/"))
            full_rep = urljoin(base_url, replacement.lstrip("/"))
            after_html = after_html.replace(f'href="{full}"', f'href="{full_rep}"')
            after_html = after_html.replace(f"href='{full}'", f"href='{full_rep}'")
            if after_html != before:
                fp.write_text(after_html, encoding="utf-8")
                log_change("fix_obvious_broken_internal_links", str(fp), f"Fix broken internal link {broken_path} → {replacement}", before, after_html)
                applied += 1

    return changes


def issues_to_backlog_md(issues: List[Issue]) -> str:
    lines = []
    lines.append("| Priority | Page | Issue | Impact | Effort | Confidence | Proposed fix | Category |")
    lines.append("|---:|---|---|---|---|---|---|---|")
    for idx, i in enumerate(issues, start=1):
        lines.append(
            f"| {idx} | {i.page} | {i.kind}: {i.message} | {i.impact} | {i.effort} | {i.confidence} | {i.recommendation} | {i.category} |"
        )
    return "\n".join(lines)


def render_report_md(meta: Dict, issues: List[Issue], changes: List[ChangeLogEntry], verify_meta: Optional[Dict] = None) -> str:
    safe = [i for i in issues if i.category in SAFE_CHANGE_CATEGORIES]
    risky = [i for i in issues if i.category not in SAFE_CHANGE_CATEGORIES]
    md = []
    md.append(f"# SEO Agent Report\n")
    md.append(f"Generated: **{now_iso()}**\n")
    md.append("## Crawl/Audit Summary\n")
    md.append("```json\n" + json.dumps(meta, indent=2) + "\n```\n")
    md.append(f"- Issues found: **{len(issues)}** (safe: {len(safe)}, needs approval: {len(risky)})\n")
    md.append("## Prioritized Backlog\n")
    md.append(issues_to_backlog_md(issues))
    md.append("\n\n## Implemented Changes\n")
    if not changes:
        md.append("_No changes applied._\n")
    else:
        md.append("| # | Category | Target | Why |")
        md.append("|---:|---|---|---|")
        for idx, c in enumerate(changes, start=1):
            md.append(f"| {idx} | {c.category} | {c.target} | {c.why} |")
        md.append("\n### Diffs (first 3)\n")
        for c in changes[:3]:
            md.append(f"#### {c.category} — {c.target}\n")
            md.append("```diff\n" + (c.diff or "")[:5000] + "\n```\n")
    md.append("## Before/After Verification\n")
    if verify_meta:
        md.append("```json\n" + json.dumps(verify_meta, indent=2) + "\n```\n")
    else:
        md.append("_Verification not run._\n")
    return "\n".join(md)
