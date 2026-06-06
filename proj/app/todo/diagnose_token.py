#!/usr/bin/env python3
"""
Diagnose token scopes using cached token from app.
"""

import sys
from pathlib import Path
import json
import base64

sys.path.insert(0, str(Path(__file__).parent))

import requests
from todo.state import (
    _load_cache,
    _decode_jwt_claims,
    TOKEN_CACHE_PATH,
    GRAPH_API_BASE,
)

print("\n" + "=" * 70)
print("Token Cache Diagnostic")
print("=" * 70 + "\n")

# Check if cache exists
if not TOKEN_CACHE_PATH.exists():
    print(f"❌ No token cache found at: {TOKEN_CACHE_PATH}")
    print("\nYou need to authenticate first by:")
    print("  1. Open http://172.18.110.116:3000")
    print("  2. Click 'Fetch latest tasks'")
    print("  3. Follow the device code login")
    sys.exit(1)

print(f"✓ Token cache found: {TOKEN_CACHE_PATH}\n")

# Load and parse cache
try:
    cache_content = TOKEN_CACHE_PATH.read_text()
    cache = json.loads(cache_content)
except Exception as e:
    print(f"❌ Failed to read cache: {e}")
    sys.exit(1)

# Try to extract token
token = None
if "AccessToken" in cache:
    # AccessToken is a dict, not a list
    for key, value in cache["AccessToken"].items():
        if isinstance(value, dict) and "secret" in value:
            token = value["secret"]
            break
elif "access_tokens" in cache:
    if cache["access_tokens"]:
        token = cache["access_tokens"][0].get("access_token")

if not token:
    print("❌ No access token found in cache")
    print("\nTry authenticating again:")
    print("  1. Open http://172.18.110.116:3000")
    print("  2. Click 'Clear cached login and retry'")
    print("  3. Click 'Fetch latest tasks'")
    sys.exit(1)

print("✓ Found cached access token\n")

# Decode token
claims = _decode_jwt_claims(token)
if not claims:
    print("❌ Could not decode token")
    sys.exit(1)

print("Token Claims:")
print(f"  User: {claims.get('upn', claims.get('email', 'unknown'))}")
print(f"  Issued by: {claims.get('iss')}")
print(f"  Audience: {claims.get('aud')}")

# Extract scopes
scopes_str = claims.get("scp") or claims.get("roles") or ""
scopes = scopes_str.split() if isinstance(scopes_str, str) else []

print(f"\nToken Scopes ({len(scopes)} found):")
if scopes:
    for scope in sorted(scopes):
        print(f"  ✓ {scope}")
else:
    print("  ❌ No scopes found!")

# Check for Tasks.Read
has_tasks_read = any("Tasks.Read" in s for s in scopes)
print(f"\n🎯 Critical: Tasks.Read in token? {'✓ YES' if has_tasks_read else '❌ NO'}")

# Test the token
print("\n" + "=" * 70)
print("Testing Token Against Graph API")
print("=" * 70 + "\n")

headers = {
    "Authorization": f"Bearer {token}",
    "Accept": "application/json",
}

# Test /me
print("Testing /me endpoint:")
resp = requests.get(f"{GRAPH_API_BASE}/me", headers=headers)
if resp.status_code == 200:
    user = resp.json()
    print(f"  ✓ User: {user.get('userPrincipalName', 'unknown')}")
else:
    print(f"  ❌ Failed: {resp.status_code}")

# Test /me/todo/lists
print("\nTesting /me/todo/lists endpoint:")
resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers, params={"$top": 1})
if resp.status_code == 200:
    print(f"  ✓ Success! Found To Do lists")
else:
    print(f"  ❌ Failed: {resp.status_code}")
    try:
        error = resp.json()
        print(f"     Error: {error.get('error', {}).get('code', 'unknown')}")
    except:
        pass

# Summary
print("\n" + "=" * 70)
print("Summary")
print("=" * 70 + "\n")

if has_tasks_read:
    print("✓ Tasks.Read IS in your token")
    print("\nIf you're still getting 401 on /me/todo/lists:")
    print("  • This might be an account-specific restriction")
    print("  • Your organization might not allow Tasks.Read for personal accounts")
    print("  • Try contacting your IT admin")
else:
    print("❌ Tasks.Read is NOT in your token")
    print("\nThis explains the 401 error. The token doesn't have the scope.")
    print("\nNext steps:")
    print("  1. Go to https://portal.azure.com")
    print("  2. App registrations → your app (56ff2ac5-f501-460a-8174-0ed10074e318)")
    print("  3. Click 'API permissions'")
    print("  4. Check if Tasks.Read is listed")
    print("  5. If it shows 'Granted', try:")
    print("     - Click 'Grant admin consent for [Tenant]'")
    print("     - Clear the cached login in the app")
    print("     - Authenticate again")

print("\n" + "=" * 70 + "\n")
