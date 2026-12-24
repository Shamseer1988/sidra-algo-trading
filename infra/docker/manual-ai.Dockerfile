# The Manual Desk's AI worker for VM 160: the unmodified Claude Code command and one Python file.
# Holds no application code, database login or broker key.
FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-redis ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code@2.1.353 && npm cache clean --force
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DISABLE_AUTOUPDATER=1
COPY apps/api/app/manual_ai_worker.py /worker/manual_ai_worker.py
WORKDIR /worker
USER node
CMD ["python3", "manual_ai_worker.py"]
