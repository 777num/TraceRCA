from tracerca.models import Event, TraceRun
from tracerca.service import Service
from tracerca.storage import Store


def test_nested_ingest_truncation_is_reported_without_losing_outer_events(tmp_path):
    service = Service(Store(tmp_path / "omissions.db"))
    run = TraceRun(
        question="bounded input",
        events=[Event(kind="model_start", data={"inputs": list(range(2001))})],
    )
    saved = service.ingest(run)
    assert len(saved.events) == 1
    assert len(saved.events[0].data["inputs"]) == 2000
    assert any(
        item["path"] == "/events/0/data/inputs" and item["original_count"] == 2001
        for item in saved.metadata["capture_truncations"]
    )
    assert service.store.get_diagnosis(saved.id).unknown_reasons
    service.store.close()
