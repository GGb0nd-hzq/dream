
from __future__ import annotations

from typing import Any

class DreamError(Exception):
    pass

class NetworkError(DreamError):
    pass

class ApiError(DreamError):

    def __init__(
        self,
        message: str,
        code: int | str | None = None,
        data: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data

    def __str__(self) -> str:
        base = super().__str__()
        return f"[{self.code}] {base}" if self.code is not None else base

class AuthError(ApiError):
    pass

class SessionExpired(AuthError):
    pass

class QrLoginAborted(AuthError):
    pass

class NotLiveError(DreamError):
    pass

class DynamicCodeRequiredError(DreamError):
    pass

class CaptchaRequiredError(DreamError):
    pass

class SubmissionClosedError(DreamError):
    pass

class UploadLimitError(DreamError):
    pass

class KeystoreError(DreamError):
    pass
