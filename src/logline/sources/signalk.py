"""Signal K server (signalk-server on a Raspberry Pi, Venus OS, a Cerbo GX, …): the
WebSocket delta stream, ``ws://<host>:3000/signalk/v1/stream``.

Every message from the server (the hello and each delta) is emitted as it is (JSON); the
``signalk`` parser turns the deltas into values. Reconnects via the runtime's restart.
"""

from typing import Any, Literal

from pydantic import Field

from logline.sources.base import Source, SourceOptions


class SignalKOptions(SourceOptions):
    host: str = Field(default="localhost", description="the Signal K server")
    port: int = Field(default=3000, ge=1, le=65535)
    tls: bool = Field(default=False, description="wss:// (a server set up with SSL)")
    subscribe: Literal["self", "all"] = Field(
        default="all", description="all: also the other vessels (AIS) and aids to navigation"
    )
    token: str | None = Field(
        default=None, description="access token, if the server requires a login"
    )
    connect_timeout: float = Field(default=10.0, gt=0)


class SignalKSource(Source):
    """Read the delta stream of a Signal K server. Use with the ``signalk`` parser."""

    kind = "signalk"
    Options = SignalKOptions
    options: SignalKOptions

    _connected = False
    _server: str | None = None

    @property
    def url(self) -> str:
        o = self.options
        scheme = "wss" if o.tls else "ws"
        return f"{scheme}://{o.host}:{o.port}/signalk/v1/stream?subscribe={o.subscribe}"

    def status(self) -> dict[str, Any]:
        return {"url": self.url, "connected": self._connected, "server": self._server}

    async def run(self) -> None:
        from websockets.asyncio.client import connect

        headers = {"Authorization": f"Bearer {self.options.token}"} if self.options.token else None
        async with connect(
            self.url,
            additional_headers=headers,
            open_timeout=self.options.connect_timeout,
            max_size=4 * 1024 * 1024,
        ) as ws:
            self._connected = True
            try:
                async for message in ws:
                    data = message.encode() if isinstance(message, str) else message
                    if self._server is None and b'"self"' in data[:2000]:
                        self._server = _server_name(data)
                    self.emit(data)
            finally:
                self._connected = False
        raise ConnectionError("Signal K server closed the connection")


def _server_name(data: bytes) -> str | None:
    import json

    try:
        hello = json.loads(data)
    except ValueError:
        return None
    if not isinstance(hello, dict) or "self" not in hello:
        return None
    return f"{hello.get('name', 'signalk')} {hello.get('version', '')}".strip()
