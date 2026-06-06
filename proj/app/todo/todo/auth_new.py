"""
Alternative auth using Authorization Code Flow (browser-based OAuth)
instead of device flow. This properly shows consent dialogs.
"""

import os
import json
from pathlib import Path
from urllib.parse import urlencode, parse_qs
from urllib.request import urlopen

import msal
import requests

GRAPH_SCOPES = ["Tasks.Read", "Tasks.Read.Shared", "User.Read"]
GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
TOKEN_CACHE_PATH = Path(__file__).resolve().parents[1] / ".msal_token_cache.bin"
CREDENTIALS_PATH = Path(__file__).resolve().parents[1] / "credentials.txt"


def _load_project_credentials() -> dict[str, str]:
    if not CREDENTIALS_PATH.exists():
        return {}

    credentials: dict[str, str] = {}
    for line in CREDENTIALS_PATH.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        credentials[key.strip()] = value.strip()
    return credentials


def _get_project_credential(name: str) -> str | None:
    credentials = _load_project_credentials()
    return credentials.get(name) or credentials.get(name.lower())


def _get_client_secret() -> str | None:
    return _get_project_credential("AZURE_CLIENT_SECRET") or os.environ.get("AZURE_CLIENT_SECRET")


def _get_authority() -> str:
    tenant_id = _get_project_credential("AZURE_TENANT_ID") or os.environ.get("AZURE_TENANT_ID") or "common"
    return f"https://login.microsoftonline.com/{tenant_id}"


def _load_cache() -> msal.SerializableTokenCache:
    cache = msal.SerializableTokenCache()
    if TOKEN_CACHE_PATH.exists():
        cache.deserialize(TOKEN_CACHE_PATH.read_text())
    return cache


def _save_cache(cache: msal.SerializableTokenCache) -> None:
    if cache.has_state_changed:
        TOKEN_CACHE_PATH.write_text(cache.serialize())


async def get_graph_access_token_authcode(state: "TodoState", redirect_uri: str) -> str:
    """
    Get token using Authorization Code Flow (browser-based).
    This properly shows the consent dialog.

    Args:
        state: The Reflex state object to update UI
        redirect_uri: The OAuth redirect URI (e.g., http://localhost:3000/callback)
    """
    client_id = _get_project_credential("AZURE_CLIENT_ID")
    client_secret = _get_client_secret()

    if not client_id:
        raise ValueError("Missing AZURE_CLIENT_ID")

    cache = _load_cache()
    app = msal.ConfidentialClientApplication(
        client_id,
        client_credential=client_secret or None,
        authority=_get_authority(),
        token_cache=cache,
    ) if client_secret else msal.PublicClientApplication(
        client_id,
        authority=_get_authority(),
        token_cache=cache,
    )

    # Check for cached token first
    accounts = app.get_accounts()
    if accounts:
        result = app.acquire_token_silent(GRAPH_SCOPES, account=accounts[0])
        if result and "access_token" in result:
            return result["access_token"]

    # Generate auth URL for user to visit
    auth_url = app.get_authorization_request_url(
        scopes=GRAPH_SCOPES,
        redirect_uri=redirect_uri,
        prompt="consent",  # Force consent dialog
    )

    async with state:
        state.login_url = auth_url
        state.login_message = (
            "Please click the link below to authorize ToDo Dashboard "
            "and explicitly approve the permissions."
        )

    print(f"[Auth] Generated auth URL: {auth_url}")

    # The app will need to handle the callback at redirect_uri
    # and call acquire_token_by_authorization_code with the code
    raise RuntimeError(
        "Authorization Code Flow requires Reflex callback handler. "
        "See login_url for the authorization endpoint."
    )


# This would need to be called from a Reflex route handler at /callback
def handle_oauth_callback(code: str, state_str: str) -> str:
    """Handle the OAuth callback with the authorization code."""
    client_id = _get_project_credential("AZURE_CLIENT_ID")
    client_secret = _get_client_secret()

    cache = _load_cache()
    app = msal.ConfidentialClientApplication(
        client_id,
        client_credential=client_secret,
        authority=_get_authority(),
        token_cache=cache,
    )

    result = app.acquire_token_by_authorization_code(
        code,
        scopes=GRAPH_SCOPES,
        redirect_uri="http://172.18.110.116:3000/callback",
    )

    _save_cache(cache)

    if "access_token" not in result:
        raise RuntimeError(f"Failed to acquire token: {result}")

    return result["access_token"]
