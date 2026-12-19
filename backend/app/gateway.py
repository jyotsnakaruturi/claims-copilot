"""The claims app's side of the payment gateway: HTTP when PAYMENT_GATEWAY_URL is set, otherwise in this process."""

from __future__ import annotations

import httpx

from .config import settings


class GatewayTimeout(Exception):
    """No answer: the money may or may not have been sent. Look for the receipt before trying again."""


class GatewayDeclined(Exception):
    """The provider refused: nothing was paid."""


def _call(method: str, path: str, **kwargs) -> httpx.Response:
    try:
        return httpx.request(method, settings.payment_gateway_url.rstrip("/") + path, timeout=settings.payment_timeout_seconds,
                             headers={"X-Service-Key": settings.service_key}, **kwargs)
    except httpx.HTTPError as e:
        raise GatewayTimeout(f"No answer from the payment gateway ({e.__class__.__name__})") from e


def pay(key: str, amount: float, claim_number: str) -> dict:
    if not settings.payment_gateway_url:
        from .services.payment_gateway import KeyReused, ledger
        try:
            return ledger().pay(key, amount, claim_number)[0]
        except KeyReused as e:
            raise GatewayDeclined(str(e)) from e
    r = _call("POST", "/payments", json={"key": key, "amount": amount, "claim_number": claim_number})
    if r.status_code == 200:
        return r.json()
    if r.status_code < 500:
        raise GatewayDeclined(f"The payment gateway refused the payment ({r.status_code}: {r.text[:200]})")
    raise GatewayTimeout(f"The payment gateway failed ({r.status_code})")


def receipt(key: str) -> dict | None:
    """The receipt for a key, or None when nothing was paid with it."""
    if not settings.payment_gateway_url:
        from .services.payment_gateway import ledger
        return ledger().receipt(key)
    r = _call("GET", f"/payments/{key}")
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise GatewayTimeout(f"The payment gateway failed ({r.status_code})")
    return r.json()
