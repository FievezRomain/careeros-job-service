"""Claim committed discovery events and preserve each owner's order."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import Engine, select
from sqlalchemy.orm import aliased, sessionmaker

from careeros_job.adapters.postgresql.discovery import DiscoveryOutboxRow
from careeros_job.application.discovery import DiscoveredVersionEvent, DiscoveredVersionEventItem


class SqlAlchemyDiscoveryEventOutbox:
    def __init__(self, engine: Engine) -> None:
        self._sessions = sessionmaker(engine)

    @contextmanager
    def claim(self) -> Iterator[DiscoveredVersionEventItem | None]:
        earlier = aliased(DiscoveryOutboxRow)
        earlier_pending = (
            select(earlier.event_id)
            .where(
                earlier.tenant_id == DiscoveryOutboxRow.tenant_id,
                earlier.account_id == DiscoveryOutboxRow.account_id,
                earlier.position < DiscoveryOutboxRow.position,
                earlier.published_at.is_(None),
            )
            .exists()
        )
        statement = (
            select(DiscoveryOutboxRow)
            .where(DiscoveryOutboxRow.published_at.is_(None), ~earlier_pending)
            .order_by(DiscoveryOutboxRow.occurred_at, DiscoveryOutboxRow.event_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        with self._sessions.begin() as session:
            row = session.scalar(statement)
            if row is None:
                yield None
                return
            yield DiscoveredVersionEventItem(
                position=row.position, event=DiscoveredVersionEvent.model_validate(row.payload)
            )
            row.published_at = datetime.now(UTC)
