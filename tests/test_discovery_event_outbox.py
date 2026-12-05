from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from careeros_job.adapters.postgresql.discovery import (
    DiscoveryOutboxRow,
    SqlAlchemyDiscoveryRepository,
)
from careeros_job.adapters.postgresql.discovery_event_outbox import SqlAlchemyDiscoveryEventOutbox
from careeros_job.adapters.postgresql.engine import create_database_engine
from careeros_job.adapters.postgresql.repository import Base
from careeros_job.application.discovery import (
    DiscoveredVersionEvent,
    DiscoveredVersionEventItem,
    PublishNextDiscoveryEvent,
)
from careeros_job.domain.opportunity import OpportunityOwner


class UnconfirmedDelivery(Exception):
    pass


class RecordingPublisher:
    def __init__(self) -> None:
        self.fail = True
        self.deliveries: list[DiscoveredVersionEventItem] = []

    def publish(self, event: DiscoveredVersionEventItem) -> None:
        self.deliveries.append(event)
        if self.fail:
            raise UnconfirmedDelivery


def test_retry_retains_the_original_event_and_feed_after_broker_confirmation() -> None:
    engine = create_database_engine("sqlite://")
    Base.metadata.create_all(engine)
    owner = OpportunityOwner(tenant_id=uuid4(), account_id=uuid4())
    occurred = datetime(2026, 12, 1, tzinfo=UTC)
    with Session(engine) as session, session.begin():
        for position in (1, 2):
            event = DiscoveredVersionEvent(
                event_id=uuid4(),
                occurred_at=occurred - timedelta(seconds=position),
                correlation_id=str(uuid4()),
                account_id=owner.account_id,
                tenant_id=owner.tenant_id,
                criteria_version_id=uuid4(),
                opportunity_id=uuid4(),
                opportunity_version=1,
                source_id="greenhouse:synthetic",
                source_external_id="synthetic-job",
            )
            session.add(
                DiscoveryOutboxRow(
                    event_id=event.event_id,
                    tenant_id=str(owner.tenant_id),
                    account_id=str(owner.account_id),
                    position=position,
                    event_type=event.event_type,
                    schema_version=event.schema_version,
                    correlation_id=event.correlation_id,
                    payload=event.model_dump(mode="json", by_alias=True),
                    occurred_at=event.occurred_at,
                )
            )

    publisher = RecordingPublisher()
    worker = PublishNextDiscoveryEvent(SqlAlchemyDiscoveryEventOutbox(engine), publisher)
    reader = SqlAlchemyDiscoveryRepository(engine)
    original = reader.list_discovered_versions(owner, after=0, limit=10)

    with pytest.raises(UnconfirmedDelivery):
        worker.execute()
    with Session(engine) as session:
        assert session.scalars(select(DiscoveryOutboxRow.published_at)).all() == [None, None]

    publisher.fail = False
    assert worker.execute()
    assert worker.execute()
    assert not worker.execute()
    assert publisher.deliveries == [original[0], *original]
    assert reader.list_discovered_versions(owner, after=0, limit=10) == original
    with Session(engine) as session:
        assert all(session.scalars(select(DiscoveryOutboxRow.published_at)))
