"""Dagster code locations for the lake (deploy/Dockerfile.lake image).

Served as gRPC code servers:
    dagster api grpc -m stock_lake.orchestration.markets   (port 4000)
    dagster api grpc -m stock_lake.orchestration.platform  (port 4001)
Needs the `orchestration` dependency group (`uv sync --group orchestration`); the host venv doesn't have it.
"""
