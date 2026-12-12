# Python 3.13, the version the app was built and tested with.
FROM python:3.13-slim

WORKDIR /app

# tzdata: the app works in IST (the alerts sheet's windows, "open since", today's counts).
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# requirements first so the dependency layer survives code changes
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

# Port 8510 — must match service.targetPort in helm/**/values.yaml.
# DATA_DIR holds the SQLite file and the Databricks pulls. It is lost when the pod goes;
# sync.py copies the app's data to Databricks and loads it back on start.
ENV TZ=Asia/Kolkata \
    DATA_DIR=/app/state \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_PORT=8510 \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    PYTHONUNBUFFERED=1

RUN mkdir -p /app/state

EXPOSE 8510

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8510/_stcore/health')"

CMD ["streamlit", "run", "app.py", "--server.port=8510", "--server.address=0.0.0.0"]
