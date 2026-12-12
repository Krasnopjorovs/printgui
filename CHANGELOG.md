# Changelog

## 1.1.0 — 2026-12-12

Friends: send a receipt to a friend's printer.

- Friends panel in the web page: your name, invitations (a code or a printed QR card), add a friend, the friend list, **Send…** for the current receipt, and the message history with pictures and status.
- End-to-end encrypted through a relay (X25519 + ChaCha20-Poly1305, Ed25519 signatures). The relay sees no names, no content and no friend lists. Printers print only for friends; friendship needs an invitation, which works once.
- Received messages print with a header (who, when). They wait during the quiet hours, over a per-friend daily paper limit, or when longer than the limit. The sender sees when a message has been printed.
- `relay/relay.py` (one file, SQLite) and `relay/install-relay.sh` (systemd + Caddy).
- API: `/api/v1/friends…`, `/api/v1/messages…`. MCP: `list_friends`, `send_to_friend`.
- `install.sh`: `--relay`, `--name`, `--tz`.
- Fix: the job history is written before the caller gets the answer, so a restart right after a job no longer loses it.

## 1.0.0 — 2026-12-12

First public release.

- Web page: drop, paste or photograph pictures, write text, live 1-bit preview on a paper strip with a mm ruler, copies, cut, test strip. English and Russian.
- HTTP API v1: receipts built from blocks (heading, text, table, image, qr, rule, space), preview, raw image and text bodies, job queue and history, idempotency keys, async jobs, paper limit per hour, optional API token.
- MCP server (Streamable HTTP) with print, preview, status, cut and job list tools.
- OpenAPI 3.1 spec and an agent guide (`/api/v1/guide`, `/llms.txt`).
- ESC/POS transport that avoids stop/start banding, steady feed speed option, clean connection close (no lost job ends), NUL nudging for network boards that hold back the end of a job.
- `install.sh` for systemd (Debian / Ubuntu), Dockerfile, tests with fake printers, GitHub Actions.
