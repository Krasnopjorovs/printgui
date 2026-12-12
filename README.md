# printgui

Print photos, notes and receipts on a network thermal printer: from a web page, from a script, or from an AI agent.

![The printgui web page](docs/images/gui.png)

printgui is a small server for ESC/POS receipt printers (80 mm or 58 mm) that sit on your network and accept raw print data on TCP port 9100. It gives you:

- **A web page.** Drop photos, paste pictures or text, take a photo with your phone. The preview shows the receipt dot for dot, exactly as it will come out of the printer.
- **An HTTP API.** Build a receipt from blocks: headings, text, tables, images, QR codes, lines. There is an OpenAPI 3.1 spec and a short guide written for agents.
- **An MCP server.** AI agents (Claude or any other MCP client) can preview and print receipts.
- **Friends.** Send a receipt to a friend's printer and it comes out there with your name on it. Messages are end-to-end encrypted through a small relay, and printers print only for friends. See [docs/friends.md](docs/friends.md).
- **From a phone.** Someone without a printer opens your invitation link on their phone and sends you photos and text from there. Your replies show up on their phone.
- **One print queue for everyone.** It keeps a job history and makes repeated requests safe with idempotency keys. A paper limit per hour stops a runaway script from emptying the roll.

The whole thing is one Python file and one HTML file. It needs only Pillow and qrcode, plus cryptography for friends.

![Example receipts printed through the API](docs/images/receipts.png)

## Quick start

You need Linux with Python 3.10 or newer, the DejaVu fonts, and a printer that takes ESC/POS on port 9100.

Try it:

```bash
git clone https://github.com/Krasnopjorovs/printgui.git && cd printgui
pip install -r requirements.txt
python3 printgui/server.py --printer 192.168.1.50
```

Then open http://localhost:8077 in a browser.

Install it as a service (Debian / Ubuntu). This puts the code in `/opt/printgui` and the settings in `/etc/printgui/printgui.env`, and it starts printgui at boot:

```bash
sudo ./install.sh --printer 192.168.1.50
```

Run the same command again later to update. Your settings stay as they are.

Or run it with Docker:

```bash
docker build -t printgui .
docker run -d --name printgui --restart unless-stopped -p 8077:8077 \
  -e PRINTER_HOST=192.168.1.50 -v printgui:/data printgui
```

## Print from a script

A receipt is a JSON document with a list of blocks:

```bash
curl -H 'Content-Type: application/json' --data @examples/alert.json http://localhost:8077/api/v1/print
```

```json
{
  "source": "monitoring",
  "idempotency_key": "disk-nas-01-2026-12-12",
  "blocks": [
    {"type": "heading", "text": "Disk almost full"},
    {"type": "table", "rows": [["Server", "nas-01"], ["Used", "91 %"]]},
    {"type": "rule", "style": "dashed"},
    {"type": "qr", "data": "https://example.com/alerts/42", "size_mm": 28}
  ]
}
```

The call returns when the paper is out: `{"ok": true, "status": "done", "mm": 74, ...}`.

You can also send a picture or plain text as it is:

```bash
curl -H 'Content-Type: image/jpeg' --data-binary @photo.jpg 'http://localhost:8077/api/v1/print?dither=atkinson'
echo 'Hello' | curl -H 'Content-Type: text/plain' --data-binary @- 'http://localhost:8077/api/v1/print?size=48'
```

`POST /api/v1/preview` takes the same body and returns the PNG that would be printed, without using paper.
There is a tiny Python client in [examples/client.py](examples/client.py). The full reference is in [docs/api.md](docs/api.md).

## Send to friends

Run a relay on any public server (`sudo ./relay/install-relay.sh --domain relay.example.com`) and turn friends on in printgui:

```bash
sudo ./install.sh --relay https://relay.example.com --name "Anna" --tz Europe/Berlin
```

In the web page, **Friends** → **Create invitation** gives you a link (or a printed QR card) for one person. A friend with printgui pastes it under **Add a friend**. A friend with only a phone opens the link, or scans the QR, and writes to you from the phone page. After that, compose a receipt and press **Send…**.
At night, messages wait until morning, and every friend has a daily paper limit. How it works, the settings and the protocol are in [docs/friends.md](docs/friends.md).

