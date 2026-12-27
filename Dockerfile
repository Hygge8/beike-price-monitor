FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY monitor monitor
COPY static static
COPY extension extension
COPY examples examples
COPY .env.example .env.example

RUN mkdir -p /app/data
VOLUME ["/app/data"]
EXPOSE 8787
CMD ["python", "-m", "monitor"]
