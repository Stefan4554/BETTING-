FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PAPER_TRADING=true REAL_MONEY_ENABLED=false
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bep ./bep
COPY config ./config
RUN useradd -r -u 10001 bep && chown -R bep /app
USER bep
# override with "worker" for the monitoring service
CMD ["sh", "-c", "python -m bep ${BEP_ROLE:-api} ${BEP_ARGS:-}"]
