# EirePolitic data pipeline

Collects, validates, transforms and develops Irish political data for EirePolitic's research, infographics and Instagram posts.

## How it works

- **Data:** Oireachtas extraction and validation build immutable batches; a production pointer resolves the current validated dataset. Irish Polling Indicator ingestion maintains polling snapshots.
- **Content:** reusable Instagram projects and approved visual templates generate review packages from validated sources. Generation does not publish.
- **Approval and delivery:** exact approved assets and captions are recorded in the publication ledger; AWS EventBridge Scheduler and Lambda execute Instagram publication.

## Operate and develop

- [Director Pack](DIRECTOR.md) — operational entry point and authoritative state.
- [Director knowledge layer](director/README.md) — workflows, data products, project and design references.
- [Instagram publishing standard](docs/operations/instagram_publishing_standard.md) — review, approval and scheduling contract.
- [December 2026 recovery audit](docs/operations/operational-recovery-audit-2026-12-22.md) — verified state, open failures and recovery sequence.
- [GitHub Actions workflows](.github/workflows/) — actual execution definitions.

Keep the generation and publication boundaries separate. Review source semantics, data lineage and the exact rendered output before approving publication; do not expose credentials or create parallel production mechanisms.
