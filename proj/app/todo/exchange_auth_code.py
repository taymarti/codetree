#!/usr/bin/env python3
"""Manual OAuth code exchange helper.

Usage:
    python exchange_auth_code.py <authorization_code>

This script exchanges an Azure OAuth authorization code for an access token
and caches it locally. Use this if the automatic callback handling doesn't work.

Example:
    1. Click "Sign in with Microsoft" in the todo app
    2. Log in with your Microsoft account
    3. You'll be redirected to a callback page with a ?code=... parameter
    4. Copy the code from the URL
    5. Run: python exchange_auth_code.py <code>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from todo.auth import exchange_code_for_token


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)

    code = sys.argv[1]

    try:
        print(f"Exchanging code for token...")
        token = exchange_code_for_token(code)
        print("✓ Success! Authentication token cached.")
        print(f"Token: {token[:50]}...")
    except Exception as e:
        print(f"✗ Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
