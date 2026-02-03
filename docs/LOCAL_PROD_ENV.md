# Local Production-Like Environment

This setup runs the app in a container with Gunicorn and a read-only filesystem,
matching production behavior as closely as possible on macOS.

## Prerequisites

- Docker Desktop
- A populated `.env` file (use the same keys as production)

## Run

```bash
docker compose -f docker-compose.local-prod.yml up --build
```

## Access

- API base: `http://localhost:5001`

## Notes

- The container is read-only; temp files are stored in `/tmp` and `/var/tmp` only.
- If you see a 500 locally, check the container logs for missing env vars.
- This does not include Caddy; add a local proxy only if you need TLS locally.
