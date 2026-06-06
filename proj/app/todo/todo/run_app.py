#!/usr/bin/env python3
"""Run the Todo app with custom OAuth callback route."""
import sys
from pathlib import Path

# Add callbacks before importing todo module
def setup_oauth_callback():
    """Set up OAuth callback handling."""
    import reflex as rx
    from todo.auth import exchange_code_for_token

    # We'll add the route after the app is created
    return exchange_code_for_token


# Import the app
from todo.todo import app

# Try to add OAuth callback route using Reflex's internals
try:
    from starlette.routing import Route
    from starlette.responses import RedirectResponse
    from todo.auth import exchange_code_for_token

    async def oauth_callback(request):
        """Handle OAuth callback."""
        code = request.query_params.get("code")
        error = request.query_params.get("error")

        if error:
            return RedirectResponse(url=f"/?error={error}", status_code=302)

        if not code:
            return RedirectResponse(url="/?error=NoAuthCode", status_code=302)

        try:
            exchange_code_for_token(code)
            return RedirectResponse(url="/", status_code=302)
        except Exception as e:
            print(f"[OAuth] Callback error: {e}")
            return RedirectResponse(url=f"/?error={str(e)}", status_code=302)

    # Add the route to the app's router
    if hasattr(app, 'router') and hasattr(app.router, 'routes'):
        app.router.routes.append(
            Route("/api/oauth/callback", oauth_callback, methods=["GET"])
        )
        print("[OAuth] OAuth callback route registered")
except Exception as e:
    print(f"[OAuth] Could not register custom route: {e}")


if __name__ == "__main__":
    app.compile()
