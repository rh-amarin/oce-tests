# Invoke with --arg model MODEL --arg model_base VALIDATED_HTTPS_BASE_URL.
{
  kind: "agent",
  values: {
    gateway: {mode: "local", bind: "lan",
      auth: {password: {source: "env", provider: "default", id: "OPENCLAW_GATEWAY_PASSWORD"}}},
    agents: {defaults: {model: ("openai/" + $model),
      models: {("openai/" + $model): {agentRuntime: {id: "openclaw"}}}}},
    models: {providers: {openai: {baseUrl: $model_base,
      api: "openai-responses", models: [{id: $model, name: $model, contextWindow: 128000, maxTokens: 8192, cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0}}]}}},
    browser: {enabled: false},
    tools: {elevated: {enabled: false}}
  }
}
