FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

# Runs as non-root for security
RUN useradd -r appuser
USER appuser

CMD ["python", "-u", "app.py"]
