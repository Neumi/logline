"""Time helpers. All times in Logline are timezone-aware UTC (requirement TI-01)."""

from datetime import UTC, datetime


def utc_now() -> datetime:
    return datetime.now(UTC)


def isoformat(t: datetime) -> str:
    """Fixed-width ISO 8601 with microseconds and `Z`, so strings sort chronologically."""
    return t.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_iso(s: str) -> datetime:
    """Parse ISO 8601; naive values are taken as UTC."""
    t = datetime.fromisoformat(s)
    return ensure_utc(t)


def ensure_utc(t: datetime) -> datetime:
    if t.tzinfo is None:
        return t.replace(tzinfo=UTC)
    return t.astimezone(UTC)
