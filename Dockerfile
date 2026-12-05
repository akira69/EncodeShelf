FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS client
WORKDIR /build
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/tsconfig.json web/vite.config.ts web/index.html ./
COPY web/public/encodeshelf.svg ./public/encodeshelf.svg
COPY web/src ./src
RUN npm run build

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY pyproject.toml ./
COPY encodeshelf ./encodeshelf
RUN pip install --no-cache-dir --target /app . && rm -rf /build
WORKDIR /app
COPY --from=client /build/dist ./web/dist
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ENCODESHELF_CONFIG=/config/config.toml
USER 1000:1000
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "encodeshelf.main:application", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
