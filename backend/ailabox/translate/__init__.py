"""Translating mail on request.

Each message's language is detected as it's indexed (``detect``). A message in a
language you don't read offers a translation; nothing is translated until you ask.
Three engines, chosen in Administration → Translation (``store``):

- **builtin**: small open translation models (Argos, run with CTranslate2) on this
  server's CPU, downloaded from the app (``builtin``). Mail never leaves the server.
- **llm**: the language model set up under Administration → AI (``llm``).
- **remote**: a LibreTranslate server, e.g. its CUDA build on a GPU machine (``remote``).

Translations are plain text: links and images always come from the original.
"""
