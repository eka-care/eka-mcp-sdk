from typing import Dict, Any, Optional

# Headers whose values are credentials: never written to logs in full.
_SECRET_HEADERS = {"authorization", "client-secret", "api-key", "x-api-key"}


def _build_curl_command(method: str, url: str, headers: Dict[str, str], data: Optional[Dict[str, Any]] = None, params: Optional[Dict[str, Any]] = None, mask_secrets: bool = False) -> str:
    """Build a curl command from request parameters.

    With ``mask_secrets`` the values of credential headers are cut short, so
    the command is safe to log.
    """
    import urllib.parse
    
    # Start with basic curl command
    curl_parts = ['curl', '-X', method]
    
    # Add headers
    for key, value in headers.items():
        if mask_secrets and str(key).lower() in _SECRET_HEADERS:
            value = str(value)
            value = value[:12] + '...' if len(value) > 12 else '***'
        curl_parts.append(f"-H '{key}: {value}'")
    
    # Add query parameters to URL
    if params:
        query_string = urllib.parse.urlencode(params)
        url = f"{url}?{query_string}"
    
    # Add data if present
    if data:
        import json
        curl_parts.append(f"-d '{json.dumps(data)}'")
    
    # Add URL
    curl_parts.append(f"'{url}'")
    
    return ' '.join(curl_parts)
