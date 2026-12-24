"""Tests for the Gmail source.

No network, no OAuth, no Google libraries. Messages are hand built dicts in
the shape the Gmail API returns, the service is a fake, and auth and
build_service run against stand-in Google modules.
"""

from __future__ import annotations

import base64
import runpy
import stat
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ClassVar

import gmail_cli
import pytest
from gmail_cli import (
    GmailSource,
    client_secret_path,
    decode_body,
    ensure_token_dir,
    header_value,
    token_path,
    walk_parts,
    write_token,
)


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


MESSAGE = {
    "payload": {
        "mimeType": "multipart/mixed",
        "headers": [
            {"name": "From", "value": "reservations@harborview.example"},
            {"name": "Subject", "value": "Your stay is confirmed"},
            {"name": "Date", "value": "Thu, 4 Jun 2026 09:12:00 -0700"},
        ],
        "parts": [
            {
                "mimeType": "multipart/alternative",
                "body": {},
                "parts": [
                    {"mimeType": "text/plain", "body": {"data": b64("plain body")}},
                    {"mimeType": "text/html", "body": {"data": b64("<p>rich body</p>")}},
                ],
            },
            {
                "mimeType": "application/pdf",
                "filename": "folio.pdf",
                "body": {"attachmentId": "att-1"},
            },
        ],
    }
}


class FakeMessages:
    def __init__(self, pages: list[dict], message: dict, attachment: dict):
        self.pages = pages
        self.message = message
        self.attachment = attachment
        self.list_calls: list[dict] = []

    def list(self, **kwargs):
        self.list_calls.append(kwargs)
        return FakeRequest(self.pages[len(self.list_calls) - 1])

    def list_next(self, request, response):
        if len(self.list_calls) >= len(self.pages):
            return None
        return self.list(userId="me")

    def get(self, **kwargs):
        return FakeRequest(self.message)

    def attachments(self):
        return FakeAttachments(self.attachment)


class FakeAttachments:
    def __init__(self, attachment: dict):
        self.attachment = attachment

    def get(self, **kwargs):
        return FakeRequest(self.attachment)


class FakeRequest:
    def __init__(self, payload):
        self.payload = payload

    def execute(self):
        return self.payload


class FakeUsers:
    def __init__(self, messages: FakeMessages):
        self._messages = messages

    def messages(self):
        return self._messages


class FakeService:
    def __init__(self, messages: FakeMessages):
        self._users = FakeUsers(messages)

    def users(self):
        return self._users


# ------------------------------------------------------------------ parsing


def test_decode_body_pads_the_base64url_gmail_leaves_short():
    assert decode_body(b64("a folio")) == b"a folio"


def test_decode_body_on_nothing():
    assert decode_body(None) == b""
    assert decode_body("") == b""


def test_header_value_is_case_insensitive_and_defaults_to_empty():
    payload = MESSAGE["payload"]
    assert header_value(payload, "from") == "reservations@harborview.example"
    assert header_value(payload, "SUBJECT") == "Your stay is confirmed"
    assert header_value(payload, "Reply-To") == ""
    assert header_value({}, "From") == ""


def test_walk_parts_finds_both_bodies_and_the_attachment():
    walked = walk_parts(MESSAGE["payload"])
    assert walked["html"] == "<p>rich body</p>"
    assert walked["text"] == "plain body"
    assert walked["attachments"] == [("folio.pdf", "att-1", None)]


def test_walk_parts_on_a_single_part_message():
    payload = {"mimeType": "text/plain", "body": {"data": b64("just text")}}
    walked = walk_parts(payload)
    assert walked == {"html": None, "text": "just text", "attachments": []}


def test_walk_parts_on_an_empty_payload():
    assert walk_parts({}) == {"html": None, "text": None, "attachments": []}


def test_a_part_with_a_filename_and_inline_data_is_an_attachment():
    """Gmail hands back a small attachment inline, with no attachmentId."""
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": b64("plain body")}},
            {
                "mimeType": "application/pdf",
                "filename": "short-folio.pdf",
                "body": {"size": 11, "data": b64("%PDF inline")},
            },
        ],
    }
    walked = walk_parts(payload)
    assert walked["text"] == "plain body"
    assert walked["attachments"] == [("short-folio.pdf", None, b"%PDF inline")]


