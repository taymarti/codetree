#!/usr/bin/env python3
"""
Debug script to inspect JWT token scopes and test Graph API endpoints.

This script will:
1. Get your Graph access token (using device flow)
2. Decode it and show you the exact scopes in the token
3. Test what Graph endpoints are actually accessible with your current token
"""

import sys
from pathlib import Path
import json
import base64

# Add todo module to path
sys.path.insert(0, str(Path(__file__).parent))

import msal
import requests
from todo.state import (
    _get_authority,
    _load_project_credentials,
    _get_project_credential,
    _get_client_secret,
    _load_cache,
    _save_cache,
    _decode_jwt_claims,
    GRAPH_SCOPES,
    GRAPH_API_BASE,
)


def print_header(title):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def get_token_interactively():
    """Get a fresh Graph token using device flow."""
    print_header("Getting Access Token")

    client_id = _get_project_credential("AZURE_CLIENT_ID")
    if not client_id:
        print("❌ Missing AZURE_CLIENT_ID in credentials.txt or environment")
        sys.exit(1)

    print(f"✓ Using Client ID: {client_id}")

    cache = _load_cache()
    client_secret = _get_client_secret()

    if client_secret:
        app = msal.ConfidentialClientApplication(
            client_id,
            client_credential=client_secret,
            authority=_get_authority(),
            token_cache=cache,
        )
    else:
        app = msal.PublicClientApplication(
            client_id,
            authority=_get_authority(),
            token_cache=cache,
        )

    accounts = app.get_accounts()
    if accounts:
        print(f"✓ Found cached account: {accounts[0].get('name', 'unknown')}")

    print(f"\n📋 Requesting scopes: {', '.join(GRAPH_SCOPES)}")
    print("\nStarting device flow authentication...")

    flow = app.initiate_device_flow(scopes=GRAPH_SCOPES)
    if "user_code" not in flow:
        print(f"❌ Failed to start device flow: {flow}")
        sys.exit(1)

    print(f"\n🔐 Please sign in:")
    print(f"   1. Visit: {flow.get('verification_uri_complete')}")
    print(f"   2. Device code: {flow.get('user_code')}")
    print(f"\n   (Or open: {flow.get('verification_uri')} and enter code {flow.get('user_code')})")
    print(f"\nWaiting for authentication...")

    result = app.acquire_token_by_device_flow(flow)
    _save_cache(cache)

    if "access_token" not in result:
        print(f"❌ Failed to get token: {result}")
        sys.exit(1)

    print("✓ Successfully authenticated!")
    return result["access_token"], result.get("scope", "")


def analyze_token(token):
    """Decode and analyze the JWT token."""
    print_header("Token Analysis")

    claims = _decode_jwt_claims(token)
    if not claims:
        print("❌ Could not decode token")
        return

    print("\nToken Claims:")
    print(f"  Issued by: {claims.get('iss')}")
    print(f"  Audience:  {claims.get('aud')}")
    print(f"  Expires:   {claims.get('exp')}")

    # Extract scopes
    scopes_str = claims.get("scp") or claims.get("roles") or ""
    scopes = scopes_str.split() if isinstance(scopes_str, str) else []

    print(f"\nScopes in Token: {len(scopes)} found")
    if scopes:
        for scope in sorted(scopes):
            print(f"  ✓ {scope}")
    else:
        print("  ❌ No scopes found in token!")

    # Check for Tasks.Read specifically
    has_tasks_read = any("Tasks.Read" in s for s in scopes)
    print(f"\n🎯 Tasks.Read present: {'✓ YES' if has_tasks_read else '❌ NO'}")

    return scopes


def test_graph_endpoints(token):
    """Test various Graph API endpoints to see what's accessible."""
    print_header("Graph API Endpoint Testing")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }

    # Test /me first
    print("\n1️⃣  Testing /me endpoint...")
    response = requests.get(f"{GRAPH_API_BASE}/me", headers=headers)
    if response.status_code == 200:
        user = response.json()
        print(f"   ✓ Authenticated as: {user.get('userPrincipalName', 'unknown')}")
        print(f"   ✓ Display name: {user.get('displayName', 'unknown')}")
    else:
        print(f"   ❌ Failed: {response.status_code}")
        return

    # Test various endpoints
    test_endpoints = [
        ("/me/todo/lists", "📋 To Do Lists (Tasks.Read)"),
        ("/me/todo/lists?$top=1", "📋 To Do Lists with $top param"),
        ("/me/mailFolders", "📧 Mail Folders (Mail.Read)"),
        ("/me/events", "📅 Calendar Events (Calendar.Read)"),
        ("/me/drive", "📁 Drive Files (Files.Read)"),
        ("/me", "👤 User Profile (User.Read)"),
    ]

    print("\n2️⃣  Testing other endpoints...")
    for endpoint, description in test_endpoints:
        response = requests.get(f"{GRAPH_API_BASE}{endpoint}", headers=headers)
        if response.status_code == 200:
            print(f"   ✓ {description}")
        else:
            try:
                error = response.json().get("error", {}).get("code", "")
                print(f"   ❌ {description} - {response.status_code} ({error})")
            except:
                print(f"   ❌ {description} - {response.status_code}")

    # Specifically test /me/todo
    print("\n3️⃣  Detailed /me/todo/lists test...")
    response = requests.get(
        f"{GRAPH_API_BASE}/me/todo/lists",
        headers=headers,
        params={"$top": 1},
    )
    print(f"   Status: {response.status_code}")
    if response.status_code == 200:
        data = response.json()
        print(f"   ✓ Successfully retrieved To Do lists!")
        print(f"   ✓ Found {len(data.get('value', []))} lists")
    else:
        try:
            error = response.json()
            print(f"   Error code: {error.get('error', {}).get('code')}")
            print(f"   Error message: {error.get('error', {}).get('message')}")
            if "innerError" in error.get("error", {}):
                print(f"   Request ID: {error['error']['innerError'].get('request-id')}")
        except:
            print(f"   Response: {response.text[:200]}")


def main():
    print("\n")
    print("╔" + "=" * 68 + "╗")
    print("║" + " " * 68 + "║")
    print("║" + "  Microsoft Graph Token & Scope Debugger".center(68) + "║")
    print("║" + " " * 68 + "║")
    print("╚" + "=" * 68 + "╝")

    # Get token
    token, requested_scope = get_token_interactively()

    print(f"\nRequested scope from response: {requested_scope}")

    # Analyze token
    scopes = analyze_token(token)

    # Test endpoints
    test_graph_endpoints(token)

    # Summary
    print_header("Summary & Troubleshooting")

    if scopes and any("Tasks.Read" in s for s in scopes):
        print("\n✅ Tasks.Read is in your token!")
        print("   Your credentials appear correct. The 401 error may be due to:")
        print("   • Account-specific permissions (contact your IT admin)")
        print("   • Organization policies restricting To Do access")
        print("   • Region or account type restrictions")
    else:
        print("\n❌ Tasks.Read is NOT in your token!")
        print("   This explains the 401 error. The scope wasn't granted.")
        print("\n   Next steps:")
        print("   1. Go to Azure Portal → App registrations → your app")
        print("   2. Click 'API permissions'")
        print("   3. Verify Tasks.Read and Tasks.Read.Shared are listed")
        print("   4. Verify they show 'Granted' status")
        print("   5. If not 'Granted', click 'Grant admin consent for [Tenant]'")
        print("   6. Try this script again after admin consent")

    print("\n" + "=" * 70 + "\n")


if __name__ == "__main__":
    main()
