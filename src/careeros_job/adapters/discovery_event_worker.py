"""Composition root for the independently started Job event publisher."""

import logging
import signal
from threading import Event

import pika
from pika.adapters.blocking_connection import BlockingChannel
from pika.exceptions import AMQPError
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import SettingsConfigDict
from sqlalchemy.exc import SQLAlchemyError

from careeros_job.adapters.postgresql.discovery_event_outbox import SqlAlchemyDiscoveryEventOutbox
from careeros_job.adapters.postgresql.engine import create_database_engine
from careeros_job.adapters.postgresql.migrations.runner import (
    DatabaseSettings,
    PostgresMigrationRunner,
)
from careeros_job.application.discovery import DiscoveredVersionEventItem, PublishNextDiscoveryEvent

LOGGER = logging.getLogger("careeros_job.discovery_event_worker")


class Settings(DatabaseSettings):
    model_config = SettingsConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)

    job_rabbitmq_url: SecretStr = Field(min_length=1)
    job_rabbitmq_exchange: str = Field(default="careeros.job", min_length=1, max_length=255)

    @field_validator("job_rabbitmq_url")
    @classmethod
    def validate_amqp_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(("amqp://", "amqps://")):
            raise ValueError("the Job publisher requires an AMQP URL")
        return value


class RabbitMqDiscoveryEventPublisher:
    def __init__(self, url: str, exchange: str) -> None:
        self._settings = pika.URLParameters(url)
        self._settings.socket_timeout = 5
        self._settings.stack_timeout = 10
        self._settings.blocked_connection_timeout = 10
        self._exchange = exchange
        self._connection: pika.BlockingConnection | None = None
        self._channel: BlockingChannel | None = None

    def publish(self, delivery: DiscoveredVersionEventItem) -> None:
        if self._connection is None:
            self._connection = pika.BlockingConnection(self._settings)
            self._channel = self._connection.channel()
            self._channel.confirm_delivery()
        channel = self._channel
        if channel is None:
            raise RuntimeError("publisher channel was not opened")
        event = delivery.event
        channel.basic_publish(
            exchange=self._exchange,
            routing_key=event.event_type,
            mandatory=True,
            body=event.model_dump_json(by_alias=True).encode(),
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,
                message_id=str(event.event_id),
                correlation_id=event.correlation_id,
                type=event.event_type,
                headers={"careeros-position": delivery.position},
            ),
        )
        LOGGER.info(
            "job_discovery_event_confirmed",
            extra={"event_id": str(event.event_id), "correlation_id": event.correlation_id},
        )

    def check_connection(self) -> None:
        if self._connection is not None:
            self._connection.process_data_events(time_limit=0)

    def close(self) -> None:
        connection, self._connection = self._connection, None
        self._channel = None
        if connection is not None and connection.is_open:
            try:
                connection.close()
            except AMQPError:
                LOGGER.info("job_publisher_connection_closed")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())
    try:
        if not PostgresMigrationRunner(engine).inspect().is_complete:
            raise RuntimeError("Apply Job migrations before starting the event publisher.")
        stop = Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        publisher = RabbitMqDiscoveryEventPublisher(
            settings.job_rabbitmq_url.get_secret_value(), settings.job_rabbitmq_exchange
        )
        work = PublishNextDiscoveryEvent(SqlAlchemyDiscoveryEventOutbox(engine), publisher)
        try:
            while not stop.is_set():
                try:
                    if not work.execute():
                        publisher.check_connection()
                        stop.wait(1)
                except (AMQPError, SQLAlchemyError, OSError):
                    LOGGER.warning("job_event_delivery_retry")
                    publisher.close()
                    stop.wait(5)
        finally:
            publisher.close()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
