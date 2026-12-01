FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ET_HOST=0.0.0.0 \
    ET_PORT=8765 \
    ET_NO_BROWSER=1 \
    ET_DATA_DIR=/data

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app /app/app
COPY run.py /app/run.py
COPY scripts /app/scripts

VOLUME ["/data"]
EXPOSE 8765

CMD ["python", "run.py"]
