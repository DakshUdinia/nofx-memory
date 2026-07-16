# NOFX ↔ LLM Endpoint Contract (Phase 1 deliverable)

Source: `~/nofx/mcp/client.go` (`BuildMCPRequestBody`, `ParseMCPResponseFull`,
`BuildUrl`, `SetAuthHeader`). This is what the proxy must speak on its NOFX-facing
side.

## Outbound request (NOFX → proxy)

- `POST {base_url}/chat/completions` — NOFX appends `/chat/completions` to the
  configured base URL (unless the URL ends with `#`, then it's used verbatim).
  Point NOFX at `http://127.0.0.1:8787/v1`.
- Headers: `Content-Type: application/json`, `Authorization: Bearer <key>`
  (dummy key; the real Zen key lives only in the proxy env).
- Body (non-streaming, single-turn):

```json
{
  "model": "<configured custom model name>",
  "messages": [
    {"role": "system", "content": "<system prompt>"},
    {"role": "user",   "content": "<market data + account state prompt>"}
  ],
  "temperature": 0.x,
  "max_tokens": N
}
```

Notes:
- `max_completion_tokens` is used instead of `max_tokens` only when NOFX's
  provider is `openai`; with a custom endpoint it sends `max_tokens`. The proxy
  accepts either and forwards as `max_tokens`.
- No `stream`, no tools in the decision path. There is a secondary tool-call
  path (`CallWithMessages`) that sends `messages` with `tool_calls` /
  `tool_call_id` fields and explicitly drops `reasoning_content` from history —
  the proxy passes these through untouched apart from model rewrite +
  sanitization.
- NOFX applies its own context-window truncation before sending.

## Response (proxy → NOFX)

NOFX parses:

```json
{
  "choices": [{"message": {
      "content": "...decision JSON/text...",
      "reasoning_content": "...chain of thought...",
      "tool_calls": []
  }}],
  "usage": {"prompt_tokens": N, "completion_tokens": N, "total_tokens": N}
}
```

- Empty `choices` ⇒ NOFX error "API returned empty response" — the proxy must
  return a well-formed error status instead of a 200 with empty choices.
- NOFX stores `reasoning_content` as `cot_trace` on the decision record.
  **Proxy policy (`strip_reasoning`, default true per plan):** capture
  reasoning to the sidecar/disk and strip it from the response. Consequence:
  NOFX's own `cot_trace` column stays empty; the canonical reasoning archive is
  the proxy capture. Set `strip_reasoning: false` to let NOFX store it too.
- **Never validate the response model name** — Zen returns `deepseek-v4-flash`
  with the `-free` suffix stripped.

## Proxy endpoints

- `POST /v1/chat/completions` — main path.
- `GET /v1/models` — NOFX may probe on config save; return the configured model.
- `GET /health`.
- Bind `127.0.0.1` only. Upstream timeout 150 s (reasoning tail latencies);
  retries with exponential backoff on 429/5xx.
