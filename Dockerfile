FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server.py .
COPY bg.mp4 .
ENV PORT=8080
EXPOSE 8080
CMD ["python3", "server.py"]
