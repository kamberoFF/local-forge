import aio_pika
from aio_pika.abc import AbstractChannel, AbstractConnection, TimeoutType

from document_settings import BrokerSettings


class _BrokerConnection(aio_pika.Connection):
    async def connect(self, timeout: TimeoutType = None) -> None:
        try:
            await super().connect(timeout=timeout)
        except BaseException:
            # A failed handshake never reaches the caller's connection context.
            await self.close()
            raise


async def connect_broker(settings: BrokerSettings) -> AbstractConnection:
    return await aio_pika.connect(
        host=settings.rabbitmq_host,
        port=settings.rabbitmq_port,
        virtualhost=settings.rabbitmq_vhost,
        login=settings.rabbitmq_user,
        password=settings.rabbitmq_password.get_secret_value(),
        heartbeat=30,
        timeout=10,
        connection_class=_BrokerConnection,
    )


async def publish_message(
    channel: AbstractChannel, queue: str, body: bytes, message_id: str | None = None
) -> None:
    await channel.default_exchange.publish(
        aio_pika.Message(
            body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=message_id,
        ),
        routing_key=queue,
        mandatory=True,
        timeout=10,
    )
