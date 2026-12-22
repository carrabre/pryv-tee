# Coding agent: security boundary

The tool `agent.command` of the [MCP sidecar](MCP_REMOTE_SIDECAR.md) lets an MCP client ask a model for code. The [enclave deployment](NITRO_DEPLOYMENT.md#7-feature-impact) disables the sidecar, so this is not available in production today.

**It writes text, it runs nothing.** No shell command is executed and no file is written on the server. The answer holds `assistantText` and, if the model returned valid JSON, `structured` with `summary`, `commands`, `files`, `patches`, `tests` and `risks`. Whether to run any of it is up to the client and its user.

## What happens to a request

1. The sidecar sends it only to `http://127.0.0.1:<PARENT_PROXY_PORT>/internal/mcp/agent-command`, signed as described [there](MCP_REMOTE_SIDECAR.md#between-sidecar-and-backend). The client never talks to a model provider.
2. The backend checks the signature, the plan, the monthly cap, and that an outgoing proxy is set if one is required (always in the enclave, elsewhere with `MODEL_PROXY_REQUIRED=1`). Otherwise it answers `503 model_proxy_required`.
3. Command, instruction, context and files become one text. At most 50 files; longer files and lists are cut and marked (`AGENT_COMMAND_MAX_FILE_CHARS`, `AGENT_COMMAND_MAX_TOTAL_FILE_CHARS`).
4. The text goes through the same [redaction](TEXT_PII_REDACTION_README.md) as every prompt. Requests to skip it are refused.
5. The model gets the text with labels, and `piiParameters` tells the client what they stand for. The labels in the answer are **not** replaced.

## Limits

- **No preview.** The caller sees what was sent only afterwards, in `preview.cleanPrompt`. With `PRYV_REQUIRE_PREVIEW=true` the tool is refused.
- **Code is hard to redact.** Credentials next to a label and in links are found, names inside file names and identifiers mostly not. See [often missed](TEXT_PII_REDACTION_README.md#often-missed). Do not send files with real customer data.
- **The answer is not checked.** It can contain wrong or harmful commands.
- **It is synchronous.** A connection that breaks loses the answer, and the cost still counts.

If commands are ever to run on a server, that belongs into a separate sandbox behind the same checks, not into this process.

## Tests

`tests/test_mcp_internal_routes.py` checks that redaction comes before the model call, that it cannot be bypassed, and that the proxy requirement holds for chat and agent calls.
