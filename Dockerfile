# The trading bot's daemon: strategies run headless and a local JSON API
# manages them (see "Docker" in the README).
#
#   docker build -t tradingbot .
#   docker run -d --name tradingbot --env-file .env -p 127.0.0.1:8787:8787 tradingbot
#   docker exec tradingbot tradingbot strategy list
#   docker stop tradingbot

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

# Dependencies first, so a code change doesn't reinstall them
COPY requirements.txt /tmp/src/
RUN pip install --no-cache-dir -r /tmp/src/requirements.txt

# The package, installed as `pip install .` installs it anywhere: the tradingbot
# command and its modules. The GUI code comes along, but tkinter doesn't, so
# `tradingbot gui` exits with a message.
COPY pyproject.toml README.md cli.py /tmp/src/
COPY engine/ /tmp/src/engine/
COPY interface/ /tmp/src/interface/
COPY database/ /tmp/src/database/
RUN pip install --no-cache-dir /tmp/src && rm -rf /tmp/src

WORKDIR /app
COPY config.example.toml config.alpaca.example.toml ./

RUN useradd --create-home --uid 10001 bot
USER bot

# The daemon listens on all of the container's addresses, because one on the
# container's own 127.0.0.1 can't be reached through a published port. Publish
# it on the host's loopback only (-p 127.0.0.1:8787:8787); the token protects
# every call except /v1/health.
ENV TRADINGBOT_API_HOST=0.0.0.0
EXPOSE 8787

# The slim image has no curl, so Python asks /v1/health (no token needed)
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/v1/health', timeout=4)"]

# Exec form so tradingbot is PID 1 and receives SIGTERM from docker stop
ENTRYPOINT ["tradingbot"]
CMD ["daemon"]
