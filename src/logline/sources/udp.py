"""UDP listener — unicast, broadcast (NMEA multiplexers, Wi-Fi gateways) and multicast."""

import asyncio
import logging
import socket
import struct
from typing import Any

from pydantic import Field

from logline.sources.base import EmitFn, Source, SourceOptions

log = logging.getLogger(__name__)


class UdpOptions(SourceOptions):
    port: int = Field(ge=1, le=65535)
    host: str = "0.0.0.0"
    multicast_group: str | None = None
    multicast_interface: str = "0.0.0.0"


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, source: "UdpSource") -> None:
        self.source = source
        self.lost: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: tuple[str | object, int]) -> None:
        self.source.on_datagram(data, f"{addr[0]}:{addr[1]}")

    def error_received(self, exc: Exception) -> None:
        log.warning("udp source %s: %s", self.source.name, exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if not self.lost.done():
            self.lost.set_exception(exc or ConnectionError("socket closed"))


class UdpSource(Source):
    """Listen for UDP datagrams (unicast, broadcast or multicast). One datagram = one message."""

    kind = "udp"
    Options = UdpOptions
    options: UdpOptions

    MAX_SENDERS = 20

    def __init__(self, name: str, options: SourceOptions, emit: EmitFn) -> None:
        super().__init__(name, options, emit)
        self._listening: str | None = None
        # Who is sending to us — the first thing to check when data looks wrong.
        self._senders: dict[str, int] = {}
        self._last_sender: str | None = None

    def on_datagram(self, data: bytes, sender: str) -> None:
        self._last_sender = sender
        if sender in self._senders or len(self._senders) < self.MAX_SENDERS:
            self._senders[sender] = self._senders.get(sender, 0) + 1
        self.emit(data)

    def status(self) -> dict[str, Any]:
        o = self.options
        return {
            "listening": self._listening,
            "multicast_group": o.multicast_group,
            "last_sender": self._last_sender,
            "senders": dict(self._senders),
        }

    def _socket(self) -> socket.socket:
        o = self.options
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            # Several programs on the same host may listen to the same broadcast.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind((o.host, o.port))
            if o.multicast_group:
                mreq = struct.pack(
                    "4s4s",
                    socket.inet_aton(o.multicast_group),
                    socket.inet_aton(o.multicast_interface),
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        return sock

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        protocol = _Protocol(self)
        transport, _ = await loop.create_datagram_endpoint(lambda: protocol, sock=self._socket())
        self._listening = f"{self.options.host}:{self.options.port}"
        try:
            await protocol.lost
        finally:
            self._listening = None
            transport.close()
