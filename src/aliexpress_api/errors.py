"""Errors that the service turns into HTTP status codes."""

from __future__ import annotations


class AliExpressError(Exception):
    """Base error. `status` is the HTTP status the API answers with."""

    status = 502

    def __init__(self, message: str, *, backend: str | None = None):
        super().__init__(message)
        self.message = message
        self.backend = backend


class NotConfigured(AliExpressError):
    """The backend is not set up (no key, no browser URL)."""

    status = 503


class NotFound(AliExpressError):
    """AliExpress (or this backend) does not know the product."""

    status = 404


class Blocked(AliExpressError):
    """AliExpress answered with an anti-bot page or a rate-limit refusal."""

    status = 503


class InvalidInput(AliExpressError):
    status = 400
