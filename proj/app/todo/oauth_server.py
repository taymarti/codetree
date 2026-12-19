#!/usr/bin/env python3
"""Standalone OAuth callback server for the todo app."""
import sys
import os
from pathlib import Path

# Set the OAuth redirect URI for this server
os.environ["OAUTH_REDIRECT_URI"] = "http://localhost:3001/callback"

# Add parent to path
sys.path.insert(0, str(Path(__file__).parent))

from starlette.applications import Starlette
from starlette.responses import RedirectResponse, JSONResponse
from starlette.routing import Route
from starlette.middleware.cors import CORSMiddleware

from todo.auth import exchange_code_for_token, GRAPH_SCOPES


async def oauth_callback(request):
    """Handle OAuth callback from Microsoft."""
    print(f"[OAuth] Callback received")
    code = request.query_params.get("code")
    error = request.query_params.get("error")

    print(f"[OAuth] Code: {code[:20] if code else 'None'}...")
    print(f"[OAuth] Error: {error}")

    if error:
        print(f"[OAuth] Error from Microsoft: {error}")
        return RedirectResponse(url=f"http://localhost:3000/?error={error}", status_code=302)

    if not code:
        print(f"[OAuth] No code received")
        return RedirectResponse(url="http://localhost:3000/?error=NoAuthCode", status_code=302)

    try:
        print(f"[OAuth] Exchanging code for token...")
        token = exchange_code_for_token(code)
        print(f"[OAuth] ✓ Code exchanged successfully, token cached")
        print(f"[OAuth] Redirecting to http://localhost:3000/")
        return RedirectResponse(url="http://localhost:3000/", status_code=302)
    except Exception as e:
        print(f"[OAuth] ✗ Error: {e}")
        import traceback
        traceback.print_exc()
        return RedirectResponse(url=f"http://localhost:3000/?error={str(e)}", status_code=302)


async def health(request):
    """Health check endpoint."""
    return JSONResponse({"status": "ok"})


async def signin(request):
    """Simple sign-in page that redirects to Microsoft."""
    # Scope comes from auth.py's single GRAPH_SCOPES list -- this used to be a
    # second, separately-hardcoded copy here, which silently drifted out of
    # sync with whatever auth.py actually requests when a scope was added.
    from urllib.parse import quote
    scope_param = quote(" ".join(GRAPH_SCOPES))
    auth_url = (
        "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize"
        f"?client_id=588272a0-a5a2-409a-b938-3e8f94d13a36"
        f"&redirect_uri=http%3A%2F%2Flocalhost%3A3001%2Fcallback"
        f"&response_type=code&scope={scope_param}"
    )
    html = f"""<!DOCTYPE html>
<html>
<head>
  <title>Sign In - Todo App</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; background: #f5f5f5; }}
    .container {{ text-align: center; background: white; padding: 40px; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); }}
    h1 {{ color: #333; margin-bottom: 30px; }}
    a {{ display: inline-block; padding: 12px 24px; background: #3b82f6; color: white; text-decoration: none; border-radius: 4px; font-weight: 500; }}
    a:hover {{ background: #2563eb; }}
  </style>
</head>
<body>
  <div class="container">
    <h1>📋 Todo App</h1>
    <a href="{auth_url}">Sign in with Microsoft</a>
  </div>
</body>
</html>"""
    from starlette.responses import HTMLResponse
    return HTMLResponse(html)


app = Starlette(
    routes=[
        Route("/", signin, methods=["GET"]),
        Route("/signin", signin, methods=["GET"]),
        Route("/callback", oauth_callback, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
    ]
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:3001"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if __name__ == "__main__":
    try:
        import uvicorn
        print("[OAuth] Starting OAuth callback server on http://localhost:3001/callback")
        uvicorn.run(app, host="127.0.0.1", port=3001, log_level="warning")
    except ImportError:
        print("Error: uvicorn not installed")
        print("Please install: pip install starlette uvicorn")
        sys.exit(1)
