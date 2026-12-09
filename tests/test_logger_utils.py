"""The logged curl command never carries a credential in full."""

from eka_mcp_sdk.utils.logger_utils import _build_curl_command

HEADERS = {
    "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature",
    "client-id": "EC_123",
    "jwt-payload": '{"w-id": "w1"}',
}


def test_logged_command_cuts_credentials_short():
    cmd = _build_curl_command("GET", "https://api.test/x", HEADERS, mask_secrets=True)
    assert "payload.signature" not in cmd
    assert "Authorization: Bearer eyJhb..." in cmd
    # Identity headers that are not credentials stay readable for debugging.
    assert "client-id: EC_123" in cmd and '"w-id": "w1"' in cmd


def test_unmasked_command_is_unchanged():
    cmd = _build_curl_command("GET", "https://api.test/x", HEADERS)
    assert "Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature" in cmd


def test_non_string_credential_value_does_not_break_the_request():
    cmd = _build_curl_command("GET", "https://api.test/x", {"api-key": 12345678901234567}, mask_secrets=True)
    assert "api-key: 123456789012..." in cmd
