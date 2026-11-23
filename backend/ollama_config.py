from typing import Annotated

from pydantic import AfterValidator, AnyHttpUrl

DEFAULT_OLLAMA_ORIGIN = AnyHttpUrl("http://127.0.0.1:11434")


def _validate_loopback_origin(url: AnyHttpUrl) -> AnyHttpUrl:
    if (
        url.host not in {"127.0.0.1", "localhost", "[::1]"}
        or url.username is not None
        or url.password is not None
        or url.path not in {None, "/"}
        or url.query is not None
        or url.fragment is not None
    ):
        raise ValueError("Ollama URL must be a loopback origin")
    return url


LoopbackOllamaOrigin = Annotated[AnyHttpUrl, AfterValidator(_validate_loopback_origin)]
