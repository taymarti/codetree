#!/usr/bin/env python3
"""Test various Graph endpoints to find which ones work."""

import sys
from pathlib import Path
import json

sys.path.insert(0, str(Path(__file__).parent))

import requests
from todo.state import _load_cache, _decode_jwt_claims, TOKEN_CACHE_PATH, GRAPH_API_BASE

# Load token from cache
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

headers = {
    "Authorization": f"Bearer {token}",
    "Accept": "application/json",
}

print("\n" + "=" * 70)
print("Testing Different Graph Endpoints for To Do")
print("=" * 70 + "\n")

endpoints = [
    ("/me/todo/lists", "To Do lists"),
    ("/me/todo/lists?$top=10", "To Do lists (with $top)"),
    ("/me/tasks", "Tasks (old API)"),
    ("/me/outlook/taskFolders", "Outlook task folders"),
    ("/me/todo/lists('tasks')/tasks", "Tasks in 'tasks' list"),
]

for endpoint, description in endpoints:
    print(f"Testing: {description}")
    print(f"  Endpoint: {endpoint}")
    resp = requests.get(f"{GRAPH_API_BASE}{endpoint}", headers=headers)
    print(f"  Status: {resp.status_code}")

    if resp.status_code == 200:
        data = resp.json()
        print(f"  ✓ SUCCESS - Found {len(data.get('value', []))} items\n")
    else:
        try:
            error = resp.json()
            code = error.get("error", {}).get("code", "unknown")
            message = error.get("error", {}).get("message", "")
            print(f"  Error code: {code}")
            if message:
                print(f"  Message: {message}")
        except:
            print(f"  Response: {resp.text[:100]}")
        print()

print("=" * 70)
print("\nIf all endpoints fail with 401 UnknownError:")
print("  → Your account might not have To Do enabled")
print("  → Check: https://outlook.microsoft.com/mail/")
print("  → Look for 'Tasks' or 'To Do' in the left sidebar")
print("  → If not present, To Do might not be available for your account")
print("\nIf some endpoints work:")
print("  → The app might be using the wrong endpoint")
print("=" * 70 + "\n")
