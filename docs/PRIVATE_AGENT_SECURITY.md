# Private Agent Security

This document covers the private server-side agent path added for MCP clients.

## Current server path

- Public clients do not call model providers directly for agent work.
- The exposed MCP tool is `agent.command` in `pryv_mcp/server.py`.
- The MCP sidecar sends agent requests only to `http://127.0.0.1:<parent_proxy_port>/internal/mcp/agent-command`.
- `/internal/mcp/agent-command` requires `X-Pryv-Mcp-*` HMAC headers, timestamp skew checks, body digest validation, and nonce replay protection before it accepts a request.
- The route also requires an active Basic or Pro subscription through `_require_internal_mcp_subscription`.

## Open Agents guidance applied

The Vercel Labs Open Agents reference describes a three-layer shape:

```text
Web -> Agent workflow -> Sandbox VM
```

It also separates the durable agent controller from the execution sandbox. The Pryv implementation uses the same boundary principle, adapted to the current Python service:

- MCP/web clients submit commands to a server-side control path.
- Model calls happen inside the Pryv server process, after auth and redaction.
- Code-writing output is returned as structured data (`summary`, `commands`, `files`, `patches`, `tests`, `risks`) instead of giving clients a direct model-provider channel.
- Any future shell or filesystem execution must remain behind the same authenticated internal route and must not be exposed as a browser-to-provider or browser-to-sandbox path.

Reference: https://github.com/vercel-labs/open-agents

## PII redaction order

The agent path formats the command, instruction, context, and attached file snippets into one agent prompt, then runs the shared redaction builder before `stream_ai_response` is called.

Important implementation points:

- `_normalize_agent_command_request` ignores caller-provided `skipPiiRedaction` unless `ALLOW_AGENT_NO_PII_REDACTION=1`.
- `_execute_agent_command` calls `_build_redacted_payload_and_content_for_model`.
- `content_for_model` is the only prompt passed to `stream_ai_response`.
- `piiParameters` are returned for auditability, but the model-bound content contains placeholders.

Covered by `tests/test_mcp_internal_routes.py`:

- `test_internal_mcp_agent_command_redacts_before_model_call`
- `test_internal_mcp_agent_command_cannot_bypass_redaction_by_default`

## Model proxy requirement

Model-bound MCP traffic uses the normal server-side provider client stack. When `MODEL_PROXY_REQUIRED=1`, `AGENT_MODEL_PROXY_REQUIRED=1`, or `NITRO_ENCLAVE_MODE=1`, the internal MCP chat and agent routes call `_ensure_model_proxy_ready` before model execution.

Proxy resolution is centralized in `secure_openai_client.resolve_proxy_url_from_env`:

- explicit `HTTPS_PROXY`, `https_proxy`, `HTTP_PROXY`, or `http_proxy`
- Nitro fallback to `http://127.0.0.1:${PARENT_EGRESS_PROXY_PORT:-3128}`

Covered by `tests/test_mcp_internal_routes.py`:

- `test_internal_mcp_agent_command_requires_configured_proxy_when_policy_requires_it`
- `test_internal_mcp_chat_requires_configured_proxy_when_policy_requires_it`

## Current limitations

- The agent route returns code-writing artifacts; it does not execute shell commands or write files on the server today.
- If server-side execution is added later, it must run only after the same MCP HMAC, subscription, redaction, and proxy checks.
- The route is synchronous today. For long-running code execution, add a durable job record before execution so request disconnects do not cancel work.
