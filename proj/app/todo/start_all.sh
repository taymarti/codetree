#!/bin/bash
# Start the Todo app (frontend :3000 / backend :8000) and the OAuth
# callback server (:3001). Ctrl+C stops both.
set -e
cd "$(dirname "$0")"

# Use the project virtualenv if present.
if [ -d .venv ]; then
  source .venv/bin/activate
fi

echo "Starting OAuth callback server on http://localhost:3001 ..."
python oauth_server.py &
OAUTH_PID=$!

echo "Starting Todo app on http://localhost:3000 ..."
reflex run --frontend-port 3000 &
APP_PID=$!

# Stop both servers on exit.
trap "kill $OAUTH_PID $APP_PID 2>/dev/null" EXIT INT TERM

echo
echo "  Todo app:      http://localhost:3000"
echo "  OAuth handler: http://localhost:3001/callback"
echo "  (Ctrl+C to stop both)"

wait
