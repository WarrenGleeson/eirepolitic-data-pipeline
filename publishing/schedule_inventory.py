from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from botocore.exceptions import ClientError

from publishing.dynamodb_ledger import DynamoDBPublicationLedger
from publishing.scheduler import EventBridgePublicationScheduler, SchedulerTarget


@dataclass(frozen=True)
class ScheduledPublicationInventoryItem:
    publication_id: str
    publication_version: int
    project_id: str
    period: str
    scheduled_local: str
    timezone: str
    scheduled_at_utc: str
    schedule_name: str
    scheduler_state: str
    scheduler_matches_ledger: bool


def list_upcoming_scheduled_publications(
    *,
    table: Any,
    scheduler_client: Any,
    scheduler_target: SchedulerTarget,
    now_utc: str | None = None,
) -> tuple[ScheduledPublicationInventoryItem, ...]:
    """Keep approval slot selection limited to now and future posts."""
    now = now_utc or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return _list_scheduled_publications(
        table=table, scheduler_client=scheduler_client, scheduler_target=scheduler_target,
        minimum_scheduled_at_utc=now,
    )


def list_scheduled_publications(
    *,
    table: Any,
    scheduler_client: Any,
    scheduler_target: SchedulerTarget,
) -> tuple[ScheduledPublicationInventoryItem, ...]:
    """Read all scheduled-state records, including overdue records requiring reconciliation."""
    return _list_scheduled_publications(
        table=table, scheduler_client=scheduler_client, scheduler_target=scheduler_target,
    )


def _list_scheduled_publications(
    *,
    table: Any,
    scheduler_client: Any,
    scheduler_target: SchedulerTarget,
    minimum_scheduled_at_utc: str | None = None,
) -> tuple[ScheduledPublicationInventoryItem, ...]:
    ledger = DynamoDBPublicationLedger(table)
    scheduler = EventBridgePublicationScheduler(scheduler_client, scheduler_target)

    records = [
        record
        for record in ledger.list_by_state("scheduled")
        if record.schedule is not None
        and (minimum_scheduled_at_utc is None or record.schedule.scheduled_at_utc >= minimum_scheduled_at_utc)
    ]
    records.sort(key=lambda record: record.schedule.scheduled_at_utc if record.schedule is not None else "")

    items: list[ScheduledPublicationInventoryItem] = []
    for record in records:
        assert record.schedule is not None
        schedule_name = scheduler.schedule_name(record.schedule)
        try:
            live = scheduler_client.get_schedule(Name=schedule_name, GroupName=scheduler.group_name)
            scheduler_state = str(live.get("State", "UNKNOWN"))
            scheduler_matches = scheduler.verify(record.schedule)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
                raise
            scheduler_state = "MISSING"
            scheduler_matches = False

        items.append(
            ScheduledPublicationInventoryItem(
                publication_id=record.request.publication_id,
                publication_version=record.request.publication_version,
                project_id=record.request.project_id,
                period=record.request.period,
                scheduled_local=record.schedule.scheduled_local,
                timezone=record.schedule.timezone,
                scheduled_at_utc=record.schedule.scheduled_at_utc,
                schedule_name=schedule_name,
                scheduler_state=scheduler_state,
                scheduler_matches_ledger=scheduler_matches,
            )
        )

    return tuple(items)
