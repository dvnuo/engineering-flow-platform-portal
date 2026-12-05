"""An administrator pulls the desktop app and its tools from their GitHub releases, and the Portal offers them."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import threading
import time
from types import SimpleNamespace
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from _apps_helpers import add_group, add_user, make_database
from app.config import get_settings
from app.db import get_db
from app.services.desktop import catalogue, platforms, pull, release as app_release, store

TOKEN = "portal-token"
API = "api.github.test"
FILES = "objects.github.test"
SIGNATURE = base64.b64encode(b"s" * 64).decode()

IMAGE_JIRA = b"MZ jira from the image"
IMAGE_AWS = b"PK\x03\x04 aws from the image"
NEW_JIRA = b"MZ jira from release v1.4.0"
NEW_KUBECTL = b"MZ kubectl from release v1.4.0"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _statement(program: bytes, version: str, **changed) -> bytes:
    said = {"version": version, "size": len(program), "sha256": _sha(program), "signature": SIGNATURE}
    said.update(changed)
    return json.dumps(said).encode()


def _app_files(version: str, program: bytes = b"", **changed) -> dict:
    program = program or f"MZ efp desktop {version}".encode()
    return {app_release.APP_FILE: program, app_release.RELEASE_FILE: _statement(program, version, **changed)}


def _package(files: dict, listed=None, platform: str = "") -> bytes:
    """A tools package: the files, and the manifest that lists them (or the one given)."""
    if listed is None:
        listed = [{"name": name, "size": len(data), "sha256": _sha(data)} for name, data in files.items()]
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        if listed is not False:
            said = {"version": "v1.4.0", "files": listed}
            if platform:
                said["platform"] = platform
            archive.writestr(pull.MANIFEST, json.dumps(said))
    return packed.getvalue()


class FakeGitHub:
    """The API on one host and the files on another, as GitHub serves a release."""

    def __init__(self) -> None:
        self.releases: dict[str, dict] = {}
        self.files: dict[int, bytes] = {}
        self.calls: list[tuple[str, str, bool]] = []
        self.status = 0
        self.digests = True
        self.stated_size: dict[str, int] = {}
        self.hold: threading.Event | None = None

    def publish(self, repo: str, tag: str, files: dict) -> None:
        assets = []
        for name, data in files.items():
            number = len(self.files) + 1
            self.files[number] = data
            assets.append({"id": number, "name": name, "data": data})
        self.releases[repo] = {"tag": tag, "assets": assets}

    def asked(self, host: str) -> list[str]:
        return [path for seen, path, _signed in self.calls if seen == host]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        self.calls.append((host, path, "authorization" in request.headers))
        if host == API:
            if self.status:
                return httpx.Response(self.status, json={"message": "no"})
            if request.headers.get("authorization") != f"Bearer {TOKEN}":
                return httpx.Response(401, json={"message": "Bad credentials"})
            latest = re.fullmatch(r"/repos/([^/]+/[^/]+)/releases/latest", path)
            if latest:
                release = self.releases.get(latest.group(1))
                if release is None:
                    return httpx.Response(404, json={"message": "Not Found"})
                listed = []
                for asset in release["assets"]:
                    item = {"id": asset["id"], "name": asset["name"], "size": self.stated_size.get(asset["name"], len(asset["data"]))}
                    if self.digests:
                        item["digest"] = "sha256:" + _sha(asset["data"])
                    listed.append(item)
                return httpx.Response(200, json={"tag_name": release["tag"], "published_at": "2026-12-04T08:00:00Z", "assets": listed})
            asset = re.fullmatch(r"/repos/[^/]+/[^/]+/releases/assets/(\d+)", path)
            if asset and request.headers.get("accept") == "application/octet-stream":
                return httpx.Response(302, headers={"location": f"https://{FILES}/file/{asset.group(1)}?signed=1"})
            return httpx.Response(404, json={"message": "Not Found"})
        if host == FILES:
            if self.hold is not None:
                self.hold.wait(10)
            return httpx.Response(200, content=self.files[int(path.rsplit("/", 1)[-1])])
        return httpx.Response(404)


@pytest.fixture
def portal(monkeypatch, tmp_path):
    from app.main import app
    import app.desktop_pages as pages
    import app.web as web_module

    image = tmp_path / "image"
    image.mkdir()
    (image / "jira.exe").write_bytes(IMAGE_JIRA)
    (image / "aws.zip").write_bytes(IMAGE_AWS)
    releases = tmp_path / "releases"
    settings = get_settings()
    monkeypatch.setattr(settings, "desktop_tools_dir", str(image))
    monkeypatch.setattr(settings, "desktop_releases_dir", str(releases))
    monkeypatch.setattr(settings, "desktop_app_repo", "acme/desktop")
    monkeypatch.setattr(settings, "desktop_tools_repo", "acme/tools")
    monkeypatch.setattr(settings, "desktop_github_token", TOKEN)
    monkeypatch.setattr(settings, "apps_github_api_url", f"https://{API}")
    for forget in (catalogue.reset_digests, store.forget, pull.forget):
        forget()

    factory, _engine = make_database()
    db = factory()
    add_group(db, "Default", is_default=True)
    root = add_user(db, "root", role="admin")
    lead = add_user(db, "lead", role="group_admin")
    alice = add_user(db, "alice")

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(pages, "SessionLocal", factory)
    viewer = {"value": (root, None)}
    monkeypatch.setattr(web_module, "_session_user_access", lambda _request: viewer["value"])
    monkeypatch.setattr(web_module, "sso_enabled", lambda: True)

    github = FakeGitHub()
    monkeypatch.setattr(pull, "_github", lambda: pull.GitHub(transport=httpx.MockTransport(github)))

    client = TestClient(app)
    try:
        yield SimpleNamespace(client=client, github=github, image=image, releases=releases, viewer=viewer, root=root, lead=lead, alice=alice, web=web_module)
    finally:
        for kind in store.KINDS:
            pull.wait(kind)
        app.dependency_overrides.pop(get_db, None)
        db.close()
        for forget in (catalogue.reset_digests, store.forget, pull.forget):
            forget()


def _page(portal):
    page = portal.client.get("/desktop/releases")
    assert page.status_code == 200
    return page.text


def _press(portal, kind, what="pull", page_text=None):
    """Press a button of the page; returns the pull once it is over."""
    form_token = re.search(r'name="token" value="([^"]+)"', page_text or _page(portal)).group(1)
    answer = portal.client.post(f"/desktop/releases/{what}", data={"kind": kind, "token": form_token}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/desktop/releases"
    return pull.wait(kind)


def _card(page_text, kind):
    return re.search(rf'<li[^>]*data-desktop-release="{kind}".*?</li>', page_text, re.S).group(0)


def _incoming(portal, kind):
    home = portal.releases / kind
    return [entry.name for entry in home.iterdir() if entry.name.startswith(store.INCOMING)] if home.is_dir() else []


# --- the app -------------------------------------------------------------------------------


def test_an_administrator_pulls_the_app_and_members_get_it_from_the_portal(portal):
    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1"))
    assert portal.client.get("/api/desktop/release").status_code == 404

    page = _page(portal)
    card = _card(page, "app")
    assert "Windows: no app yet" in card and "Mac: no app yet" in card
    assert "The latest release of acme/desktop is v0.5.1." in card
    assert "Pull v0.5.1" in card and "data-release-back" not in card

    done = _press(portal, "app", page_text=page)
    assert (done.state, done.tag, done.percent) == (pull.DONE, "v0.5.1", 100)

    offered = portal.client.get("/api/desktop/release").json()
    program = f"MZ efp desktop 0.5.1".encode()
    assert (offered["version"], offered["sha256"], offered["signature"]) == ("0.5.1", _sha(program), SIGNATURE)
    assert portal.client.get(offered["url"]).content == program

    card = _card(_page(portal), "app")
    assert "Windows: EFP Desktop 0.5.1" in card and "Mac: no app yet" in card and "Release v0.5.1 was pulled." in card
    assert re.search(r'From release v0\.5\.1, pulled <time datetime="20\d\d-[^"]+Z">[^<]+</time> by root\.', card)
    # The image holds no app, so going back from the only release is offering none.
    assert "That is the one in use." in card and "Pull v0.5.1 again" in card and "Stop offering v0.5.1" in card

    # The Portal's token went to the API and never to where the files are kept.
    assert {signed for host, _path, signed in portal.github.calls if host == API} == {True}
    assert {signed for host, _path, signed in portal.github.calls if host == FILES} == {False}
    assert len(portal.github.asked(FILES)) == 2
    assert _incoming(portal, "app") == []
    kept = store.kept(store.APP)
    assert (kept.current.tag, kept.current.by, kept.current.about, kept.previous) == ("v0.5.1", "root", "0.5.1", None)


def test_a_pulled_app_is_offered_instead_of_the_images_and_going_back_returns_to_it(portal):
    old = _app_files("0.5.0")
    (portal.image / app_release.APP_FILE).write_bytes(old[app_release.APP_FILE])
    (portal.image / app_release.RELEASE_FILE).write_bytes(old[app_release.RELEASE_FILE])
    assert app_release.current().version == "0.5.0"
    assert "That came with this Portal&#39;s image." in _card(_page(portal), "app")

    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1"))
    assert _press(portal, "app").state == pull.DONE
    assert app_release.current().version == "0.5.1"
    card = _card(_page(portal), "app")
    assert "Go back to the image&#39;s" in card and "data-release-done" in card

    portal.github.publish("acme/desktop", "v0.6.0", _app_files("0.6.0"))
    pull.forget()
    page = _page(portal)
    assert "Pull v0.6.0" in _card(page, "app")
    assert _press(portal, "app", page_text=page).state == pull.DONE
    assert app_release.current().version == "0.6.0"
    kept = store.kept(store.APP)
    assert (kept.current.tag, kept.previous.tag) == ("v0.6.0", "v0.5.1")

    # Back to the release before, and back again to the newer one: the two change places.
    page = _page(portal)
    assert "Go back to v0.5.1" in _card(page, "app")
    _press(portal, "app", "back", page)
    assert app_release.current().version == "0.5.1"
    # What the last pull brought is no longer the one in use: the page stops saying it was pulled.
    card = _card(_page(portal), "app")
    assert "data-release-done" not in card and "Go back to v0.6.0" in card and "Pull v0.6.0" in card and "again" not in card
    _press(portal, "app", "back")
    assert app_release.current().version == "0.6.0"

    # With nothing before it, back is the image's.
    first = store.kept(store.APP).current
    store._write(portal.releases / "app", store.Kept(current=first))
    _press(portal, "app", "back")
    assert app_release.current().version == "0.5.0"
    assert store.kept(store.APP) == store.Kept(current=None, previous=first)


@pytest.mark.parametrize(
    "files, said",
    [
        (_app_files("0.5.1", sha256="0" * 64), "does not describe the program beside it"),
        (_app_files("0.5.1", program=b"\x7fELF not for Windows"), "does not describe the program beside it"),
        ({app_release.APP_FILE: b"MZ alone"}, "has no file named efp-desktop.release.json"),
        ({app_release.RELEASE_FILE: _statement(b"MZ x", "0.5.1")}, "has no file named efp-desktop.exe"),
    ],
)
def test_a_release_of_the_app_that_is_not_whole_changes_nothing(portal, files, said):
    portal.github.publish("acme/desktop", "v0.5.0", _app_files("0.5.0"))
    assert _press(portal, "app").state == pull.DONE

    portal.github.publish("acme/desktop", "v0.5.1", files)
    pull.forget()
    failed = _press(portal, "app")
    assert failed.state == pull.FAILED and said in failed.message.format(**failed.params)
    assert app_release.current().version == "0.5.0"
    assert store.kept(store.APP).current.tag == "v0.5.0" and _incoming(portal, "app") == []
    card = _card(_page(portal), "app")
    assert "data-release-failed" in card and said in card and "Windows: EFP Desktop 0.5.0" in card


def test_a_file_that_arrives_other_than_the_release_lists_it_is_refused(portal):
    files = _app_files("0.5.1")
    portal.github.publish("acme/desktop", "v0.5.1", files)
    portal.github.stated_size[app_release.APP_FILE] = len(files[app_release.APP_FILE]) + 1
    failed = _press(portal, "app")
    assert failed.state == pull.FAILED and "did not arrive as release v0.5.1 lists it" in failed.message.format(**failed.params)
    assert app_release.current() is None and _incoming(portal, "app") == []

    # A GitHub that states no checksum: the size still has to be the listed one.
    portal.github.stated_size[app_release.APP_FILE] = len(files[app_release.APP_FILE]) - 1
    portal.github.digests = False
    pull.forget()
    assert _press(portal, "app").state == pull.FAILED

    portal.github.stated_size.clear()
    pull.forget()
    assert _press(portal, "app").state == pull.DONE


# --- the tools -----------------------------------------------------------------------------


def test_pulled_tools_are_offered_and_the_images_fill_in_what_the_release_lacks(portal):
    package = _package({"jira.exe": NEW_JIRA, "kubectl.exe": NEW_KUBECTL, "rogue.exe": b"MZ not a tool the Portal knows", "notes.txt": b"hello"})
    portal.github.publish("acme/tools", "v1.4.0", {pull.TOOLS_PACKAGE: package, "efp-bridge-windows-amd64.zip": b"PK something else"})

    page = _page(portal)
    card = _card(page, "tools")
    assert "Windows: 2 tools" in card and "That came with this Portal&#39;s image." in card
    assert "The latest release of acme/tools is v1.4.0." in card

    done = _press(portal, "tools", page_text=page)
    assert (done.state, done.tag) == (pull.DONE, "v1.4.0")
    offered = {tool["name"]: tool for tool in catalogue.offered_tools()}
    assert set(offered) == {"jira", "kubectl", "aws"}
    assert offered["jira"]["sha256"] == _sha(NEW_JIRA) and offered["kubectl"]["sha256"] == _sha(NEW_KUBECTL)
    assert offered["aws"]["sha256"] == _sha(IMAGE_AWS)

    pulled = store.current_dir(store.TOOLS)
    assert sorted(entry.name for entry in pulled.iterdir()) == ["jira.exe", "kubectl.exe"]
    assert store.kept(store.TOOLS).current.about == "2"
    card = _card(_page(portal), "tools")
    assert "Windows: 3 tools" in card and "by root." in card
    assert "1 of them is not in that release and comes with this Portal&#39;s image." in card
    assert len(portal.github.asked(FILES)) == 1  # the package, and nothing else of the release

    _press(portal, "tools", "back")
    assert {tool["name"]: tool["sha256"] for tool in catalogue.offered_tools()} == {"jira": _sha(IMAGE_JIRA), "aws": _sha(IMAGE_AWS)}


def test_a_portal_whose_image_holds_nothing_gets_its_desktop_side_by_a_pull(portal):
    for entry in portal.image.iterdir():
        entry.unlink()
    assert catalogue.desktop_enabled() is False
    assert portal.client.get("/desktop/devices").status_code == 404
    assert "Windows: no tools yet" in _card(_page(portal), "tools")

    portal.github.publish("acme/tools", "v1.4.0", {pull.TOOLS_PACKAGE: _package({"jira.exe": NEW_JIRA, "aws.zip": IMAGE_AWS})})
    pull.forget()
    assert _press(portal, "tools").state == pull.DONE
    assert catalogue.desktop_enabled() is True
    assert portal.client.get("/desktop/devices").status_code == 200

    get_settings().desktop_tools_dir = ""
    assert catalogue.desktop_enabled() is True and catalogue.tool_file("jira")[0].read_bytes() == NEW_JIRA


@pytest.mark.parametrize(
    "package, said",
    [
        (_package({"jira.exe": NEW_JIRA}, listed=[{"name": "jira.exe", "size": len(NEW_JIRA), "sha256": "0" * 64}]), "jira.exe in the tools package of release v1.4.0 is not as its manifest lists it"),
        (_package({"jira.exe": NEW_JIRA}, listed=[{"name": "jira.exe", "size": len(NEW_JIRA) + 1, "sha256": _sha(NEW_JIRA)}]), "is not as its manifest lists it"),
        (_package({"jira.exe": NEW_JIRA}, listed=[{"name": "jira.exe", "size": True, "sha256": _sha(NEW_JIRA)}]), "is not as its manifest lists it"),
        (_package({"kubectl.exe": NEW_KUBECTL}, listed=[{"name": "jira.exe", "size": 1, "sha256": "0" * 64}]), "is not as its manifest lists it"),
        (_package({"jira.exe": b"\x7fELF a Linux build"}), "is not as its manifest lists it"),
        (_package({"jira.exe": NEW_JIRA}, listed=False), "cannot be read"),
        (_package({"jira.exe": NEW_JIRA}, listed={"jira.exe": 1}), "holds none of the tools this Portal offers"),
        (_package({"rogue.exe": b"MZ rogue", "../jira.exe": NEW_JIRA}), "holds none of the tools this Portal offers"),
        (b"not a zip at all", "cannot be read"),
    ],
)
def test_a_tools_package_that_is_not_as_listed_changes_nothing(portal, package, said):
    portal.github.publish("acme/tools", "v1.4.0", {pull.TOOLS_PACKAGE: package})
    failed = _press(portal, "tools")
    assert failed.state == pull.FAILED and said in failed.message.format(**failed.params)
    assert store.kept(store.TOOLS) == store.Kept() and _incoming(portal, "tools") == []
    assert {tool["name"]: tool["sha256"] for tool in catalogue.offered_tools()} == {"jira": _sha(IMAGE_JIRA), "aws": _sha(IMAGE_AWS)}
    assert not list((portal.releases).rglob("jira.exe"))


def test_a_release_without_the_tools_package_says_which_file_is_missing(portal):
    portal.github.publish("acme/tools", "v1.3.0", {"efp-bridge-windows-amd64.zip": b"PK bridge"})
    failed = _press(portal, "tools")
    assert failed.message.format(**failed.params) == f"Release v1.3.0 of acme/tools has no file named {pull.TOOLS_PACKAGE}."


# --- a Mac -----------------------------------------------------------------------------------

MAC = platforms.MAC
MAC_APP_FILE = "efp-desktop-darwin-arm64.zip"
MAC_RELEASE_FILE = "efp-desktop-darwin-arm64.release.json"
MAC_TOOLS_PACKAGE = "efp-desktop-tools-darwin-arm64.zip"
MAC_APP = b"PK\x03\x04 EFP Desktop.app"
MAC_JIRA = b"\xcf\xfa\xed\xfe jira for a Mac"
MAC_AWS = b"PK\x03\x04 the aws folder for a Mac"


def _mac_app_files(version: str, program: bytes = MAC_APP, **changed) -> dict:
    changed.setdefault("platform", MAC)
    return {MAC_APP_FILE: program, MAC_RELEASE_FILE: _statement(program, version, **changed)}


def _files_of(base: Path) -> list[str]:
    return sorted(path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file())


def test_a_release_with_the_app_for_both_is_pulled_whole_and_each_computer_gets_its_own(portal):
    files = {**_app_files("0.5.1"), **_mac_app_files("0.5.1")}
    portal.github.publish("acme/desktop", "v0.5.1", files)
    done = _press(portal, "app")
    assert (done.state, done.tag, done.percent) == (pull.DONE, "v0.5.1", 100)

    windows = portal.client.get("/api/desktop/release").json()
    mac = portal.client.get(f"/api/desktop/release?platform={MAC}").json()
    assert (windows["platform"], windows["version"], windows["url"]) == ("windows-amd64", "0.5.1", "/api/desktop/release/efp-desktop.exe")
    assert (mac["platform"], mac["version"], mac["sha256"], mac["url"]) == (MAC, "0.5.1", _sha(MAC_APP), f"/api/desktop/release/{MAC_APP_FILE}")
    assert portal.client.get(windows["url"]).content == files[app_release.APP_FILE]
    assert portal.client.get(mac["url"]).content == MAC_APP

    # The Windows files where they always were, the Mac's in the folder of its name.
    assert _files_of(store.current_dir(store.APP)) == [
        f"darwin-arm64/{MAC_RELEASE_FILE}",
        f"darwin-arm64/{MAC_APP_FILE}",
        "efp-desktop.exe",
        "efp-desktop.release.json",
    ]
    card = _card(_page(portal), "app")
    assert "Windows: EFP Desktop 0.5.1" in card and "Mac: EFP Desktop 0.5.1" in card
    assert len(portal.github.asked(FILES)) == 4 and _incoming(portal, "app") == []


def test_a_release_with_the_mac_app_alone_leaves_the_windows_one_as_it_was(portal):
    for name, data in _app_files("0.5.0").items():
        (portal.image / name).write_bytes(data)
    portal.github.publish("acme/desktop", "v0.6.0", _mac_app_files("0.6.0"))
    assert _press(portal, "app").state == pull.DONE
    assert app_release.current().version == "0.5.0" and app_release.current(MAC).version == "0.6.0"
    assert store.kept(store.APP).current.about == "0.6.0"
    card = _card(_page(portal), "app")
    assert "Windows: EFP Desktop 0.5.0" in card and "Mac: EFP Desktop 0.6.0" in card

    _press(portal, "app", "back")
    assert app_release.current().version == "0.5.0" and app_release.current(MAC) is None


@pytest.mark.parametrize(
    "mac, said",
    [
        ({MAC_APP_FILE: MAC_APP}, f"has no file named {MAC_RELEASE_FILE}"),
        ({MAC_RELEASE_FILE: _statement(MAC_APP, "0.5.1", platform=MAC)}, f"has no file named {MAC_APP_FILE}"),
        (_mac_app_files("0.5.1", platform=""), "does not describe the program beside it"),
        (_mac_app_files("0.5.1", platform="windows-amd64"), "does not describe the program beside it"),
        (_mac_app_files("0.5.1", program=b"MZ the Windows program under the Mac's name"), "does not describe the program beside it"),
        (_mac_app_files("0.5.1", sha256="0" * 64), "does not describe the program beside it"),
    ],
)
def test_a_mac_app_that_is_not_whole_fails_the_pull_and_the_windows_one_with_it(portal, mac, said):
    portal.github.publish("acme/desktop", "v0.5.0", _app_files("0.5.0"))
    assert _press(portal, "app").state == pull.DONE

    portal.github.publish("acme/desktop", "v0.5.1", {**_app_files("0.5.1"), **mac})
    pull.forget()
    failed = _press(portal, "app")
    assert failed.state == pull.FAILED and said in failed.message.format(**failed.params)
    assert app_release.current().version == "0.5.0" and app_release.current(MAC) is None
    assert store.kept(store.APP).current.tag == "v0.5.0" and _incoming(portal, "app") == []


def test_a_windows_statement_that_names_a_mac_is_not_taken(portal):
    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1", platform=MAC))
    failed = _press(portal, "app")
    assert failed.state == pull.FAILED and "does not describe the program beside it" in failed.message.format(**failed.params)
    assert app_release.current() is None


def test_the_tools_of_both_are_pulled_and_each_computer_is_offered_its_own(portal):
    windows = _package({"jira.exe": NEW_JIRA, "kubectl.exe": NEW_KUBECTL}, platform="windows-amd64")
    mac = _package({"jira": MAC_JIRA, "aws.zip": MAC_AWS, "jira.exe": NEW_JIRA, "rogue": b"\xcf\xfa\xed\xfe not a tool"}, platform=MAC)
    portal.github.publish("acme/tools", "v1.4.0", {pull.TOOLS_PACKAGE: windows, MAC_TOOLS_PACKAGE: mac})
    assert "Mac: no tools yet" in _card(_page(portal), "tools")

    done = _press(portal, "tools")
    assert (done.state, done.percent) == (pull.DONE, 100)
    assert _files_of(store.current_dir(store.TOOLS)) == ["darwin-arm64/aws.zip", "darwin-arm64/jira", "jira.exe", "kubectl.exe"]
    assert store.kept(store.TOOLS).current.about == "4"

    for_windows = {tool["name"]: tool for tool in catalogue.offered_tools()}
    for_mac = {tool["name"]: tool for tool in catalogue.offered_tools(MAC)}
    assert {name: tool["sha256"] for name, tool in for_windows.items()} == {"jira": _sha(NEW_JIRA), "kubectl": _sha(NEW_KUBECTL), "aws": _sha(IMAGE_AWS)}
    assert {name: tool["sha256"] for name, tool in for_mac.items()} == {"jira": _sha(MAC_JIRA), "aws": _sha(MAC_AWS)}
    assert (for_mac["jira"]["archive"], for_mac["aws"]["archive"]) == ("", "zip")
    assert for_mac["jira"]["url"] == f"/api/desktop/tools/jira?platform={MAC}"

    card = _card(_page(portal), "tools")
    assert "Windows: 3 tools" in card and "Mac: 2 tools" in card
    assert "1 of them is not in that release and comes with this Portal&#39;s image." in card
    assert len(portal.github.asked(FILES)) == 2

    _press(portal, "tools", "back")
    assert catalogue.offered_tools(MAC) == [] and set(tool["name"] for tool in catalogue.offered_tools()) == {"jira", "aws"}


def test_a_release_with_the_mac_tools_alone_adds_them_beside_the_images(portal):
    portal.github.publish("acme/tools", "v1.4.0", {MAC_TOOLS_PACKAGE: _package({"jira": MAC_JIRA}, platform=MAC)})
    assert _press(portal, "tools").state == pull.DONE
    assert _files_of(store.current_dir(store.TOOLS)) == ["darwin-arm64/jira"]
    assert {tool["name"]: tool["sha256"] for tool in catalogue.offered_tools()} == {"jira": _sha(IMAGE_JIRA), "aws": _sha(IMAGE_AWS)}
    assert {tool["name"]: tool["sha256"] for tool in catalogue.offered_tools(MAC)} == {"jira": _sha(MAC_JIRA)}
    card = _card(_page(portal), "tools")
    assert "Windows: 2 tools" in card and "Mac: 1 tool" in card
    assert "2 of them are not in that release and come with this Portal&#39;s image." in card


@pytest.mark.parametrize(
    "mac, said",
    [
        (_package({"jira": NEW_JIRA}, platform=MAC), "jira in the tools package of release v1.4.0 is not as its manifest lists it"),
        (_package({"jira": MAC_JIRA}), f"{MAC_TOOLS_PACKAGE} of release v1.4.0 was packed for another platform than its name says"),
        (_package({"jira": MAC_JIRA}, platform="windows-amd64"), "was packed for another platform than its name says"),
        (_package({"jira.exe": NEW_JIRA}, platform=MAC), "holds none of the tools this Portal offers"),
        (b"not a zip at all", "cannot be read"),
    ],
)
def test_mac_tools_that_are_not_as_listed_fail_the_pull_and_the_windows_ones_with_them(portal, mac, said):
    portal.github.publish("acme/tools", "v1.4.0", {pull.TOOLS_PACKAGE: _package({"jira.exe": NEW_JIRA}), MAC_TOOLS_PACKAGE: mac})
    failed = _press(portal, "tools")
    assert failed.state == pull.FAILED and said in failed.message.format(**failed.params)
    assert store.kept(store.TOOLS) == store.Kept() and _incoming(portal, "tools") == []
    assert {tool["name"]: tool["sha256"] for tool in catalogue.offered_tools()} == {"jira": _sha(IMAGE_JIRA), "aws": _sha(IMAGE_AWS)}
    assert catalogue.offered_tools(MAC) == []


def test_a_windows_package_that_says_it_is_a_macs_is_not_taken(portal):
    portal.github.publish("acme/tools", "v1.4.0", {pull.TOOLS_PACKAGE: _package({"jira.exe": NEW_JIRA}, platform=MAC)})
    failed = _press(portal, "tools")
    assert failed.state == pull.FAILED
    assert failed.message.format(**failed.params) == f"{pull.TOOLS_PACKAGE} of release v1.4.0 was packed for another platform than its name says. Nothing was changed."


def test_files_put_by_hand_in_the_images_mac_folder_are_offered_to_a_mac(portal):
    home = portal.image / MAC
    home.mkdir()
    (home / "jira").write_bytes(MAC_JIRA)
    for name, data in _mac_app_files("0.6.1").items():
        (home / name).write_bytes(data)
    catalogue.reset_digests()

    assert [tool["name"] for tool in catalogue.offered_tools(MAC)] == ["jira"]
    assert app_release.current(MAC).version == "0.6.1" and app_release.current() is None
    page = _page(portal)
    assert "Mac: EFP Desktop 0.6.1" in _card(page, "app") and "That came with this Portal&#39;s image." in _card(page, "app")
    assert "Windows: 2 tools" in _card(page, "tools") and "Mac: 1 tool" in _card(page, "tools")


# --- GitHub ----------------------------------------------------------------------------------


def test_what_github_refuses_is_said_on_the_page_and_the_page_still_opens(portal, monkeypatch):
    card = _card(_page(portal), "app")
    assert "acme/desktop has no release that the Portal&#39;s token can read." in card and "Pull the latest release" in card

    portal.github.status = 401
    pull.forget()
    assert "GitHub does not accept the Portal&#39;s token." in _card(_page(portal), "tools")
    failed = _press(portal, "app")
    assert failed.state == pull.FAILED and "EFP_DESKTOP_GITHUB_TOKEN" in failed.message

    portal.github.status = 502
    pull.forget()
    assert "GitHub answered 502 for acme/desktop." in _card(_page(portal), "app")

    def unreachable(_request):
        raise httpx.ConnectError(f"cannot connect with {TOKEN}")

    monkeypatch.setattr(pull, "_github", lambda: pull.GitHub(transport=httpx.MockTransport(unreachable)))
    pull.forget()
    page = _page(portal)
    assert f"GitHub could not be reached at {API}:" in page and TOKEN not in page

    monkeypatch.setattr(get_settings(), "desktop_app_repo", "not a repository")
    pull.forget()
    assert "Set EFP_DESKTOP_APP_REPO to owner/name." in _card(_page(portal), "app")
    assert _press(portal, "app").state == pull.FAILED


def test_the_portals_own_token_is_used_unless_the_desktop_has_one(portal, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "desktop_github_token", "")
    monkeypatch.setattr(settings, "git_repo_auth_pat", "the-clone-token")
    assert pull.token() == "the-clone-token"
    monkeypatch.setattr(settings, "desktop_github_token", " own ")
    assert pull.token() == "own"
    assert pull.repo_of(store.APP) == "acme/desktop" and pull.repo_of(store.TOOLS) == "acme/tools"
    monkeypatch.setattr(settings, "desktop_tools_repo", "https://github.com/acme/tools")
    assert pull.repo_of(store.TOOLS) == ""


def test_github_is_asked_for_the_latest_release_once_a_minute(portal):
    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1"))
    for _ in range(3):
        _page(portal)
    assert portal.github.asked(API).count("/repos/acme/desktop/releases/latest") == 1


def test_a_link_to_a_file_is_followed_only_over_tls(portal, monkeypatch):
    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1"))

    def plain(request):
        answer = portal.github(request)
        if answer.status_code == 302:
            answer.headers["location"] = answer.headers["location"].replace("https://", "http://")
        return answer

    monkeypatch.setattr(pull, "_github", lambda: pull.GitHub(transport=httpx.MockTransport(plain)))
    failed = _press(portal, "app")
    assert failed.state == pull.FAILED and "not one the Portal understands" in failed.message
    assert portal.github.asked(FILES) == []


# --- one pull at a time, and who may ---------------------------------------------------------


def test_one_pull_of_a_kind_at_a_time_and_the_page_says_how_far_it_is(portal):
    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1"))
    portal.github.hold = threading.Event()
    page = _page(portal)
    form_token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    try:
        assert portal.client.post("/desktop/releases/pull", data={"kind": "app", "token": form_token}, follow_redirects=False).status_code == 303
        deadline = time.monotonic() + 10
        while not portal.github.asked(FILES) and time.monotonic() < deadline:
            time.sleep(0.02)
        running = pull.job(store.APP)
        assert running.state == pull.RUNNING and running.tag == "v0.5.1"
        assert pull.start(store.APP, "root") is False

        card = _card(_page(portal), "app")
        assert "data-release-running" in card and "Pulling v0.5.1: 0%" in card
        assert "data-release-pull" not in card and "data-release-back" not in card
        # The other kind is not held up.
        assert "data-release-pull" in _card(_page(portal), "tools")
        assert _incoming(portal, "app") != [] and app_release.current() is None
    finally:
        portal.github.hold.set()
    assert pull.wait(store.APP).state == pull.DONE
    assert app_release.current().version == "0.5.1"


def test_only_a_system_administrator_sees_the_page_or_changes_anything(portal):
    portal.github.publish("acme/desktop", "v0.5.1", _app_files("0.5.1"))
    form_token = re.search(r'name="token" value="([^"]+)"', _page(portal)).group(1)

    for someone in (portal.alice, portal.lead):
        portal.viewer["value"] = (someone, None)
        assert portal.client.get("/desktop/releases").status_code == 404
        for what in ("pull", "back"):
            assert portal.client.post(f"/desktop/releases/{what}", data={"kind": "app", "token": form_token}).status_code == 404

    portal.viewer["value"] = (None, "missing_session")
    signed_out = portal.client.get("/desktop/releases", follow_redirects=False)
    assert signed_out.status_code == 302 and signed_out.headers["location"] == "/login/sso?next=%2Fdesktop%2Freleases"
    assert portal.client.post("/desktop/releases/pull", data={"kind": "app", "token": form_token}, follow_redirects=False).status_code == 302

    # The form's value is made for one administrator: another's, or none, starts nothing.
    portal.viewer["value"] = (portal.root, None)
    for fields in ({"kind": "app"}, {"kind": "app", "token": "made-up"}, {"kind": "everything", "token": form_token}):
        assert portal.client.post("/desktop/releases/pull", data=fields, follow_redirects=False).status_code == 303
    assert pull.job(store.APP) is None and app_release.current() is None

    page = portal.client.get("/desktop/releases")
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"


def test_the_way_to_the_page_is_shown_to_system_administrators_only(portal):
    devices = portal.client.get("/desktop/devices")
    assert devices.status_code == 200 and 'href="/desktop/releases" data-desktop-releases-link' in devices.text
    portal.viewer["value"] = (portal.lead, None)
    assert "data-desktop-releases-link" not in portal.client.get("/desktop/devices").text

    source = Path("app/templates/app.html").read_text(encoding="utf-8")
    item = source.index('id="desktop-releases-nav-item"')
    block = source.rindex("{% if is_system_admin %}", 0, item)
    assert "{% endif %}\n          </div>" in source[item:] and source.count("{% if is_administrator %}", block, item) == 0
    script = Path("app/static/js/auth_form.js").read_text(encoding="utf-8")
    assert 'candidate === "/desktop/releases"' in script


# --- where the releases are kept ---------------------------------------------------------------


def test_the_releases_directory_keeps_the_one_in_use_and_the_one_before(portal):
    def pulled(tag):
        staged = store.incoming(store.TOOLS)
        (staged / "jira.exe").write_bytes(f"MZ {tag}".encode())
        return store.adopt(store.TOOLS, staged, tag=tag, by="root", about="1")

    first, second, third = pulled("v1"), pulled("v2"), pulled("release/3 ..")
    assert re.fullmatch(r"release_3-[0-9a-f]{6}", third.dir)
    home = portal.releases / "tools"
    kept = store.kept(store.TOOLS)
    assert (kept.current, kept.previous) == (third, second)
    assert store.current_dir(store.TOOLS) == home / third.dir

    # What current.json no longer names goes once it is old; a download in progress is left alone.
    unfinished = store.incoming(store.TOOLS)
    assert (home / first.dir).is_dir()
    long_ago = time.time() - store.ABANDONED_SECONDS - 60
    os.utime(home / first.dir, (long_ago, long_ago))
    store._prune(store.TOOLS)
    assert not (home / first.dir).exists() and unfinished.is_dir() and (home / second.dir).is_dir()
    os.utime(unfinished, (long_ago, long_ago))
    store._prune(store.TOOLS)
    assert not unfinished.exists()

    # current.json is read as data: a name that is not a plain directory here is no release.
    for name in ("../image", "", "missing-000000", ".hidden", "a/b"):
        (home / store.POINTER).write_text(json.dumps({"current": {"tag": "x", "dir": name}}), encoding="utf-8")
        store.forget()
        assert store.kept(store.TOOLS) == store.Kept() and store.current_dir(store.TOOLS) is None
    for text in ("[1]", "{not json", "x" * (store.POINTER_MAX_BYTES + 1)):
        (home / store.POINTER).write_text(text, encoding="utf-8")
        assert store.kept(store.TOOLS) == store.Kept()
    assert store.go_back(store.APP) is False

    get_settings().desktop_releases_dir = ""
    store.forget()
    assert store.root() is None and store.current_dir(store.TOOLS) is None
    with pytest.raises(store.StoreError):
        store.incoming(store.TOOLS)
    assert catalogue.tool_file("jira")[0].read_bytes() == IMAGE_JIRA
