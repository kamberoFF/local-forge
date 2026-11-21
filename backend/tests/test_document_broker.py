import subprocess
import sys
from pathlib import Path
from textwrap import dedent


def test_refused_broker_connection_is_closed_before_leaving_its_loop():
    reproduce = dedent("""\
        import asyncio
        import gc
        import warnings

        from aio_pika.exceptions import AMQPError

        from document_broker import connect_broker
        from document_settings import BrokerSettings

        async def verify():
            with warnings.catch_warnings(record=True) as observed:
                warnings.simplefilter("always")
                try:
                    await connect_broker(
                        BrokerSettings(
                            rabbitmq_host="127.0.0.1",
                            rabbitmq_port=1,
                            rabbitmq_password="local-test",
                        )
                    )
                except (AMQPError, OSError):
                    pass
                else:
                    raise AssertionError("Expected the broker to refuse the connection")
                # The connection may be finalized off its event loop.
                await asyncio.to_thread(gc.collect)
            assert not [str(warning.message) for warning in observed], observed

        asyncio.run(verify())
        """)
    result = subprocess.run(
        [sys.executable, "-c", reproduce],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
