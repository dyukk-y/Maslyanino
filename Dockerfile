FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# Необязательные модули: docker compose build --build-arg EXTRAS="[llm,telethon]"
ARG EXTRAS=""
COPY pyproject.toml README.md ./
COPY vestnik ./vestnik
RUN pip install ".${EXTRAS}" \
    && useradd --uid 1000 --create-home bot \
    && mkdir -p /app/data /app/preview \
    && chown bot:bot /app/data /app/preview

USER bot
VOLUME /app/data
# бот останавливается плавно: доотправляет начатое, на это нужно до 30 секунд
STOPSIGNAL SIGINT
CMD ["python", "-m", "vestnik"]
