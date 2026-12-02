"""Local Apple Mail API. No direct database access."""
from .api import Mail, MailError

__all__ = ["Mail", "MailError"]
