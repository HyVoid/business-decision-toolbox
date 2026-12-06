#!/usr/bin/env python3
"""update_catalog.py -- Candidate discovery & link health check (READ-ONLY on tool-catalog.csv).

Replaces the legacy auto-overwrite + LLM classification pipeline with a safe
human-in-the-loop workflow aligned with the 9-category product directory:

  1. NEVER modifies catalog/tool-catalog.csv or catalog/*.md.
  2. Reads catalog/tool-catalog.csv (6-column schema) and matches existing entries
     by normalized GitHub repository URL, safely ignoring direct Store URLs.
  3. Scans public, non-fork, non-archived repositories under OWNER and excludes
     known non-product repos (brand story, central directory, etc.) plus any
     repo manually marked `ignored` in catalog/candidate-queue.csv.
  4. Writes newly discovered repositories into catalog/candidate-queue.csv with
     status `pending_review` and a lightweight 9-category keyword hint (no LLM
     calls, no external API keys, and zero risk of brand-voice drift).
  5. Marks previously queued candidates as `indexed` automatically once their
     repository URL appears in catalog/tool-catalog.csv.
  6. Probes indexed GitHub URLs missing from the active public list and reports
     renames or 404/archived alerts for manual review (never auto-deletes).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List, Sequence, Set, Tuple

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

OWNER = "HyVoid"
API_BASE = "https://api.github.com"

# Public repositories that are intentionally NOT products in the catalog.
# Brand story repo (HyVoid) and this central navigation hub are permanently excluded.
EXCLUDED_REPOS: Set[str] = {
    "hyvoid",
    "about-me",
    "business-decision-toolbox",
    "affiliate-program-collaborations",
}

ROOT = Path(__file__).resolve().parents[1]
CATALOG_DIR = ROOT / "catalog"
CATALOG_CSV_PATH = CATALOG_DIR / "tool-catalog.csv"
QUEUE_CSV_PATH = CATALOG_DIR / "candidate-queue.csv"

QUEUE_COLUMNS: Tuple[str, ...] = (
    "status",
    "github_repo",
    "repository_url",
    "discovered_date",
    "suggested_primary_category",
    "repo_description",
    "review_notes",
)

# Lightweight keyword hints mapped strictly to the 9 official category slugs.
# Used ONLY as a starting suggestion inside candidate-queue.csv for human review.
CATEGORY_HINTS: Dict[str, Tuple[str, ...]] = {
    "ecommerce-retail": (
        "amazon", "fba", "shopify", "etsy", "ecommerce", "e-commerce",
        "marketplace", "sqp", "wbr", "seller central", "dtc", "vat", "retail",
    ),
    "inventory-supply-chain": (
        "inventory", "reorder", "replenish", "warehouse", "3pl", "atp",
        "fulfillment", "freight", "forwarder", "supply chain", "cin7", "stock",
    ),
    "construction-project-controls": (
        "construction", "boq", "qto", "rebar", "bbs", "aia", "cvr", "tender",
        "bid", "tunnel", "plumbing", "hvac", "s-curve", "estimating", "takeoff",
    ),
    "real-estate-property": (
        "real estate", "multifamily", "property", "rental", "hoa", "homeowner",
        "rtl", "loan sizer", "brrrr", "underwriting", "feasibility", "vacancy",
    ),
    "finance-cash-flow": (
        "cash flow", "cashflow", "financial model", "3-statement", "mrr",
        "burn rate", "runway", "nav", "investment pool", "loan", "accounting",
        "invoice allocation", "multi-entity",
    ),
    "pricing-costing": (
        "pricing", "landed cost", "margin", "break-even", "breakeven",
        "menu pricing", "label pricing", "cost allocation", "deduction",
    ),
    "marketing-media-analytics": (
        "marketing", "attribution", "tiktok", "roas", "media buying",
        "affiliate", "ftd", "ad spend", "campaign", "crm",
    ),
    "workforce-capacity": (
        "workforce", "payroll", "crew", "scheduling", "timesheet",
        "employee performance", "flight duty", "capacity", "fte",
    ),
    "manufacturing-industrial": (
        "manufacturing", "mrp", "kanban", "shop-floor", "din 743", "shaft",
        "industrial", "energy tco", "ppwr", "epr", "packaging", "recipe cost",
    ),
}

GITHUB_REPO_URL_RE = re.compile(
    rf"^https?://github\.com/{re.escape(OWNER)}/([^/?#]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)

HTTP_TIMEOUT = 30
HTTP_RETRIES = 3


@dataclass(frozen=True)
class RepoInfo:
    """Metadata for one public, non-fork, non-archived GitHub repository."""

    name: str
    html_url: str
    description: str
    topics: Tuple[str, ...]

    @property
    def slug_lower(self) -> str:
        return self.name.strip().lower()


# --------------------------------------------------------------------------
# Logging & HTTP helpers
# --------------------------------------------------------------------------


def log(message: str) -> None:
    """Print progress logs immediately for GitHub Actions visibility."""
    print(message, flush=True)


def github_token() -> str:
    """Read optional GITHUB_TOKEN (recommended to avoid low unauthenticated limits)."""
    return os.environ.get("GITHUB_TOKEN", "").strip()


def http_json(url: str, token: str) -> Tuple[int, object]:
    """Fetch JSON from the GitHub API with exponential backoff on 5xx/network errors."""
    last_error: Exception | None = None
    for attempt in range(1, HTTP_RETRIES + 1):
        request = urllib.request.Request(url, method="GET")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("User-Agent", "Theseus-Workshop-Candidate-Discovery")
        if token:
            request.add_header("Authorization", f"Bearer {token}")

        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
                raw = response.read().decode("utf-8", errors="replace")
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as error:
            if 400 <= error.code < 500:
                raw = error.read().decode("utf-8", errors="replace") if error.fp else ""
                try:
                    return error.code, (json.loads(raw) if raw else None)
                except json.JSONDecodeError:
                    return error.code, None
            last_error = error
        except (urllib.error.URLError, TimeoutError) as error:
            last_error = error

        if attempt < HTTP_RETRIES:
            time.sleep(2 * attempt)

    raise RuntimeError(
        f"GitHub API GET {url} failed after {HTTP_RETRIES} attempts: {last_error}"
    )


# --------------------------------------------------------------------------
# GitHub scanning & catalog reading
# --------------------------------------------------------------------------


def list_public_repos(token: str) -> List[RepoInfo]:
    """Return all public, non-fork, non-archived repositories owned by OWNER."""
    repos: List[RepoInfo] = []
    page = 1

    while True:
        url = f"{API_BASE}/users/{OWNER}/repos?per_page=100&page={page}&type=owner"
        status, data = http_json(url, token)
        if status != 200 or not isinstance(data, list):
            raise RuntimeError(f"Failed to list repos for {OWNER} (HTTP {status}).")
        if not data:
            break

        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get("fork") or item.get("archived") or item.get("private"):
                continue

            name = str(item.get("name") or "").strip()
            if not name:
                continue
            html_url = str(
                item.get("html_url") or f"https://github.com/{OWNER}/{name}"
            ).strip()
            description = " ".join(str(item.get("description") or "").split())
            raw_topics = item.get("topics") or []
            topics = tuple(str(t).strip().lower() for t in raw_topics if str(t).strip())

            repos.append(
                RepoInfo(
                    name=name,
                    html_url=html_url,
                    description=description,
                    topics=topics,
                )
            )

        if len(data) < 100:
            break
        page += 1

    return sorted(repos, key=lambda r: r.slug_lower)


def extract_github_slug(url: str) -> str | None:
    """Extract lowercase repository slug if URL points to OWNER's GitHub repo."""
    match = GITHUB_REPO_URL_RE.match(url.strip())
    if not match:
        return None
    return match.group(1).strip().lower()


