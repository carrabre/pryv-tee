# Deploying Pryv TEE on Marlin

This guide walks through deploying the Pryv TEE application inside a Marlin enclave. Marlin is our production enclave host (formerly Oyster), so the steps focus on preparing artifacts, configuring secrets, bootstrapping the enclave, and verifying the runtime.

## Prerequisites

- Access to the Marlin portal with the correct permissions (enclave creation, resource limits, filesystem uploads).
- Docker (for building the Pryv image) and Git on your local machine.
- `Marlin CLI` or an equivalent `marlin` tool for pushing artifacts and starting jobs.
- Environment secrets for any AI providers you plan to enable (`OPENAI_API_KEY`, `GOOGLE_API_KEY`, `CLAUDE_API_KEY`, etc.).
- `marlin-config.yaml` (or the equivalent deployment manifest) describing the enclave, networking, and resources.

## Build artifacts

1. **Build the Docker image (Linux/ARM64)**:  
   ```bash
   docker build --platform=linux/arm64 -t pryv-tee:latest .
   docker tag pryv-tee:latest registry.marlin.dev/<your-org>/pryv-tee:latest
   docker push registry.marlin.dev/<your-org>/pryv-tee:latest
   ```
   Replace `<your-org>` with the organization/registry namespace assigned by Marlin. If Marlin requires signed artifacts, capture the digest with:
   ```bash
   docker inspect --format '{{index .RepoDigests 0}}' registry.marlin.dev/<your-org>/pryv-tee:latest
   ```

2. **Prepare static assets**:  
   Ensure `templates/`, `static/`, and `docs/` are baked into the image (this already happens via the Dockerfile). Double-check `.env` entries are handled via runtime variables rather than baked into the container.

3. **Record the image SHA**:  
   Marlin prefers immutable references, so capture `docker image inspect pryv-tee --format '{{.Id}}'` and paste it into the enclave manifest.

## Configuration

1. **Secrets**  
   Add API secrets via Marlin’s secret manager (or use volume mounts). The application expects:
   - `OPENAI_API_KEY`
   - `GOOGLE_API_KEY`
   - `CLAUDE_API_KEY`
   - `PINATA_API_KEY`/`PINATA_SECRET` (if Pinata uploads are enabled)
   - Any Stripe/webhook secrets from `.env`

2. **Runtime config**  
   At launch, set environment variables for:
   - `FLASK_ENV=production`
   - `PORT=5000` (or the port bound by Marlin)
   - `TELEMETRY_ENDPOINT`, `LOG_LEVEL`, etc., as needed.
   - `MARLIN_HOSTNAME`/`MARLIN_PATH` if the enclave uses special routing.

3. **Persistent storage** (if needed)  
   Mount a persistent volume for chat histories or use remote storage (Pinata/IPFS). Ensure Marlin knows which directories should survive restarts (`/app/data` or similar directories used by `pinata.py`).

4. **Network & firewall**  
   Open outbound HTTPS (443) so the app can reach AI provider APIs, Pinata, and webhook endpoints. Restrict inbound traffic to the public API port (usually 5000).

## Deploy steps

1. **Upload the image** to Marlin’s registry or supply a signed hash. Example:
   ```bash
   marlin artifact push --image registry.marlin.dev/<your-org>/pryv-tee:latest
   ```
2. **Create or update the enclave** using the Marlin portal/CLI with:
   - Immutable image reference `registry.marlin.dev/<your-org>/pryv-tee@sha256:<digest>`.
   - Secrets and env vars from above (`--env-file ./marlin.env`, `--secret OPENAI_API_KEY`, etc.).
   - Resource allocations from `perf_settings.py`.
   - Health check (e.g., `curl http://localhost:5000/health`).
   ```bash
   marlin enclave create \
     --name pryv-tee-prod \
     --image registry.marlin.dev/<your-org>/pryv-tee:latest \
     --cpu 2 \
     --memory 4G \
     --port 5000 \
     --env-file ./marlin.env \
     --secret OPENAI_API_KEY \
     --secret GOOGLE_API_KEY \
     --secret CLAUDE_API_KEY
   ```
3. **Start the enclave**:
   ```bash
   marlin enclave start pryv-tee-prod
   marlin enclave status pryv-tee-prod
   ```
   Wait for the status to reach `RUNNING` and the health check to return 200.
4. **Wire up DNS/subdomain** (see next section) so requests reach the Marlin endpoint.

### Subdomain & routing

1. Request a Marlin subdomain (e.g., `pryv-tee.marlin.dev`) via their portal or support channel.
2. Point your custom domain to that subdomain using a CNAME:
   ```text
   tee.example.com CNAME pryv-tee.marlin.dev
   ```
3. If you manage TLS yourself, upload the cert and key as secrets and reference them in the enclave manifest:
   ```yaml
   networking:
     hostname: tee.example.com
     tls:
       mode: custom
       certificate: /secrets/tee-cert.crt
       private_key: /secrets/tee-key.key
   ```
4. Test the routing:
   ```bash
   curl https://tee.example.com/health
   ```
   You should receive a 200 OK with Pryv’s `/health` response.

## Verification

- **API smoke test**: Run the existing `tests/test_api_integration.py` against the public endpoint to ensure `/prompt` streams work.
- **Check logs** via Marlin’s logging console; look for `Streamer`/`Gemini` debug lines confirming the AI calls reach their providers.
- **Pinata uploads**: Verify that uploads succeed and `pinata` debug logs show `Save new json 200`.
- **Monitor costs** by reviewing the Marlin job metrics plus the provider usage logs (OpenAI/Gemini).

## Monitoring & maintenance

- Enable `perf_settings.py` metrics and use the `monitor_and_refuel.sh` script to keep the enclave funded.
- Schedule periodic `marlin` CLI health checks and IPFS cleanup via `cleanup_subscriptions_and_duplicates.py` when appropriate.
- When pushing updates, build a new image, update the manifest with the new digest, and redeploy with zero-downtime rolling restarts.

## Refueling & balance

Marlin enclaves consume credits over time. Keep them funded by:

1. **Checking the balance** via the Marlin CLI:
   ```bash
   marlin account balance
   marlin enclave usage pryv-tee-prod
   ```
2. **Refueling automatically** with the helper scripts:
   ```bash
   ./monitor_and_refuel.sh
   ```
   This script checks the current balance and triggers `./refuel.sh` when the threshold is low.
3. **Manually topping up** (if automation fails):
   ```bash
   ./refuel.sh --amount 1000
   ```
   Pass the amount in USD or credits as required by your Marlin billing setup. Monitor the logs to confirm the transaction completes successfully.

## Troubleshooting

- **429 from Gemini**: Add retries or backoff when the AI provider returns `429 Too Many Requests`; check the Marlin service quota and increase if necessary.
- **Pinata failures**: Ensure the IPFS key pair is still valid and that the secret hasn’t rotated.
- **Streaming timeouts**: Confirm Marlin’s network allows SSE streaming; adjust timeouts in `ai_functions.py` if needed.

## Next steps

1. Automate deployment via a CI/CD pipeline that builds the Docker image, pushes to Marlin, and triggers a redeploy.
2. Document how to collect logs from Marlin and link them into your observability stack (e.g., Grafana or Datadog).
3. Keep `docs/api/FRONTEND_API_GUIDE.md` and `docs/GEMINI_3_OVERVIEW.md` synchronized whenever new Marlin features (like custom tokens or storage paths) are introduced.
