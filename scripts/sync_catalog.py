#!/usr/bin/env python3
"""Sync catalog/tool-catalog.csv into the nine official category Markdown pages.

Design principles:
- Single source of truth: reads the 6-column standard CSV strictly and validates
  every row before modifying any Markdown file.
- Non-destructive updates: replaces only the table block inside each category
  page's `## Available Decision Tools` section (wrapped in HTML comment markers),
  preserving manual sections such as `## Related Tool Bundles` and
  `## Related Categories`.
- Deterministic ordering & deduplication: lists primary-category tools first,
  followed by cross-listed tools, deduplicating by normalized repository URL.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Dict, List, Sequence
from urllib.parse import quote, urljoin, urlsplit

# Exact 6-column CSV schema required for the 9-category navigation system.
REQUIRED_COLUMNS: tuple[str, ...] = (
    "repo_name",
    "primary_category",
    "navigation_categories",
    "decision_question",
    "primary_capability",
    "repository_url",
)

# Official 9 category slugs matching Gumroad store categories and catalog/*.md.
CATEGORY_METADATA: Dict[str, Dict[str, object]] = {
    "ecommerce-retail": {
        "title": "E-commerce & Retail",
        "summary": (
            "Practical decision-support tools for online stores, marketplace "
            "sellers, and multi-channel retail operations."
        ),
        "related": [
            "inventory-supply-chain",
            "marketing-media-analytics",
            "pricing-costing",
            "finance-cash-flow",
        ],
    },
    "inventory-supply-chain": {
        "title": "Inventory & Supply Chain",
        "summary": (
            "Practical decision-support tools for stock planning, purchasing, "
            "warehouse operations, logistics costing, and multi-node inventory control."
        ),
        "related": [
            "ecommerce-retail",
            "pricing-costing",
            "manufacturing-industrial",
            "finance-cash-flow",
        ],
    },
    "construction-project-controls": {
        "title": "Construction & Project Controls",
        "summary": (
            "Practical decision-support tools for quantity takeoffs, tender "
            "estimating, BOQ pricing, project job costing, progress schedules, "
            "and construction cash flow control."
        ),
        "related": [
            "finance-cash-flow",
            "workforce-capacity",
            "pricing-costing",
            "real-estate-property",
        ],
    },
    "real-estate-property": {
        "title": "Real Estate & Property",
        "summary": (
            "Practical decision-support tools for property acquisition screening, "
            "deal underwriting, transitional lending, rental operations, and "
            "community budget management."
        ),
        "related": [
            "finance-cash-flow",
            "construction-project-controls",
            "pricing-costing",
        ],
    },
    "finance-cash-flow": {
        "title": "Finance & Cash Flow",
        "summary": (
            "Practical decision-support tools for short-term cash forecasting, "
            "financial modeling, multi-entity expense allocation, fund "
            "unitization, and liquidity monitoring."
        ),
        "related": [
            "pricing-costing",
            "ecommerce-retail",
            "construction-project-controls",
            "real-estate-property",
        ],
    },
    "pricing-costing": {
        "title": "Pricing & Costing",
        "summary": (
            "Practical decision-support tools for unit cost structures, landed "
            "cost reconciliation, tiered quoting, margin protection, and shared "
            "overhead allocation."
        ),
        "related": [
            "finance-cash-flow",
            "manufacturing-industrial",
            "inventory-supply-chain",
            "ecommerce-retail",
        ],
    },
    "marketing-media-analytics": {
        "title": "Marketing & Media Analytics",
        "summary": (
            "Practical decision-support tools for marketing attribution, "
            "paid-versus-organic performance evaluation, channel benchmarking, "
            "and budget allocation."
        ),
        "related": [
            "ecommerce-retail",
            "finance-cash-flow",
            "pricing-costing",
        ],
    },
    "workforce-capacity": {
        "title": "Workforce & Capacity",
        "summary": (
            "Practical decision-support tools for crew scheduling, payroll and "
            "labor costing, FTE capacity planning, performance tracking, and "
            "regulated duty-time compliance."
        ),
        "related": [
            "construction-project-controls",
            "finance-cash-flow",
            "manufacturing-industrial",
        ],
    },
    "manufacturing-industrial": {
        "title": "Manufacturing & Industrial",
        "summary": (
            "Practical decision-support tools for production material flow, "
            "manufacturing cost foundations, industrial energy comparisons, "
            "packaging compliance, and engineering calculations."
        ),
        "related": [
            "pricing-costing",
            "inventory-supply-chain",
            "workforce-capacity",
            "ecommerce-retail",
        ],
    },
}

START_MARKER = "<!-- CATALOG:START -->"
END_MARKER = "<!-- CATALOG:END -->"

MARKER_BLOCK_RE = re.compile(
    rf"{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}",
    re.DOTALL,
)
SECTION_BLOCK_RE = re.compile(
    r"(## Available Decision Tools[ \t]*\n)(.*?)(?=\n## |\n---|\Z)",
    re.DOTALL,
)


@dataclass(frozen=True)
class CatalogEntry:
    """Validated representation of one product row in tool-catalog.csv."""

    repo_name: str
    primary_category: str
    navigation_categories: tuple[str, ...]
    decision_question: str
    primary_capability: str
    repository_url: str

    @property
    def dedup_key(self) -> str:
        """Normalize URL so cross-listed duplicates are caught reliably."""
        return self.repository_url.strip().rstrip("/").lower()


def escape_markdown_cell(text: str) -> str:
    """Escape pipe characters and collapse whitespace inside Markdown cells."""
    cleaned = " ".join(text.strip().split())
    return cleaned.replace("|", r"\|")


def format_tool_name(repo_name: str) -> str:
    """Format the Decision Tool cell, italicizing Early Access badges cleanly."""
    cleaned = escape_markdown_cell(repo_name)
    suffix = "(Early Access)"
    if cleaned.endswith(suffix):
        base_name = cleaned[: -len(suffix)].strip()
        return f"**{base_name}** *{suffix}*"
    return f"**{cleaned}**"


def format_repository_link(url: str) -> str:
    """Render GitHub repositories vs. direct store links clearly."""
    cleaned_url = url.strip()
    if "github.com/" in cleaned_url.lower():
        return f"[View Repository]({cleaned_url})"
    return f"[Store Page]({cleaned_url}) *(Direct)*"


def parse_navigation_categories(raw_value: str, primary: str, row_num: int) -> tuple[str, ...]:
    """Parse pipe/comma/semicolon-separated category slugs and validate them."""
    tokens = [
        token.strip().lower()
        for token in re.split(r"[|,;]", raw_value)
        if token.strip()
    ]
    ordered: List[str] = []
    # Always guarantee the primary category is included first.
    for slug in [primary, *tokens]:
        if slug not in CATEGORY_METADATA:
            raise ValueError(
                f"Row {row_num}: unknown category slug '{slug}'. "
                f"Allowed slugs: {', '.join(CATEGORY_METADATA.keys())}"
            )
        if slug not in ordered:
            ordered.append(slug)
    return tuple(ordered)


def load_catalog(csv_path: Path) -> List[CatalogEntry]:
    """Load and strictly validate catalog/tool-catalog.csv."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Catalog CSV not found: {csv_path}")

    entries: List[CatalogEntry] = []
    seen_urls: set[str] = set()

    # utf-8-sig cleanly handles BOM if the CSV was saved from Microsoft Excel.
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"Catalog CSV is empty: {csv_path}")

        actual_columns = tuple(col.strip() for col in reader.fieldnames)
        if actual_columns != REQUIRED_COLUMNS:
            raise ValueError(
                "CSV header mismatch.\n"
                f"Expected: {REQUIRED_COLUMNS}\n"
                f"Actual:   {actual_columns}"
            )

        for row_num, raw_row in enumerate(reader, start=2):
            # Guard against malformed rows with extra unquoted commas.
            if None in raw_row:
                raise ValueError(
                    f"Row {row_num}: too many columns (check unquoted commas)."
                )

            row = {k: (v or "").strip() for k, v in raw_row.items()}
            if not any(row.values()):
                continue  # Skip completely blank lines safely.

            missing = [col for col in REQUIRED_COLUMNS if not row[col]]
            if missing:
                raise ValueError(
                    f"Row {row_num}: missing required field(s): {', '.join(missing)}"
                )

            primary = row["primary_category"].lower()
            if primary not in CATEGORY_METADATA:
                raise ValueError(
                    f"Row {row_num}: invalid primary_category '{primary}'."
                )

            nav_categories = parse_navigation_categories(
                row["navigation_categories"], primary, row_num
            )

            url = row["repository_url"]
            if not (url.startswith("https://") or url.startswith("http://")):
                raise ValueError(
                    f"Row {row_num}: repository_url must start with http(s):// -> '{url}'"
                )

            entry = CatalogEntry(
                repo_name=row["repo_name"],
                primary_category=primary,
                navigation_categories=nav_categories,
                decision_question=row["decision_question"],
                primary_capability=row["primary_capability"],
                repository_url=url,
            )

            if entry.dedup_key in seen_urls:
                raise ValueError(
                    f"Row {row_num}: duplicate repository_url '{entry.repository_url}'."
                )
            seen_urls.add(entry.dedup_key)
            entries.append(entry)

    return entries


