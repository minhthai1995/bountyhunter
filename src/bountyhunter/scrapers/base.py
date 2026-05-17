from abc import ABC, abstractmethod
from collections.abc import Iterator

from ..models import Bounty


class BaseScraper(ABC):
    name: str = "base"

    @abstractmethod
    def fetch(self) -> Iterator[Bounty]:
        """Yield Bounty objects. Implementations should handle pagination & rate limits."""
        raise NotImplementedError
