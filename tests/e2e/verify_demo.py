"""Signed-in acceptance checks against a running isolated Compose stack."""

import argparse
import os
import re
import subprocess
from collections.abc import Callable
from time import monotonic, sleep
from typing import TypeVar
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import Browser, Error, Page, expect, sync_playwright

T = TypeVar("T")
DETECTED = "/demo/detected-incidents"
METRICS = "/services/order-service/metrics?limit=12"
AUTO_TITLE = "Order service HTTP 5xx spike"
SAMPLE_TITLE = "S1 · Order service HTTP 500 spike"


def eventually(read: Callable[[], T | None], timeout: float = 35) -> T:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = read()
        if result is not None:
            return result
        sleep(0.25)
    raise AssertionError("Timed out waiting for the stack to reach the expected state")


def signed_in(browser: Browser, workbench: str) -> Page:
    page = browser.new_page()
    page.set_default_timeout(60_000)
    def report_request_failure(request) -> None:
        path = urlsplit(request.url).path
        if path.startswith("/api/"):
            print(f"Browser request failed: {request.method} {path} ({request.failure})", flush=True)

    def report_server_error(response) -> None:
        path = urlsplit(response.url).path
        if path.startswith("/api/") and response.status >= 500:
            print(f"Browser received HTTP {response.status}: {response.request.method} {path}", flush=True)

    page.on("requestfailed", report_request_failure)
    page.on("response", report_server_error)
    page.goto(workbench, wait_until="domcontentloaded", timeout=120_000)
    page.get_by_role("button", name="Create a local account").click()
    page.get_by_label("Email").fill(f"acceptance-{uuid4()}@example.com")
    page.get_by_label("Password").fill("Local-Acceptance-Password")
    with page.expect_response(lambda response: response.url.endswith("/auth/login"), timeout=120_000) as logged_in:
        with page.expect_response(lambda response: response.url.endswith("/auth/register"), timeout=90_000) as registered:
            page.get_by_role("button", name="Create account", exact=True).click()
        assert registered.value.ok, f"Registration returned HTTP {registered.value.status}"
    assert logged_in.value.ok, logged_in.value.status
    expect(page.get_by_role("heading", name="Investigations")).to_be_visible()
    return page


def citations(page: Page) -> list[str]:
    links = page.locator('a[href^="#evidence-"]')
    ids = [link.get_attribute("href")[len("#evidence-"):] for link in links.all()]
    for evidence_id in ids:
        expect(page.locator(f"#evidence-{evidence_id}")).to_be_visible()
    return ids


def verify_sample(page: Page, api: str, restart: Callable[[], None]) -> None:
    with page.expect_response(
        lambda response: response.url.endswith("/demo/incidents") and response.status == 201,
    ) as created:
        page.get_by_role("button", name="Create S1 sample").click()
    incident_id = created.value.json()["id"]
    expect(page.get_by_role("heading", name=SAMPLE_TITLE)).to_be_visible()

    with page.expect_response(
        lambda response: response.request.method == "POST"
        and (response.url.endswith("/analysis") or response.url.endswith(f"/analysis/{incident_id}"))
    ) as run:
        page.get_by_role("button", name="Run baseline analysis").click()
    assert run.value.ok, run.value.text()
    diagnosis = run.value.json()
    expect(page.get_by_text("CODE ERROR", exact=True)).to_be_visible()
    saved_citations = citations(page)
    assert len(saved_citations) == 2, saved_citations

    restart()

    def healthy() -> bool | None:
        try:
            return True if page.request.get(f"{api}/health/db", timeout=2000).ok else None
        except Error:
            return None

    eventually(healthy, timeout=180)
    analysis_posts: list[str] = []
    page.on("request", lambda request: analysis_posts.append(request.url)
            if request.method == "POST" and request.url.endswith(f"/analysis/{incident_id}") else None)
    with page.expect_response(lambda response: response.url.endswith(f"{incident_id}/investigation")) as restored:
        page.reload()
    assert restored.value.json()["diagnosis"] == diagnosis
    expect(page.get_by_text("CODE ERROR", exact=True)).to_be_visible()
    assert citations(page) == saved_citations
    assert not analysis_posts, analysis_posts
    print(f"S1 incident {incident_id}; persisted evidence {', '.join(saved_citations)}; "
          f"offline analysis {diagnosis['analysis_duration_ms']} ms", flush=True)


def sign_in_engineer(page: Page, email: str, password: str) -> None:
    page.get_by_role("button", name="Sign out").click()
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill(password)
    with page.expect_response(lambda response: response.url.endswith("/auth/login"), timeout=120_000) as logged_in:
        page.get_by_role("button", name="Sign in", exact=True).click()
    assert logged_in.value.ok, logged_in.value.status
    expect(page.get_by_role("heading", name="Investigations")).to_be_visible()