GITHUB_API_BASE = "https://api.github.com"
MANAGED_GITHUB_OWNER = "HyVoid"


def github_api_get_json(url: str, token: str = "", redirect_depth: int = 0) -> dict | list | None:
    """Fetch GitHub API JSON, following repository-rename redirects safely."""
    if redirect_depth > 3:
        raise RuntimeError("Too many GitHub API redirects while resolving a repository.")

    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", "Theseus-Workshop-Public-Catalog-Sync")
    if token:
        request.add_header("Authorization", f"Bearer {token}")

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        if exc.code in {301, 302, 307, 308}:
            location = exc.headers.get("Location") if exc.headers else None
            if location:
                target = urljoin(url, location)
                parsed_target = urlsplit(target)
                if parsed_target.scheme == "https" and parsed_target.netloc == "api.github.com":
                    return github_api_get_json(target, token, redirect_depth + 1)
        raise RuntimeError(
            f"GitHub API request failed ({exc.code}) for {url}: {exc}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to verify GitHub repository via {url}: {exc}") from exc

    if not isinstance(payload, (dict, list)):
        raise RuntimeError(f"Unexpected GitHub API response while requesting {url}.")

    # Some API clients surface GitHub's stable-ID rename redirect as JSON.
    if isinstance(payload, dict) and payload.get("message") == "Moved Permanently":
        target = str(payload.get("url") or "").strip()
        parsed_target = urlsplit(target)
        if (
            parsed_target.scheme == "https"
            and parsed_target.netloc == "api.github.com"
            and parsed_target.path.startswith("/repositories/")
        ):
            return github_api_get_json(target, token, redirect_depth + 1)
        raise RuntimeError(
            f"GitHub reported a repository move but returned an unsafe redirect: {target!r}"
        )
    return payload


