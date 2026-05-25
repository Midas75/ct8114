FROM ghcr.io/gjb8114/clang-tidy-gjb8114:latest

ENV PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        python3-pip \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app
RUN pip3 config set global.index-url https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple \
 && pip3 install --no-cache-dir --break-system-packages -r /app/requirements.txt

ENTRYPOINT []
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]