## Use it from an AI agent

- **MCP.** The endpoint is `http://<server>:8077/mcp` (Streamable HTTP). Tools: `print_receipt`, `preview_receipt`, `printer_status`, `cut_paper`, `list_jobs`, and with friends turned on `list_friends` and `send_to_friend`.
  With Claude Code: `claude mcp add --transport http printer http://<server>:8077/mcp`
- **OpenAPI.** Point any tool-calling framework at `http://<server>:8077/api/v1/openapi.json`.
- **Plain instructions.** `http://<server>:8077/api/v1/guide` (also served as `/llms.txt`) explains the API in one page, made for a model to read.

Errors tell the agent exactly what to fix, for example `blocks[2].size: 300 is out of range, allowed 10..200`.
If an agent retries with the same `idempotency_key`, nothing prints twice.

## Settings

Set them as environment variables, or in `/etc/printgui/printgui.env` when installed as a service. The most used ones also exist as command-line options (`--help`).

| Variable | Default | What it does |
|---|---|---|
| `PRINTER_HOST` | (required) | Printer IP address or host name |
| `PRINTER_PORT` | 9100 | Raw TCP port of the printer |
| `LISTEN_ADDR` / `LISTEN_PORT` | 0.0.0.0 / 8077 | Where the web page and the API listen |
| `API_TOKEN` | (empty) | If set, printing and the job list need `Authorization: Bearer <token>` |
| `PAPER_DOTS` | 576 | Print width in dots: 576 for 80 mm paper, 384 for 58 mm |
| `DOTS_PER_MM` | 8 | 8 for 203 dpi printers |
| `PRINT_SPEED` | 0 | Feed speed in mm/s, 0 = as fast as the printer takes data |
| `PRINT_MODE` | raster | `raster` (GS v 0) or `column` (ESC *) for printers without raster images |
| `MAX_MM` | 3000 | Longest single job |
| `PAPER_MM_PER_HOUR` | 5000 | Paper for all jobs together per hour, 0 = no limit |
| `MIN_PRINT_SPEED` / `NUDGE_SECONDS` | 40 / 2.5 | How long to keep the connection alive after a job (see [docs/printers.md](docs/printers.md)) |
| `STATE_DIRECTORY` | next to server.py | Where `jobs.jsonl` (job history), and with friends `friends.json` (your keys) and received messages, are kept |
| `RELAY_URL` / `FRIEND_NAME` | (empty) / host name | Turn on friends and choose how they see you |
| `FRIENDS_QUIET` / `FRIENDS_MM_PER_DAY` / `FRIENDS_MAX_MM` | 22-7 / 1000 / 600 | When friends' messages wait instead of printing |
| `TZ` | system | Time zone for quiet hours and dates, e.g. `Europe/Berlin` |

## Getting good prints

Click **Test strip** in the web page. It prints the same patch at several feed speeds next to a gray scale. Then set `PRINT_SPEED` to the sharpest one that has no bands.
For dark photos, raise the gamma (1.6–1.9) or try the Atkinson dither.
[docs/printers.md](docs/printers.md) explains the printer quirks printgui works around, and how to tune them.

## Security

By default there is no login. printgui is meant for a home or office network. If other people share that network, set `API_TOKEN`; the web page asks for it once and remembers it.
Do not expose printgui to the internet directly. If you need that, put it behind a reverse proxy with TLS and keep the token on.

## Development

```bash
pip install pillow qrcode cryptography pytest openapi-spec-validator opencv-python-headless
pytest -q
```

The tests run printgui against fake printers, including one that sends status bytes and reads slowly, and one with the "lazy network board" quirk. They decode the ESC/POS stream back into an image and compare it with the preview. For friends, the tests start a relay and several printgui servers and check four things: friends exchange messages, strangers and reused invitations are ignored, the quiet hours and paper limits hold messages back, and the relay never sees plain text. The phone page's protocol code runs in Node against the same relay and printgui (the tests skip it when Node.js is missing).

## License

MIT, see [LICENSE](LICENSE). The phone page bundles the @noble crypto libraries (MIT, Paul Miller) and IBM Plex Sans (SIL Open Font License, `relay/static/OFL-IBM-Plex-Sans.txt`).
