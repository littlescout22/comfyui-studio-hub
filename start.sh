#!/usr/bin/env bash
cd "$(dirname "$0")"
python3 server.py &
PID=$!
sleep 1
xdg-open "http://127.0.0.1:8765" 2>/dev/null || open "http://127.0.0.1:8765" 2>/dev/null || true
wait $PID
