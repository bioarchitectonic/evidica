"""Small requests-based HTTP layer with bounded retry semantics."""
from __future__ import annotations

from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping, Optional
import time

import requests

from .errors import (
    ProviderHTTPError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransportError,
)
from .types import RateLimit


@dataclass(frozen=True)
class RequestPolicy:
    timeout: float = 30.0
    max_attempts: int = 3
    backoff_seconds: float = 0.2
    max_backoff_seconds: float = 2.0

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.backoff_seconds < 0 or self.max_backoff_seconds < 0:
            raise ValueError("backoff values must not be negative")


def _float_header(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            delta = parsedate_to_datetime(str(value)).timestamp() - time.time()
            return max(0.0, delta)
        except (TypeError, ValueError, OverflowError):
            return None


def _int_header(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def rate_limit_from_headers(headers: Mapping[str, Any]) -> Optional[RateLimit]:
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    relevant = {
        key: value
        for key, value in lowered.items()
        if any(token in key for token in ("ratelimit", "rate-limit", "retry-after", "budget", "usage", "credit"))
    }
    if not relevant:
        return None
    return RateLimit(
        limit=_int_header(
            lowered.get("x-ratelimit-limit")
            or lowered.get("x-rate-limit-limit")
            or lowered.get("ratelimit-limit")
        ),
        remaining=_int_header(
            lowered.get("x-ratelimit-remaining")
            or lowered.get("x-rate-limit-remaining")
            or lowered.get("ratelimit-remaining")
        ),
        reset=(
            lowered.get("x-ratelimit-reset")
            or lowered.get("x-rate-limit-reset")
            or lowered.get("ratelimit-reset")
        ),
        retry_after=_float_header(lowered.get("retry-after")),
        headers=relevant,
    )


class ProviderHttpClient:
    """Bounded retries for connection failures, 429, and transient 5xx."""

    def __init__(
        self,
        provider: str,
        *,
        session: Optional[requests.Session] = None,
        policy: Optional[RequestPolicy] = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider = provider
        self.session = session or requests.Session()
        self.policy = policy or RequestPolicy()
        self.sleeper = sleeper

    def request(self, method: str, url: str, **kwargs: Any):
        kwargs.setdefault("timeout", self.policy.timeout)
        last_transport_error: Optional[Exception] = None
        for attempt in range(self.policy.max_attempts):
            try:
                response = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                last_transport_error = exc
                if attempt + 1 >= self.policy.max_attempts:
                    raise ProviderTransportError(
                        self.provider,
                        "Request failed after "
                        f"{self.policy.max_attempts} attempt(s) "
                        f"({type(exc).__name__}).",
                        retryable=True,
                    ) from exc
                self.sleeper(self._backoff(attempt))
                continue

            status = int(response.status_code)
            if status == 429:
                retry_after = _float_header(response.headers.get("Retry-After"))
                if attempt + 1 >= self.policy.max_attempts:
                    raise ProviderRateLimitError(
                        self.provider,
                        "Provider rate limit exceeded.",
                        retry_after=retry_after,
                    )
                delay = retry_after if retry_after is not None else self._backoff(attempt)
                self.sleeper(min(delay, self.policy.max_backoff_seconds))
                continue
            if 500 <= status <= 599:
                if attempt + 1 < self.policy.max_attempts:
                    self.sleeper(self._backoff(attempt))
                    continue
                raise ProviderHTTPError(
                    self.provider,
                    f"Provider returned HTTP {status}.",
                    retryable=True,
                    status_code=status,
                )
            if status >= 400:
                raise ProviderHTTPError(
                    self.provider,
                    f"Provider returned HTTP {status}.",
                    retryable=False,
                    status_code=status,
                )
            return response

        raise ProviderTransportError(
            self.provider,
            "Request failed after bounded retries"
            + (f" ({type(last_transport_error).__name__})."
               if last_transport_error else "."),
            retryable=True,
        )

    def get_json(self, url: str, **kwargs: Any) -> tuple[Mapping[str, Any], RateLimit | None]:
        response = self.request("GET", url, **kwargs)
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise ProviderResponseError(
                self.provider,
                "Provider returned malformed JSON.",
            ) from exc
        if not isinstance(payload, Mapping):
            raise ProviderResponseError(
                self.provider,
                "Provider JSON root must be an object.",
            )
        return payload, rate_limit_from_headers(response.headers)

    def get_text(self, url: str, **kwargs: Any) -> tuple[str, RateLimit | None]:
        response = self.request("GET", url, **kwargs)
        return response.text, rate_limit_from_headers(response.headers)

    def _backoff(self, attempt: int) -> float:
        return min(
            self.policy.backoff_seconds * (2 ** attempt),
            self.policy.max_backoff_seconds,
        )
