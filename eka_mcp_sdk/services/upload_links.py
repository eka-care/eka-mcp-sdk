"""Single-use upload links for upload_patient_record.

An AI client such as Claude or ChatGPT cannot hand this server a file the user
attached in its chat. When upload_patient_record is called without a file, it
returns a link to a page on this server instead. The user picks the file there,
and the page saves it with the same code (RecordsService.upload_file_bytes) and
the same identity as the tool call.

A hosting server turns links on with enable_upload_links(), passing a key-value
store it already has (remote-mcp: its OAuth Redis store, so every replica sees
every link) and the base URL users reach it on. Until then the tool asks for
the file in the chat instead.
"""

import html
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any

from fastmcp import FastMCP
from fastmcp.utilities.ui import (
    create_page,
    create_secure_html_response,
    create_status_message,
)
from key_value.aio.protocols import AsyncKeyValue
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse

from ..auth.models import EkaAPIError
from ..clients.eka_emr_client import EkaEMRClient
from .records_service import (
    MAX_UPLOAD_FILE_SIZE_BYTES,
    RecordsService,
    detect_file_type,
)

logger = logging.getLogger(__name__)

UPLOAD_LINK_TTL_SECONDS = 15 * 60
UPLOAD_LINK_COLLECTION = "record-upload-links"
UPLOAD_ROUTE_PREFIX = "/records/upload/"
# Room for the multipart boundaries and headers around the file itself.
_FORM_OVERHEAD_BYTES = 64 * 1024
# secrets.token_urlsafe(32): 43 URL-safe characters.
_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_MAX_MB = MAX_UPLOAD_FILE_SIZE_BYTES // (1024 * 1024)
# No scripts; the form may only post back to this server.
_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src https: data:; "
    "base-uri 'none'; form-action 'self'"
)


@dataclass
class _UploadLinks:
    store: AsyncKeyValue
    public_base_url: str


_links: _UploadLinks | None = None


def enable_upload_links(mcp: FastMCP, store: AsyncKeyValue, public_base_url: str) -> None:
    """Serve upload links on this server.

    Args:
        mcp: The server; the upload page is added to it as a custom route,
            which is reached without OAuth (the link's token is the credential).
        store: Where pending uploads are kept for 15 minutes. Use a store every
            replica shares (Redis) when there is more than one.
        public_base_url: The URL users reach this server on, e.g. https://mcp.eka.care
    """
    global _links
    _links = _UploadLinks(store=store, public_base_url=public_base_url.rstrip("/"))
    mcp.custom_route(UPLOAD_ROUTE_PREFIX + "{token}", methods=["GET", "POST"])(
        _upload_page
    )
    logger.info("Record upload links enabled at %s", _links.public_base_url)


def upload_links_enabled() -> bool:
    return _links is not None


async def create_upload_link(pending: dict[str, Any]) -> str:
    """Store a pending upload and return its single-use link.

    Args:
        pending: patient_id, the record's metadata (title, tags, document_type,
            document_date) and the caller's identity (access_token,
            extra_headers), replayed when the file arrives.
    """
    if _links is None:
        raise RuntimeError("Upload links are not enabled on this server")
    token = secrets.token_urlsafe(32)
    await _links.store.put(
        key=token,
        value=pending,
        collection=UPLOAD_LINK_COLLECTION,
        ttl=UPLOAD_LINK_TTL_SECONDS,
    )
    return f"{_links.public_base_url}{UPLOAD_ROUTE_PREFIX}{token}"


def _page(body: str, status_code: int = 200) -> HTMLResponse:
    content = f'<div class="container">{body}</div>'
    return create_secure_html_response(
        create_page(content, title="Upload medical record", csp_policy=_CSP),
        status_code=status_code,
    )


def _message(text: str, ok: bool = False, status_code: int = 200) -> HTMLResponse:
    return _page(create_status_message(text, is_success=ok), status_code)


def _expired() -> HTMLResponse:
    return _message(
        "This upload link has expired or was already used. "
        "Ask the assistant for a new one.",
        status_code=410,
    )


def _form(pending: dict[str, Any], error: str | None = None) -> str:
    title = pending.get("title")
    heading = (
        f"<h1>Upload: {html.escape(title)}</h1>" if title else "<h1>Upload a medical record</h1>"
    )
    error_html = create_status_message(error, is_success=False) if error else ""
    return f"""
        {heading}
        {error_html}
        <p class="help-text">Choose a PDF, JPEG or PNG file, up to {_MAX_MB} MB.
        It is saved to the patient's medical records.</p>
        <form method="post" enctype="multipart/form-data">
            <input type="file" name="file" accept="application/pdf,image/jpeg,image/png" required>
            <div class="button-group">
                <button type="submit" class="btn-primary">Upload</button>
            </div>
        </form>
    """


async def _upload_page(request: Request) -> HTMLResponse:
    token = request.path_params.get("token", "")
    if _links is None or not _TOKEN_PATTERN.match(token):
        return _expired()

    pending = await _links.store.get(key=token, collection=UPLOAD_LINK_COLLECTION)
    if not pending:
        return _expired()

    if request.method == "GET":
        return _page(_form(pending))

    # Starlette does not cap file parts, so refuse a large body before reading it.
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_UPLOAD_FILE_SIZE_BYTES + _FORM_OVERHEAD_BYTES:
        return _page(_form(pending, f"The file is larger than {_MAX_MB} MB."), 413)

    try:
        form = await request.form(max_files=1, max_fields=1)
    except HTTPException:
        return _page(_form(pending, "Choose one file to upload."), 400)
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        return _page(_form(pending, "Choose a file to upload."), 400)
    file_bytes = await upload.read(MAX_UPLOAD_FILE_SIZE_BYTES + 1)
    await form.close()

    if len(file_bytes) > MAX_UPLOAD_FILE_SIZE_BYTES:
        return _page(_form(pending, f"The file is larger than {_MAX_MB} MB."), 413)
    try:
        content_type, extension = detect_file_type(file_bytes)
    except EkaAPIError:
        return _page(_form(pending, "Only PDF, JPEG and PNG files can be uploaded."), 415)

    # Single use: only the request that removes the link goes on to save, even
    # if the form is sent twice at once.
    if not await _links.store.delete(key=token, collection=UPLOAD_LINK_COLLECTION):
        return _expired()

    client = EkaEMRClient(
        access_token=pending.get("access_token"),
        custom_headers=pending.get("extra_headers") or {},
    )
    try:
        result = await RecordsService(client).upload_file_bytes(
            pending["patient_id"],
            file_bytes,
            f"record.{extension}",
            content_type,
            title=pending.get("title"),
            tags=pending.get("tags"),
            document_type=pending.get("document_type"),
            document_date=pending.get("document_date"),
        )
    except EkaAPIError as e:
        logger.warning(
            "Upload link: saving the record failed (status %s): %s", e.status_code, e.message
        )
        if e.status_code in (401, 403):
            return _message(
                "Your sign-in has expired, so the file was not saved. "
                "Ask the assistant for a new upload link.",
                status_code=401,
            )
        return _message(
            "The file could not be saved. Ask the assistant for a new upload link.",
            status_code=502,
        )
    finally:
        await client.close()

    logger.info(
        "Upload link: saved document %s for patient %s",
        result.get("document_id"),
        pending["patient_id"],
    )
    return _message(
        "The file was saved to the patient's records. You can go back to the chat.",
        ok=True,
    )
