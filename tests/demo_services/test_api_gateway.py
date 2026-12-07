import asyncio
import importlib.util
import os
import sys
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from httpx import HTTPStatusError, ReadTimeout, Request, RequestError, Response


def load_app(module_name: str, path: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module

api_gateway_main = load_app("api_gateway_main", os.path.abspath(os.path.join(os.path.dirname(__file__), "../../demo-services/api-gateway/main.py")))
app = api_gateway_main.app

def test_health() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "api-gateway"}

def test_get_user_success() -> None:
    with patch("api_gateway_main.http_client.get", new_callable=AsyncMock) as mock_get:
        req = Request("GET", "http://user-service:8000/users/1")
        mock_get.return_value = Response(200, json={"user_id": "1", "name": "Alice"}, request=req)
        with TestClient(app) as client:
            response = client.get("/api/users/1")
            assert response.status_code == 200
            assert response.json() == {"user_id": "1", "name": "Alice"}

def test_get_user_not_found() -> None:
    with patch("api_gateway_main.http_client.get", new_callable=AsyncMock) as mock_get:
        req = Request("GET", "http://user-service:8000/users/999")
        resp = Response(404, text="User not found", request=req)
        mock_get.side_effect = HTTPStatusError("Error", request=req, response=resp)
        with TestClient(app) as client:
            response = client.get("/api/users/999")
            assert response.status_code == 404

def test_get_user_downstream_failure() -> None:
    with patch("api_gateway_main.http_client.get", new_callable=AsyncMock) as mock_get:
        req = Request("GET", "http://user-service:8000/users/1")
        mock_get.side_effect = RequestError("Connection failed", request=req)
        with TestClient(app) as client:
            response = client.get("/api/users/1")
            assert response.status_code == 503

def test_get_order_success() -> None:
    with patch("api_gateway_main.http_client.get", new_callable=AsyncMock) as mock_get:
        req = Request("GET", "http://order-service:8000/orders/A100")
        mock_get.return_value = Response(200, json={"order_id": "A100", "amount": 99.99}, request=req)
        with TestClient(app) as client:
            response = client.get("/api/orders/A100")
            assert response.status_code == 200
            assert response.json() == {"order_id": "A100", "amount": 99.99}


def test_checkout_forwards_user_dependency_flag() -> None:
    url = "http://order-service:8000/orders/A100?include_user=true"
    with patch("api_gateway_main.http_client.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = Response(200, json={"user": {"user_id": "1"}}, request=Request("GET", url))
        with TestClient(app) as client:
            assert client.get("/api/orders/A100?include_user=true").json()["user"]["user_id"] == "1"
    mock_get.assert_awaited_once_with(url)


def test_order_gateway_logs_upstream_timeout_without_request_details(caplog) -> None:
    with patch("api_gateway_main.http_client.get", new_callable=AsyncMock) as mock_get:
        mock_get.side_effect = ReadTimeout("private upstream request detail")
        with pytest.raises(HTTPException) as error:
            asyncio.run(api_gateway_main.get_order("A100"))
    assert error.value.status_code == 503
    assert "order-service request failed (ReadTimeout)" in caplog.text
    assert "private upstream request detail" not in caplog.text


def test_gateway_rejects_path_traversal_ids() -> None:
    with TestClient(app) as client:
        assert client.get("/api/users/..%2Fmetrics").status_code in {404, 422}
        assert client.get("/api/users/bad..id").status_code == 422
        assert client.get("/api/orders/..%2Fchaos").status_code in {404, 422}
        assert client.get("/api/orders/bad..id").status_code == 422
