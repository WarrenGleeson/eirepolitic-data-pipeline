# Operational recovery audit — 2026-12-22

Status: active recovery, not a completed cutover. Scope: current main, GitHub Actions since 2026-10-01, the production Oireachtas pointer and Instagram publication inventory. Treat AWS and source data as authoritative for live state; successful workflow conclusions alone do not prove external publication or row-level freshness.

## Regular refreshes

| Workflow | Intended cadence | Observed October–December |
|---|---|---|
| Oireachtas Refresh Validation Orchestrator | Weekly Sunday; monthly first; yearly January 2 | 13 successive successes after startup failures on October 1 and 4; sampled recent jobs completed refresh, validation, and promotion. December 20 production pointer confirmed batch `scheduled-weekly-50627711140-1`. |
| Monthly Extract (legacy XML/CSV/member outputs) | Monthly | October, November, December runs succeeded. Check legacy consumers before decommissioning or changing. |
| Irish Polling Indicator ingestion | Daily, reuse gate | 82 successful runs in the review window; latest December 22 ingest job actually ran. Live S3 manifest was updated December 22 and reports 780 raw poll rows, latest poll date December 6. The manifest identifies source reuse/license status as unconfirmed; maintain existing reuse gate and verify publication rights. |
| Director catalogue drift check | Daily, plus CI | Failing. Inventory had 148 entries vs 162 registered workflows; only 89 workflow files are on main. Historical registered entries are not runnable main workflows. Regenerated inventory from the complete live API listing. |

Weekly refreshes use a 35-day overlap, so the October missed week should be covered by the October 11 successful run, subject to data checks. The missed October 1 monthly legislation refresh is not fully covered by the next monthly window (previous month plus seven days); check complete September bill coverage before any targeted candidate backfill.

The older weekly/monthly/yearly Oireachtas refresh workflows are manual entry points; the orchestrator now owns the production cron schedule. Its weekly path runs speech issue classification and its first weekly run each month invokes the recurring party speech review. Avoid overlapping manual production promotions. Live EventBridge rule `eirepolitic-instagram-insights-daily` is disabled (daily 03:15 UTC when enabled); inspect prior collector failures and validate before enabling. Actual Insights S3 freshness and legacy output completeness remain to be checked.

## Content series and backlog

| Series | Classification | Current status / next action |
|---|---|---|
| Monthly Party Speech Breakdown | Reusable, automated generation; 11 party carousels per approved batch | September, October and November data periods need reconciliation. September shows published ledger records; first-week November and December generation jobs succeeded (runs 41313008481 and 47670130824, review artifacts available). October and November data-period publication is not evidenced in the ledger. Verify exact review packages, approval and email delivery; obtain fresh approval if expired. |
| IPI polling carousel | Reusable, on demand | Latest polling render activity on other branches in October may have been reused for unrelated renders; no automatic poll-change trigger or evidence of recent polling publication. Compare actual distinct upstream poll releases against archived/published content. |
| Bill tracker enacted | Reusable template for finite, content-specific batches | Two published October 2–3. Not automatically a monthly obligation; future bills require current authoritative source and refreshed content. |
| Bill tracker first/second/third stages | Reusable candidate with branch/session-dependent implementations | Second-stage batch mostly published Oct–Nov; one overdue record in ledger. First/third stage render work occurred on branches in October. Catalog approved vs unpublished items, verify unique bill/stage identity and promote reusable adapters to main only after QA. |
| Recorded voting participation (TDs, parties, constituencies) | Reusable candidate; currently session-specific scheduler | October failures followed by October 25 successful scheduling and November 7 TD recovery. Compare execution records and provider media rather than rerunning old schedules. |
| Monthly parliamentary-question overview | Reusable candidate; branch render seen October 9 | Verify reviewed assets and period logic; no recurring production workflow confirmed. |
| Ridiculous sentences weekly | Experimental/manual dataset generation | Last workflow run April; defaults are a historical test week. Not safe to schedule as-is; no repeatable approved post contract confirmed. |
| Constituency/member profile; polling snapshot; close parliamentary votes | Campaigns, test or predecessor paths | Review briefs and completed references, decide which can become reusable. No automatic cadence inferred. Bannerbear/Placid visual test paths are superseded for new generic production work. |

Current main contains three registered factory projects in `instagram/projects/*/project.yml`. Do not infer that every historical campaign is due monthly. Review `director/semantics.md`, source attribution and visual QA before rendering content.

## Publishing and approval

As of December 22 the publication ledger scan showed 46 published, 71 cancelled and three overdue scheduled control records. The latest scheduled-time published ledger record was November 8; no upcoming live EventBridge jobs were returned. Ledger state is not independent verification of Instagram media. The three overdue records (two TD voting records and one second-stage Bill tracker record) need reconciliation against durable execution attempts and provider media; never blindly repost.

The standard publisher failed October 9 in preparation, followed by two successful branch-based standard publish runs on the same date. Determine exact inputs/log error before declaring root cause. Other October recorded voting dispatches failed before a later successful dispatch and TD recovery.

The standard publisher passed a live Meta-connected and publishing-enabled health check on December 22 (run 51114250789). Production email approval backend code currently only supports the party speech project. Review tokens have a 14-day expiry. The live approval Lambda is Active/Successful, last modified October 17. The S3 `latest/party_issue_monthly_profile_v2/` approval-registry prefix contained no objects; the review email code only registers a token when the approval domain is configured. SES reported no active receipt rule set and no registered domain identities in us-east-2. Verify domain, SES receiving deployment, email delivery and DNS before changing configuration. The missing registry and inactive receipt path prevent confirming automated email approval end to end. Preserve exact fingerprint, immutable assets, human approval and collision checks.

## Recovery sequence

1. Close catalogue drift, expose overdue records in read-only inventory; validate with tests and the existing workflow.
2. Verify current physical data freshness, recent expected cron windows, approval delivery and receipt infrastructure, publisher health, and Instagram Insights collection.
3. Reconcile overdue and failed publication attempts against actual provider media, including the recovered TD series; do not mutate the ledger without evidence.
4. Build a durable content-series registry with due periods, source-readiness gates, existing approved artifacts, artifact QA, review state, publication state and deduplication keys.
5. Recover missing completed periods in order, send exact rendered packages for human approval, and reserve future calendar slots only after approval. Never backdate or automatically post unapproved backlog.
6. Extend reusable post generation from the current approved factory, targeting one approved post per calendar day. Add polling-change detection, reusable voting and bill content, and additional verified data-driven series. Build lead-time and coverage monitoring using the existing ledger, Scheduler, approval system and AWS infrastructure, not a parallel publisher.

Sources: current `main` workflow YAML, Actions history and artifacts, the S3 production pointer (read via High Director), the DynamoDB publication ledger (read-only projection) and EventBridge group inventory (read-only). No secrets or review links captured. No runtime resources were changed during inspection. PR #226 catalogue check and branch read-only schedule inventory passed; publishing foundation CI initially stopped at CloudFormation lint (exit 4). After moving tests before lint, all focused publication tests passed. The remaining CloudFormation lint warning (W3005) was a redundant DependsOn on the receipt rule set, already enforced by Ref; removed only the redundant declaration without deploying infrastructure. Keep lint failures visible.
