from sqlalchemy import inspect
from sqlalchemy.engine import Engine


REQUIRED_AGENT_COLUMNS = (
    "runtime_profile_id",
    "agent_settings_repo_url",
    "agent_settings_branch",
    "agent_settings_subdir",
    "profile_revision_applied",
)
REQUIRED_RUNTIME_PROFILE_COLUMNS = (
    "owner_user_id",
    "is_default",
    "connector_modes_json",
)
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
REQUIRED_DELEGATION_RULE_EVENT_COLUMNS = (
    "updated_at",
)
REQUIRED_USER_COLUMNS = (
    "last_login_at",
    "onboarding_completed_at",
    "preferences_json",
    "group_id",
)


def assert_portal_schema_ready(engine: Engine) -> None:
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    missing = [table for table in REQUIRED_PORTAL_TABLES if table not in existing_tables]
    if missing:
        missing_joined = ", ".join(sorted(missing))
        raise RuntimeError(
            "Database schema is incomplete for this Portal build. "
            f"Missing tables: {missing_joined}. "
            "Run 'alembic upgrade head' before starting Portal."
        )

    existing_columns = {column["name"] for column in inspector.get_columns("delegation_rule_events")}
    missing_columns = [column for column in REQUIRED_DELEGATION_RULE_EVENT_COLUMNS if column not in existing_columns]
    if missing_columns:
        missing_columns_joined = ", ".join(missing_columns)
        raise RuntimeError(
            "Database schema is incompatible with this Portal build. Missing columns on 'delegation_rule_events': "
            f"{missing_columns_joined}. Run `alembic upgrade head` before starting Portal."
        )

    existing_user_columns = {column["name"] for column in inspector.get_columns("users")}
    missing_user_columns = [column for column in REQUIRED_USER_COLUMNS if column not in existing_user_columns]
    if missing_user_columns:
        missing_columns_joined = ", ".join(missing_user_columns)
        raise RuntimeError(
            "Database schema is incompatible with this Portal build. Missing columns on 'users': "
            f"{missing_columns_joined}. Run `alembic upgrade head` before starting Portal."
        )


def assert_phase5_schema_compatibility(engine: Engine) -> None:
    inspector = inspect(engine)
    if "agents" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("agents")}
    missing = [column for column in REQUIRED_AGENT_COLUMNS if column not in existing_columns]
    if not missing:
        return

    missing_joined = ", ".join(missing)
    raise RuntimeError(
        "Database schema is incompatible with this Portal build. Missing columns on 'agents': "
        f"{missing_joined}. Run `alembic upgrade head` before starting Portal."
    )


def assert_runtime_profile_schema_compatibility(engine: Engine) -> None:
    inspector = inspect(engine)
    if "runtime_profiles" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("runtime_profiles")}
    missing = [column for column in REQUIRED_RUNTIME_PROFILE_COLUMNS if column not in existing_columns]
    if not missing:
        return

    missing_joined = ", ".join(missing)
    raise RuntimeError(
        "Database schema is incompatible with this Portal build. Missing columns on 'runtime_profiles': "
        f"{missing_joined}. Run `alembic upgrade head` before starting Portal."
    )