def load_indexed_repos(catalog_csv: Path) -> Dict[str, str]:
    """Read catalog/tool-catalog.csv (read-only) and return {slug_lower: display_name}.

    Non-GitHub URLs (such as direct Gumroad store entries) are skipped cleanly.
    """
    if not catalog_csv.exists():
        raise FileNotFoundError(f"Official catalog CSV not found: {catalog_csv}")

    indexed: Dict[str, str] = {}
    with catalog_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = set(reader.fieldnames or [])
        if "repository_url" not in fieldnames or "repo_name" not in fieldnames:
            raise ValueError(
                f"{catalog_csv} must contain 'repo_name' and 'repository_url' columns."
            )

        for row in reader:
            url = (row.get("repository_url") or "").strip()
            title = (row.get("repo_name") or "").strip()
            slug = extract_github_slug(url)
            if slug:
                indexed[slug] = title or slug

    return indexed


def suggest_category_hint(repo: RepoInfo) -> str:
    """Compute a lightweight 9-category keyword hint for human reviewers only."""
    haystack = " ".join(
        [
            repo.name.replace("-", " ").replace("_", " "),
            repo.description,
            " ".join(repo.topics),
        ]
    ).lower()

    best_slug = "needs-manual-review"
    best_score = 0
    tie = False

    for slug, keywords in CATEGORY_HINTS.items():
        score = sum(1 for kw in keywords if kw in haystack)
        if score > best_score:
            best_slug = slug
            best_score = score
            tie = False
        elif score == best_score and score > 0:
            tie = True

    if best_score == 0 or tie:
        return "needs-manual-review"
    return best_slug


