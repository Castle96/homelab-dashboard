FROM docker.io/library/python:3.13-slim

WORKDIR /app
COPY server.py ./
COPY backend ./backend
COPY static ./static
COPY services.toml ./services.toml

RUN mkdir -p /app/data /app/uploads

EXPOSE 8787
CMD ["python3", "server.py", "--host", "0.0.0.0", "--port", "8787"]
