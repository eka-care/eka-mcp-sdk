"""Records calls go to the vault as EMR requests.

The vault files a record into the clinic's EMR, and lists from there, only when
the jwt-payload issuer is emr.eka.care (or the client-id is a doctor app).
Tokens from accounts.eka.care carry another issuer, which put records into the
doctor's personal records where the EMR never shows them.
"""

import asyncio
import json
from unittest.mock import patch

import httpx
import jwt

from eka_mcp_sdk.clients import base_client
from eka_mcp_sdk.clients.base_client import EMR_ISSUER, _use_emr_issuer
from eka_mcp_sdk.clients.eka_emr_client import EkaEMRClient

DOCTOR_CLAIMS = {
    "iss": "https://accounts.eka.care/oauth2",
    "aud": ["eka-remote-mcp"],
    "b-id": "77001",
    "uuid": "u-1",
    "oid": "o-1",
    "exp": 9999999999,
}


def _payload(headers: dict) -> dict:
    return json.loads(headers["jwt-payload"])


# --- the header rewrite -------------------------------------------------------


def test_sets_emr_issuer_and_keeps_other_claims():
    headers = {"jwt-payload": json.dumps(DOCTOR_CLAIMS)}
    _use_emr_issuer(headers)
    assert _payload(headers) == {**DOCTOR_CLAIMS, "iss": EMR_ISSUER}


def test_leaves_payload_without_business_alone():
    raw = json.dumps({**DOCTOR_CLAIMS, "b-id": ""})
    headers = {"jwt-payload": raw}
    _use_emr_issuer(headers)
    assert headers["jwt-payload"] == raw


def test_leaves_patient_and_emr_issuers_alone():
    for iss in ("phr.eka.care", "emr.eka.care"):
        raw = json.dumps({**DOCTOR_CLAIMS, "iss": iss})
        headers = {"jwt-payload": raw}
        _use_emr_issuer(headers)
        assert headers["jwt-payload"] == raw


def test_ignores_missing_or_unreadable_payload():
    headers = {"client-id": "x"}
    _use_emr_issuer(headers)
    assert headers == {"client-id": "x"}

    headers = {"jwt-payload": "not json"}
    _use_emr_issuer(headers)
    assert headers == {"jwt-payload": "not json"}


def test_header_name_case_does_not_matter():
    headers = {"JWT-Payload": json.dumps(DOCTOR_CLAIMS)}
    _use_emr_issuer(headers)
    assert json.loads(headers["JWT-Payload"])["iss"] == EMR_ISSUER


# --- what actually goes out ---------------------------------------------------


def _sent_requests(call, *, access_token=None, custom_headers=None):
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    client = EkaEMRClient(access_token=access_token, custom_headers=custom_headers)
    client._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch.object(base_client.settings, "client_id", "EC_test"), \
         patch.object(base_client.settings, "client_secret", None), \
         patch.object(base_client.settings, "api_base_url", "http://api.test"):
        asyncio.run(call(client))
    return sent


def test_claude_path_records_calls_are_emr_requests():
    """Public pod: the doctor's OAuth token is the only identity."""
    token = jwt.encode(DOCTOR_CLAIMS, "test-signing-key-that-is-32-byte", algorithm="HS256")

    async def calls(client):
        await client.list_medical_records("pt-1")
        await client.get_medical_record("pt-1", "doc-1")
        await client.delete_medical_record("pt-1", "doc-1")
        await client.initiate_medical_record_upload("pt-1", [{"files": []}])

    sent = _sent_requests(calls, access_token=token)

    assert len(sent) == 4
    for request in sent:
        assert "/mr/api/v1/docs" in request.url.path
        assert _payload(request.headers) == {**DOCTOR_CLAIMS, "iss": EMR_ISSUER}
        # The token itself and the client id are untouched.
        assert request.headers["authorization"] == f"Bearer {token}"
        assert request.headers["client-id"] == "EC_test"
        assert request.headers["x-pt-id"] == "pt-1"


def test_matrix_path_records_calls_are_emr_requests():
    """Internal pod: matrix sends the identity as a jwt-payload header."""
    matrix_payload = json.dumps({**DOCTOR_CLAIMS, "iss": "https://accounts.eka.care"})

    async def calls(client):
        await client.initiate_medical_record_upload("pt-1", [{"files": []}])

    sent = _sent_requests(calls, custom_headers={"jwt-payload": matrix_payload})

    assert len(sent) == 1
    assert _payload(sent[0].headers)["iss"] == EMR_ISSUER
    assert _payload(sent[0].headers)["b-id"] == "77001"
    assert "authorization" not in sent[0].headers


def test_other_calls_keep_the_token_issuer():
    token = jwt.encode(DOCTOR_CLAIMS, "test-signing-key-that-is-32-byte", algorithm="HS256")

    async def calls(client):
        await client.get_business_entities_raw()

    sent = _sent_requests(calls, access_token=token)

    assert _payload(sent[0].headers)["iss"] == DOCTOR_CLAIMS["iss"]
