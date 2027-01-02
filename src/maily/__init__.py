"""Local Apple Mail and Calendar API. No direct database access."""
from .api import Mail, MailError
from .calendar import Calendar, CalendarError

__all__ = ["Mail", "MailError", "Calendar", "CalendarError"]