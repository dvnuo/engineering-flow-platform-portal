"""Conversations shared from EFP Desktop: the copy the app sends, who may open its link, and the page."""

import base64
import hashlib
import json

import pytest

from _apps_helpers import add_user
from app.config import get_settings
from app.models import AuditLog, DesktopShare, DesktopShareFile, Group
from app.services.desktop import shares
from test_desktop_client import _as, _bearer, _sign_in, harness  # noqa: F401 - the fixture is used by name

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
OTHER_PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 40
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
SESSION = "ses_3fa2b1c0ffee"


def _id(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _image(data: bytes) -> dict:
    return {"file_id": _id(data), "data": base64.b64encode(data).decode()}


def _copy(scope="group", images=(PNG,), **extra) -> dict:
    copy = {
        "scope": scope,
        "title": "Why the  deploy\nfails",
        "assistant_name": "repo-helper",
        "messages": [
            {"role": "user", "markdown": "Why does the deploy stage fail? <script>x</script>", "timestamp": 1764900000000,
             "attachments": [{"name": "error.png", "file_id": _id(PNG)}, {"name": "build.log"}]},
            {"role": "assistant", "kind": "tool", "markdown": "**Read** build.log"},
            {"role": "assistant", "markdown": "The jenkins user lacks the deploy role.", "model": "github-copilot/gpt-5"},
            {"role": "system", "markdown": "hidden"},
            {"role": "assistant", "markdown": "   "},
        ],
        "images": [_image(data) for data in images],
    }
    copy.update(extra)
    return copy


@pytest.fixture
def shared(harness, monkeypatch):  # noqa: F811 - the imported fixture
    import app.share_pages as share_pages

    monkeypatch.setattr(share_pages, "SessionLocal", harness.factory)
    monkeypatch.setattr(get_settings(), "session_share_anyone_enabled", True)
    default = harness.db.query(Group).filter(Group.is_default.is_(True)).one()
    harness.carol = add_user(harness.db, "carol", group=default)
    harness.token = _sign_in(harness, harness.alice)
    return harness


def _put(h, body, session=SESSION):
    return h.client.put(f"/api/desktop/shares/{session}", content=json.dumps(body), headers=_bearer(h.token))


def _share(h, body=None):
    answer = _put(h, body or _copy())
    assert answer.status_code == 200, answer.text
    return answer.json()


def _path(url: str) -> str:
    return url.split("://", 1)[1].split("/", 1)[1].join(["/", ""])


def _view(h, user, url, suffix=""):
    h.viewer["value"] = (user, None) if user is not None else (None, "missing_session")
    return h.client.get(_path(url) + suffix, follow_redirects=False)


# --- the app's side ------------------------------------------------------------------------


def test_a_conversation_is_not_shared_until_the_app_sends_it(shared):
    answer = shared.client.get(f"/api/desktop/shares/{SESSION}", headers=_bearer(shared.token))
    assert answer.status_code == 200
    assert answer.json() == {"shared": False, "group_name": "Dev", "anyone_enabled": True}


def test_sharing_keeps_the_copy_for_the_audience_and_answers_with_the_link(shared):
    body = _share(shared)
    assert body["shared"] is True
    assert body["scope"] == "group"
    assert body["group_name"] == "Dev"
    assert body["message_count"] == 3
    assert body["url"].startswith("http://testserver/share/")
    again = shared.client.get(f"/api/desktop/shares/{SESSION}", headers=_bearer(shared.token)).json()
    assert again["url"] == body["url"]

    row = shared.db.query(DesktopShare).one()
    assert (row.owner_user_id, row.session_key, row.title, row.assistant_name) == (shared.alice.id, SESSION, "Why the deploy fails", "repo-helper")
    messages = json.loads(row.content_json)["messages"]
    assert [(m["role"], m["kind"]) for m in messages] == [("user", "message"), ("assistant", "tool"), ("assistant", "message")]
    user = messages[0]
    assert user["author"] == "Alice <b>A</b>"
    assert user["timestamp"].startswith("2025-12-05T")
    assert user["attachments"] == [
        {"file_id": _id(PNG), "name": "error.png", "content_type": "image/png", "type": "image"},
        {"file_id": "", "name": "build.log", "content_type": "", "type": "file"},
    ]
    assert messages[2]["author"] == "repo-helper"
    assert messages[2]["model"] == "github-copilot/gpt-5"
    assert [f.file_id for f in shared.db.query(DesktopShareFile).all()] == [_id(PNG)]
    audit = [a.action for a in shared.db.query(AuditLog).all() if a.target_type == "desktop_session"]
    assert audit == ["share_desktop_session"]


def test_sending_the_copy_again_replaces_it_under_the_same_link(shared):
    first = _share(shared)
    body = _copy(images=(OTHER_PNG,))
    body["messages"][0]["attachments"] = [{"name": "second.png", "file_id": _id(OTHER_PNG)}]
    body["messages"].append({"role": "user", "markdown": "And now?"})
    second = _share(shared, body)
    assert second["url"] == first["url"]
    assert second["message_count"] == 4
    shared.db.expire_all()
    assert shared.db.query(DesktopShare).count() == 1
    # The image the copy no longer shows is gone; the new one is kept.
    assert [f.file_id for f in shared.db.query(DesktopShareFile).all()] == [_id(OTHER_PNG)]


def test_an_image_no_message_shows_is_not_kept(shared):
    body = _copy(images=(PNG, OTHER_PNG))
    _share(shared, body)
    assert [f.file_id for f in shared.db.query(DesktopShareFile).all()] == [_id(PNG)]


@pytest.mark.parametrize(
    "change",
    [
        lambda b: b.update(images=[{"file_id": _id(PNG), "data": base64.b64encode(OTHER_PNG).decode()}]),
        lambda b: b.update(images=[_image(SVG)]),
        lambda b: b.update(images=[{"file_id": _id(PNG), "data": "not base64!"}]),
        lambda b: b.update(messages="not a list"),
        lambda b: b.update(scope="everyone"),
    ],
    ids=["hash", "svg", "base64", "messages", "scope"],
)
def test_a_copy_that_cannot_be_kept_is_refused(shared, change):
    body = _copy()
    change(body)
    answer = _put(shared, body)
    assert answer.status_code == 400
    assert shared.db.query(DesktopShare).count() == 0


def test_a_key_that_ends_in_a_newline_is_no_key(shared):
    answer = shared.client.put(f"/api/desktop/shares/{SESSION}%0A", content=json.dumps(_copy()), headers=_bearer(shared.token))
    assert answer.status_code == 404
    assert shared.db.query(DesktopShare).count() == 0


def test_a_body_nested_too_deep_is_refused(shared):
    answer = shared.client.put(f"/api/desktop/shares/{SESSION}", content="[" * 200_000, headers=_bearer(shared.token))
    assert answer.status_code == 400


def test_a_lone_surrogate_is_kept_as_a_question_mark(shared):
    body = json.dumps(_copy()).replace("Why does", "Why \\ud83d does", 1)
    answer = shared.client.put(f"/api/desktop/shares/{SESSION}", content=body, headers=_bearer(shared.token))
    assert answer.status_code == 200, answer.text
    messages = json.loads(shared.db.query(DesktopShare).one().content_json)["messages"]
    assert messages[0]["markdown"].startswith("Why ? does")


def test_two_first_shares_at_once_keep_the_later_copy(shared, monkeypatch):
    first = _share(shared)
    # The second request looked before the first one was kept.
    real_find, looked = shares.find, []

    def find(db, owner_user_id, session_key):
        if not looked:
            looked.append(1)
            return None
        return real_find(db, owner_user_id, session_key)

    monkeypatch.setattr(shares, "find", find)
    body = _copy()
    body["messages"].append({"role": "user", "markdown": "And now?"})
    second = _share(shared, body)
    assert second["url"] == first["url"]
    assert second["message_count"] == 4
    shared.db.expire_all()
    assert shared.db.query(DesktopShare).count() == 1


def test_a_link_for_anyone_needs_the_portal_to_allow_it(shared, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_share_anyone_enabled", False)
    answer = _put(shared, _copy(scope="anyone"))
    assert answer.status_code == 400
    assert answer.json()["detail"] == "Sharing with anyone is turned off on this Portal"
    status = shared.client.get(f"/api/desktop/shares/{SESSION}", headers=_bearer(shared.token)).json()
    assert status["anyone_enabled"] is False


def test_a_copy_larger_than_the_upload_limit_is_refused(shared, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    body = _copy()
    body["messages"][0]["markdown"] = "x" * (1024 * 1024)
    assert _put(shared, body).status_code == 413


def test_the_audience_changes_without_sending_the_copy_again(shared):
    first = _share(shared)
    changed = shared.client.patch(f"/api/desktop/shares/{SESSION}", json={"scope": "members"}, headers=_bearer(shared.token))
    assert changed.status_code == 200
    assert changed.json()["scope"] == "members"
    assert changed.json()["url"] == first["url"]
    shared.db.expire_all()
    assert shared.db.query(DesktopShare).one().scope == "members"
    missing = shared.client.patch("/api/desktop/shares/ses_other", json={"scope": "members"}, headers=_bearer(shared.token))
    assert missing.status_code == 404


def test_stopping_the_share_takes_the_link_and_its_images_away(shared):
    body = _share(shared)
    assert shared.client.delete(f"/api/desktop/shares/{SESSION}", headers=_bearer(shared.token)).status_code == 204
    assert shared.db.query(DesktopShare).count() == 0
    assert shared.db.query(DesktopShareFile).count() == 0
    assert _view(shared, shared.alice, body["url"]).status_code == 404
    assert shared.client.delete(f"/api/desktop/shares/{SESSION}", headers=_bearer(shared.token)).status_code == 404


def test_only_the_app_with_its_token_shares_and_only_its_member_s_conversations(shared):
    assert shared.client.put(f"/api/desktop/shares/{SESSION}", json=_copy()).status_code == 401
    assert shared.client.get(f"/api/desktop/shares/{SESSION}").status_code == 401
    _share(shared)
    # Bob's app knows nothing of Alice's conversation, and his share of the same id is his own.
    bob = _sign_in(shared, shared.bob, name="BOB-PC")
    assert shared.client.get(f"/api/desktop/shares/{SESSION}", headers=_bearer(bob)).json()["shared"] is False
    assert shared.client.delete(f"/api/desktop/shares/{SESSION}", headers=_bearer(bob)).status_code == 404
    assert shared.client.get("/api/desktop/shares/..%2Fetc", headers=_bearer(shared.token)).status_code == 404


# --- who may open the link -----------------------------------------------------------------


def test_a_link_for_the_group_opens_for_its_members_only(shared):
    url = _share(shared)["url"]
    for user in (shared.alice, shared.bob):
        page = _view(shared, user, url)
        assert page.status_code == 200, user.username
        assert "Why the deploy fails" in page.text
        assert "Alice &lt;b&gt;A&lt;/b&gt;" in page.text
        assert _view(shared, user, url, "/data.json").status_code == 200
    outside = _view(shared, shared.carol, url)
    assert outside.status_code == 403
    assert "Why the deploy fails" not in outside.text
    assert _view(shared, shared.carol, url, "/data.json").status_code == 404
    assert _view(shared, shared.carol, url, f"/files/{_id(PNG)}").status_code == 404
    visitor = _view(shared, None, url)
    assert visitor.status_code == 302
    assert visitor.headers["location"].startswith("/login?next=/share/")
    assert _view(shared, None, url, "/data.json").status_code == 401


def test_a_link_for_the_members_opens_for_any_signed_in_member(shared):
    url = _share(shared, _copy(scope="members"))["url"]
    assert _view(shared, shared.carol, url).status_code == 200
    assert _view(shared, None, url).status_code == 302
    shared.viewer["value"] = (shared.carol, "not_allowlisted")
    refused = shared.client.get(_path(url), follow_redirects=False)
    assert refused.status_code in (302, 303, 307)
    assert "/unauthorized" in refused.headers["location"]


def test_a_link_for_anyone_opens_without_signing_in_while_the_portal_allows_it(shared, monkeypatch):
    url = _share(shared, _copy(scope="anyone"))["url"]
    assert _view(shared, None, url).status_code == 200
    assert _view(shared, None, url, "/data.json").status_code == 200
    monkeypatch.setattr(get_settings(), "session_share_anyone_enabled", False)
    assert _view(shared, None, url).status_code == 302
    assert _view(shared, shared.carol, url).status_code == 200


def test_the_page_gets_the_copy_and_its_images(shared):
    url = _share(shared)["url"]
    data = _view(shared, shared.bob, url, "/data.json").json()
    assert data["status"] == "ok"
    assert data["desktop"] is True
    assert data["stored"] is False and data["running"] is False
    assert data["synced_at"]
    assert data["title"] == "Why the deploy fails"
    assert data["assistant_name"] == "repo-helper"
    assert data["owner_display_name"] == "Alice <b>A</b>"
    assert data["can_open_in_portal"] is False
    assert data["message_count"] == 3
    assert data["messages"][0]["markdown"] == "Why does the deploy stage fail? <script>x</script>"

    image = _view(shared, shared.bob, url, f"/files/{_id(PNG)}")
    assert image.status_code == 200
    assert image.content == PNG
    assert image.headers["content-type"] == "image/png"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert _view(shared, shared.bob, url, f"/files/{_id(OTHER_PNG)}").status_code == 404


def test_the_page_says_the_conversation_is_a_copy_from_the_desktop_app(shared):
    url = _share(shared)["url"]
    page = _view(shared, shared.alice, url)
    assert "A read-only copy of a conversation in EFP Desktop" in page.text
    assert 'data-lucide="monitor"' in page.text


def test_the_audiences_are_read_and_enforced(shared, monkeypatch):
    assert shares.read_scope(None) == "group"
    assert shares.read_scope(" Members ") == "members"
    with pytest.raises(shares.CopyRefused):
        shares.read_scope("public")
    monkeypatch.setattr(get_settings(), "session_share_anyone_enabled", False)
    with pytest.raises(shares.CopyRefused):
        shares.read_scope("anyone")
    assert shares.effective_scope(DesktopShare(scope="anyone")) == "members"
    assert shares.effective_scope(DesktopShare(scope="nonsense")) == "group"


def test_image_types_are_told_by_their_content():
    assert shares.image_type(PNG) == "image/png"
    assert shares.image_type(b"\xff\xd8\xff\xe0 jpeg") == "image/jpeg"
    assert shares.image_type(b"GIF89a....") == "image/gif"
    assert shares.image_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert shares.image_type(b"BM....") == "image/bmp"
    assert shares.image_type(SVG) is None
    assert shares.image_type(b"") is None
