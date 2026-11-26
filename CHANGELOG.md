# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Project skeleton: FastAPI backend, React web app, Docker Compose deployment,
  documentation site and CI.
- Typed configuration from environment variables and `neutron.toml`.
- First-run setup (setup token, admin account), password login, TOTP two-factor
  authentication, personal API tokens.
- `neutron` command-line tool: `serve`, `migrate`, `setup`, `create-admin`,
  `setup-token`, `openapi`, `config-docs`.
- Dual licensing (AGPL-3.0-or-later or commercial), Contributor License Agreement and
  CLA bot, code of conduct, AI use policy.
- Mail reading: link an account to a Stalwart mailbox; a sync worker
  (`neutron worker`) indexes mailboxes and message metadata over JMAP and keeps them
  current; conversation list, threads, and a reader that renders sanitised HTML in a
  sandboxed frame, with remote images blocked by default and loaded on request through
  a signed proxy that refuses internal addresses; inline images and attachments;
  archive, trash, spam, read and unread, star, labels, move; keyboard shortcuts; live
  updates over server-sent events; phone layout.
