"""Revision 0051: the engine choice leaves assistants and assistant types."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from app.models.agent import Agent
from app.models.assistant_type import AssistantType

BEFORE = "20261129_0050"
REVISION = "20261130_0051"
RETIRED_IMAGE = "registry.example/retired-runtime:1.2.3"
KEPT_IMAGE = "registry.example/custom:7"


def _alembic(database_url: str):
    from alembic.config import Config

    cfg = Config(str(Path("alembic.ini")))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _columns(engine, table_name: str) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns(table_name)}


def _indexes(engine, table_name: str) -> set[str]:
    return {index["name"] for index in inspect(engine).get_indexes(table_name)}


def _insert(conn, table_name: str, values: dict) -> None:
    """Insert a row as the schema of the moment wants it: every required column the caller left out gets a filler."""
    row = dict(values)
    for column in inspect(conn).get_columns(table_name):
        name = column["name"]
        if name in row or column["nullable"] or column.get("default") is not None:
            continue
        kind = str(column["type"]).upper()
        if "DATE" in kind or "TIME" in kind:
            row[name] = "2026-11-01 00:00:00"
        elif "INT" in kind or "BOOL" in kind:
            row[name] = 1
        else:
            row[name] = "x"
    names = ", ".join(row)
    params = ", ".join(":" + name for name in row)
    conn.execute(text(f"INSERT INTO {table_name} ({names}) VALUES ({params})"), row)


def _insert_agent(conn, agent_id: str, *, image: str, runtime_type: str) -> None:
    _insert(conn, "agents", {"id": agent_id, "name": agent_id, "owner_user_id": 1, "image": image, "runtime_type": runtime_type})


def _images(engine) -> dict[str, str]:
    with engine.connect() as conn:
        return {row.id: row.image for row in conn.execute(text("SELECT id, image FROM agents"))}


def _upgraded_to_before(tmp_path, monkeypatch, name: str):
    from alembic import command

    from app.config import get_settings

    database_url = f"sqlite:///{tmp_path / name}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("DEFAULT_AGENT_IMAGE_REPO", "registry.example/runtime")
    monkeypatch.setenv("DEFAULT_AGENT_IMAGE_TAG", "9.9")
    get_settings.cache_clear()
    cfg = _alembic(database_url)
    command.upgrade(cfg, BEFORE)
    engine = create_engine(database_url)
    with engine.begin() as conn:
        _insert(conn, "users", {"id": 1, "username": "owner"})
        _insert_agent(conn, "kept", image=KEPT_IMAGE, runtime_type="native")
        _insert_agent(conn, "moved", image=RETIRED_IMAGE, runtime_type="opencode")
        _insert_agent(conn, "moved-upper", image=RETIRED_IMAGE, runtime_type="OpenCode")
    return cfg, engine


def test_upgrade_drops_the_engine_columns_and_moves_retired_assistants(tmp_path, monkeypatch):
    from alembic import command

    from app.config import get_settings

    try:
        cfg, engine = _upgraded_to_before(tmp_path, monkeypatch, "one-runtime.db")
        assert "runtime_type" in _columns(engine, "agents")
        assert "ix_agents_runtime_type" in _indexes(engine, "agents")
        types_before = {row.id for row in engine.connect().execute(text("SELECT id FROM assistant_types"))}

        command.upgrade(cfg, REVISION)

        assert "runtime_type" not in _columns(engine, "agents")
        assert "ix_agents_runtime_type" not in _indexes(engine, "agents")
        assert "runtime_type" not in _columns(engine, "assistant_types")
        # Every other index and row of the rebuilt tables is still there.
        assert "ix_agents_owner_user_id" in _indexes(engine, "agents")
        assert {row.id for row in engine.connect().execute(text("SELECT id FROM assistant_types"))} == types_before
        assert _images(engine) == {
            "kept": KEPT_IMAGE,
            "moved": "registry.example/runtime:9.9",
            "moved-upper": "registry.example/runtime:9.9",
        }
        # The history tables keep the column for the rows that carry it.
        for table_name in ("agent_executions", "error_events", "usage_daily_rollups"):
            assert "runtime_type" in _columns(engine, table_name)
    finally:
        get_settings.cache_clear()


def test_upgrade_is_a_no_op_when_the_columns_are_already_gone(tmp_path, monkeypatch):
    from alembic import command

    from app.config import get_settings

    try:
        cfg, engine = _upgraded_to_before(tmp_path, monkeypatch, "one-runtime-again.db")
        command.upgrade(cfg, REVISION)
        command.stamp(cfg, BEFORE)

        command.upgrade(cfg, REVISION)

        assert "runtime_type" not in _columns(engine, "agents")
        assert "runtime_type" not in _columns(engine, "assistant_types")
        assert _images(engine)["kept"] == KEPT_IMAGE
    finally:
        get_settings.cache_clear()


def test_downgrade_brings_the_columns_back_on_native(tmp_path, monkeypatch):
    from alembic import command

    from app.config import get_settings

    try:
        cfg, engine = _upgraded_to_before(tmp_path, monkeypatch, "one-runtime-down.db")
        command.upgrade(cfg, REVISION)

        command.downgrade(cfg, BEFORE)

        assert "runtime_type" in _columns(engine, "agents")
        assert "ix_agents_runtime_type" in _indexes(engine, "agents")
        assert "runtime_type" in _columns(engine, "assistant_types")
        with engine.connect() as conn:
            assert {row[0] for row in conn.execute(text("SELECT runtime_type FROM agents"))} == {"native"}
            assert {row[0] for row in conn.execute(text("SELECT runtime_type FROM assistant_types"))} == {"native"}
        # As revision 0018 left it: no server default on the assistants' column.
        agents_column = next(c for c in inspect(engine).get_columns("agents") if c["name"] == "runtime_type")
        assert agents_column["default"] is None and agents_column["nullable"] is False
    finally:
        get_settings.cache_clear()


def test_models_no_longer_map_the_engine():
    assert "runtime_type" not in Agent.__table__.c
    assert "runtime_type" not in AssistantType.__table__.c


def test_a_moved_assistant_keeps_its_image_when_the_deployment_names_no_repository(tmp_path, monkeypatch):
    from alembic import command

    from app.config import get_settings

    try:
        cfg, engine = _upgraded_to_before(tmp_path, monkeypatch, "one-runtime-no-repo.db")
        monkeypatch.setenv("DEFAULT_AGENT_IMAGE_REPO", "")
        get_settings.cache_clear()

        command.upgrade(cfg, REVISION)

        assert _images(engine)["moved"] == RETIRED_IMAGE
        assert "runtime_type" not in _columns(engine, "agents")
    finally:
        get_settings.cache_clear()