def list_public_repository_keys(owner: str = MANAGED_GITHUB_OWNER) -> set[str]:
    """Return public repository keys for an owner using GitHub's public repo listing."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    page = 1
    public_keys: set[str] = set()
    while True:
        url = (
            f"{GITHUB_API_BASE}/users/{owner}/repos"
            f"?per_page=100&page={page}&type=owner"
        )
        payload = github_api_get_json(url, token)
        if not isinstance(payload, list):
            raise RuntimeError(
                f"Unexpected GitHub repository-list response for {owner}; "
                "catalog synchronization was stopped."
            )
        for item in payload:
            if not isinstance(item, dict) or item.get("private") is True:
                continue
            name = str(item.get("name") or "").strip()
            repo_owner = str((item.get("owner") or {}).get("login") or owner).strip()
            if name and repo_owner:
                public_keys.add(f"{repo_owner.lower()}/{name.lower()}")
        if len(payload) < 100:
            break
        page += 1
    return public_keys


def resolve_public_repository(owner: str, repo: str) -> str | None:
    """Resolve an old repository name to its current public full_name.

    A 404 or private result is excluded. Permission, rate-limit, and network
    errors are raised so uncertain API responses never cause destructive removal.
    """
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    url = f"{GITHUB_API_BASE}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
    payload = github_api_get_json(url, token)
    if payload is None or not isinstance(payload, dict) or payload.get("private") is not False:
        return None
    full_name = str(payload.get("full_name") or "").strip()
    parts = full_name.split("/")
    if len(parts) != 2 or not all(parts):
        raise RuntimeError(
            f"GitHub returned public repository metadata without a valid full_name for {owner}/{repo}."
        )
    return full_name


def filter_private_repositories(
    entries: Sequence[CatalogEntry],
) -> tuple[List[CatalogEntry], List[str], List[tuple[str, str]]]:
    """Keep public repositories, repair renamed URLs, and exclude inaccessible ones."""
    public_keys = list_public_repository_keys()
    visible: List[CatalogEntry] = []
    excluded: List[str] = []
    renamed: List[tuple[str, str]] = []

    for entry in entries:
        repo_key = github_repository_key(entry.repository_url)
        if repo_key is None:
            visible.append(entry)
            continue
        owner, repo = repo_key.split("/", 1)
        if owner != MANAGED_GITHUB_OWNER.lower() or repo_key in public_keys:
            visible.append(entry)
            continue

        canonical_full_name = resolve_public_repository(owner, repo)
        if canonical_full_name is None:
            excluded.append(repo_key)
            continue
        canonical_key = canonical_full_name.lower()
        canonical_url = f"https://github.com/{canonical_full_name}"
        if canonical_key != repo_key or entry.repository_url.rstrip("/") != canonical_url:
            renamed.append((repo_key, canonical_key))
            entry = replace(entry, repository_url=canonical_url)
        visible.append(entry)

    return visible, excluded, renamed


def github_repository_key(url: str) -> str | None:
    """Return owner/repo for a plain GitHub repository URL, or None for other hosts."""
    parsed = urlsplit(url.strip())
    if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        return None

    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if len(parts) != 2:
        raise ValueError(
            f"Expected a repository URL in https://github.com/owner/repo form: {url}"
        )

    repo_name = parts[1]
    if repo_name.lower().endswith(".git"):
        repo_name = repo_name[:-4]
    return f"{parts[0].lower()}/{repo_name.lower()}"


def serialize_catalog(entries: Sequence[CatalogEntry]) -> str:
    """Serialize the official 6-column catalog deterministically as UTF-8 CSV."""
    from io import StringIO

    buffer = StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(REQUIRED_COLUMNS)
    for entry in entries:
        writer.writerow(
            [
                entry.repo_name,
                entry.primary_category,
                "|".join(entry.navigation_categories),
                entry.decision_question,
                entry.primary_capability,
                entry.repository_url,
            ]
        )
    return buffer.getvalue()


def filter_private_repositories(
    entries: Sequence[CatalogEntry],
) -> tuple[List[CatalogEntry], List[str]]:
    """Remove non-public HyVoid GitHub repositories from the public source catalog.

    Non-GitHub links and repositories owned by other accounts are left unchanged.
    Private, deleted, or otherwise non-public HyVoid repositories are excluded.
    When they become public again, candidate discovery can return them for review.
    """
    public_keys = list_public_repository_keys()
    visible: List[CatalogEntry] = []
    excluded: List[str] = []

    for entry in entries:
        repo_key = github_repository_key(entry.repository_url)
        if repo_key is None:
            visible.append(entry)
            continue

        owner, _ = repo_key.split("/", 1)
        if owner != MANAGED_GITHUB_OWNER.lower():
            visible.append(entry)
        elif repo_key in public_keys:
            visible.append(entry)
        else:
            excluded.append(repo_key)

    return visible, excluded


def write_catalog(csv_path: Path, entries: Sequence[CatalogEntry]) -> None:
    """Replace the official catalog with its public-only entries."""
    csv_path.write_text(serialize_catalog(entries), encoding="utf-8", newline="")


def group_entries_by_category(
    entries: Sequence[CatalogEntry],
) -> Dict[str, List[CatalogEntry]]:
    """Group entries into the 9 categories with primary items listed first."""
    grouped: Dict[str, List[CatalogEntry]] = {
        slug: [] for slug in CATEGORY_METADATA
    }

    for slug in CATEGORY_METADATA:
        seen_in_category: set[str] = set()
        primary_items: List[CatalogEntry] = []
        cross_listed_items: List[CatalogEntry] = []

        for entry in entries:
            if slug not in entry.navigation_categories:
                continue
            if entry.dedup_key in seen_in_category:
                continue
            seen_in_category.add(entry.dedup_key)

            if entry.primary_category == slug:
                primary_items.append(entry)
            else:
                cross_listed_items.append(entry)

        grouped[slug] = [*primary_items, *cross_listed_items]

    return grouped


def render_table(entries: Sequence[CatalogEntry]) -> str:
    """Render the standardized 4-column Markdown table wrapped in markers."""
    lines = [
        START_MARKER,
        "| Decision Tool | Business Question | Primary Capability | Repository |",
        "| :--- | :--- | :--- | :--- |",
    ]

    for entry in entries:
        tool_cell = format_tool_name(entry.repo_name)
        question_cell = escape_markdown_cell(entry.decision_question)
        capability_cell = escape_markdown_cell(entry.primary_capability)
        link_cell = format_repository_link(entry.repository_url)
        lines.append(
            f"| {tool_cell} | {question_cell} | {capability_cell} | {link_cell} |"
        )

    lines.append(END_MARKER)
    return "\n".join(lines)


def build_new_category_page(slug: str, table_block: str) -> str:
    """Create a clean category Markdown file from scratch if missing."""
    meta = CATEGORY_METADATA[slug]
    related_slugs = meta["related"]
    assert isinstance(related_slugs, list)

    related_lines = "\n".join(
        f"* [{CATEGORY_METADATA[r]['title']}](./{r}.md)" for r in related_slugs
    )

    return (
        f"# {meta['title']}\n\n"
        f"{meta['summary']}\n\n"
        f"## Available Decision Tools\n\n"
        f"{table_block}\n\n"
        f"## Related Categories\n\n"
        f"{related_lines}\n\n"
        f"---\n\n"
        "*Each project links to its dedicated GitHub repository, where the "
        "business problem, analytical method, workflow, and scope boundaries "
        "are documented in detail.*\n\n"
        "[← Back to Business Decision Toolbox](../README.md)\n"
    )


def update_category_markdown(
    file_path: Path, slug: str, table_block: str
) -> str:
    """Update only the decision tools table while preserving manual sections."""
    if not file_path.exists():
        return build_new_category_page(slug, table_block)

    original = file_path.read_text(encoding="utf-8")

    # Preferred path: replace content between explicit HTML markers.
    if MARKER_BLOCK_RE.search(original):
        return MARKER_BLOCK_RE.sub(lambda _: table_block, original, count=1)

    # First-run migration path: wrap existing Available Decision Tools table.
    match = SECTION_BLOCK_RE.search(original)
    if match:
        replacement = f"{match.group(1)}\n{table_block}\n"
        return SECTION_BLOCK_RE.sub(lambda _: replacement, original, count=1)

    raise ValueError(
        f"{file_path} is missing both '{START_MARKER}' markers and an "
        "'## Available Decision Tools' section."
    )


def archive_csv_snapshot(csv_path: Path, history_dir: Path) -> Path | None:
    """Archive a dated rollback snapshot in catalog/history/ only when CSV content changed."""
    current_content = csv_path.read_text(encoding="utf-8-sig")
    history_dir.mkdir(parents=True, exist_ok=True)

    existing_snapshots = sorted(history_dir.glob("tool-catalog-*.csv"))
    if existing_snapshots:
        latest_content = existing_snapshots[-1].read_text(encoding="utf-8-sig")
        if latest_content == current_content:
            return None

    snapshot_path = history_dir / f"tool-catalog-{date.today().isoformat()}.csv"
    snapshot_path.write_text(current_content, encoding="utf-8", newline="")
    return snapshot_path


def sync_all_categories(
    csv_path: Path,
    catalog_dir: Path,
    check_only: bool = False,
    snapshot: bool = False,
    history_dir: Path | None = None,
) -> int:
    """Enforce public-only repository visibility and sync all 9 category pages."""
    original_entries = load_catalog(csv_path)
    entries, excluded_repositories, renamed_repositories = filter_private_repositories(
        original_entries
    )

    if renamed_repositories:
        print("[VISIBILITY] Updated renamed public repository URLs:")
        for old_key, new_key in renamed_repositories:
            print(f"  [RENAMED] {old_key} -> {new_key}")

    if excluded_repositories:
        print(
            "[VISIBILITY] Excluding repositories not publicly accessible "
            "under their current or redirected GitHub URL:"
        )
        for repo_key in excluded_repositories:
            print(f"  [HIDDEN] {repo_key}")

    catalog_needs_update = bool(excluded_repositories or renamed_repositories)
    if check_only and catalog_needs_update:
        if renamed_repositories:
            print(
                f"[ERROR] {len(renamed_repositories)} renamed repository "
                "URL(s) need canonical updates in tool-catalog.csv.",
                file=sys.stderr,
            )
        if excluded_repositories:
            print(
                f"[ERROR] {len(excluded_repositories)} non-public repository "
                "entry/entries remain in tool-catalog.csv.",
                file=sys.stderr,
            )
        return 1

    if catalog_needs_update:
        write_catalog(csv_path, entries)
        if renamed_repositories:
            print(
                f"[OK] Updated {len(renamed_repositories)} renamed repository "
                "URL(s) in catalog/tool-catalog.csv."
            )
        if excluded_repositories:
            print(
                f"[OK] Removed {len(excluded_repositories)} non-public repository "
                "entry/entries from catalog/tool-catalog.csv."
            )

    grouped = group_entries_by_category(entries)

    changed_files: List[Path] = []
    for slug, cat_entries in grouped.items():
        md_path = catalog_dir / f"{slug}.md"
        table_block = render_table(cat_entries)
        updated_content = update_category_markdown(md_path, slug, table_block)

        previous_content = (
            md_path.read_text(encoding="utf-8") if md_path.exists() else ""
        )
        if updated_content != previous_content:
            changed_files.append(md_path)
            if not check_only:
                md_path.parent.mkdir(parents=True, exist_ok=True)
                md_path.write_text(updated_content, encoding="utf-8")

        print(
            f"[OK] {slug:<30} | {len(cat_entries):>2} public tools"
            f"{' (updated)' if md_path in changed_files else ' (unchanged)'}"
        )

    print(
        f"\nValidated {len(entries)} public catalog entries across "
        f"{len(CATEGORY_METADATA)} official categories."
    )

    if snapshot and not check_only:
        target_history_dir = history_dir or (catalog_dir / "history")
        saved_snapshot = archive_csv_snapshot(csv_path, target_history_dir)
        if saved_snapshot:
            print(f"[OK] Archived rollback snapshot -> {saved_snapshot}")
        else:
            print("[OK] Rollback snapshot unchanged (matches latest history file).")

    if check_only and changed_files:
        print(
            "Out-of-sync category files detected:\n"
            + "\n".join(f" - {path}" for path in changed_files),
            file=sys.stderr,
        )
        return 1

    return 0

def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Validate catalog/tool-catalog.csv and synchronize the 9 category "
            "Markdown pages."
        )
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=Path("catalog/tool-catalog.csv"),
        help="Path to the 6-column tool-catalog.csv file.",
    )
    parser.add_argument(
        "--catalog-dir",
        type=Path,
        default=Path("catalog"),
        help="Directory containing the 9 category Markdown files.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify files are up to date without writing changes (CI mode).",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="Archive a dated rollback snapshot to catalog/history/ if tool-catalog.csv changed.",
    )
    parser.add_argument(
        "--history-dir",
        type=Path,
        default=Path("catalog/history"),
        help="Directory for dated rollback snapshots of tool-catalog.csv.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point with clean error reporting for local runs and GitHub Actions."""
    args = parse_args(argv)
    try:
        return sync_all_categories(
            csv_path=args.csv,
            catalog_dir=args.catalog_dir,
            check_only=args.check,
            snapshot=args.snapshot,
            history_dir=args.history_dir,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] Catalog sync failed: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - defensive fallback
        print(f"[ERROR] Unexpected error during catalog sync: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
