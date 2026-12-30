FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py features.py platform_api.py preprocessing.py replay.py replay_runner.py secret_box.py settings_store.py verify_api.py ./
COPY static ./static
COPY templates ./templates
COPY evidence/full-loop/summary.json ./evidence/full-loop/summary.json

ENV DEMO_DB=/data/demo.sqlite3 \
    DEMO_TRUSTED_HOSTS=localhost,127.0.0.1,[::1]

VOLUME ["/data"]
EXPOSE 8765

CMD ["python", "-m", "flask", "--app", "app", "run", "--host", "0.0.0.0", "--port", "8765"]
