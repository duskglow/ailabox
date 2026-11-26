# AI providers

AI is optional and set per feature in the `[ai]` section of `neutron.toml`.

| Feature | Needs |
|---|---|
| Semantic search ("find mail about…") | an embedding model |
| Natural-language search, Ask mode | a language model |
| Routing suggestions | embeddings; a language model improves them |

## Local (default)

The `ollama` profile runs [Ollama](https://ollama.com) inside the stack:

```toml
[ai]
embedding_provider = "ollama"
embedding_model = "nomic-embed-text"
```

`nomic-embed-text` runs on a CPU with about 1 GB of memory. Indexing a large archive
the first time takes hours and runs in the background.

A useful local language model needs much more memory, and ideally a GPU. You can run
Ollama on a separate machine and point `ollama_url` at it.

## Cloud

```toml
[ai]
llm_provider = "anthropic"
llm_model = "claude-sonnet-5-5"
api_key = "..."
```

!!! warning
    With a cloud provider, the content of the messages involved in a feature is sent to
    that provider. Keep embeddings local if you want only some features to use the cloud.

Any OpenAI-compatible server (vLLM, llama.cpp, LM Studio) works with
`openai_compatible` and `openai_compatible_url`.