def probe_missing_repo(slug: str, token: str) -> Tuple[str, str]:
    """Check whether an indexed GitHub repo was renamed, archived, or deleted.

    Returns (alert_type, detail_message). Never modifies catalog/tool-catalog.csv.
    """
    status, data = http_json(f"{API_BASE}/repos/{OWNER}/{slug}", token)
    if status == 404:
        return ("missing_or_private", f"Repository '{slug}' returned HTTP 404 (deleted or private).")
    if status == 200 and isinstance(data, dict):
        current_name = str(data.get("name") or "").strip()
        if current_name and current_name.lower() != slug.lower():
            return (
                "renamed",
                f"Repository '{slug}' redirected to '{current_name}' "
                f"(update repository_url in catalog/tool-catalog.csv).",
            )
        if data.get("archived"):
            return ("archived", f"Repository '{slug}' is archived on GitHub.")
        return ("ok", "")
    return ("api_warning", f"Unexpected HTTP {status} while checking '{slug}'.")


# --------------------------------------------------------------------------
# Candidate queue I/O
# --------------------------------------------------------------------------


def load_queue(queue_csv: Path) -> List[Dict[str, str]]:
    """Load existing candidate-queue.csv if present, normalizing expected columns."""
    if not queue_csv.exists():
        return []

    rows: List[Dict[str, str]] = []
    with queue_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for raw_row in reader:
            cleaned = {col: (raw_row.get(col) or "").strip() for col in QUEUE_COLUMNS}
            if cleaned["github_repo"]:
                rows.append(cleaned)
    return rows


def serialize_queue(rows: Sequence[Dict[str, str]]) -> str:
    """Serialize candidate queue deterministically as UTF-8 LF CSV."""
    output_lines: List[str] = [",".join(QUEUE_COLUMNS)]
    for row in rows:
        cells: List[str] = []
        for col in QUEUE_COLUMNS:
            val = " ".join((row.get(col) or "").replace("\r", " ").replace("\n", " ").split())
            if any(ch in val for ch in (",", '"')):
                val = '"' + val.replace('"', '""') + '"'
            cells.append(val)
        output_lines.append(",".join(cells))
    return "\n".join(output_lines) + "\n"


