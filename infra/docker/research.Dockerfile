FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app
WORKDIR /app
COPY apps/api/pyproject.toml apps/api/README.md ./
RUN pip install --upgrade pip && pip install -e ".[research]"
COPY apps/api ./
# Dependencies are in the layer above; this only links the package.
RUN pip install --no-deps -e . && addgroup --system sidra && adduser --system --ingroup sidra sidra \
    && mkdir -p /app/logs /app/research_data /app/parquet_lake && chown -R sidra:sidra /app
# Research-only image for Proxmox VM 160 (includes pyarrow + duckdb; zero broker credentials).
ARG SIDRA_BUILD_COMMIT=unknown
ENV SIDRA_BUILD_COMMIT=$SIDRA_BUILD_COMMIT
USER sidra
CMD ["python", "-m", "app.research_worker"]
