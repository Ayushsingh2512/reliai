import httpx
import pytest

from experiments.s1_smoke import activate_fault, clear_fault


def test_clear_fault_retries_a_lost_response():
    attempts = 0

    def clear(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.method == "DELETE"
        if attempts == 1:
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(clear)) as client:
        clear_fault(client, "http://order-service/chaos", {})

    assert attempts == 2


def test_clear_fault_does_not_retry_an_http_rejection():
    attempts = 0

    def reject(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(403)

    with (
        httpx.Client(transport=httpx.MockTransport(reject)) as client,
        pytest.raises(httpx.HTTPStatusError),
    ):
        clear_fault(client, "http://order-service/chaos", {})

    assert attempts == 1


def test_memory_activation_confirms_state_without_reposting():
    calls = []

    def request_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "POST":
            raise httpx.ReadTimeout("response lost while allocating", request=request)
        return httpx.Response(200, json={"mode": "memory_pressure", "active": True})

    with httpx.Client(transport=httpx.MockTransport(request_handler)) as client:
        result = activate_fault(client, "http://order-service/chaos", {}, {"mode": "memory_pressure"})

    assert result["active"]
    assert calls == ["POST", "GET"]
