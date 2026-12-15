import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from iesplan.migrations.v1_2_0_calc_config import UpgradeDrainError
from iesplan.migrations.v1_10_0_data_generators import upgrade_data_generators


def test_upgrade_keeps_frozen_inputs(pg_engine):
    current = json.loads(
        (
            Path(__file__).parent
            / "fixtures/computation_contracts/calculation-config/valid/stepped-full.json"
        ).read_text()
    )
    legacy = {**current, "predictions": [{"algorithm": "ies.predictor.naive@1.0.0"}]}
    with pg_engine.connect() as conn:
        schema = "legacy_" + uuid4().hex
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        conn.execute(text(f"SET LOCAL search_path TO {schema}"))
        for table in ("projects", "project_versions", "datasets"):
            conn.execute(text(f"CREATE TABLE {table} (id int)"))
            conn.execute(text(f"INSERT INTO {table} VALUES (1)"))
        for name, column in (("calc_configs", "content"), ("calc_snapshots", "calc_config_snapshot")):
            conn.execute(text(f"CREATE TABLE {name} (id int, {column} jsonb)"))
            conn.execute(
                text(f"INSERT INTO {name} VALUES (1, CAST(:v AS jsonb))"),
                {"v": json.dumps(legacy)},
            )
        conn.execute(text("CREATE TABLE tasks (id int, project_id int, type text, status text)"))
        conn.execute(text("INSERT INTO tasks VALUES (1,1,'calc','running')"))
        conn.execute(text("CREATE TABLE local_artifacts (id int PRIMARY KEY, kind text)"))
        conn.execute(
            text(
                "CREATE TABLE member_artifact_installs (artifact_id int REFERENCES local_artifacts, kind text)"
            )
        )
        for table in ("local_artifacts", "member_artifact_installs"):
            conn.execute(text(f"INSERT INTO {table} VALUES (1,'predictor'),(2,'solver')"))
        with pytest.raises(UpgradeDrainError):
            upgrade_data_generators(conn)
        assert conn.scalar(text("SELECT content FROM calc_configs")) == legacy
        conn.execute(text("UPDATE tasks SET status='completed'"))
        upgrade_data_generators(conn)
        assert conn.scalar(text("SELECT content FROM calc_configs")) == current
        assert conn.scalar(text("SELECT calc_config_snapshot FROM calc_snapshots")) == legacy
        for table in ("projects", "project_versions"):
            assert conn.scalar(text(f"SELECT baseline_operation_years FROM {table}")) == 20
        assert conn.scalar(text("SELECT generator_recipe FROM datasets")) is None
        for table in ("local_artifacts", "member_artifact_installs"):
            assert conn.scalars(text(f"SELECT kind FROM {table}")).all() == ["solver"]
            conn.execute(text(f"INSERT INTO {table} VALUES (3,'data_generator')"))
        conn.execute(text("INSERT INTO tasks VALUES (2,1,'dataset_regeneration','queued')"))