def write_step_summary(
    new_candidates: Sequence[Dict[str, str]],
    promoted_to_indexed: Sequence[str],
    pending_total: int,
    health_alerts: Sequence[Tuple[str, str, str]],
) -> None:
    """Append a clear human-review summary to GITHUB_STEP_SUMMARY when running in Actions."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return

    lines = [
        "### Catalog Candidate Discovery & Link Check",
        "",
        "- **Official `catalog/tool-catalog.csv`**: untouched (human-reviewed source of truth).",
        f"- **New candidates added to `catalog/candidate-queue.csv`**: `{len(new_candidates)}`",
        f"- **Previously queued candidates now indexed**: `{len(promoted_to_indexed)}`",
        f"- **Total candidates currently awaiting review**: `{pending_total}`",
        "",
    ]

    if new_candidates:
        lines.extend(
            [
                "#### Newly Discovered Candidates (Review Required)",
                "",
                "| Repository | Suggested Category (Hint Only) | Description |",
                "| :--- | :--- | :--- |",
            ]
        )
        for item in new_candidates:
            desc = item["repo_description"].replace("|", r"\|") or "*(no description)*"
            lines.append(
                f"| [{item['github_repo']}]({item['repository_url']}) "
                f"| `{item['suggested_primary_category']}` | {desc} |"
            )
        lines.extend(
            [
                "",
                "**Next step:** To publish a candidate, manually add a reviewed 6-column row to "
                "`catalog/tool-catalog.csv` (or change its status to `ignored` in "
                "`catalog/candidate-queue.csv` if it is not a catalog product).",
                "",
            ]
        )

    if health_alerts:
        lines.extend(
            [
                "#### Existing Catalog Link Alerts (Manual Verification Needed)",
                "",
            ]
        )
        for tool_title, alert_type, detail in health_alerts:
            lines.append(f"- **[{alert_type}]** `{tool_title}` — {detail}")
        lines.append("")

    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------


def run_discovery(
    catalog_csv: Path,
    queue_csv: Path,
    *,
    dry_run: bool,
    skip_health_check: bool,
) -> int:
    """Run candidate discovery and optional link health checks without touching tool-catalog.csv."""
    token = github_token()
    today_iso = date.today().isoformat()

    indexed_repos = load_indexed_repos(catalog_csv)
    public_repos = list_public_repos(token)
    public_by_slug = {repo.slug_lower: repo for repo in public_repos}

    log(
        f"Scanned {len(public_repos)} public non-fork repos under {OWNER}; "
        f"{len(indexed_repos)} GitHub repos currently indexed in {catalog_csv.name}."
    )

    queue_rows = load_queue(queue_csv)
    queue_by_slug: Dict[str, Dict[str, str]] = {
        row["github_repo"].strip().lower(): row for row in queue_rows
    }

    # 1. Reconcile queue state with the public catalog and GitHub visibility.
    promoted_to_indexed: List[str] = []
    visibility_removed: List[str] = []
    visibility_reopened: List[str] = []
    for row in queue_rows:
        slug = row["github_repo"].strip().lower()
        status = row["status"].strip().lower()

        if slug in indexed_repos:
            if status != "indexed":
                row["status"] = "indexed"
                row["review_notes"] = (
                    f"Confirmed in the public tool-catalog.csv on {today_iso}"
                )
                promoted_to_indexed.append(row["github_repo"])
        elif status == "indexed":
            if slug in public_by_slug:
                row["status"] = "pending_review"
                row["review_notes"] = (
                    f"Repository is public but no longer present in the official "
                    f"catalog as of {today_iso}; returned to human review."
                )
                visibility_reopened.append(row["github_repo"])
            else:
                row["status"] = "not_public"
                row["review_notes"] = (
                    f"Removed from the public catalog on {today_iso} because the "
                    "repository is no longer publicly listed. It will return to "
                    "pending_review if it becomes public again."
                )
                visibility_removed.append(row["github_repo"])
        elif status == "not_public" and slug in public_by_slug:
            row["status"] = "pending_review"
            row["review_notes"] = (
                f"Repository became public again on {today_iso}; returned to "
                "human review before catalog re-entry."
            )
            visibility_reopened.append(row["github_repo"])

    if visibility_removed:
        log(
            f"  [VISIBILITY] Marked {len(visibility_removed)} formerly indexed "
            "repository/repositories as not_public."
        )
    if visibility_reopened:
        log(
            f"  [VISIBILITY] Reopened {len(visibility_reopened)} public-again "
            "repository/repositories for human review."
        )

    # 2. Discover new repositories that are neither indexed, excluded, nor already queued.
    new_candidates: List[Dict[str, str]] = []
    for repo in public_repos:
        if repo.slug_lower in EXCLUDED_REPOS:
            continue
        if repo.slug_lower in indexed_repos:
            continue
        if repo.slug_lower in queue_by_slug:
            continue

        candidate = {
            "status": "pending_review",
            "github_repo": repo.name,
            "repository_url": repo.html_url,
            "discovered_date": today_iso,
            "suggested_primary_category": suggest_category_hint(repo),
            "repo_description": repo.description,
            "review_notes": "Review category, decision_question, and primary_capability before adding to tool-catalog.csv.",
        }
        queue_rows.append(candidate)
        queue_by_slug[repo.slug_lower] = candidate
        new_candidates.append(candidate)
        log(
            f"  [CANDIDATE] {repo.name} "
            f"(hint: {candidate['suggested_primary_category']})"
        )

    # 3. Optional link health check on indexed GitHub repos (report-only).
    health_alerts: List[Tuple[str, str, str]] = []
    if not skip_health_check:
        for slug, tool_title in sorted(indexed_repos.items()):
            if slug in public_by_slug:
                continue
            alert_type, detail = probe_missing_repo(slug, token)
            if alert_type != "ok":
                health_alerts.append((tool_title, alert_type, detail))
                log(f"  [ALERT:{alert_type}] {tool_title}: {detail}")

    # 4. Write candidate-queue.csv only if content actually changed.
    new_content = serialize_queue(queue_rows)
    old_content = queue_csv.read_text(encoding="utf-8") if queue_csv.exists() else ""

    if new_content != old_content:
        if dry_run:
            log(f"(dry-run) Would update {queue_csv} ({len(new_candidates)} new candidate(s)).")
        else:
            queue_csv.parent.mkdir(parents=True, exist_ok=True)
            queue_csv.write_text(new_content, encoding="utf-8", newline="")
            log(f"Updated {queue_csv} (+{len(new_candidates)} new, {len(promoted_to_indexed)} marked indexed).")
    else:
        log("No changes to candidate-queue.csv.")

    pending_total = sum(
        1 for row in queue_rows if row["status"].strip().lower() == "pending_review"
    )
    log(
        f"Summary: {len(new_candidates)} new candidate(s), "
        f"{pending_total} total pending review, {len(health_alerts)} link alert(s)."
    )

    if not dry_run:
        write_step_summary(
            new_candidates=new_candidates,
            promoted_to_indexed=promoted_to_indexed,
            pending_total=pending_total,
            health_alerts=health_alerts,
        )

    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Discover unindexed public repositories into catalog/candidate-queue.csv "
            "for human review without modifying catalog/tool-catalog.csv."
        )
    )
    parser.add_argument(
        "--catalog-csv",
        type=Path,
        default=CATALOG_CSV_PATH,
        help="Path to the official human-reviewed tool-catalog.csv (read-only).",
    )
    parser.add_argument(
        "--queue-csv",
        type=Path,
        default=QUEUE_CSV_PATH,
        help="Path to the staging candidate-queue.csv file.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print discovered candidates and link alerts without writing files.",
    )
    parser.add_argument(
        "--skip-health-check",
        action="store_true",
        help="Skip probing indexed repos that are absent from the public listing.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run_discovery(
            catalog_csv=args.catalog_csv,
            queue_csv=args.queue_csv,
            dry_run=args.dry_run,
            skip_health_check=args.skip_health_check,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"[ERROR] Candidate discovery failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
