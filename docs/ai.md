# AI providers

Everything works without AI. Two optional kinds of model add features:

| Feature | Needs |
|---|---|
| [Search by meaning](search.md#search-by-meaning) | an embedding model |
| [Describe it](search.md#describe-it-and-ask) (natural-language search) | a language model |
| [Ask](search.md#describe-it-and-ask) (answers from your mail) | a language model; an embedding model makes it much better |

Both are configured in the `[ai]` section of `neutron.toml` and can come from
different places, for example local embeddings with a cloud language model.

## What leaves your server

| Provider | What it receives |
|---|---|
| Local (Ollama or your own server) | nothing leaves your network |
| Cloud embeddings | the text of every message, while indexing |
| Cloud language model, **Describe it** | your description and your label names, never mail |
| Cloud language model, **Ask** | your question and excerpts from up to 8 relevant messages |

The Ask answer says when excerpts were sent to a cloud provider.

## Local embeddings with Ollama (recommended)

Turn on the `ollama` profile in `.env` (`COMPOSE_PROFILES=ollama`, plus any other
profiles you use), download the model once, and configure it:

```bash
docker compose up -d
docker compose exec ollama ollama pull nomic-embed-text
```

```toml
[ai]
embedding_provider = "ollama"
embedding_model = "nomic-embed-text"
```

`nomic-embed-text` is about 270 MB and runs on a CPU in about 1 GB of memory. The
first index of a large mailbox takes a while; the worker does it in the background,
newest mail first, and search by meaning improves as it goes.

## Language model

### Claude (Anthropic)

```toml
[ai]
llm_provider = "anthropic"
api_key = "sk-ant-..."
# llm_model = "claude-opus-5-5"   # the default
```

Neutron uses Claude's structured output, so answers always have the expected shape.
It also enables Anthropic's server-side refusal fallback: if a safety check declines
a request, it's retried on a suitable model rather than failing.

### Local language models

A local model needs much more memory than embeddings, and ideally a GPU. Run Ollama
on a capable machine and point Neutron at it:

```toml
[ai]
llm_provider = "ollama"
llm_model = "qwen3:14b"
ollama_url = "http://gpu-box.example.lan:11434"
```

Small models (under about 7B parameters) handle **Describe it** reasonably well but
give unreliable **Ask** answers.

### llama.cpp on your own GPUs

`llama-server` provides an OpenAI-compatible API. Run one server for the language model
and, optionally, one for embeddings, each on its own GPU if you have two:

```bash
# Language model, e.g. on an NVIDIA card (16 GB fits a 14B model at Q4_K_M)
llama-server -m Qwen3-14B-Instruct-Q4_K_M.gguf --device CUDA0 -ngl 99 -c 16384 \
  --jinja --reasoning-budget 0 --host 0.0.0.0 --port 8080 --api-key LLM_KEY

# Embeddings, e.g. on an AMD card with the Vulkan backend
llama-server -m nomic-embed-text-v1.5.Q8_0.gguf --embedding --device Vulkan0 -ngl 99 \
  -c 8192 -b 8192 -ub 8192 --host 0.0.0.0 --port 8081 --api-key EMBED_KEY
```

- `--jinja` uses the model's chat template, which JSON-schema output needs.
- `--reasoning-budget 0` turns off "thinking" for models that have it. Neutron asks
  for short JSON answers, and thinking first only adds waiting.
- Always set `--api-key`, and let only the Neutron server reach these ports.

```toml
[ai]
llm_provider = "openai_compatible"
openai_compatible_url = "http://gpu-host:8080"
api_key = "LLM_KEY"
llm_model = "qwen3-14b"

embedding_provider = "openai_compatible"
embedding_url = "http://gpu-host:8081"
embedding_api_key = "EMBED_KEY"
embedding_model = "nomic-embed-text-v1.5"   # keep "nomic-embed" in the name: it
                                             # turns on the prefixes the model needs
```

Then check both from the Neutron server:

```bash
docker compose exec api neutron ai-check --long
```

It reports each model, the embedding size, whether a related text scores higher than
an unrelated one, and how long a short and an Ask-sized request take.

### OpenAI-compatible servers

vLLM, llama.cpp's server, LM Studio and similar work with `openai_compatible`:

```toml
[ai]
llm_provider = "openai_compatible"
openai_compatible_url = "http://llm.example.lan:8000"
llm_model = "my-model"
embedding_provider = "openai_compatible"   # if it serves embeddings too
embedding_model = "my-embedding-model"
```

## Changing the embedding model

Change `embedding_model` and restart the worker. Messages are re-embedded in the
background. Until that finishes, search by meaning only covers mail already done with
the new model, and keyword search is unaffected.