def verify_detection(page: Page, api: str, gateway: str, order: str, token: str) -> None:
    access_token = page.evaluate("sessionStorage.getItem('reliai.accessToken')")
    authorization = {"Authorization": f"Bearer {access_token}"}
    chaos = {"X-Chaos-Token": token}

    def get(path: str):
        response = page.request.get(f"{api}/api/v1{path}", headers=authorization)
        assert response.ok, response.text()
        return response.json()

    assert page.request.delete(f"{order}/chaos", headers=chaos).ok
    existing = {incident["id"] for incident in get(DETECTED)}

    def new_incidents():
        return [incident for incident in get(DETECTED) if incident["id"] not in existing]

    def baseline():
        if not page.request.get(f"{gateway}/api/orders/A100", timeout=8_000).ok:
            return None
        items = get(METRICS)["items"]
        if items and items[0]["request_count"] and items[0]["error_rate"] == 0:
            return items[0]["collected_at"]
        sleep(1)
        return None

    baseline_at = eventually(baseline, timeout=75)
    injection_started = monotonic()
    response = page.request.post(f"{order}/chaos", headers=chaos,
                                 data={"mode": "crash", "duration_seconds": 100})
    assert response.ok, response.text()

    def violating_polls():
        return list(reversed([
            poll for poll in get(METRICS)["items"]
            if poll["collected_at"] > baseline_at and (poll["error_rate"] or 0) > .05
        ]))

    try:
        for _ in range(4):
            assert page.request.get(f"{gateway}/api/orders/A100").status == 500

        first = eventually(lambda: violating_polls() or None)
        assert len(first) == 1, first
        assert new_incidents() == [], "The first violating poll created an incident"

        created = eventually(lambda: new_incidents() or None)
        observed_detection_ms = round((monotonic() - injection_started) * 1000)
        assert len(created) == 1 and created[0]["severity"] == "HIGH", created
        incident_id = created[0]["id"]
        investigation_path = f"/demo/incidents/{incident_id}/investigation"
        second = get(investigation_path)
        assert second["linked_poll_count"] == 2, second
        assert len(violating_polls()) == 2
        assert page.request.get(f"{gateway}/api/orders/A100").status == 500

        def third_linked():
            state = get(investigation_path)
            return state if state["linked_poll_count"] >= 3 else None

        third = eventually(third_linked)
        assert third["linked_poll_count"] == 3, third
        assert third["latest_poll_at"] == violating_polls()[2]["collected_at"]
        assert third["latest_poll_at"] > second["latest_poll_at"]
        assert third["evidence"] == second["evidence"]
        assert [item["id"] for item in new_incidents()] == [incident_id]

        page.get_by_role("button", name="Refresh list").click()
        page.get_by_role("button", name=re.compile(
            rf"^{re.escape(AUTO_TITLE)}.*{re.escape(incident_id[:8])}$",
        )).click()
        latest = page.get_by_text("3 linked polls", exact=False)
        expect(latest).to_be_visible()
        expect(latest.locator("time")).to_have_attribute("datetime", third["latest_poll_at"] + "Z")
        page.get_by_role("button", name="Run baseline analysis").click()
        expect(page.get_by_text("CODE ERROR", exact=True)).to_be_visible()
        assert citations(page) == [item["id"] for item in second["evidence"]]

        # Clear the injector before resolving so no new requests hit the fault.
        assert page.request.delete(f"{order}/chaos", headers=chaos).ok
        page.get_by_role("button", name="Resolve incident").click()
        expect(page.locator(".incident-meta").get_by_text("resolved", exact=True)).to_be_visible()
        resolved = get(f"/incidents/{incident_id}")["resolved_at"]
        assert resolved
        page.reload()
        expect(page.locator(".incident-meta").get_by_text("resolved", exact=True)).to_be_visible()
        assert get(f"/incidents/{incident_id}")["resolved_at"] == resolved
        print(f"Detection incident {incident_id}; 0/1/1 incidents across three violating polls; "
              f"latest {third['latest_poll_at']}Z; resolved {resolved}Z; "
              f"observed detection in {observed_detection_ms} ms", flush=True)
    finally:
        page.request.delete(f"{order}/chaos", headers=chaos)


