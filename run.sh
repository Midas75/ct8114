set -eu

PORT="${PORT:-8000}"
CONTAINER_NAME="${CONTAINER_NAME:-ct8114}"
IMAGE_NAME="${IMAGE_NAME:-ct8114:v1}"

docker rm -vf "$CONTAINER_NAME" >/dev/null 2>&1 || true
docker run -d --restart=always \
  --name "$CONTAINER_NAME" \
  -p "${PORT}:${PORT}" \
  -e PORT="$PORT" \
  "$IMAGE_NAME" \
  uvicorn server:app --host 0.0.0.0 --port "$PORT"