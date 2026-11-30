import asyncio

import pytest

from tracerca.service import Service
from tracerca.storage import ConflictError, Store


def test_changed_loaded_source_cannot_be_relabelled_as_a_fresh_version(tmp_path, monkeypatch):
    service = Service(Store(tmp_path / "runtime.db"))
    monkeypatch.setattr(
        "tracerca.service.runtime_source_fingerprint", lambda: "edited-after-import"
    )
    with pytest.raises(ConflictError, match="restart"):
        asyncio.run(service.capture({"runner": "demo", "scenario": "success"}))
    assert service.store.list_runs()["total"] == 0
    service.store.close()


def test_reimported_recorded_copy_keeps_its_nonexecution_boundary(tmp_path):
    from tracerca.models import Assertion

    service = Service(Store(tmp_path / "reimport.db"))
    original = asyncio.run(service.capture({"runner": "demo", "scenario": "success"}))
    clone = asyncio.run(service.replay(original.id, mode="recorded"))
    from tracerca.models import new_id

    clone.id = new_id()
    imported = service.ingest(clone, external=True)
    assert imported.source == "imported"
    with pytest.raises(ValueError, match="original execution"):
        service.create_case(imported.id, name="copy", assertions=[Assertion(kind="protocol")])
    service.store.close()
