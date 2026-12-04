from uuid import uuid4

import pytest
from app import tasks


def test_diagnosis_task_retries_transient_errors(monkeypatch):
    calls = []
    incident_id = uuid4()

    async def diagnose(requested_id, mode):
        calls.append((requested_id, mode))
        if len(calls) == 1:
            raise tasks.TransientDiagnosisError("temporary provider error")
        return {"rca_mode": "RCA_BASELINE"}

    monkeypatch.setattr(tasks, "diagnose", diagnose)
    result = tasks.run_diagnosis.apply(args=(str(incident_id), "offline")).get()
    assert result == {"rca_mode": "RCA_BASELINE"}
    assert calls == [(incident_id, "offline"), (incident_id, "offline")]


@pytest.mark.asyncio
async def test_already_processed_collection_slot_does_not_poll(monkeypatch):
    class Lease:
        async def acquire(self):
            return True

        async def release(self):
            pass

    class Broker:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def lock(self, *_, **__):
            return Lease()

        async def set(self, key, value, *, nx, ex):
            assert key.endswith(":42") and nx and ex > 0

    def should_not_poll(**_):
        pytest.fail("A duplicate slot started a collector")

    monkeypatch.setattr(tasks.Redis, "from_url", lambda _: Broker())
    monkeypatch.setattr(tasks, "create_collector", should_not_poll)
    assert await tasks.collect_once(42) == []
