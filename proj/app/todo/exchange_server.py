"""Separate server for OAuth token exchange."""
import asyncio
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse
from todo.auth import exchange_code_for_token

app = FastAPI()


@app.get("/callback")
async def callback(code: str = Query(None), error: str = Query(None)):
    """Handle OAuth callback from Microsoft."""
    if error:
        return HTMLResponse(f"""
            <html>
            <body>
                <h1>Authentication Error</h1>
                <p>{error}</p>
                <script>
                    if (window.opener) {{
                        window.close();
                    }}
                </script>
            </body>
            </html>
        """)

    if not code:
        return HTMLResponse("""
            <html>
            <body>
                <h1>Invalid Request</h1>
                <p>No authorization code received.</p>
            </body>
            </html>
        """)

    try:
        # Exchange the code for a token
        token = exchange_code_for_token(code)
        print(f"[Exchange] Successfully exchanged code for token")
        return HTMLResponse("""
            <html>
            <body>
                <h1>Authentication Successful</h1>
                <p>You can close this window.</p>
                <script>
                    if (window.opener) {
                        window.opener.location.reload();
                        window.close();
                    } else {
                        window.location.href = '/';
                    }
                </script>
            </body>
            </html>
        """)
    except Exception as e:
        print(f"[Exchange] Token exchange failed: {e}")
        return HTMLResponse(f"""
            <html>
            <body>
                <h1>Authentication Failed</h1>
                <p>Error: {str(e)}</p>
                <script>
                    if (window.opener) {{
                        window.opener.location.reload();
                        window.close();
                    }}
                </script>
            </body>
            </html>
        """)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
