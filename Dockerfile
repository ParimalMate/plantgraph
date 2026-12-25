FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --quiet --no-cache-dir --root-user-action=ignore --disable-pip-version-check \
    -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1
