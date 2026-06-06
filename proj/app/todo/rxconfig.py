import os

# Allow large websocket messages — the "Email screenshot" feature sends a
# multi-MB PNG data URL back to the server, well over Reflex's 1MB default.
os.environ.setdefault("REFLEX_SOCKET_MAX_HTTP_BUFFER_SIZE", str(50 * 1000 * 1000))

import reflex as rx

config = rx.Config(
    app_name="todo",
    plugins=[
        rx.plugins.SitemapPlugin(),
        rx.plugins.TailwindV4Plugin(),
    ],
)
