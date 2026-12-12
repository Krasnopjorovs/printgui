# printgui API reference

Base URL: `http://<server>:8077`. The same information, shorter and written for a model to read, is served at `/api/v1/guide` (and `/llms.txt`). The machine-readable spec is at `/api/v1/openapi.json`.

## Endpoints

| Method and path | What it does |
|---|---|
| `POST /api/v1/print` | Print a receipt. Waits until the paper is out (unless `wait` is false). |
| `POST /api/v1/preview` | Same body, returns the PNG that would be printed. Uses no paper. |
| `GET /api/v1/status` | Printer online/busy, queue length, paper size and limits, fonts, block types. |
| `GET /api/v1/jobs?limit=20` | Recent jobs, newest first. The history survives restarts. |
| `GET /api/v1/jobs/{id}` | One job. |
| `POST /api/v1/cut` | Feed to the cutter and cut now. |
| `POST /api/v1/test` | Print the calibration strip (about 19 cm). |
| `GET /api/v1/openapi.json` | OpenAPI 3.1 spec. |
| `GET /api/v1/guide`, `/llms.txt` | Short guide for agents (Markdown). |
| `POST /mcp` | MCP server, Streamable HTTP. |
| `GET /api/v1/friends`, `POST /api/v1/friends/{name or id}/send`, `GET /api/v1/messages` | Friends: print on a friend's printer. See [friends.md](friends.md). |

Every print, cut and test job goes through one queue, so callers never interleave.

## The receipt document

```json
{
  "blocks": [ ... ],
  "copies": 1,
  "cut": true,
  "gap_mm": 3,
  "idempotency_key": "optional, repeat-safe",
  "source": "who is printing, shown in the job history",
  "wait": true
}
```

| Field | Type | Default | Notes |
|---|---|---|---|
| `blocks` | array | (required) | 1–100 blocks, printed top to bottom |
| `copies` | integer | 1 | 1–20 |
| `cut` | boolean | true | false: feed to the tear bar instead |
| `gap_mm` | number | 3 | Space between blocks, 0–50 |
| `idempotency_key` | string | (none) | The same key within 24 hours returns the first job and prints nothing |
| `source` | string | client IP | Shown in the job history. The `X-Source` header works too |
| `wait` | boolean | true | false: answer `202` at once and poll `/api/v1/jobs/{id}` |

Unknown fields are rejected. A misspelled option fails loudly instead of being ignored.

## Blocks

All sizes are in printer dots unless the name says `_mm`. At 203 dpi, 8 dots make 1 mm, and an 80 mm printer has 576 dots across.

### heading

`{"type": "heading", "text": "Disk almost full"}`
Same options as `text`, with these defaults: size 44, bold, centred.

### text

| Option | Default | Values |
|---|---|---|
| `text` | (required) | Any text; `\n` starts a new line, long lines wrap |
| `size` | 28 | 10–200 dots |
| `font` | sans | `sans`, `serif`, `mono` (DejaVu) |
| `bold` | false | |
| `align` | left | `left`, `center`, `right` |
| `inverse` | false | White text on a black bar |

### table

Rows of label and value: the label goes left, the value right-aligned, with a dotted leader between them. A value that is too long for the line moves to a line of its own.

| Option | Default | Values |
|---|---|---|
| `rows` | (required) | `[["Server", "nas-01"], ["Used", 91]]`. A row may also have just one cell. |
| `size` | 26 | 10–120 |
| `font`, `bold` | sans, false | |
| `leader` | true | Dotted line between label and value |

### image

| Option | Default | Values |
|---|---|---|
| `url` or `base64` | (one required) | http(s) URL (downloaded by the server, 25 MB max), or base64 / `data:` URL |
| `width` | 100 | Percent of the print width, 10–100 |
| `align` | center | `left`, `center`, `right` |
| `dither` | fs | `fs`, `atkinson`, `bayer`, `threshold` |
| `gamma` | 1.4 | 0.3–3, above 1 lightens midtones |
| `brightness`, `contrast` | 0 | −100–100 |
| `sharpen` | 120 | 0–500 |
| `invert` | auto | `auto` (inverts dark backgrounds), `on`, `off` |
| `rotate` | false | Turn a landscape picture to run along the paper |

Pure black-and-white pictures (logos, screenshots) are not dithered unless you give a tone option.

### qr

| Option | Default | Values |
|---|---|---|
| `data` | (required) | Text or URL |
| `size_mm` | 40 | 10 to the print width |
| `error_correction` | M | `L`, `M`, `Q`, `H` |
| `align` | center | |
| `caption` | (none) | Small text under the code |

### rule and space

`{"type": "rule", "style": "solid|dashed|dotted", "thickness": 2}` and `{"type": "space", "mm": 5}`

## Raw bodies

`POST /api/v1/print` (and `/preview`) also accepts:

- **`Content-Type: image/*`:** a photo. The options of the image block go in as query parameters: `?dither=atkinson&gamma=1.8&width=80&rotate=true`.
- **`Content-Type: text/plain`:** UTF-8 text. The options of the text block go in as query parameters: `?size=40&align=center&bold=true`.

`copies`, `cut`, `wait`, `idempotency_key` and `source` work as query parameters too.

## Responses

A job:

```json
{"ok": true, "id": "303e3b606efb", "kind": "print", "status": "done", "source": "ops-agent",
 "mm": 46, "copies": 1, "cut": true, "seconds": 7.0, "error": null, "idempotency_key": null,
 "created": "2026-12-12T09:26:03+0000", "started": "...", "finished": "...", "duplicate": false}
```

| HTTP | Meaning |
|---|---|
| 200 | Printed (or preview PNG) |
| 202 | Queued (`wait: false`) |
| 400 | Bad request. `error` says exactly which field and why |
| 401 | `API_TOKEN` is set and the request has no valid `Authorization: Bearer` header |
| 413 | Longer than `MAX_MM` or the body is too large |
| 429 | Paper limit per hour reached (`PAPER_MM_PER_HOUR`) |
| 502 | The printer did not answer (off, offline, no paper). Nothing was printed |

## MCP

Endpoint: `POST /mcp`, Streamable HTTP, stateless, JSON responses. Protocol versions 2025-06-18, 2025-03-26 and 2024-11-05.

| Tool | Input | Output |
|---|---|---|
| `print_receipt` | The document (without `wait`) | The finished job as JSON text |
| `preview_receipt` | `blocks`, `gap_mm` | A PNG image and its length in mm |
| `printer_status` | — | Status JSON |
| `cut_paper` | — | The job |
| `list_jobs` | `limit` | Recent jobs |
| `list_friends` | — | Your friends (friends turned on) |
| `send_to_friend` | `friend` (name or id), `blocks`, `gap_mm` | The message: sent to the friend's relay |

A bad argument comes back as a tool result with `isError: true` and the same message the HTTP API gives. That way the model can fix the call and try again.

When `API_TOKEN` is set, MCP clients must send `Authorization: Bearer <token>` too.
