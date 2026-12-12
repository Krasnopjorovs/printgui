# Changelog

## 1.2.0 — 2026-12-12

Write to a printer from a phone.

- **Phone page.** The relay now serves a page for phones. Someone without a printer opens your invitation link (or scans the QR on the invitation card), types a name and can send you photos and text. They print on your printer with their name on top. Your replies (**Send…** in printgui) show up on their phone. Encryption stays end to end: the keys live in the phone's browser and the relay still sees only sealed envelopes. Nothing to install on the phone.
- Invitations are links now (`https://relay/#pg1:…`), and the QR on the invitation card holds the link. printgui still accepts a bare `pg1:` code, and the link works in **Add a friend** too.
- Friends on a phone are marked as such. When they look at your message, it shows as *seen on the phone*.
- The relay answers any origin (CORS), so a phone page on one relay can reach friends on another.
- The relay status in the web page is known right after start (the first mailbox check no longer waits 25 s).
- Fix: two mailbox checks in the same second could be refused as a replay.
- Fix: a friend's "printed" report can only change your own messages to that friend.
- Docker image: time zones work (`TZ`), so quiet hours are local.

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
