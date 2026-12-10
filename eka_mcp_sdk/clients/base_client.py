import json
import logging
from abc import ABC, abstractmethod
from typing import Any

import httpx

from ..auth.manager import AuthenticationManager
from ..auth.models import EkaAPIError
from ..config.settings import settings
from ..utils.logger_utils import _build_curl_command

logger = logging.getLogger(__name__)

EMR_ISSUER = "emr.eka.care"
PHR_ISSUER = "phr.eka.care"


def _use_emr_issuer(headers: dict[str, str]) -> None:
    """Mark a request as coming from the doctor's EMR.

    The vault files a record into the clinic's EMR (and lists from there) only
    when the request's jwt-payload issuer is emr.eka.care or its client-id is a
    doctor app. Otherwise it uses the caller's personal records, which the EMR
    never shows. Tokens from accounts.eka.care (the remote MCP's OAuth login,
    and matrix agent configs) carry another issuer, so this sets it.

    Only when the payload names a business (b-id): the vault needs it to find
    the clinic. Patient (phr.eka.care) payloads are left alone.
    """
    key = next((k for k in headers if k.lower() == "jwt-payload"), None)
    if key is None:
        return
    try:
        payload = json.loads(headers[key])
    except (TypeError, ValueError):
        return
    if not isinstance(payload, dict) or not payload.get("b-id"):
        return
    if payload.get("iss") in (EMR_ISSUER, PHR_ISSUER):
        return
    payload["iss"] = EMR_ISSUER
    headers[key] = json.dumps(payload)


class BaseEkaClient(ABC):
    """Base client for Eka.care API interactions."""

    def __init__(
        self,
        access_token: str | None = None,
        custom_headers: dict[str, str] | None = None,
    ):
        self._http_client = httpx.AsyncClient(timeout=30.0)
        self._auth_manager = AuthenticationManager(access_token)
        self._custom_headers = custom_headers or {}
        self.last_curl_command: str | None = None
        self.access_token = access_token

    async def _make_request(
        self,
        method: str,
        endpoint: str,
        api_base_url: str | None = None,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        emr_scope: bool = False,
    ) -> dict[str, Any]:
        """Make authenticated request to Eka.care API.

        emr_scope: the request reads or writes the clinic's EMR records in the
        vault (see _use_emr_issuer).
        """
        # Get current settings and initialize url for exception handling
        api_base = api_base_url or settings.api_base_url
        url = f"{api_base}{endpoint}"
        headers = headers or {}

        try:
            if not settings.client_id:
                raise EkaAPIError(
                    "EKA_CLIENT_ID environment variable is required but not set"
                )

            headers["client-id"] = settings.client_id

            if self.access_token or settings.client_secret:
                # Get authentication context
                auth_context = await self._auth_manager.get_auth_context()

                # Add auth headers for all apis
                headers.update(auth_context.auth_headers)

            # Add instance custom headers
            if self._custom_headers:
                headers.update(self._custom_headers)

            if emr_scope:
                _use_emr_issuer(headers)

            # Generate curl command for debugging
            curl_cmd = _build_curl_command(method, url, headers, data, params)
            self.last_curl_command = curl_cmd  # Store for test access
            # Logs get the command with credentials cut short.
            log_curl_cmd = _build_curl_command(
                method, url, headers, data, params, mask_secrets=True
            )

            # Use standard Python logging
            logger.debug(f"API Request: {method} {endpoint}")
            if params:
                logger.debug(f"Request params: {params}")
            logger.info("Curl command: %s", log_curl_cmd)

            # Make request
            response = await self._http_client.request(
                method=method, url=url, headers=headers, json=data, params=params
            )

            # Log response status
            logger.debug(f"API Response: {response.status_code}")

            # Handle response
            if response.status_code >= 400:
                logger.error(
                    f"API error: {response.status_code} - {response.text[:200]}"
                )
                logger.error("Failed request curl: %s", log_curl_cmd)

                error_detail = await self._parse_error_response(response)
                raise EkaAPIError(
                    message=error_detail["message"],
                    status_code=response.status_code,
                    error_code=error_detail.get("error_code"),
                )

            # Handle 204 No Content or empty responses
            if response.status_code == 204 or not response.text:
                return {"success": True, "status_code": response.status_code}

            if headers.get("Accept") == "application/x-protobuf":
                return response.content

            try:
                response_data = response.json()
            except Exception:
                # If JSON parsing fails but status is successful, return success
                if 200 <= response.status_code < 300:
                    return {
                        "success": True,
                        "status_code": response.status_code,
                        "raw_response": response.text,
                    }
                raise

            return response_data

        except httpx.RequestError as e:
            logger.error(f"Network error for {method} {url}: {e!s}")
            raise EkaAPIError(f"Network error: {e!s}")
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP error for {method} {url}: {e.response.status_code} - {e.response.text}"
            )
            raise EkaAPIError(
                f"HTTP error: {e.response.status_code}", e.response.status_code
            )
        except Exception as e:
            logger.error(f"Unexpected error for {method} {url}: {e!s}")
            raise EkaAPIError(f"Unexpected error: {e!s}")

    async def _parse_error_response(self, response: httpx.Response) -> dict[str, Any]:
        """Parse error response from Eka.care API."""
        try:
            error_data = response.json()
            return {
                "message": error_data.get("message")
                or (error_data.get("error") if isinstance(error_data.get("error"), str) else None)
                or f"API error: {response.status_code}",
                "error_code": error_data.get("error", error_data.get("code")),
                "details": error_data,
            }
        except Exception:
            return {
                "message": f"API error: {response.status_code} - {response.text}",
                "error_code": None,
                "details": {
                    "status_code": response.status_code,
                    "response": response.text,
                },
            }

    async def close(self) -> None:
        """Close HTTP client connections."""
        await self._http_client.aclose()

    @abstractmethod
    def get_api_module_name(self) -> str:
        """Return the name of the API module this client handles."""
