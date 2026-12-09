import logging
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.dependencies import CurrentContext
from fastmcp.server.context import Context
from fastmcp.server.dependencies import AccessToken, get_access_token

from fastmcp.server.transforms.tool_transform import ToolTransform
from fastmcp.tools.tool_transform import ArgTransformConfig, ToolTransformConfig

from ..auth.models import EkaAPIError
from ..clients.eka_emr_client import EkaEMRClient
from ..config.settings import settings
from ..services.records_service import RecordsService
from ..services.upload_links import (
    UPLOAD_LINK_TTL_SECONDS,
    create_upload_link,
    upload_links_enabled,
)
from ..utils.fastmcp_helper import readonly_tool_annotations, write_tool_annotations
from ..utils.tool_registration import get_extra_headers

logger = logging.getLogger(__name__)


def _error(message: str, error_code: str | None = None) -> dict[str, Any]:
    return {
        "success": False,
        "error": {"message": message, "status_code": None, "error_code": error_code},
    }


def register_records_tools(mcp: FastMCP) -> None:
    """Register Medical Records (vault) MCP tools."""

    @mcp.tool(
        title="List Patient Records",
        tags={"records", "read", "list"},
        annotations=readonly_tool_annotations(),
    )
    async def list_patient_records(
        patient_id: Annotated[str, "Patient ID (oid from list/mobile lookup)"],
        updated_after: Annotated[
            int | None, "Only return records updated after this epoch (seconds)"
        ] = None,
        offset: Annotated[
            str | None, "Pagination token (next_token from a previous response)"
        ] = None,
        ctx: Context = CurrentContext(),
    ) -> dict[str, Any]:
        """
        List a patient's medical records (lab reports, prescriptions, scans, etc.).

        When to use this tool
        Use this to browse or page through the documents stored in a patient's
        medical record vault. Returns lightweight metadata per record, not the
        file contents. To get a downloadable file, follow up with get_patient_record.

        Trigger Keywords / Phrases
        list patient records, medical records, documents, lab reports, vault,
        uploaded reports, patient files, show records

        Args:
            patient_id: Patient's unique identifier (oid)
            updated_after: Only return records updated after this epoch (seconds)
            offset: Pagination token from a previous response's next_token

        Returns:
            Records with items (document_id, type, upload_date, title, tags, thumbnail)
            and a next_token for pagination. Empty items array if the patient has no records.
        """
        await ctx.info(
            f"[list_patient_records] Listing records for patient: {patient_id}"
        )

        try:
            token: AccessToken | None = get_access_token()
            client = EkaEMRClient(
                access_token=token.token if token else None,
                custom_headers=get_extra_headers(),
            )
            records_service = RecordsService(client)
            result = await records_service.list_patient_records(
                patient_id, updated_after, offset
            )

            await ctx.info("Retrieved patient records successfully")

            return {"success": True, "data": result}
        except EkaAPIError as e:
            await ctx.error(f"Failed to list patient records: {e.message}")
            return {
                "success": False,
                "error": {
                    "message": e.message,
                    "status_code": e.status_code,
                    "error_code": e.error_code,
                },
            }

    @mcp.tool(
        title="Get Patient Record",
        tags={"records", "read", "details"},
        annotations=readonly_tool_annotations(),
    )
    async def get_patient_record(
        patient_id: Annotated[str, "Patient ID (oid from list/mobile lookup)"],
        document_id: Annotated[
            str, "Record/document unique identifier (from list_patient_records)"
        ],
        ctx: Context = CurrentContext(),
    ) -> dict[str, Any]:
        """
        Get a single medical record's metadata and a signed download URL for the file.

        When to use this tool
        Use this after list_patient_records when you need the full details of one
        record, including a time-limited download URL to retrieve the actual file.

        Trigger Keywords / Phrases
        get record, fetch record, download record, open document, record details,
        view lab report, get file

        Args:
            patient_id: Patient's unique identifier (oid)
            document_id: The record's unique identifier

        Returns:
            Record metadata plus a signed download URL for the underlying file.
        """
        await ctx.info(
            f"[get_patient_record] Getting record {document_id} for patient: {patient_id}"
        )

        try:
            token: AccessToken | None = get_access_token()
            client = EkaEMRClient(
                access_token=token.token if token else None,
                custom_headers=get_extra_headers(),
            )
            records_service = RecordsService(client)
            result = await records_service.get_patient_record(patient_id, document_id)

            await ctx.info("Retrieved patient record successfully")

            return {"success": True, "data": result}
        except EkaAPIError as e:
            await ctx.error(f"Failed to get patient record: {e.message}")
            return {
                "success": False,
                "error": {
                    "message": e.message,
                    "status_code": e.status_code,
                    "error_code": e.error_code,
                },
            }

    @mcp.tool(
        title="Delete Patient Record",
        tags={"records", "write", "delete"},
        annotations=write_tool_annotations(destructive=True),
    )
    async def delete_patient_record(
        patient_id: Annotated[str, "Patient ID (oid from list/mobile lookup)"],
        document_id: Annotated[
            str,
            "Record/document unique identifier to delete (from list_patient_records)",
        ],
        ctx: Context = CurrentContext(),
    ) -> dict[str, Any]:
        """
        Permanently delete a medical record from a patient's vault. This is irreversible.

        When to use this tool
        Use this to remove a document from a patient's medical record vault. Because
        deletion cannot be undone, confirm the document_id first via list_patient_records
        or get_patient_record, and confirm intent with the user before calling.

        Trigger Keywords / Phrases
        delete record, remove document, delete file, discard record, remove from vault

        Args:
            patient_id: Patient's unique identifier (oid)
            document_id: The record's unique identifier to delete

        Returns:
            Confirmation of the deletion.
        """
        await ctx.info(
            f"[delete_patient_record] Deleting record {document_id} for patient: {patient_id}"
        )

        try:
            token: AccessToken | None = get_access_token()
            client = EkaEMRClient(
                access_token=token.token if token else None,
                custom_headers=get_extra_headers(),
            )
            records_service = RecordsService(client)
            result = await records_service.delete_patient_record(
                patient_id, document_id
            )

            await ctx.info("Deleted patient record successfully")

            return {"success": True, "data": result}
        except EkaAPIError as e:
            await ctx.error(f"Failed to delete patient record: {e.message}")
            return {
                "success": False,
                "error": {
                    "message": e.message,
                    "status_code": e.status_code,
                    "error_code": e.error_code,
                },
            }

    @mcp.tool(
        title="Upload Patient Record",
        tags={"records", "write", "upload"},
        annotations=write_tool_annotations(),
    )
    async def upload_patient_record(
        patient_id: Annotated[str, "Patient ID (oid from list/mobile lookup)"],
        file_url: Annotated[
            str | None,
            "https URL of the file the user shared (PDF or JPEG/PNG image, max 5MB). "
            "Leave out when you have no URL for the file.",
        ] = None,
        file_path: Annotated[
            str | None, "Absolute path to a file on this machine (local servers only)"
        ] = None,
        title: Annotated[str | None, "Human-readable title (max 256 chars)"] = None,
        tags: Annotated[
            list[str] | None, "Tags for the record (max 10, each 2-20 chars)"
        ] = None,
        document_type: Annotated[
            str | None, "Document type code, e.g. 'lr' for lab report"
        ] = None,
        document_date: Annotated[
            int | None, "Document reference date as epoch seconds"
        ] = None,
        ctx: Context = CurrentContext(),
    ) -> dict[str, Any]:
        """
        Save a file (prescription, lab report, scan) to a patient's medical records.

        When to use this tool
        Use this to add a document to a patient's medical record vault.
        - If you have a URL for the file (an https link the user shared), pass it
          as file_url. Pass it exactly as given; never construct or guess one.
        - If you have no URL for it (for example the user attached it in this
          chat), call without file_url. The result is then either an upload_url
          to give the user: a single-use page, valid 15 minutes, where they pick
          the file; or an error asking the user to share the file another way.
          After the user says the upload is done, call list_patient_records to
          confirm it.

        Trigger Keywords / Phrases
        upload record, add document, attach lab report, upload file, add to vault,
        store medical record, upload prescription, save report

        Args:
            patient_id: Patient's unique identifier (oid)
            file_url: Optional https URL of a PDF or image (JPEG/PNG), max 5MB
            file_path: Optional path to a local file (local servers only)
            title: Optional human-readable title
            tags: Optional list of tags
            document_type: Optional document type code (e.g. "lr")
            document_date: Optional document reference date as epoch seconds

        Returns:
            The saved record (document_id, status "uploaded"), or for a call
            without a file, status "awaiting_upload" with the upload_url.
        """
        # Never log file_url: presigned URLs carry credentials in their query string.
        source = "file_url" if file_url else "file_path" if file_path else "no file"
        await ctx.info(
            f"[upload_patient_record] Uploading ({source}) for patient: {patient_id}"
        )

        if file_path and not settings.allow_local_files:
            return _error(
                "file_path is not available on this server. Pass file_url, or call "
                "without a file to get an upload link for the user.",
                "file_path_not_allowed",
            )

        token: AccessToken | None = get_access_token()
        access_token = token.token if token else None

        if not file_url and not file_path:
            if not upload_links_enabled():
                return _error(
                    "No file was given and this server cannot take uploads. Ask the "
                    "user to attach the file in this chat, or pass its https URL as "
                    "file_url.",
                    "file_required",
                )
            upload_url = await create_upload_link(
                {
                    "patient_id": patient_id,
                    "title": title,
                    "tags": tags,
                    "document_type": document_type,
                    "document_date": document_date,
                    "access_token": access_token,
                    "extra_headers": get_extra_headers(),
                }
            )
            await ctx.info("Created an upload link for the user")
            return {
                "success": True,
                "data": {
                    "status": "awaiting_upload",
                    "upload_url": upload_url,
                    "expires_in_minutes": UPLOAD_LINK_TTL_SECONDS // 60,
                    "next_step": (
                        "Give the user this link to upload the file; it works once, "
                        "for 15 minutes. When they say it is done, call "
                        "list_patient_records to confirm the record was saved."
                    ),
                },
            }

        client = EkaEMRClient(
            access_token=access_token,
            custom_headers=get_extra_headers(),
        )
        try:
            records_service = RecordsService(client)
            result = await records_service.upload_patient_record(
                patient_id=patient_id,
                file_path=file_path,
                file_url=file_url,
                title=title,
                tags=tags,
                document_type=document_type,
                document_date=document_date,
            )

            await ctx.info(
                f"Uploaded patient record successfully: {result.get('document_id')}"
            )

            return {"success": True, "data": result}
        except EkaAPIError as e:
            await ctx.error(f"Failed to upload patient record: {e.message}")
            return {
                "success": False,
                "error": {
                    "message": e.message,
                    "status_code": e.status_code,
                    "error_code": e.error_code,
                },
            }
        finally:
            await client.close()

    if not settings.allow_local_files:
        # A remote server must not read its own disk for a caller: hide file_path
        # from the tool's schema (the tool also refuses it above).
        mcp.add_transform(
            ToolTransform(
                {
                    "upload_patient_record": ToolTransformConfig(
                        arguments={"file_path": ArgTransformConfig(hide=True)}
                    )
                }
            )
        )
