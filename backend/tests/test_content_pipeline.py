"""M3/M4: bounded content, positional records and no full-result copies."""
from __future__ import annotations

import io
import json
import weakref
import zipfile
from array import array
from functools import partial

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from iesplan.application.packages.archive import ArchiveBuilder
from iesplan.application.worker.compute_cases import result_step_series
from iesplan.computation import ComputeResult
from iesplan.config import settings
from iesplan.core.content import (
    CHUNK_BYTES,
    FrozenSequence,
    GeneratedContent,
    freeze_owned_json,
    json_chunks,
    read_content,
    text_lines,
)
from iesplan.db import Base
from iesplan.storage import ObjectCorruptError, get_object_content, put_content
from iesplan.storage.contracts import ObjectWriteError


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_utf8_and_newlines_across_every_byte_boundary(ending):
    raw = ending.join(["光伏🙂", "", "末行"]).encode()
    source = GeneratedContent(lambda: (raw[n:n + 1] for n in range(len(raw))))
    assert list(text_lines(source)) == ["光伏🙂", "", "末行"]
    assert list(text_lines(source)) == ["光伏🙂", "", "末行"]


def test_streamed_json_shares_frozen_array_and_keeps_public_serialization():
    values = array("d", [0.0, -0.0, 1.0 / 3.0] * 10000)
    reference = weakref.ref(values)
    outputs = freeze_owned_json({"series": {"a": {
        "instance_id": "dev", "variable_id": "flow", "unit": "kW", "values": values,
    }}, "nested": ({"x": 1},)})
    del values
    result = ComputeResult(bundle_id="bundle", receipt_id="receipt",
                           execution_status="completed", math_status="solved", outputs=outputs)
    assert result.outputs is outputs
    assert reference() is not None
    assert isinstance(outputs["series"]["a"]["values"], FrozenSequence)
    with pytest.raises(TypeError):
        outputs["series"]["a"]["values"][0] = 2
    with pytest.raises(TypeError):
        outputs["nested"][0]["x"] = 2
    view = result.to_mapping()
    assert view["outputs"] is result.outputs
    chunks = list(json_chunks(view))
    assert max(map(len, chunks)) <= CHUNK_BYTES
    assert json.loads(b"".join(chunks)) == result.to_dict()
    step_series = result_step_series(result.outputs)
    assert step_series["a"]["values"] is result.outputs["series"]["a"]["values"]
    streamed = GeneratedContent(partial(json_chunks, {"data": {"a": step_series["a"]["values"]}}))
    assert json.loads(read_content(streamed))["data"]["a"] == list(reference())
    assert read_content(streamed) == read_content(streamed)


def test_json_batches_preserve_nested_boundaries_and_exact_public_bytes():
    value = {"items": [{"name": f"列-{index}", "value": -0.0} for index in range(1025)],
             "mixed": [None, {"nested": [1, "a|b"]}, []],
             "array": array("d", [0.0, 1.0 / 3.0] * 513)}
    public = {**value, "array": list(value["array"])}
    expected = json.dumps(public, ensure_ascii=False, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode()
    assert b"".join(json_chunks(freeze_owned_json(value))) == expected


def test_storage_content_outlives_session_and_failed_write_publishes_nothing(tmp_path, monkeypatch):
    from iesplan.bootstrap import collect_immutable_tables

    collect_immutable_tables()
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = sa.create_engine("sqlite://")
    Base.metadata.create_all(engine)
    total = 0

    def chunks():
        nonlocal total
        for index in range(32):
            part = bytes([index]) * CHUNK_BYTES
            total += len(part)
            yield part

    with Session(engine) as db:
        handle = put_content(db, GeneratedContent(chunks), "application/octet-stream", "test")
        db.commit()
        stored = get_object_content(db, handle.id)
        assert handle.size_bytes == total == 32 * CHUNK_BYTES
    # No DB or open file handle is retained in the reader.
    assert [chunk[0] for chunk in stored.iter_chunks()] == list(range(32))
    assert [chunk[0] for chunk in stored.iter_chunks()] == list(range(32))
    before = set((tmp_path / "objects").iterdir())

    def interrupted():
        yield b"partial"
        raise OSError("actual write source failure")

    with Session(engine) as db, pytest.raises(ObjectWriteError) as failure:
        put_content(db, GeneratedContent(interrupted), "application/octet-stream", "test")
    assert isinstance(failure.value.__cause__, OSError)
    assert str(failure.value.__cause__) == "actual write source failure"
    assert set((tmp_path / "objects").iterdir()) == before
    # Exercise the real read error, not an integrity/size precheck.
    (tmp_path / "objects" / handle.oid).unlink()
    with pytest.raises(ObjectCorruptError):
        list(stored.iter_chunks())
    engine.dispose()


def test_archive_streams_entries_and_is_byte_repeatable():
    builder = ArchiveBuilder()
    with builder as archive:
        archive.writestr("small.json", b'{"ok":true}')
        archive.writestr("large.bin", GeneratedContent(lambda: (
            bytes([index]) * CHUNK_BYTES for index in range(20)
        )))
    source = builder.content()
    raw = read_content(source)
    assert raw == read_content(source)
    assert max(map(len, source.iter_chunks())) <= CHUNK_BYTES
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.read("small.json") == b'{"ok":true}'
        assert archive.read("large.bin") == b"".join(
            bytes([index]) * CHUNK_BYTES for index in range(20))
