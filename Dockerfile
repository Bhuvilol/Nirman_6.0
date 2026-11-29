# Live replay backend (FastAPI + WebSocket). Run as ONE instance so every screen shares the same run.
FROM python:3.11-slim
WORKDIR /app
COPY live_demo/requirements.txt live_demo/requirements.txt
RUN pip install --no-cache-dir -r live_demo/requirements.txt
COPY live_demo live_demo
COPY node2_kaggle node2_kaggle
COPY node3_graph node3_graph
COPY node4_council/scenarios node4_council/scenarios
ENV PORT=8000
CMD uvicorn live_demo.app:app --host 0.0.0.0 --port ${PORT} --workers 1
