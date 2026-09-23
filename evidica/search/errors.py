"""Typed provider failures.

Search orchestration can mark a provider run as failed/partial without
mistaking configuration, throttling, transport, and malformed-payload failures
for a legitimate zero-result search.
"""
from __future__ import annotations

from typing import Optional


class ProviderError(RuntimeError):
    code = "provider_error"

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.retryable = retryable
        self.status_code = status_code

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "status_code": self.status_code,
        }


class UnknownProviderError(ProviderError):
    code = "unknown_provider"


class ProviderNotConfiguredError(ProviderError):
    code = "not_configured"


class ProviderQueryError(ProviderError):
    code = "invalid_query"


class ProviderTransportError(ProviderError):
    code = "transport_error"


class ProviderHTTPError(ProviderError):
    code = "http_error"


class ProviderRateLimitError(ProviderHTTPError):
    code = "rate_limited"

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        retry_after: Optional[float] = None,
        status_code: int = 429,
    ) -> None:
        super().__init__(
            provider,
            message,
            retryable=True,
            status_code=status_code,
        )
        self.retry_after = retry_after

    def to_dict(self) -> dict:
        value = super().to_dict()
        value["retry_after"] = self.retry_after
        return value


class ProviderResponseError(ProviderError):
    code = "invalid_response"
