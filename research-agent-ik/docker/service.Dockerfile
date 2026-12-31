# One image recipe for every Python service: docker build -f docker/service.Dockerfile --build-arg SERVICE=gateway .
FROM python:3.12-slim
ARG SERVICE
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 SERVICE=${SERVICE} FASTEMBED_CACHE_PATH=/models
WORKDIR /app
COPY libs /app/libs
RUN pip install /app/libs/llmcore[openai,local-embed] /app/libs/common
COPY services/${SERVICE}/requirements.txt /app/services/${SERVICE}/requirements.txt
RUN pip install -r /app/services/${SERVICE}/requirements.txt
COPY services/${SERVICE} /app/services/${SERVICE}
COPY tests/fixtures /app/tests/fixtures
WORKDIR /app/services/${SERVICE}
RUN useradd -m app && mkdir -p /models && chown -R app /app /models
USER app
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]