def test_an_inline_attachment_needs_no_second_call():
    payload = {
        "mimeType": "application/pdf",
        "filename": "folio.pdf",
        "body": {"data": b64("%PDF inline")},
    }
    messages = FakeMessages([{}], {"payload": payload}, {})
    result = GmailSource(service=FakeService(messages)).get("rid1")
    assert result["attachments"] == [("folio.pdf", b"%PDF inline")]


def test_a_filename_part_with_no_body_at_all_is_ignored():
    payload = {"parts": [{"mimeType": "application/pdf", "filename": "empty.pdf", "body": {}}]}
    assert walk_parts(payload)["attachments"] == []


def test_the_first_body_of_each_kind_wins():
    payload = {
        "parts": [
            {"mimeType": "text/html", "body": {"data": b64("first")}},
            {"mimeType": "text/html", "body": {"data": b64("second")}},
        ]
    }
    assert walk_parts(payload)["html"] == "first"


# ------------------------------------------------------------------- source


def test_search_follows_pagination_and_asks_for_full_pages():
    messages = FakeMessages(
        [{"messages": [{"id": "a"}, {"id": "b"}]}, {"messages": [{"id": "c"}]}],
        MESSAGE,
        {},
    )
    source = GmailSource(service=FakeService(messages))
    assert source.search("after:2026/06/07") == ["a", "b", "c"]
    assert messages.list_calls[0]["maxResults"] == 500
    assert messages.list_calls[0]["q"] == "after:2026/06/07"


def test_each_thread_builds_its_own_service(monkeypatch: pytest.MonkeyPatch):
    """The HTTP transport under a Gmail service is not thread safe, so no two threads share one."""
    monkeypatch.setattr(gmail_cli, "build_service", lambda _token: object())
    source = GmailSource()
    with ThreadPoolExecutor(max_workers=1) as one, ThreadPoolExecutor(max_workers=1) as two:
        first = one.submit(source.service).result()
        assert one.submit(source.service).result() is first
        assert two.submit(source.service).result() is not first


def test_search_on_a_query_that_matches_nothing():
    messages = FakeMessages([{}], MESSAGE, {})
    assert GmailSource(service=FakeService(messages)).search("folio") == []


def test_get_returns_the_shape_fetch_expects():
    messages = FakeMessages([{}], MESSAGE, {"data": b64("%PDF folio")})
    result = GmailSource(service=FakeService(messages)).get("rid1")
    assert result["html"] == "<p>rich body</p>"
    assert result["text"] == "plain body"
    assert result["from"] == "reservations@harborview.example"
    assert result["subject"] == "Your stay is confirmed"
    assert result["date"] == "Thu, 4 Jun 2026 09:12:00 -0700"
    assert result["attachments"] == [("folio.pdf", b"%PDF folio")]


# -------------------------------------------------------------------- token


def test_the_token_lives_under_the_config_directory(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert token_path() == tmp_path / ".config" / "boomerang" / "token.json"


def test_the_token_directory_is_owner_only(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))
    target = ensure_token_dir()
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_the_token_file_is_owner_only(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))
    target = write_token('{"token": "not a real one"}')
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text(encoding="utf-8") == '{"token": "not a real one"}'


def test_rewriting_a_token_keeps_the_mode(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))
    write_token("first")
    target = write_token("second")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text(encoding="utf-8") == "second"


def test_the_scope_is_readonly_and_nothing_else():
    assert gmail_cli.SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]


# ------------------------------------------------------------ client secret


def test_client_secret_comes_from_the_flag(tmp_path: Path):
    assert client_secret_path(tmp_path / "secret.json") == tmp_path / "secret.json"


