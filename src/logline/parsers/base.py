"""Parser plugin API.

Parsers are pure and synchronous: raw message in, samples out. They may raise any
exception on bad input — the runtime counts it as a parse error for that source
and carries on (NF-03). Raw data is already on disk before a parser sees it.
"""

from abc import ABC, abstractmethod
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from logline.core.model import RawMessage, Sample


class ParseError(ValueError):
    pass


class ParserOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Parser(ABC):
    name: ClassVar[str]
    Options: ClassVar[type[ParserOptions]] = ParserOptions

    def __init__(self, source: str, options: ParserOptions) -> None:
        self.source = source
        self.options = options

    @abstractmethod
    def parse(self, msg: RawMessage) -> list[Sample]:
        """Return zero or more samples; raise on malformed input."""
