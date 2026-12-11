# Headless trading bot: runs cli.py against the Binance Futures testnet.
#
#   docker build -t tradingbot .
#   docker run --rm --env-file .env tradingbot
#   docker run --rm --env-file .env -v "$PWD/my-config.toml:/app/config.toml:ro" tradingbot run config.toml

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only the engine and the CLI; the tkinter GUI (cli.py gui) is not part of the image
COPY engine/ engine/
COPY cli.py config.example.toml config.alpaca.example.toml ./

RUN useradd --create-home --uid 10001 bot
USER bot

# Exec form so python is PID 1 and receives SIGTERM from docker stop
ENTRYPOINT ["python", "cli.py"]
CMD ["run", "config.example.toml"]
