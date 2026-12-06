# Candidate Discovery & Catalog Link Audit — 2026-12-06

## Run record

- Workflow: [Discover New Product Candidates (Human-Reviewed)](https://github.com/HyVoid/business-decision-toolbox/actions/runs/47588896737/attempts/1)
- Run ID: `47588896737`
- Job ID: `145890373015`
- Trigger: `workflow_dispatch`
- Result: `success`
- Completed: 2026-12-06 00:39 UTC (08:39 Asia/Taipei)
- Scanned: 68 public, non-fork repositories
- Official catalog: 73 GitHub repository entries
- Newly discovered candidates: 0
- Candidates promoted to indexed: 0
- Candidates awaiting review at scan time: 2
- Catalog link alerts: 7

## Candidate review disposition

| Candidate | Review outcome | Reason |
| :--- | :--- | :--- |
| [landlord-property-tracker-excel](https://github.com/HyVoid/landlord-property-tracker-excel) | `ignored` | Substantial overlap with the existing [Rental Property Operations & Vacancy Tracker](https://github.com/HyVoid/rental-property-management-excel-template). The smaller 5–20-unit audience and added compliance/tenant-communication features do not establish a sufficiently distinct catalog-level decision problem. |
| [Membership-Engagement-Analytics-Workspace](https://github.com/HyVoid/Membership-Engagement-Analytics-Workspace) | `ignored` | Nonprofit, association, and community membership lifecycle analytics has no accurate home in the current nine product categories. It should not be forced into Marketing & Media Analytics or Workforce & Capacity. |

Both candidate repositories were confirmed private during manual review. Their records remain in `catalog/candidate-queue.csv` with the review rationale; neither was added to `catalog/tool-catalog.csv`.

## Catalog link alerts — visibility confirmed

The workflow reported seven `missing_or_private` alerts. Follow-up repository metadata checks confirmed that all seven repositories are currently **private** and **not archived**. These are visibility/accessibility issues, not evidence that the repositories were deleted.

| Catalog entry | Repository | Current visibility |
| :--- | :--- | :--- |
| Café Audit | [Caf-audit-tool-for-efficient-reviews](https://github.com/HyVoid/Caf-audit-tool-for-efficient-reviews) | Private |
| Flora Pastry & Coffee Shop | [Flora-Pastry-Coffee-Shop-Operating-Control-System](https://github.com/HyVoid/Flora-Pastry-Coffee-Shop-Operating-Control-System) | Private |
| Marketing Audit | [Marketing-Audit-Decision-Console](https://github.com/HyVoid/Marketing-Audit-Decision-Console) | Private |
| Shopify & 3PL Inventory Reconciliation Tool | [multi-node-inventory-reconciliation](https://github.com/HyVoid/multi-node-inventory-reconciliation) | Private |
| Paid Media Data Hub | [Paid-Media-Data-Hub](https://github.com/HyVoid/Paid-Media-Data-Hub) | Private |
| Personal & Business Budget Manager | [Personal-Business-Dual-Track-Budget-Manager](https://github.com/HyVoid/Personal-Business-Dual-Track-Budget-Manager) | Private |
| Reckon IIF Converter | [Reckon-IIF-Converter](https://github.com/HyVoid/Reckon-IIF-Converter) | Private |

**Handling:** Keep the seven records in the formal catalog for now. Do not automatically remove or rewrite them based on a 404 response: repository privacy may be temporary or intentional. However, public visitors cannot open these links while the repositories remain private, so the catalog's public accessibility is currently reduced.

## Files changed / not changed

- Updated `catalog/candidate-queue.csv`: both pending candidates now have a final `ignored` review disposition and documented reasons.
- Did not modify `catalog/tool-catalog.csv`: no new public candidate qualified for formal inclusion.
- Did not modify the nine category pages: there were no catalog additions to sync.
- Did not remove the seven private repositories from the official catalog.

## Final state

The two-candidate review queue is cleared. The next catalog maintenance item is the visibility decision for the seven existing catalog repositories listed above.


## Follow-up — public-only catalog policy (2026-12-06)

The initial handling decision above was superseded after the directory visibility rule was implemented.

- The seven repositories confirmed as non-public were removed automatically from the active `catalog/tool-catalog.csv` and all nine generated category pages.
- The active catalog now contains **67 entries**, down from 74. The seven removed repository URLs no longer appear in the active catalog or category pages.
- Six removed repositories that already had candidate-queue records are now marked `not_public`. The remaining removed repository had no queue record; if it becomes public again, candidate discovery will add it as `pending_review`.
- Repositories that become public again are routed to `pending_review` and must pass human review before being re-added.
- The current rollback snapshot, `catalog/history/tool-catalog-2026-12-06.csv`, contains the 67-entry public-only catalog.
- Earlier dated snapshots remain unchanged as historical audit records. They are not used to generate the active directory.

The rule is enforced by `scripts/sync_catalog.py`, coordinated by `.github/workflows/sync-catalog.yml`, with queue reconciliation triggered after successful catalog synchronization by `.github/workflows/candidate-discovery.yml`.