def test_client_secret_falls_back_to_the_environment(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("BOOMERANG_GMAIL_CLIENT_SECRET", str(tmp_path / "secret.json"))
    assert client_secret_path(None) == tmp_path / "secret.json"


def test_client_secret_missing_says_what_to_do(monkeypatch):
    monkeypatch.delenv("BOOMERANG_GMAIL_CLIENT_SECRET", raising=False)
    with pytest.raises(SystemExit) as caught:
        client_secret_path(None)
    assert "--client-secret" in str(caught.value)


# --------------------------------------------------------------------- cli


def test_the_get_command_refuses_a_traversal_id(tmp_path: Path):
    with pytest.raises(SystemExit):
        gmail_cli.main(["get", "../escape", "--out", str(tmp_path)])
    assert list(tmp_path.iterdir()) == []


def test_the_get_command_writes_through_the_shared_writer(tmp_path: Path, monkeypatch, capsys):
    messages = FakeMessages([{}], MESSAGE, {"data": b64("%PDF folio")})
    monkeypatch.setattr(gmail_cli, "GmailSource", lambda: GmailSource(FakeService(messages)))
    assert gmail_cli.main(["get", "rid1", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "rid1.html").read_text(encoding="utf-8") == "<p>rich body</p>"
    assert (tmp_path / "rid1.pdf").read_bytes() == b"%PDF folio"
    assert "rid1.pdf" in capsys.readouterr().out


def test_the_get_command_says_so_when_the_message_is_empty(tmp_path: Path, monkeypatch, capsys):
    messages = FakeMessages([{}], {"payload": {}}, {})
    monkeypatch.setattr(gmail_cli, "GmailSource", lambda: GmailSource(FakeService(messages)))
    assert gmail_cli.main(["get", "rid1", "--out", str(tmp_path)]) == 1
    assert "nothing written" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_the_search_command_prints_one_id_per_line(tmp_path: Path, monkeypatch, capsys):
    messages = FakeMessages([{"messages": [{"id": "a"}, {"id": "b"}]}], MESSAGE, {})
    monkeypatch.setattr(gmail_cli, "GmailSource", lambda: GmailSource(FakeService(messages)))
    assert gmail_cli.main(["search", "folio"]) == 0
    assert capsys.readouterr().out.splitlines() == ["a", "b"]


# ------------------------------------------------------------------ google
#
# Stand-in Google modules, put in sys.modules, so auth and build_service run
# their real code with no Google library installed and no network.

GOOGLE_MODULES = (
    "google",
    "google.auth",
    "google.auth.transport",
    "google.auth.transport.requests",
    "google.oauth2",
    "google.oauth2.credentials",
    "google_auth_oauthlib",
    "google_auth_oauthlib.flow",
    "googleapiclient",
    "googleapiclient.discovery",
)


class StandInRequest:
    pass


class StandInCredentials:
    """Credentials whose state a test sets; refresh makes them valid."""

    state: ClassVar[dict] = {"valid": True, "expired": False, "refresh_token": "not a real one"}
    loaded_from: ClassVar[list[tuple[str, list[str]]]] = []
    refreshed_with: ClassVar[list[object]] = []

    def __init__(self, label: str = "stored") -> None:
        self.label = label
        self.valid = self.state["valid"]
        self.expired = self.state["expired"]
        self.refresh_token = self.state["refresh_token"]

    @classmethod
    def from_authorized_user_file(cls, filename: str, scopes: list[str]):
        cls.loaded_from.append((filename, scopes))
        return cls()

    def refresh(self, request) -> None:
        StandInCredentials.refreshed_with.append(request)
        self.label = "refreshed"
        self.valid = True
        self.expired = False

    def to_json(self) -> str:
        return f'{{"token": "{self.label}"}}'


class StandInFlow:
    made_with: ClassVar[list[tuple[str, list[str]]]] = []

    @classmethod
    def from_client_secrets_file(cls, filename: str, scopes: list[str]):
        cls.made_with.append((filename, scopes))
        return cls()

    def run_local_server(self, port: int):
        assert port == 0
        return StandInCredentials(label="from the flow")


def stand_in_build(name: str, version: str, *, credentials, cache_discovery: bool):
    return {"api": (name, version), "credentials": credentials, "cache": cache_discovery}


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch):
    """Install the stand-in Google modules and reset their recorded calls."""
    for name in GOOGLE_MODULES:
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["google.auth.transport.requests"].Request = StandInRequest
    sys.modules["google.oauth2.credentials"].Credentials = StandInCredentials
    sys.modules["google_auth_oauthlib.flow"].InstalledAppFlow = StandInFlow
    sys.modules["googleapiclient.discovery"].build = stand_in_build
    monkeypatch.setattr(
        StandInCredentials,
        "state",
        {"valid": True, "expired": False, "refresh_token": "not a real one"},
    )
    monkeypatch.setattr(StandInCredentials, "loaded_from", [])
    monkeypatch.setattr(StandInCredentials, "refreshed_with", [])
    monkeypatch.setattr(StandInFlow, "made_with", [])


def test_a_missing_google_library_says_how_to_install_it(monkeypatch: pytest.MonkeyPatch):
    for name in GOOGLE_MODULES:
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(SystemExit) as caught:
        gmail_cli.build_service()
    assert str(caught.value) == gmail_cli.INSTALL_HINT


def test_auth_runs_the_flow_once_and_stores_the_token_owner_only(google, tmp_path: Path):
    secret = tmp_path / "secret.json"
    target = gmail_cli.authorize(secret, tmp_path / "config" / "token.json")
    assert StandInFlow.made_with == [(str(secret), gmail_cli.SCOPES)]
    assert target.read_text(encoding="utf-8") == '{"token": "from the flow"}'
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_the_auth_command_prints_where_the_token_went(
    google, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert gmail_cli.main(["auth", "--client-secret", str(tmp_path / "secret.json")]) == 0
    assert capsys.readouterr().out.strip() == f"token written to {token_path()}"
    assert token_path().read_text(encoding="utf-8") == '{"token": "from the flow"}'


def test_build_service_with_no_token_says_to_run_auth(google, tmp_path: Path):
    with pytest.raises(SystemExit) as caught:
        gmail_cli.build_service(tmp_path / "token.json")
    assert "gmail_cli.py auth --client-secret PATH" in str(caught.value)
    assert StandInCredentials.loaded_from == []


def test_build_service_uses_a_valid_token_as_it_is(google, tmp_path: Path):
    target = write_token('{"token": "stored"}', tmp_path / "token.json")
    service = gmail_cli.build_service(target)
    assert StandInCredentials.loaded_from == [(str(target), gmail_cli.SCOPES)]
    assert StandInCredentials.refreshed_with == []
    assert service["api"] == ("gmail", "v1")
    assert service["cache"] is False
    assert service["credentials"].label == "stored"
    assert target.read_text(encoding="utf-8") == '{"token": "stored"}'


def test_build_service_refreshes_an_expired_token_and_stores_it(google, tmp_path: Path):
    """A token lasts about an hour; without the refresh every later run fails."""
    StandInCredentials.state = {"valid": False, "expired": True, "refresh_token": "not a real one"}
    target = write_token('{"token": "stored"}', tmp_path / "token.json")
    service = gmail_cli.build_service(target)
    assert len(StandInCredentials.refreshed_with) == 1
    assert isinstance(StandInCredentials.refreshed_with[0], StandInRequest)
    assert service["credentials"].valid is True
    assert service["credentials"].label == "refreshed"
    assert target.read_text(encoding="utf-8") == '{"token": "refreshed"}'
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_build_service_does_not_refresh_without_a_refresh_token(google, tmp_path: Path):
    StandInCredentials.state = {"valid": False, "expired": True, "refresh_token": None}
    target = write_token('{"token": "stored"}', tmp_path / "token.json")
    gmail_cli.build_service(target)
    assert StandInCredentials.refreshed_with == []
    assert target.read_text(encoding="utf-8") == '{"token": "stored"}'


def test_running_the_file_as_a_script_hits_the_main_guard(monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.setattr(sys, "argv", ["gmail_cli.py"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(Path(gmail_cli.__file__)), run_name="__main__")
    assert caught.value.code == 2
    assert "command" in capsys.readouterr().err
