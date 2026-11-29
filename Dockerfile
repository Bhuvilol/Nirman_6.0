# Live backend + private Node 4 council in one container. Run as ONE instance.
FROM python:3.11-slim
WORKDIR /app
COPY live_demo/requirements.txt live_demo/requirements.txt
COPY node4_council/requirements.txt node4_council/requirements.txt
RUN pip install --no-cache-dir -r live_demo/requirements.txt -r node4_council/requirements.txt
COPY live_demo live_demo
COPY node2_kaggle node2_kaggle
COPY node3_graph node3_graph
COPY node4_council node4_council
COPY start.sh .
ENV PORT=8000 \
    LIVE_MODEL_PATH=/app/live_demo/data/node2_baseline.joblib \
    LIVE_TELEMETRY_PATH=/app/live_demo/data/day_2024_07_02.csv.gz \
    NODE4_BASE_URL=http://127.0.0.1:8004 \
    LLM_PROVIDER=mock \
    ALLOW_DEMO_EVIDENCE=true \
    USE_MOCK_GRAPH_RAG=true \
    OLLAMA_WARMUP=false
CMD ["./start.sh"]
