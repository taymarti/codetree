#!/bin/bash
# Start both the main app and the OAuth server

echo "Starting OAuth callback server on port 3001..."
cd /home/taymarti/taymarti/codetree/proj/app/todo
python oauth_server.py &
OAUTH_PID=$!

sleep 2

echo "Starting Todo app on port 3000..."
reflex run &
APP_PID=$!

echo "Both servers started:"
echo "  - Todo app: http://localhost:3000"
echo "  - OAuth handler: http://localhost:3001/callback"
echo ""
echo "Press Ctrl+C to stop both servers"

# Wait for both processes
wait $APP_PID $OAUTH_PID