def verify_monitoring(page: Page, gateway: str) -> None:
    navigation = page.get_by_role("navigation", name="ReliAI")
    navigation.get_by_role("link", name="Dashboard").click()
    expect(page.get_by_role("heading", name="Dashboard", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="order-service", exact=True)).to_be_visible()

    navigation.get_by_role("link", name="Dependencies", exact=True).click()
    expect(page.get_by_role("heading", name="Dependencies", exact=True)).to_be_visible()
    graph = page.get_by_role("region", name="Service topology")
    expect(graph.get_by_role("link", name=re.compile(r"^user-service(?:\s|$)"))).to_be_visible()
    expect(graph.get_by_role("link", name=re.compile(r"^api-gateway(?:\s|$)"))).to_be_visible()
    order_node = graph.get_by_role("link", name=re.compile(r"^order-service(?:\s|$)"))
    expect(order_node).to_be_visible()
    order_node.click()
    expect(page).to_have_url(re.compile(r"/services/[a-f0-9-]{36}$"))
    expect(page.get_by_role("heading", name="Metric snapshots")).to_be_visible()

    navigation.get_by_role("link", name="Analytics", exact=True).click()
    expect(page.get_by_role("heading", name="Daily incidents in UTC")).to_be_visible()
    expect(page.locator("meter")).to_have_count(7)
    expect(page.get_by_role("heading", name="Incidents by service and day")).to_be_visible()
    expect(page.locator(".heatmap").get_by_role("rowheader", name="order-service", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="SLO compliance")).to_be_visible()
    expect(page.get_by_role("columnheader", name="Observed windows")).to_be_visible()

    navigation.get_by_role("link", name="AI Analysis", exact=True).click()
    expect(page.get_by_role("heading", name="Saved diagnoses")).to_be_visible()
    expect(page.get_by_role("alert")).to_have_count(0)
    navigation.get_by_role("link", name="Experiments", exact=True).click()
    expect(page.get_by_role("heading", name="Experiments", exact=True)).to_be_visible()
    expect(page.get_by_role("cell", name="S1", exact=True).first).to_be_visible()
    print("Verified dashboard, topology, analytics, and diagnoses in the browser", flush=True)

    def gateway_request() -> bool | None:
        try:
            response = page.request.get(f"{gateway}/api/users/1", timeout=15_000)
            return True if response.ok else None
        except Error:
            return None

    eventually(gateway_request, timeout=75)
    navigation.get_by_role("link", name="Logs", exact=True).click()
    expect(page.get_by_role("heading", name="Logs", exact=True)).to_be_visible()
    page.get_by_role("combobox", name="Service").select_option(label="api-gateway")
    page.get_by_label("Refresh every 5 seconds").check()
    expect(page.get_by_text("GET /api/users/1 returned HTTP 200", exact=True).first).to_be_visible()
    print("Monitoring browser check passed: dashboard, live Redis logs, topology, analytics, and diagnoses", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", help="Isolated verification Compose project name")
    parser.add_argument("--channel", default="msedge", help="Playwright Chromium browser channel")
    parser.add_argument("--workbench", default=verification_url("WORKBENCH", 15173), help="Workbench URL")
    parser.add_argument("--flow", choices=["both", "sample", "detection", "monitoring"], default="both")
    args = parser.parse_args()
    expect.set_options(timeout=60_000)
    env_file = os.getenv("RELIAI_VERIFY_ENV_FILE", ".env.example")
    docker_context = os.getenv("RELIAI_DOCKER_CONTEXT", "").strip()
    docker_bin = ["docker", "--context", docker_context] if docker_context else ["docker"]
    compose = [*docker_bin, "compose", "--env-file", env_file, "-f", "docker-compose.yml",
               "-f", "docker-compose.verify.yml", "-p", args.project]

    def restart_backend() -> None:
        subprocess.run([*compose, "restart", "backend"], check=True, timeout=180)
        subprocess.run([
            *compose, "up", "--no-build", "--no-recreate", "--no-deps", "--wait", "--wait-timeout", "360", "backend",
        ], check=True, timeout=420)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        page = signed_in(browser, args.workbench)
        api = verification_url("API", 18001)
        if args.flow in ("both", "sample"):
            verify_sample(page, api, restart_backend)
        if args.flow in ("both", "detection"):
            sign_in_engineer(
                page,
                os.getenv("RELIAI_ENGINEER_EMAIL", "engineer@reliai.local"),
                os.getenv("RELIAI_ENGINEER_PASSWORD", "EngineerLocal123!"),
            )
            verify_detection(page, api, verification_url("GATEWAY", 18080),
                             verification_url("ORDER", 18082), "reliai-local-verification")
        if args.flow == "monitoring":
            verify_monitoring(page, verification_url("GATEWAY", 18080))
        browser.close()


def verification_url(name: str, default_port: int) -> str:
    return f"http://127.0.0.1:{os.getenv(f'RELIAI_VERIFY_{name}_PORT', str(default_port))}"


if __name__ == "__main__":
    main()
