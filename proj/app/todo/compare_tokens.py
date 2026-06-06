#!/usr/bin/env python3
"""Compare our token with what Graph Explorer would use."""

import sys
from pathlib import Path
import json
import base64

sys.path.insert(0, str(Path(__file__).parent))

from todo.state import _decode_jwt_claims, TOKEN_CACHE_PATH

print("\n" + "=" * 70)
print("Detailed Token Analysis")
print("=" * 70 + "\n")

# Load our cached token
cache_content = TOKEN_CACHE_PATH.read_text()
cache = json.loads(cache_content)

token = None
if "AccessToken" in cache:
    for key, value in cache["AccessToken"].items():
        if isinstance(value, dict) and "secret" in value:
            token = value["secret"]
            break

if not token:
    print("❌ No token found")
    sys.exit(1)

claims = _decode_jwt_claims(token)

print("Full Token Claims (decoded JWT):\n")
for key, value in sorted(claims.items()):
    if key in ['scp', 'scope']:
        # Pretty print scopes
        scopes = value.split() if isinstance(value, str) else value
        print(f"{key}:")
        for scope in scopes:
            print(f"  - {scope}")
    elif isinstance(value, (dict, list)):
        print(f"{key}: {json.dumps(value, indent=2)}")
    else:
        print(f"{key}: {value}")

print("\n" + "=" * 70)
print("Key Fields to Check")
print("=" * 70 + "\n")

print(f"Audience (aud): {claims.get('aud')}")
print(f"  Expected: 00000003-0000-0000-c000-000000000000 (Microsoft Graph)")
print(f"  Match: {'✓' if claims.get('aud') == '00000003-0000-0000-c000-000000000000' else '❌'}")

print(f"\nIssuer (iss): {claims.get('iss')}")
print(f"  Expected pattern: https://sts.windows.net/[tenant-id]/")
print(f"  Match: {'✓' if 'sts.windows.net' in str(claims.get('iss', '')) else '❌'}")

print(f"\nUser Principal Name (upn): {claims.get('upn')}")

print(f"\nApp ID (appid): {claims.get('appid')}")
print(f"  This should be your client ID: 56ff2ac5-f501-460a-8174-0ed10074e318")
print(f"  Match: {'✓' if claims.get('appid') == '56ff2ac5-f501-460a-8174-0ed10074e318' else '❌'}")

print(f"\nToken Type (typ): {claims.get('typ')}")
print(f"  Expected: Bearer")
print(f"  Match: {'✓' if claims.get('typ') == 'Bearer' else '❌'}")

# Check for any suspicious claims
print(f"\nOther potentially relevant claims:")
for key in ['unique_name', 'oid', 'tid', 'ver', 'acr', 'aio']:
    if key in claims:
        print(f"  {key}: {claims[key]}")

print("\n" + "=" * 70)
print("Recommendations")
print("=" * 70 + "\n")

# Check token format
has_required_scopes = any(s in claims.get('scp', '') for s in ['Tasks.Read', 'User.Read'])
correct_audience = claims.get('aud') == '00000003-0000-0000-c000-000000000000'

if has_required_scopes and correct_audience:
    print("✓ Token appears correctly formatted")
    print("\nSince Graph Explorer works but our app doesn't, try:")
    print("  1. Clear token cache and re-authenticate:")
    print("     - http://172.18.110.116:3000")
    print("     - Click 'Clear cached login and retry'")
    print("     - Click 'Fetch latest tasks'")
    print("     - Follow login instructions carefully")
    print("\n  2. If still failing, check if there's a:")
    print("     - Conditional Access policy in Azure AD")
    print("     - Client app restriction in the app registration")
    print("     - Device compliance requirement")
else:
    print("❌ Token may be malformed")
    if not has_required_scopes:
        print("   - Missing required scopes")
    if not correct_audience:
        print("   - Wrong audience")

print("\n" + "=" * 70 + "\n")
