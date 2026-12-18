FROM node:22.23.4-bookworm-slim@sha256:9f0dde62d10e7ff7a310ecaebd66225f6b46c17e6cb778449a77b05d3541bea2

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN --mount=type=cache,target=/root/.cache/pip python3 -m pip install --break-system-packages -r requirements.txt

COPY . .
RUN install -d -o 1000 -g 1000 -m 0750 /app/data

USER 1000:1000

CMD ["python3", "main.py"]
