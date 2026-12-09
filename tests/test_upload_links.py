"""upload_patient_record without a file, and the single-use upload page.

One tool serves every client: with file_url it saves now; without a file it
returns an upload link when the server offers them, or asks for the file. The
page saves through the same RecordsService.upload_file_bytes as the tool.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client, FastMCP
from fastmcp.server.auth import AccessToken
from key_value.aio.stores.memory import MemoryStore
from starlette.testclient import TestClient

from eka_mcp_sdk.auth.models import EkaAPIError
from eka_mcp_sdk.services import upload_links
from eka_mcp_sdk.tools import records_tools
from eka_mcp_sdk.tools.records_tools import register_records_tools

PDF = b"%PDF-1.4 blood report"
BASE = "https://mcp.example.test"


@pytest.fixture(autouse=True)
def links_off_after_each_test():
    yield
    upload_links._links = None


def _server(links: bool = False) -> tuple[FastMCP, MemoryStore]:
    mcp = FastMCP("test")
    register_records_tools(mcp)
    store = MemoryStore()
    if links:
        upload_links.enable_upload_links(mcp, store, BASE + "/")
    return mcp, store


def _call(mcp: FastMCP, **arguments) -> dict:
    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool(
                "upload_patient_record", {"patient_id": "p1", **arguments}
            )
            return result.structured_content

    return asyncio.run(run())


def _token(url: str) -> str:
    return url.rsplit("/", 1)[1]


# ------------------------------------------------------------------- the tool


def test_without_a_file_and_without_links_it_asks_for_the_file():
    mcp, _ = _server(links=False)
    out = _call(mcp)
    assert out["success"] is False
    assert out["error"]["error_code"] == "file_required"


def test_without_a_file_it_returns_a_single_use_link_with_the_callers_identity():
    mcp, store = _server(links=True)
    with patch.object(records_tools, "get_access_token",
                      return_value=AccessToken(token="tok", client_id="c", scopes=[])), \
         patch.object(records_tools, "get_extra_headers", return_value={"jwt-payload": "{}"}):
        out = _call(mcp, title="Blood test", tags=["lab"], document_type="lr")

    data = out["data"]
    assert out["success"] is True and data["status"] == "awaiting_upload"
    assert data["upload_url"].startswith(BASE + "/records/upload/")
    assert data["expires_in_minutes"] == 15
    pending = asyncio.run(
        store.get(key=_token(data["upload_url"]), collection=upload_links.UPLOAD_LINK_COLLECTION)
    )
    assert pending == {
        "patient_id": "p1", "title": "Blood test", "tags": ["lab"], "document_type": "lr",
        "document_date": None, "access_token": "tok", "extra_headers": {"jwt-payload": "{}"},
    }


def test_file_path_is_hidden_and_refused_on_a_remote_server():
    mcp, _ = _server()

    async def schema():
        async with Client(mcp) as client:
            [tool] = [t for t in await client.list_tools() if t.name == "upload_patient_record"]
            return tool.inputSchema["properties"]

    assert "file_path" not in asyncio.run(schema())
    assert "file_url" in asyncio.run(schema())


def test_file_path_is_refused_by_the_tool_itself_when_local_files_are_off():
    # Defence in depth: even if the schema were not transformed.
    fn = MagicMock()
    with patch.object(records_tools.settings, "allow_local_files", False):
        mcp = FastMCP("raw")
        # Register with local files on so file_path stays in the schema...
        with patch.object(records_tools.settings, "allow_local_files", True):
            register_records_tools(mcp)
        # ...then call it with local files off.
        with patch.object(records_tools, "EkaEMRClient", fn):
            out = _call(mcp, file_path="/etc/passwd")
    assert out["error"]["error_code"] == "file_path_not_allowed"
    fn.assert_not_called()


def _upload_via_tool(token, headers):
    """Call the tool with file_url as one client would; return what reached the service."""
    mcp, _ = _server()
    service = MagicMock()
    service.upload_patient_record = AsyncMock(return_value={"document_id": "d1"})
    client = MagicMock(); client.close = AsyncMock()
    with patch.object(records_tools, "get_access_token", return_value=token), \
         patch.object(records_tools, "get_extra_headers", return_value=headers), \
         patch.object(records_tools, "EkaEMRClient", return_value=client) as make_client, \
         patch.object(records_tools, "RecordsService", return_value=service):
        out = _call(mcp, file_url="https://files.example.test/r.pdf", title="Rx")
    assert out == {"success": True, "data": {"document_id": "d1"}}
    return make_client.call_args.kwargs, service.upload_patient_record.call_args.kwargs


def test_the_tool_does_the_same_upload_whichever_client_calls_it():
    # (a) Claude / ChatGPT on the public server: an OAuth bearer, no x-eka headers.
    ai_identity, ai_upload = _upload_via_tool(
        AccessToken(token="tok", client_id="c", scopes=[]), {}
    )
    # (b) matrix (widget, WhatsApp) on the internal server: jwt-payload header only.
    matrix_identity, matrix_upload = _upload_via_tool(None, {"jwt-payload": "{}"})

    assert ai_upload == matrix_upload  # same file, same record fields
    assert ai_identity == {"access_token": "tok", "custom_headers": {}}
    assert matrix_identity == {"access_token": None, "custom_headers": {"jwt-payload": "{}"}}


# ------------------------------------------------------------------- the page


@pytest.fixture
def page():
    """A server with links on, one pending upload, and the vault mocked."""
    mcp, _ = _server(links=True)
    url = asyncio.run(upload_links.create_upload_link({
        "patient_id": "p1", "title": "Blood test", "tags": ["lab"], "document_type": "lr",
        "document_date": 1700000000, "access_token": "tok", "extra_headers": {"jwt-payload": "{}"},
    }))
    upload = AsyncMock(return_value={"document_id": "doc-1"})
    client = MagicMock(); client.close = AsyncMock()
    with patch.object(upload_links.RecordsService, "upload_file_bytes", upload), \
         patch.object(upload_links, "EkaEMRClient", return_value=client) as make_client, \
         TestClient(mcp.http_app()) as http:
        yield http, url.removeprefix(BASE), upload, make_client


def test_page_shows_the_form(page):
    http, path, _, _ = page
    r = http.get(path)
    assert r.status_code == 200
    assert 'type="file"' in r.text and "Blood test" in r.text
    assert r.headers["x-frame-options"] == "DENY"


def test_unknown_link_is_expired(page):
    http, _, _, _ = page
    assert http.get("/records/upload/" + "a" * 43).status_code == 410
    assert http.get("/records/upload/not-a-token").status_code == 410


def test_upload_saves_with_the_same_code_and_identity_then_the_link_is_spent(page):
    http, path, upload, make_client = page

    r = http.post(path, files={"file": ("x.pdf", PDF, "application/pdf")})

    assert r.status_code == 200 and "saved" in r.text
    make_client.assert_called_once_with(access_token="tok", custom_headers={"jwt-payload": "{}"})
    args, kwargs = upload.call_args
    assert args == ("p1", PDF, "record.pdf", "application/pdf")
    assert kwargs == {"title": "Blood test", "tags": ["lab"], "document_type": "lr",
                      "document_date": 1700000000}
    assert http.get(path).status_code == 410
    assert http.post(path, files={"file": ("x.pdf", PDF, "application/pdf")}).status_code == 410
    upload.assert_called_once()


def test_too_large_file_is_refused_and_the_link_still_works(page):
    http, path, upload, _ = page
    big = b"%PDF" + b"0" * (5 * 1024 * 1024)
    r = http.post(path, files={"file": ("big.pdf", big, "application/pdf")})
    assert r.status_code == 413
    upload.assert_not_called()
    assert http.get(path).status_code == 200


def test_unsupported_file_type_is_refused_and_the_link_still_works(page):
    http, path, upload, _ = page
    r = http.post(path, files={"file": ("x.txt", b"hello", "text/plain")})
    assert r.status_code == 415
    upload.assert_not_called()
    assert http.get(path).status_code == 200


def test_expired_sign_in_says_ask_for_a_new_link(page):
    http, path, upload, _ = page
    upload.side_effect = EkaAPIError("Unauthorized", status_code=401)
    r = http.post(path, files={"file": ("x.pdf", PDF, "application/pdf")})
    assert r.status_code == 401 and "new upload link" in r.text
