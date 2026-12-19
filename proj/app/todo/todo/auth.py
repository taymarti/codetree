"""Simple MSAL token management."""
import os
import json
from pathlib import Path
import msal
import requests

# Scopes already consented as a group from way back; safe to request silently
# together as-is.
CORE_SCOPES = ["Tasks.ReadWrite", "Calendars.ReadWrite", "User.Read", "Mail.Send"]
# A scope added later needs its own interactive consent before it'll succeed
# silently -- until that happens, acquire_token_silent(GRAPH_SCOPES, ...) fails
# outright (MSAL won't partially satisfy a scope list), so get_cached_token()
# falls back to CORE_SCOPES rather than breaking every existing Graph call in
# the meantime. The sign-in link still requests the full list, so completing
# one interactive sign-in after adding a scope here covers everything again.
GRAPH_SCOPES = CORE_SCOPES + ["Notes.ReadWrite"]
GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"

# Paths
APP_DIR = Path(__file__).resolve().parent.parent
TOKEN_CACHE_PATH = APP_DIR / ".msal_token_cache.bin"
CREDENTIALS_PATH = APP_DIR / "credentials.txt"


def load_credentials():
    """Load Azure credentials from file."""
    creds = {}
    if CREDENTIALS_PATH.exists():
        for line in CREDENTIALS_PATH.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                creds[key.strip()] = val.strip()
    return creds


def get_msal_app():
    """Create MSAL application."""
    creds = load_credentials()
    client_id = creds.get("AZURE_CLIENT_ID") or os.environ.get("AZURE_CLIENT_ID")
    client_secret = creds.get("AZURE_CLIENT_SECRET") or os.environ.get("AZURE_CLIENT_SECRET")
    tenant = creds.get("AZURE_TENANT_ID") or os.environ.get("AZURE_TENANT_ID") or "common"

    if not client_id:
        raise ValueError("Missing AZURE_CLIENT_ID")

    # Load cached tokens
    cache = msal.SerializableTokenCache()
    if TOKEN_CACHE_PATH.exists():
        cache.deserialize(TOKEN_CACHE_PATH.read_text())

    authority = f"https://login.microsoftonline.com/{tenant}"

    if client_secret:
        app = msal.ConfidentialClientApplication(
            client_id,
            authority=authority,
            client_credential=client_secret,
            token_cache=cache,
        )
    else:
        app = msal.PublicClientApplication(
            client_id,
            authority=authority,
            token_cache=cache,
        )

    return app, cache


def save_cache(cache):
    """Save token cache to disk."""
    if cache.has_state_changed:
        TOKEN_CACHE_PATH.write_text(cache.serialize())


def get_redirect_uri():
    """Get the redirect URI."""
    return "http://localhost:3001/callback"


def get_cached_token():
    """Get token from cache if it exists and is valid."""
    try:
        app, cache = get_msal_app()
        accounts = app.get_accounts()

        if not accounts:
            return None

        result = app.acquire_token_silent(GRAPH_SCOPES, account=accounts[0])
        if not result:
            # A scope in GRAPH_SCOPES hasn't been consented yet (e.g. Notes.Read
            # was just added) -- fall back so already-granted features keep
            # working. Whatever calls the not-yet-consented scope will get a
            # token missing it and should fail with a clear message, not here.
            result = app.acquire_token_silent(CORE_SCOPES, account=accounts[0])

        if result and "access_token" in result:
            save_cache(cache)
            return result["access_token"]

        return None
    except Exception as e:
        print(f"[Auth] Token retrieval failed: {e}")
        return None


def exchange_code_for_token(code: str):
    """Exchange authorization code for token."""
    app, cache = get_msal_app()

    result = app.acquire_token_by_authorization_code(
        code,
        scopes=GRAPH_SCOPES,
        redirect_uri=get_redirect_uri(),
    )

    if "access_token" in result:
        save_cache(cache)
        return result["access_token"]
    else:
        raise RuntimeError(result.get("error_description", "Unknown error"))


def get_user_info(token: str):
    """Get user info from Microsoft Graph."""
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(f"{GRAPH_API_BASE}/me", headers=headers)

    if resp.status_code == 200:
        data = resp.json()
        return data.get("userPrincipalName", "User")
    else:
        return None
