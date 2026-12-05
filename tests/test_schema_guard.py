from sqlalchemy import Column, Integer, String, Table, MetaData, create_engine

from app.services.schema_guard import assert_phase5_schema_compatibility, assert_portal_schema_ready

REQUIRED_PORTAL_TABLES = (
    "alembic_version",
    "users",
    "user_allowlist",
    "agents",
    "audit_logs",
    "agent_session_metadata",
    "runtime_profiles",
    "runtime_capability_catalog_snapshots",
    "agent_tasks",
    "agent_executions",
    "delegation_rules",
    "delegation_rule_runs",
    "delegation_rule_events",
    "assistant_types",
    "platform_settings",
    "user_connectors",
    "session_shares",
    "session_share_transcripts",
    "session_share_files",
    "usage_daily_rollups",
    "error_events",
    "groups",
    "apps",
    "app_releases",
    "app_template_versions",
    "app_executions",
    "app_traffic_daily",
    "app_visits",
    "app_audit_events",
    "app_consents",
    "desktop_tokens",
    "desktop_shares",
    "desktop_share_files",
)


def test_schema_guard_passes_when_agents_table_has_required_columns():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    Table(
        "agents",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("runtime_profile_id", String(36)),
        Column("agent_settings_repo_url", String(512)),
        Column("agent_settings_branch", String(128)),
        Column("agent_settings_subdir", String(255)),
        Column("profile_revision_applied", Integer),
    )
    metadata.create_all(engine)

    assert_phase5_schema_compatibility(engine)


def test_schema_guard_passes_when_agents_table_missing_on_brand_new_db():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    Table("users", metadata, Column("id", Integer, primary_key=True))
    metadata.create_all(engine)

    assert_phase5_schema_compatibility(engine)


def test_schema_guard_raises_with_actionable_message_when_columns_missing():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    Table("agents", metadata, Column("id", String(36), primary_key=True))
    metadata.create_all(engine)

    try:
        assert_phase5_schema_compatibility(engine)
    except RuntimeError as exc:
        message = str(exc)
        assert "runtime_profile_id" in message
        assert "profile_revision_applied" in message
        assert "alembic upgrade head" in message
    else:
        raise AssertionError("expected RuntimeError for missing agent columns")


def test_portal_schema_ready_raises_when_required_tables_missing():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    Table("users", metadata, Column("id", Integer, primary_key=True))
    metadata.create_all(engine)

    try:
        assert_portal_schema_ready(engine)
    except RuntimeError as exc:
        message = str(exc)
        assert "Database schema is incomplete" in message
        assert "agents" in message
        assert "alembic_version" in message
        assert "alembic upgrade head" in message
    else:
        raise AssertionError("expected RuntimeError for missing required portal tables")


def test_portal_schema_ready_passes_with_all_required_tables():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    for table_name in REQUIRED_PORTAL_TABLES:
        if table_name == "alembic_version":
            Table(table_name, metadata, Column("version_num", String(32), primary_key=True))
        elif table_name == "users":
            Table(
                table_name,
                metadata,
                Column("id", Integer, primary_key=True),
                Column("last_login_at", String(32)),
                Column("onboarding_completed_at", String(32)),
                Column("preferences_json", String(32)),
                Column("group_id", Integer),
            )
        elif table_name == "platform_settings":
            Table(table_name, metadata, Column("key", String(64), primary_key=True))
        elif table_name == "delegation_rule_events":
            Table(table_name, metadata, Column("id", String(36), primary_key=True), Column("updated_at", String(32)))
        else:
            Table(table_name, metadata, Column("id", String(36), primary_key=True))
    metadata.create_all(engine)

    assert_portal_schema_ready(engine)


def test_portal_schema_guard_requires_delegation_tables_not_automation_tables():
    assert "delegation_rules" in REQUIRED_PORTAL_TABLES
    assert "delegation_rule_runs" in REQUIRED_PORTAL_TABLES
    assert "delegation_rule_events" in REQUIRED_PORTAL_TABLES
    assert "automation_rules" not in REQUIRED_PORTAL_TABLES
    assert "automation_rule_runs" not in REQUIRED_PORTAL_TABLES
    assert "automation_rule_events" not in REQUIRED_PORTAL_TABLES


def test_portal_schema_guard_does_not_require_retired_sync_jobs_table():
    from app.services.schema_guard import REQUIRED_PORTAL_TABLES as GUARD_TABLES

    assert "runtime_profile_sync_jobs" not in GUARD_TABLES


def test_portal_schema_guard_requires_the_session_shares_table():
    # A Portal started against a database without migration 0041 must stop
    # before its first /share/{token} request raises in the middle of a page.
    from app.services.schema_guard import REQUIRED_PORTAL_TABLES as GUARD_TABLES

    assert "session_shares" in GUARD_TABLES
    # Nor without migration 0050: a share page of a stopped assistant reads
    # the Portal's copy of the session from these two.
    assert "session_share_transcripts" in GUARD_TABLES
    assert "session_share_files" in GUARD_TABLES
    # Nor without migration 0054: a conversation shared from EFP Desktop.
    assert "desktop_shares" in GUARD_TABLES
    assert "desktop_share_files" in GUARD_TABLES
    assert set(REQUIRED_PORTAL_TABLES) == set(GUARD_TABLES)
