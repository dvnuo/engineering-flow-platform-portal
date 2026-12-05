"""What the desktop app reads about its member: their connectors and the tools to run them with.

One answer holds everything the app needs to run a connector's tools on the
member's computer (docs/DESKTOP_CONTRACT.md): for each connector whether the
member has it set up and whose values those are, the tools' configuration
for it with the credentials set apart (``tools_config``), and the downloads
(``catalogue``). The values are the member's effective settings, the same
ones their assistants in pods get: their own where they customized a
connector, their group's or the platform's Default connectors where they
follow those.

The answer carries credentials. It is given to a signed-in desktop app only,
is never cached, and is never logged.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.i18n import translate
from app.models.user import User
from app.repositories.assistant_type_repo import AssistantTypeRepository
from app.services.apps.access import display_name_of
from app.services.connector_defaults_service import MODE_CUSTOM, connector_mode, group_sets
from app.services.connector_registry import STATE_NOT_SET_UP, ConnectorSpec, list_connector_specs
from app.services.desktop import catalogue, platforms, tools_config
from app.services.group_service import GroupService
from app.services.runtime_profile_service import RuntimeProfileService

SOURCE_MEMBER = "member"
SOURCE_GROUP = "group"
SOURCE_PLATFORM = "platform"
# The Connectors page, where a member sets a connector up or changes it.
SETTINGS_PATH = "/app#/connectors"


def desktop_connector_specs() -> list[ConnectorSpec]:
    """The connectors the desktop app offers, in the order the Connectors page lists them."""
    return [spec for spec in list_connector_specs(include_local=False) if spec.type in catalogue.CONNECTOR_TOOLS]


def build_profile(db: Session, user: User, locale: str, platform: str = platforms.DEFAULT) -> dict[str, Any]:
    service = RuntimeProfileService(db)
    row = service.get_or_create_for_user(user)
    effective = service.effective_config_for(row)
    modes = service.connector_modes(row)
    group_modes = GroupService.modes_of(GroupService(db).find_group_of(user))

    connectors: list[dict[str, Any]] = []
    for spec in desktop_connector_specs():
        rendered = tools_config.render(spec.type, effective)
        configured = bool(rendered.config) and spec.state_of(effective) != STATE_NOT_SET_UP
        if not configured:
            source = ""
        elif connector_mode(spec, modes) == MODE_CUSTOM:
            source = SOURCE_MEMBER
        elif group_sets(spec, group_modes):
            source = SOURCE_GROUP
        else:
            source = SOURCE_PLATFORM
        connectors.append(
            {
                "id": spec.type,
                "title": translate(locale, spec.label),
                "about": translate(locale, spec.description),
                "configured": configured,
                "source": source,
                "tools": list(catalogue.CONNECTOR_TOOLS[spec.type]),
                "hosts": rendered.hosts if configured else [],
                "config": rendered.config if configured else None,
                "secrets": rendered.secrets if configured else {},
            }
        )
    return {
        "user": {"username": str(user.username), "name": display_name_of(user)},
        "settings_url": SETTINGS_PATH,
        "connectors": connectors,
        "tools": catalogue.offered_tools(platform),
        "assistant_types": assistant_types(db),
    }


def assistant_types(db: Session) -> list[dict[str, Any]]:
    """The assistant types a member may start an agent from, in the Portal's own order.

    Each one's instructions and skills are fetched from
    ``/api/desktop/kits/{id}`` (app/services/desktop/kits.py); the branches
    they come from are the Portal's business and are not sent.
    """
    return [
        {"id": str(row.id), "name": str(row.name or ""), "description": str(row.description or ""), "icon": str(row.icon or "")}
        for row in AssistantTypeRepository(db).list_active()
    ]
