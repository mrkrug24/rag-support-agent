FROM python:3.12.10-slim@sha256:fd95fa221297a88e1cf49c55ec1828edd7c5a428187e67b5d1805692d11588db
WORKDIR /app
COPY requirements.lock.txt .
RUN pip install --no-cache-dir --no-deps -r requirements.lock.txt && pip check
COPY nimbus nimbus
COPY configs configs
COPY data data
COPY scripts scripts
COPY tests tests
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
