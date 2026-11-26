import anyio
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send


class DisconnectResponse(StreamingResponse):
    async def respond(self, scope: Scope, receive: Receive, send: Send) -> None:
        raise NotImplementedError

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # ASGI 2.4 write errors cannot detect disconnect while waiting for Ollama.
        async with anyio.create_task_group() as tasks:

            async def stream() -> None:
                try:
                    await self.respond(scope, receive, send)
                except OSError:
                    pass
                finally:
                    tasks.cancel_scope.cancel()

            tasks.start_soon(stream)
            await self.listen_for_disconnect(receive)
            tasks.cancel_scope.cancel()
