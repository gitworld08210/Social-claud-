"""Client-side configuration constants.

These values are deliberately centralized so that limits (such as the legacy
post text limit) are configurable in one place rather than hard-coded across
the domain layer.
"""

from __future__ import annotations

from dataclasses import dataclass

# Legacy-style post text limit. Configurable; defaults to the classic 280.
DEFAULT_POST_TEXT_LIMIT: int = 280


@dataclass(frozen=True)
class DomainConfig:
    """Tunable domain rules.

    Attributes:
        post_text_limit: Maximum allowed length of ``Post.text``.
    """

    post_text_limit: int = DEFAULT_POST_TEXT_LIMIT


#: The default configuration used by validation helpers when none is supplied.
DEFAULT_CONFIG = DomainConfig()
