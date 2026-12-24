from __future__ import annotations

from .permissions import Permission

_PERMISSION_CODES = {"missing_permission", "missing_permissions", "missing_read_permission", "invalid_permissions", "verification_required"}


class NookupError(Exception):
    """Every error raised by this module."""

    code: str | None = None
    """The code of an API error, for example "group_not_found". None for the other errors."""

    @property
    def _is_permission(self) -> bool:
        # A permission is missing, in the code or in the portal: the bot stops rather than work halfway.
        return self.code in _PERMISSION_CODES


class ApiError(NookupError):
    """Nookup refused the request. `code` is stable and listed in the documentation; `message` explains it in English."""

    def __init__(self, code: str, message: str, status: int = 0, retry_after: float | None = None, request_id: str | None = None):
        super().__init__(f"{message} ({code}, HTTP {status})" + (f" [request {request_id}]" if request_id else ""))
        self.code, self.message, self.status, self.retry_after, self.request_id = code, message, status, retry_after, request_id

    @classmethod
    def _read(cls, status: int, body: object) -> ApiError:
        e = body.get("error") if isinstance(body, dict) else None
        if not isinstance(e, dict) or not isinstance(e.get("code"), str):
            return cls("unavailable", "Nookup is unavailable for now.", status)
        return cls(e["code"], str(e.get("message", "")), status, e.get("retry_after"), e.get("request_id"))


class NetworkError(NookupError):
    """Nookup could not be reached."""

    def __init__(self, reason: str):
        super().__init__(f"Nookup could not be reached: {reason}")


class ConfigError(NookupError):
    """Something is missing or wrong in the bot's setup, such as the token."""


class MediaError(NookupError):
    """A sound or a video could not be read or sent."""


class CallClosed(NookupError):
    """The call is over, or the bot has left it."""

    def __init__(self) -> None:
        super().__init__("The call is over, or the bot has left it.")


class NotRoomManager(NookupError):
    """The room chief has not allowed this bot to manage the room."""

    def __init__(self) -> None:
        super().__init__("The room chief has not allowed this bot to manage the room.")


class MissingPermission(NookupError):
    """The code uses something it has not declared with `Bot.permissions`."""

    def __init__(self, permission: Permission):
        super().__init__(f"This bot uses the \"{permission}\" permission without declaring it. Add Permission.{permission.name} to bot.permissions(...) in your code, and turn it on in the developer portal.")
        self.permission = permission

    @property
    def _is_permission(self) -> bool:
        return True
