"""What the desktop app gets beside its member's settings: the download page that asks for no sign-in, the assistant types and their kits, and the lists of apps and tasks."""

from datetime import datetime, timedelta
import io
import tarfile
import zipfile

import pytest

from _apps_helpers import SHA_1, FakeSource, add_app, add_user, enable_apps, remove_from_allowlist
from app.config import get_settings
from app.models.agent import Agent
from app.models.agent_task import AgentTask
from app.models.assistant_type import AssistantType
from app.repositories.agent_task_repo import AgentTaskRepository
from app.services.apps.errors import RefNotFound, SourceUnavailable
from app.services.desktop import kits
from test_desktop_client import (  # noqa: F401 - the fixture, and the helpers that sign an app in
    MAC,
    _as,
    _bearer,
    _offer_app,
    _offer_mac_app,
    _sign_in,
    harness,
)

AGENTS_SHA = "a" * 40
SKILLS_SHA = "b" * 40
NEWER_SKILLS_SHA = "c" * 40


def _tarball(top, files, *, links=()):
    """A repository's download as GitHub packs it: everything under one folder named after the commit."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        for name, target in links:
            info = tarfile.TarInfo(f"{top}/{name}")
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return raw.getvalue()


class Repositories(FakeSource):
    """The two repositories a kit is made from, each with its branches and the files of each commit."""

    def __init__(self):
        super().__init__(refs={})
        self.branches = {
            ("engineering-flow-platform-agents", "dev"): AGENTS_SHA,
            ("engineering-flow-platform-skills", "dev"): SKILLS_SHA,
        }
        self.trees = {
            AGENTS_SHA: _tarball(
                "dvnuo-agents-aaaaaaa",
                {
                    "AGENTS.md": b"# Dev assistant\n",
                    "README.md": b"not for the assistant\n",
                    "instructions/overview.instructions.md": b"Overview\n",
                    "portal/cards.yaml": b"cards: []\n",
                },
            ),
            SKILLS_SHA: _tarball(
                "dvnuo-skills-bbbbbbb",
                {
                    "review-pull-request/skill.md": b"---\nname: review-pull-request\ndescription: Reviews\n---\nBody\n",
                    "review-pull-request/checklist.md": b"- tests\n",
                    ".github/workflows/ci.yml": b"on: push\n",
                    "README.md": b"# Skills\n",
                },
                links=[("review-pull-request/escape", "/etc/passwd")],
            ),
            NEWER_SKILLS_SHA: _tarball("dvnuo-skills-ccccccc", {"write-tests/skill.md": b"---\nname: write-tests\n---\n"}),
        }

    def resolve_ref(self, repo, ref):
        self.calls.append(("resolve_ref", repo.name, ref))
        self._maybe_fail("resolve_ref")
        sha = self.branches.get((repo.name, ref))
        if sha is None:
            raise RefNotFound(ref=ref, repo=repo.full_name)
        return type("Resolved", (), {"sha": sha, "ref": ref})()

    def download_tarball(self, repo, sha, dest, *, max_bytes=None):
        self.calls.append(("download_tarball", sha))
        self._maybe_fail("download_tarball")
        dest.write(self.trees[sha])
        return len(self.trees[sha])


@pytest.fixture
def repositories(monkeypatch, tmp_path):
    source = Repositories()
    monkeypatch.setattr(kits, "source_for", lambda _db: source)
    monkeypatch.setattr(kits, "cache_dir", lambda: tmp_path / "kits")
    kits.forget()
    yield source
    kits.forget()


def _add_type(harness, name="Dev", **fields):
    values = {"name": name, "description": f"{name} work", "icon": "code", "agent_settings_branch": "dev", "skill_branch": "dev"}
    values.update(fields)
    row = AssistantType(**values)
    harness.db.add(row)
    harness.db.commit()
    harness.db.refresh(row)
    return row


# --- the download page ----------------------------------------------------------------


def test_the_download_page_asks_nobody_to_sign_in(harness):
    _offer_app(harness.tools, version="0.7.0")
    harness.viewer["value"] = (None, "missing_session")
    page = harness.client.get("/desktop/download", follow_redirects=False)
    assert page.status_code == 200
    assert 'href="/api/desktop/release/efp-desktop.exe"' in page.text and "Download EFP Desktop 0.7.0 for Windows" in page.text
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"
    # Nothing of a member's is on it, and the way to the computers leads through the sign-in.
    assert "data-desktop-devices-link" not in page.text
    assert 'href="/login/sso?next=%2Fdesktop%2Fdevices" data-desktop-sign-in-link' in page.text
    assert "On a Mac" not in page.text
    # The file itself needs no sign-in either, so the link works for whoever reads the page.
    assert harness.client.get("/api/desktop/release/efp-desktop.exe").status_code == 200


def test_the_download_page_offers_each_platform_and_knows_a_member(harness):
    _offer_app(harness.tools, version="0.7.0")
    _offer_mac_app(harness.tools, version="0.7.0")
    _as(harness, harness.alice)
    page = harness.client.get("/desktop/download").text
    assert page.index("for Windows") < page.index("for Mac") and f'data-desktop-download="{MAC}"' in page
    assert "On a Mac" in page
    assert 'href="/desktop/devices" data-desktop-devices-link' in page and "data-desktop-sign-in-link" not in page


def test_somebody_the_portal_does_not_let_in_still_gets_the_download(harness):
    _offer_app(harness.tools, version="0.7.0")
    remove_from_allowlist(harness.db, "bob")
    harness.viewer["value"] = (harness.bob, "not_allowlisted")
    page = harness.client.get("/desktop/download", follow_redirects=False)
    assert page.status_code == 200 and "data-desktop-download" in page.text
    assert "data-desktop-devices-link" not in page.text


def test_the_computers_page_sends_whoever_is_not_signed_in_to_the_download(harness):
    # Apps installed before the download page existed open this address for a newer build.
    for viewer in ((None, "missing_session"), (harness.bob, "not_allowlisted")):
        harness.viewer["value"] = viewer
        answer = harness.client.get("/desktop/devices", follow_redirects=False)
        assert answer.status_code == 302 and answer.headers["location"] == "/desktop/download"
    # Removing a computer is a member's own business and still asks for the sign-in.
    harness.viewer["value"] = (None, "missing_session")
    refused = harness.client.post("/desktop/devices/remove", data={"id": 1, "token": "x"}, follow_redirects=False)
    assert refused.headers["location"].startswith("/login/sso?next=")


def test_the_download_page_is_there_as_soon_as_there_is_something_to_download(harness, monkeypatch):
    harness.viewer["value"] = (None, "missing_session")
    # Tools but no build of the app yet: the page says so.
    empty = harness.client.get("/desktop/download")
    assert empty.status_code == 200 and "data-desktop-download=" not in empty.text
    assert "no build of EFP Desktop to download yet" in empty.text
    # Neither: there is no desktop side to speak of.
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", "")
    assert harness.client.get("/desktop/download").status_code == 404


# --- assistant types and their kits ---------------------------------------------------


def test_the_profile_lists_the_assistant_types_in_use(harness):
    dev = _add_type(harness, "Dev", sort_order=2)
    business = _add_type(harness, "Business", sort_order=1, description=None)
    _add_type(harness, "Retired", is_active=False)
    token = _sign_in(harness, harness.alice)
    listed = harness.client.get("/api/desktop/profile", headers=_bearer(token)).json()["assistant_types"]
    assert listed == [
        {"id": business.id, "name": "Business", "description": "", "icon": "code"},
        {"id": dev.id, "name": "Dev", "description": "Dev work", "icon": "code"},
    ]
    # Where the instructions and skills come from is not the app's business.
    assert "branch" not in str(listed)


def test_a_kit_is_the_types_instructions_and_skills_and_nothing_else(harness, repositories):
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    answer = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
    assert answer.status_code == 200 and answer.headers["content-type"] == "application/zip"
    assert answer.headers["etag"].startswith(f'"{AGENTS_SHA[:12]}-{SKILLS_SHA[:12]}-')
    assert answer.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(answer.content)) as kit:
        assert sorted(kit.namelist()) == [
            "AGENTS.md",
            "instructions/overview.instructions.md",
            "skills/README.md",
            "skills/review-pull-request/checklist.md",
            "skills/review-pull-request/skill.md",
        ]
        # The files are passed on as they are.
        assert kit.read("skills/review-pull-request/skill.md").startswith(b"---\nname: review-pull-request\n")
        assert kit.read("AGENTS.md") == b"# Dev assistant\n"
    assert ("resolve_ref", "engineering-flow-platform-agents", "dev") in repositories.calls
    assert ("resolve_ref", "engineering-flow-platform-skills", "dev") in repositories.calls


def test_an_app_that_has_the_kit_is_told_so_and_gets_the_next_one_when_a_branch_moves(harness, repositories):
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    first = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
    downloads = [call for call in repositories.calls if call[0] == "download_tarball"]
    assert len(downloads) == 2

    same = harness.client.get(f"/api/desktop/kits/{dev.id}", headers={**_bearer(token), "If-None-Match": first.headers["etag"]})
    assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == first.headers["etag"]
    # Built once: neither repository was downloaded again, and within the minute GitHub was not even asked.
    assert [call for call in repositories.calls if call[0] == "download_tarball"] == downloads
    assert len([call for call in repositories.calls if call[0] == "resolve_ref"]) == 2
    # A proxy on the way may have marked the name as a weak one, and an app may ask for any.
    for held in ("W/" + first.headers["etag"], '"other", ' + first.headers["etag"], "*"):
        assert harness.client.get(f"/api/desktop/kits/{dev.id}", headers={**_bearer(token), "If-None-Match": held}).status_code == 304
    assert harness.client.get(f"/api/desktop/kits/{dev.id}", headers={**_bearer(token), "If-None-Match": '"other"'}).status_code == 200

    repositories.branches[("engineering-flow-platform-skills", "dev")] = NEWER_SKILLS_SHA
    kits.forget()  # as a minute later
    moved = harness.client.get(f"/api/desktop/kits/{dev.id}", headers={**_bearer(token), "If-None-Match": first.headers["etag"]})
    assert moved.status_code == 200 and moved.headers["etag"].startswith(f'"{AGENTS_SHA[:12]}-{NEWER_SKILLS_SHA[:12]}-')
    with zipfile.ZipFile(io.BytesIO(moved.content)) as kit:
        assert "skills/write-tests/skill.md" in kit.namelist() and "skills/review-pull-request/skill.md" not in kit.namelist()


def test_a_type_without_branches_uses_the_portals_own(harness, repositories, monkeypatch):
    monkeypatch.setattr(get_settings(), "default_agent_settings_branch", "dev")
    monkeypatch.setattr(get_settings(), "default_skill_branch", "dev")
    plain = _add_type(harness, "Plain", agent_settings_branch=None, skill_branch=None)
    token = _sign_in(harness, harness.alice)
    assert harness.client.get(f"/api/desktop/kits/{plain.id}", headers=_bearer(token)).status_code == 200


def test_a_kit_needs_a_signed_in_member_and_a_type_in_use(harness, repositories):
    dev = _add_type(harness)
    retired = _add_type(harness, "Retired", is_active=False)
    assert harness.client.get(f"/api/desktop/kits/{dev.id}").status_code == 401
    token = _sign_in(harness, harness.alice)
    assert harness.client.get(f"/api/desktop/kits/{retired.id}", headers=_bearer(token)).status_code == 404
    assert harness.client.get("/api/desktop/kits/no-such-type", headers=_bearer(token)).status_code == 404
    remove_from_allowlist(harness.db, "alice")
    assert harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token)).status_code == 401


def test_a_kit_that_cannot_be_made_says_so_without_the_portals_own_business(harness, repositories, caplog):
    dev = _add_type(harness, skill_branch="release/secret-branch")
    token = _sign_in(harness, harness.alice)
    with caplog.at_level("WARNING"):
        missing = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
    assert missing.status_code == 502 and missing.json()["detail"] == kits.UNREADABLE
    # Which branch of which repository it was is for whoever reads the Portal's log, not for every member's app.
    assert "secret-branch" not in missing.text and "engineering-flow-platform-skills" not in missing.text
    assert "secret-branch" in caplog.text

    reachable = _add_type(harness, "Other")
    repositories.fail["download_tarball"] = SourceUnavailable(reason="HTTP 503")
    away = harness.client.get(f"/api/desktop/kits/{reachable.id}", headers=_bearer(token))
    assert away.status_code == 502 and "503" not in away.text
    # GitHub is not asked again at once for a kit that could not be made, however many apps ask.
    repositories.fail.clear()
    asked = len(repositories.calls)
    assert harness.client.get(f"/api/desktop/kits/{reachable.id}", headers=_bearer(token)).status_code == 502
    assert len(repositories.calls) == asked
    # Nothing half-made is kept: half a minute later the next try builds it.
    kits.forget()
    assert harness.client.get(f"/api/desktop/kits/{reachable.id}", headers=_bearer(token)).status_code == 200


def test_a_download_that_is_no_archive_is_no_kit_and_no_error_page(harness, repositories):
    repositories.trees[SKILLS_SHA] = repositories.trees[SKILLS_SHA][:40]  # cut short on the way
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    broken = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
    assert broken.status_code == 502 and broken.json()["detail"] == kits.UNREADABLE


def test_a_kit_has_its_limits(harness, repositories, monkeypatch):
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    for limit, most in (("MAX_KIT_FILES", 2), ("MAX_KIT_BYTES", 20), ("MAX_SOURCE_ENTRIES", 3)):
        kits.forget()
        with monkeypatch.context() as lowered:
            lowered.setattr(kits, limit, most)
            refused = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
        assert refused.status_code == 502 and refused.json()["detail"] == kits.TOO_LARGE, limit
    kits.forget()
    assert harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token)).status_code == 200


def test_only_so_many_kits_are_made_at_a_time(harness, repositories):
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    taken = [kits._slots.acquire(blocking=False) for _ in range(kits.BUILDERS)]
    try:
        assert all(taken)
        busy = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
        assert busy.status_code == 502 and busy.json()["detail"] == kits.BUSY
        assert repositories.calls == []
    finally:
        for _ in taken:
            kits._slots.release()
    # Being busy is not remembered as a failure of the kit.
    assert harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token)).status_code == 200


def test_a_kit_takes_the_folder_the_portal_reads_of_each_repository(harness, repositories, monkeypatch):
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    whole = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token)).headers["etag"]

    monkeypatch.setattr(get_settings(), "default_skill_repo_subdir", "packs/dev/")
    repositories.trees[SKILLS_SHA] = _tarball(
        "dvnuo-skills-bbbbbbb",
        {"packs/dev/triage/SKILL.md": b"---\nname: triage\n---\n", "packs/ops/deploy/SKILL.md": b"---\nname: deploy\n---\n"},
    )
    answer = harness.client.get(f"/api/desktop/kits/{dev.id}", headers={**_bearer(token), "If-None-Match": whole})
    # The same two commits, another folder of them: another kit, so an app that holds the first one gets this one.
    assert answer.status_code == 200 and answer.headers["etag"] != whole
    with zipfile.ZipFile(io.BytesIO(answer.content)) as kit:
        skills = [name for name in kit.namelist() if name.startswith("skills/")]
    assert skills == ["skills/triage/SKILL.md"]

    # A folder that leaves the repository is refused, as it is for a hosted assistant: not the whole repository instead.
    monkeypatch.setattr(get_settings(), "default_skill_repo_subdir", "../elsewhere")
    assert harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token)).status_code == 502


def test_names_that_a_members_computer_cannot_write_are_left_out(harness, repositories):
    repositories.trees[SKILLS_SHA] = _tarball(
        "dvnuo-skills-bbbbbbb",
        {
            "triage/SKILL.md": b"---\nname: triage\n---\n",
            "triage/notes/.keep": b"",
            "triage/C:/Windows/evil.txt": b"x",
            "triage/a:stream": b"x",
            "triage/CON.md": b"x",
            "triage/trailing.": b"x",
            "triage/back\\slash.md": b"x",
            "triage/caf\udce9.md": b"x",
            "../outside.md": b"x",
        },
    )
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    answer = harness.client.get(f"/api/desktop/kits/{dev.id}", headers=_bearer(token))
    assert answer.status_code == 200
    with zipfile.ZipFile(io.BytesIO(answer.content)) as kit:
        assert [name for name in kit.namelist() if name.startswith("skills/")] == ["skills/triage/SKILL.md", "skills/triage/notes/.keep"]


# --- apps and tasks --------------------------------------------------------------------


def test_apps_are_listed_with_the_address_a_browser_opens(harness, monkeypatch):
    token = _sign_in(harness, harness.alice)
    # A Portal without apps says so, and the app shows no list.
    assert harness.client.get("/api/desktop/apps", headers=_bearer(token)).json() == {"enabled": False, "page": "", "apps": []}

    enable_apps(monkeypatch)
    mine = add_app(harness.db, harness.alice, slug="mindmap", name="Mind map", description="Draw one")
    shared = add_app(harness.db, harness.bob, slug="board", name="Board", visibility="public", current_release_id="rel-1")
    add_app(harness.db, harness.bob, slug="secret", name="Secret")
    add_app(harness.db, harness.bob, slug="draft", name="Draft", visibility="public")

    answer = harness.client.get("/api/desktop/apps", headers=_bearer(token)).json()
    assert answer["enabled"] is True and answer["page"] == "/app#/apps"
    assert [app["name"] for app in answer["apps"]] == ["Mind map", "Board"]
    own, other = answer["apps"]
    assert own == {
        "id": mine.id,
        "name": "Mind map",
        "description": "Draw one",
        "owner": "Alice <b>A</b>",
        "mine": True,
        "ready": False,  # registered, not deployed yet
        "url": "https://app.example.com/mindmap/",
        "page": f"/app#/apps/{mine.id}",
    }
    assert other["id"] == shared.id and other["mine"] is False and other["owner"] == "bob" and other["ready"] is True
    # Nothing that is the owner's alone travels: no repository, no token.
    assert "token" not in str(answer) and "repo" not in str(answer)
    assert harness.client.get("/api/desktop/apps").status_code == 401


def test_tasks_are_the_members_own_newest_first(harness):
    assistant = Agent(
        name="Reviewer", owner_user_id=harness.alice.id, image="efp:1", deployment_name="d", service_name="s", pvc_name="p", status="running"
    )
    harness.db.add(assistant)
    harness.db.commit()
    now = datetime.utcnow().replace(microsecond=0)

    def add(owner, title, status, age, visibility="private"):
        task = AgentTask(
            assignee_agent_id=assistant.id, source="portal", task_type="agent_async_task", title=title, status=status,
            owner_user_id=owner.id, created_at=now - timedelta(hours=age + 1), updated_at=now - timedelta(hours=age),
            visibility=visibility,
        )
        harness.db.add(task)
        harness.db.commit()
        return task

    old = add(harness.alice, "Review   the\nlogin change", "done", 5)
    new = add(harness.alice, None, "running", 1)
    add(harness.bob, "Bob's own", "queued", 0)
    shared = add(harness.bob, "Bob's, for his group to read", "queued", 0, visibility="public")
    # Alice may read that one on the Portal. The app lists her own.
    readable = AgentTaskRepository(harness.db).list_visible_to_user_summaries(user_id=harness.alice.id)
    assert shared.id in [task["id"] for task in readable]

    token = _sign_in(harness, harness.alice)
    answer = harness.client.get("/api/desktop/tasks", headers=_bearer(token)).json()
    assert answer["page"] == "/app#/tasks"
    assert [task["id"] for task in answer["tasks"]] == [new.id, old.id]
    assert answer["tasks"][0] == {
        "id": new.id,
        "title": "agent_async_task",
        "status": "running",
        "assistant": "Reviewer",
        "created": (now - timedelta(hours=2)).isoformat() + "Z",
        "updated": (now - timedelta(hours=1)).isoformat() + "Z",
        "page": f"/app#/tasks/{new.id}",
    }
    assert answer["tasks"][1]["title"] == "Review the login change"
    assert harness.client.get("/api/desktop/tasks").status_code == 401


def test_the_new_addresses_follow_the_rules_of_the_others(harness, repositories, monkeypatch):
    dev = _add_type(harness)
    token = _sign_in(harness, harness.alice)
    addresses = (f"/api/desktop/kits/{dev.id}", "/api/desktop/apps", "/api/desktop/tasks")
    monkeypatch.setattr(get_settings(), "desktop_minimum_version", "0.7.0")
    for address in addresses:
        old = harness.client.get(address, headers={**_bearer(token), "User-Agent": "EFP-Desktop/0.6.0"})
        assert old.status_code == 426, address
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", "")
    for address in addresses:
        assert harness.client.get(address, headers=_bearer(token)).status_code == 404, address
    assert SHA_1  # the helpers' own commit id stays importable for the apps' tests
