# Translation

Ailabox tells which language each message is written in. When you open one in a
language you don't read, a bar above it says so and offers **Translate**. The original
is always shown first; nothing is translated until you ask, and **Show original** flips
back. A translation is kept, so the second time is instant.

Translations are plain text: links, images and attachments stay in the original, and
scam warnings still apply to it. Machine translation makes mistakes (small models
especially sometimes add or change a detail), so check the original for anything that
matters.

Search with `lang:`, e.g. `lang:tr` or `lang:turkish`.

## Choosing how to translate

**Administration → Translation** (administrators). Choose one:

| Choice | Runs where | Notes |
|---|---|---|
| **Built in** (the default) | this server's processor | Nothing to install by hand: add the languages you need in the settings. Mail never leaves the server. |
| **The language model** | wherever Administration → AI points | No extra setup. Slower and less literal; only used for people who let the language model read their mail. |
| **Another server** | a LibreTranslate server you run | Fastest with a GPU. The message text is sent to that server. |
| **Off** | | No translations are offered. |

Also set the language to translate **into**. Each person chooses the **languages they
read** (mail in those is never offered a translation) in **Settings → AI and
translation**.

### Japanese, Korean and Chinese

The small translation models that Built in and LibreTranslate use do badly with some
languages, Japanese, Korean and Chinese especially: they garble sentences and names. So
for people who let a language model read their mail (Settings → AI and translation),
messages in the languages under
**Use the language model instead for** (Japanese, Korean and Chinese to start with) are
translated by the language model, whichever choice is made above. It's slower but much
better at them. Its translations say so, with a warning that a language model can get
things wrong, leave things out, or add things that aren't there. Without a language
model, these languages go to the main choice like any other.

### Built in

Each language is a download of about 100 to 150 MB: open translation models from the
[Argos Translate](https://www.argosopentech.com/) project, run with CTranslate2. They're
kept on the `models` volume, so they survive upgrades. A language translates into
English directly; between two other languages, Ailabox goes through English, which
needs both packs.

A language in use takes about 250 MB of memory and is unloaded after ten minutes
without use. On a small server (2 processors), a typical email takes a few seconds.

An administrator can also install a language straight from a message: the bar offers
**Install Turkish translation** when it isn't installed yet.

The list of packs comes from the
[Argos package index](https://github.com/argosopentech/argospm-index), which also
links to each model's details and license. Packs are checked before use: one that
isn't laid out as expected, is far larger than expected, or isn't the language asked
for is rejected.

### A GPU machine you already use for AI

If you run llama.cpp (or Ollama) on a GPU machine, there are two ways to use it for
translation:

- **The language model**: choose it in Administration → Translation, with no extra setup.
  It uses the model you already have, so it's slower than a dedicated translator and
  translates more freely.
- **LibreTranslate on the same machine**: llama.cpp can't load translation models
  (it runs GGUF language models; these are CTranslate2 models), so translation runs as
  a second service beside it. They share the GPU happily: translation models need only
  a few hundred MB of video memory next to a 14B language model.

A Compose file for LibreTranslate's CUDA build (needs the NVIDIA container toolkit):

```yaml
services:
  libretranslate:
    image: libretranslate/libretranslate:latest-cuda
    restart: unless-stopped
    ports:
      - "5000:5000"   # or "192.0.2.10:5000:5000" to listen on one address only
    environment:
      LT_LOAD_ONLY: "en,de,fr,es,tr"   # the languages you need; fewer loads faster
      # LT_API_KEYS: "true"            # require keys (see LibreTranslate's docs)
    volumes:
      - lt_models:/home/libretranslate/.local
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
volumes:
  lt_models:
```

Then choose **Another server** in Administration → Translation, enter its address (for
example `http://gpu-box.lan:5000`) and an API key if you set one up, and press
**Check**.

Message text travels to that server unencrypted unless you put it behind TLS, the same
as for a language model on your network. Firewall the port so only the Ailabox server
can reach it.

## Privacy

- **Built in**: nothing leaves your server, apart from downloading the language packs.
- **The language model**: the message text goes to wherever your language model runs.
  With a cloud provider, that's the provider.
- **Another server**: the message text goes to that server.
