#!/usr/bin/env python3
"""Test different request variations to see which works."""

import sys
from pathlib import Path
import json

sys.path.insert(0, str(Path(__file__).parent))

import requests
from todo.state import TOKEN_CACHE_PATH, GRAPH_API_BASE

# Load token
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

print("\n" + "=" * 70)
print("Testing Different Request Configurations")
print("=" * 70 + "\n")

tests = [
    {
        "name": "Default (what we're using now)",
        "headers": {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    },
    {
        "name": "With User-Agent (browser-like)",
        "headers": {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        },
    },
    {
        "name": "With ConsistencyLevel header",
        "headers": {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "ConsistencyLevel": "eventual",
        },
    },
    {
        "name": "With X-PimSDKVersion header",
        "headers": {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "X-PimSDKVersion": "4.0.0",
        },
    },
    {
        "name": "Minimal headers",
        "headers": {
            "Authorization": f"Bearer {token}",
        },
    },
]

for test in tests:
    print(f"Test: {test['name']}")
    resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=test["headers"])

    if resp.status_code == 200:
        data = resp.json()
        print(f"  ✓ SUCCESS - Found {len(data.get('value', []))} lists\n")
    else:
        try:
            error = resp.json()
            code = error.get("error", {}).get("code", "unknown")
            print(f"  ❌ Status {resp.status_code}: {code}\n")
        except:
            print(f"  ❌ Status {resp.status_code}\n")

print("=" * 70)
print("\nIf ANY test succeeds:")
print("  → We found the issue! Headers matter.")
print("  → We can fix the app by adding those headers.")
print("\nIf ALL tests fail:")
print("  → The issue is not the request format")
print("  → Likely a backend restriction or policy")
print("=" * 70 + "\n")
