# Nitro Thinking Model Debugging

Use this guide after deploying the current `pryv-tee` runtime to a Nitro parent host. The enclave now forwards structured runtime logs to the parent journal through `pryv-runtime-log-bridge.service`, so GPT thinking-model failures can be traced without enabling Nitro debug mode.

## Quick start

From your MacBook, tail the production logs with:

```bash
./scripts/deploy/view_nitro_runtime_logs.sh ec2-user@<host> thinking -f
```

If you are already on the parent instance, use:

```bash
sudo journalctl -u pryv-runtime-log-bridge.service -u pryv-egress-proxy.service -u pryv-parent-bridge.service -u pryv-enclave.service -f -o cat
```

## Key events

- `prompt.request.accepted` and `prompt.request.rejected`: request normalization, requested reasoning effort, and route-level validation.
- `prompt.job.started`, `prompt.job.first_chunk`, `prompt.job.limit_reached_midstream`, `prompt.job.failed`, `prompt.job.completed`: private `/prompt` lifecycle for the app chat flow.
- `openai.responses.start`, `openai.responses.first_delta`, `openai.responses.complete`, `openai.responses.error`: OpenAI Responses request/stream lifecycle, including upstream request IDs and usage metadata when available.
- `ai.http.response`, `ai.http.retry`, `ai.http.error`, `ai.proxy.configured`: secure transport diagnostics for OpenAI and other AI-provider HTTP traffic.
- `nitro.http_connect_proxy.*`: parent egress-proxy failures and policy rejections.

## Debug plan

1. Start with the client-side `X-Request-Id` when available. If you do not have it, find the corresponding `prompt.request.accepted` event and note the generated request ID.
2. Filter the runtime bridge logs by that request ID. The accepted request, prompt job, OpenAI responses, and HTTP transport events should all share it.
3. If you see `prompt.request.accepted` but never `prompt.job.first_chunk`, inspect `openai.responses.start` and `ai.http.*` next. This usually means the failure happened before the first streamed delta.
4. If `openai.responses.error` is present, use `upstream_status`, `upstream_request_id`, and `upstream_error` to determine whether the provider rejected reasoning parameters, timed out, or failed upstream.
5. If `prompt.job.limit_reached_midstream` appears, the failure is billing or budget enforcement rather than a provider regression.
6. If `ai.http.retry` or `nitro.http_connect_proxy.error` appears without a matching OpenAI response event, the issue is likely enclave egress, DNS, or parent proxy reachability.

## Suggested grep filters

```bash
sudo journalctl -u pryv-runtime-log-bridge.service -o cat -n 500 | grep '"request_id":"req_123"'
sudo journalctl -u pryv-runtime-log-bridge.service -o cat -n 500 | grep 'openai.responses.error'
sudo journalctl -u pryv-egress-proxy.service -o cat -n 200
```
