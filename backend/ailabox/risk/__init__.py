"""Scam and phishing scoring for incoming mail.

Mail is hostile input. Before anything summarises a message in Ailabox's own voice (the
Today briefing), these checks decide how suspicious it is:

- ``checks``: facts read from the message itself (links, authentication results,
  sender details, attachments, phone numbers). Plain code: a message can't talk it out
  of an answer.
- ``history``: what your own mail says (who usually uses this name, first contact).
- ``score``: combines them, and what the language model thought, into a level.

The language model and other learned signals can only make a message look *more*
suspicious, never clear one the checks flagged.
"""
