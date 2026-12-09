"""AIS from the internet over aisstream.io's protocol: by default Open Waters
(openwaters.io, free for personal use, a token from openwaters.io/ais/token/ without an
account). aisstream.io itself shuts down on 31 December 2026 and gives out no new keys;
Open Waters serves the same protocol at its /v0 endpoint, so this works with either.
Settings that still name aisstream.io's address are moved to Open Waters (an aisstream
key does not work there: a new token is needed).

Asks for every vessel in a box around the boat (``radius_nm``) and keeps that box
centred: when the boat has moved a quarter of the radius, it subscribes again around the
new position. Without a fix it uses ``lat``/``lon`` if given (at home, in the marina),
otherwise it waits for one.

Each message (JSON) is emitted as it is; the ``aisstream`` parser turns them into AIS
targets, which join those from the boat's own receiver on the chart. Needs internet
(in port, mobile data, satellite …): with none, the targets age and go. Coverage is
that of the service's shore stations (Open Waters: AISHub and public feeds): good near
coasts, little offshore. Not for collision avoidance: the positions are often a minute old.
"""

import asyncio
import json
import math
from typing import Any

from pydantic import Field, field_validator

from logline import __version__
from logline.sources.base import Source, SourceOptions

URL = "wss://ais.openwaters.io/v0/stream"  # Open Waters, aisstream.io's protocol
OLD_URL = "wss://stream.aisstream.io/v0/stream"  # shut down 31 December 2026
USER_AGENT = f"Logline/{__version__} (chart plotter; personal use)"  # Open Waters asks for one
MESSAGE_TYPES = [
    "PositionReport",
    "StandardClassBPositionReport",
    "ExtendedClassBPositionReport",
    "ShipStaticData",
    "StaticDataReport",
    "AidsToNavigationReport",
]
WAIT_FOR_FIX_S = 5.0
CHECK_EVERY_S = 10.0


class AisStreamOptions(SourceOptions):
    api_key: str = Field(
        default="",
        max_length=2000,  # Open Waters tokens are signed JSON, about 330 characters
        description="your token: free for personal use at openwaters.io/ais/token/ (no account)",
    )
    radius_nm: float = Field(
        default=25.0, ge=1, le=300, description="vessels this far around the boat (nm)"
    )
    lat: float | None = Field(
        default=None, ge=-90, le=90, description="centre when there is no fix (optional)"
    )
    lon: float | None = Field(
        default=None, ge=-180, le=180, description="centre when there is no fix (optional)"
    )
    url: str = Field(default=URL, description="the WebSocket (Open Waters, or aisstream.io's)")
    connect_timeout: float = Field(default=15.0, gt=0)

    @field_validator("api_key")
    @classmethod
    def _clean_key(cls, v: str) -> str:
        """Tokens have no spaces or quotes: copied ones often do (a line break, the
        quotes of an example like websocat's). Removed, so the key works as pasted."""
        return "".join(v.split()).strip("\"'")


def box(lat: float, lon: float, radius_nm: float) -> list[list[float]]:
    """[[south, west], [north, east]] around a position (aisstream's order: lat, lon)."""
    dlat = radius_nm / 60
    dlon = radius_nm / (60 * max(0.05, math.cos(math.radians(lat))))
    return [
        [max(-90.0, lat - dlat), max(-180.0, lon - dlon)],
        [min(90.0, lat + dlat), min(180.0, lon + dlon)],
    ]


def distance_nm(a: tuple[float, float], b: tuple[float, float]) -> float:
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(a[0] - b[0], (a[1] - b[1]) * k) * 60


class AisStreamSource(Source):
    """Live AIS around the boat from the internet (Open Waters, free token). Use with the
    aisstream parser."""

    kind = "aisstream"
    Options = AisStreamOptions
    options: AisStreamOptions

    _state = "starting"
    _centre: tuple[float, float] | None = None
    _messages = 0

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"state": self._state, "messages": self._messages}
        if self._centre:
            out["centre"] = f"{self._centre[0]:.3f}, {self._centre[1]:.3f}"
            out["radius_nm"] = self.options.radius_nm
        return out

    def _where(self) -> tuple[float, float] | None:
        pos = self.boat_position()
        if pos is not None:
            return pos
        o = self.options
        return (o.lat, o.lon) if o.lat is not None and o.lon is not None else None

    async def run(self) -> None:
        if not self.options.api_key.strip():
            self._state = "no API key"
            raise ValueError(
                "no token: get one (free, no account) at openwaters.io/ais/token/, "
                "enter it as api_key in the options"
            )
        while await self._session():  # True: the boat moved, subscribe around it again
            pass
        raise ConnectionError(f"{self._host()} closed the connection")

    def _url(self) -> str:
        """The address; aisstream.io's own one (shut down) becomes Open Waters'."""
        url = self.options.url.strip()
        return URL if url.rstrip("/") == OLD_URL else url

    def _host(self) -> str:
        return self._url().split("/")[2] if "//" in self._url() else self._url()

    async def _session(self) -> bool:
        from websockets.asyncio.client import connect

        while (centre := self._where()) is None:
            self._state = "waiting for the boat's position (or set lat/lon in the options)"
            await asyncio.sleep(WAIT_FOR_FIX_S)
        self._state = "connecting"
        async with connect(
            self._url(),
            open_timeout=self.options.connect_timeout,
            max_size=1024 * 1024,
            user_agent_header=USER_AGENT,
        ) as ws:
            # the server closes the connection unless the subscription comes within 3 s
            await ws.send(
                json.dumps(
                    {
                        "APIKey": self.options.api_key.strip(),
                        "BoundingBoxes": [box(*centre, self.options.radius_nm)],
                        "FilterMessageTypes": MESSAGE_TYPES,
                    }
                )
            )
            self._centre = centre
            self._state = "connected"
            loop = asyncio.get_running_loop()
            next_check = loop.time() + CHECK_EVERY_S
            try:
                while True:
                    try:
                        message = await asyncio.wait_for(ws.recv(), timeout=CHECK_EVERY_S)
                    except TimeoutError:
                        message = None
                    if message is not None:
                        data = message.encode() if isinstance(message, str) else message
                        if data.lstrip().startswith(b'{"error"'):
                            self._state = f"refused: {_error(data)}"
                            raise ConnectionError(f"{self._host()}: {_error(data)}")
                        self._messages += 1
                        self.emit(data)
                    if loop.time() >= next_check:
                        next_check = loop.time() + CHECK_EVERY_S
                        now = self._where()
                        if now and distance_nm(now, centre) > self.options.radius_nm / 4:
                            self._state = "moving the area with the boat"
                            return True
            finally:
                if self._state == "connected":
                    self._state = "disconnected"


def _error(data: bytes) -> str:
    try:
        return str(json.loads(data).get("error"))
    except (ValueError, AttributeError):
        return data[:200].decode(errors="replace")
