FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY services/frontend/requirements.txt .
RUN pip install -r requirements.txt
COPY services/frontend/app /app/app
RUN useradd -m app && chown -R app /app
USER app
EXPOSE 8501
CMD ["streamlit", "run", "app/app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]