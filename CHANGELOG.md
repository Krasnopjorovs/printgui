# Changelog

## 1.0.0 — 2026-12-12

First public release.

- Web page: drop, paste or photograph pictures, write text, live 1-bit preview on a paper strip with a mm ruler, copies, cut, test strip. English and Russian.
- HTTP API v1: receipts built from blocks (heading, text, table, image, qr, rule, space), preview, raw image and text bodies, job queue and history, idempotency keys, async jobs, paper limit per hour, optional API token.
- MCP server (Streamable HTTP) with print, preview, status, cut and job list tools.
- OpenAPI 3.1 spec and an agent guide (`/api/v1/guide`, `/llms.txt`).
- ESC/POS transport that avoids stop/start banding, steady feed speed option, clean connection close (no lost job ends), NUL nudging for network boards that hold back the end of a job.
- `install.sh` for systemd (Debian / Ubuntu), Dockerfile, tests with fake printers, GitHub Actions.
