"""The collector reads the watched areas from the owner; a deploy restarts both, so a refused connection is retried before the run fails."""
import httpx
import pytest

from ingestion_service.infrastructure.delivery.http import HttpAreas
from ingestion_service.platform.errors import DeliveryError


def _areas(transport):
    a = HttpAreas("http://owner:1", "/areas", "t", transport=transport)
    a.RETRY_WAIT = 0.0
    return a


def test_refused_connection_is_retried_until_the_owner_is_up():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"areas": [{"area_id": "a"}]})

    assert _areas(httpx.MockTransport(handler)).areas() == [{"area_id": "a"}]
    assert calls["n"] == 3


def test_owner_that_never_comes_up_still_fails_the_run():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(DeliveryError):
        _areas(httpx.MockTransport(handler)).areas()


def test_http_error_status_is_not_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503)

    with pytest.raises(DeliveryError):
        _areas(httpx.MockTransport(handler)).areas()
    assert calls["n"] == 1
