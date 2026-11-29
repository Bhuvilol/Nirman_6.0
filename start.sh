#!/bin/sh
# Node 4 council (mock LLM, private on localhost) + live backend (public).
(cd node4_council && uvicorn app.main:app --host 127.0.0.1 --port 8004) &
exec uvicorn live_demo.app:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
