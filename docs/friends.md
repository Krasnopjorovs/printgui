# Friends: send a receipt to someone else's printer

Two people with printgui can make friends. After that, each of them can compose a receipt (text, photos, anything the editor makes) and press **Send…**. It comes out of the friend's printer with a small header: who sent it and when.

![The Friends panel](images/friends.png)

## How it works

```
 your printgui ──(sealed envelope)──▶ relay ──▶ friend's printgui ──▶ friend's printer
       ▲                                                   │
       └───────────────────── "printed" ◀──────────────────┘
```

- **Relay.** Printers sit at home behind routers and cannot reach each other. Each printgui connects out to a relay, a small mailbox server, and waits there for its mail. No ports need to be opened at home. The relay runs on any public server; see [Run a relay](#run-a-relay).
- **Addresses.** Every printgui makes its own keys on first start. Its address is its public key. There are no accounts and no passwords.
- **End-to-end encryption.** Every message is encrypted for the friend's key and signed by yours (X25519, ChaCha20-Poly1305, Ed25519). The relay sees only sealed envelopes. It does not see names or content, and it does not know who is friends with whom. It deletes each envelope once it has been delivered, or after 14 days.
- **Friends only.** A printer prints only for friends. Messages from anyone else are thrown away without a trace.

## Make friends

1. Anna opens **Friends** and clicks **Create invitation**. She sends the code to Boris any way she likes, or clicks **Print invitation card** to print it as a QR code.
2. Boris opens **Friends**, pastes the code under **Add a friend** and clicks **Connect**.
3. Anna's printgui checks the invitation and confirms. Both printers print a small card: `✉ Boris ⇄ Anna`.

An invitation works for one person, once, for 7 days. Both sides agree: Anna by creating it, Boris by using it.
**Remove** ends the friendship on both sides.

## When a message arrives

A friend's message prints at once, unless one of these holds it back:

| Setting | Default | What happens |
|---|---|---|
| `FRIENDS_QUIET` | `22-7` | Messages that arrive between 22:00 and 07:00 wait and print when the quiet hours end. Empty = never wait. |
| `FRIENDS_MM_PER_DAY` | 1000 | If a friend has already printed this much paper in the last 24 hours, new messages from them wait. |
| `FRIENDS_MAX_MM` | 600 | Longer messages wait. |
| `PAPER_MM_PER_HOUR` | 5000 | The general paper limit of the printer also counts. |

Waiting messages are listed under **Messages** with the reason. **Print now** prints them. The sender sees *delivered to the relay* first and *printed* once your printer has printed it.
Set `TZ` (for example `Europe/Berlin`) if the server's clock is UTC, so that the quiet hours and the dates on the receipts are local.

## Turn it on

```bash
sudo ./install.sh --relay https://relay.example.com --name "Anna" --tz Europe/Berlin
```

Or set `RELAY_URL` and `FRIEND_NAME` in `/etc/printgui/printgui.env` and restart. It needs the `python3-cryptography` package, which `install.sh` installs. Friends can use different relays: each printgui posts to the friend's own relay.

Keep `friends.json` (in `/var/lib/printgui`) safe. It holds your keys. If you lose it, you get a new address and have to make friends again.

## From scripts and agents

| Call | What it does |
|---|---|
| `GET /api/v1/friends` | Your name, relay status and friends |
| `POST /api/v1/friends/<name or id>/send` | Same body as `/api/v1/print`: a JSON document, an image or text |
| `GET /api/v1/messages` | Sent and received messages with their status |
| `GET /api/v1/messages/<id>.png` | What a message looks like |
| `POST /api/v1/messages/<id>/print` | Print a received message now |
| `POST /api/v1/friends/invite`, `/invite/print`, `/accept`, `/name`, `/<id>/remove` | What the Friends panel does |

MCP tools: `list_friends` and `send_to_friend`. Making friends is left to people, in the web page. Agents can only send to friends that exist.

```bash
curl -H 'Content-Type: application/json' http://localhost:8077/api/v1/friends/Boris/send \
  --data '{"blocks": [{"type": "heading", "text": "Good morning!"}, {"type": "text", "text": "Coffee at 10?"}]}'
```

## Run a relay

The relay is `relay/relay.py`: one Python file and an SQLite database, no accounts. On a server with a public address and Caddy:

```bash
git clone https://github.com/Krasnopjorovs/printgui.git && cd printgui
sudo ./relay/install-relay.sh --domain relay.example.com
```

The installer puts the relay on `127.0.0.1:8078` as the `printgui-relay` service and adds the domain to `/etc/caddy/Caddyfile` (keeping a backup). Caddy then gets the certificate.
Point the domain's DNS at the server first. With another web server, proxy `https://your-domain/` to `http://127.0.0.1:8078/`, at the root of the host name.

Relay limits (environment variables): `RELAY_SENDS_PER_HOUR` (120 per sender), `RELAY_MAX_ENVELOPE_KB` (2048), `RELAY_MAX_MAILBOX_MB` (50), `RELAY_MAX_MAILBOX_COUNT` (300), `RELAY_TTL_DAYS` (14).

## Protocol (printgui/1)

- **Address.** Base32 (lower case, no padding) of the Ed25519 public key, 52 characters.
- **Requests to a relay** carry three headers:
  - `X-PG-Key`: the address;
  - `X-PG-Time`: unix seconds, within 5 minutes of the relay's clock;
  - `X-PG-Sig`: base64url Ed25519 signature of `METHOD\nPATH?QUERY\nTIME\nSHA256_HEX(BODY)`. Replayed signatures are refused.
- **Relay API.**
  - `POST /v1/send {to, id, data}` puts an envelope into a mailbox.
  - `GET /v1/inbox?wait=25` waits up to 55 s for envelopes and returns at most 20.
  - `POST /v1/ack {ids}` deletes delivered envelopes.
  - `GET /v1/health` checks that the relay is up.
- **Envelope.**
  - Fields: `{v: 1, from, to, id, box, eph, nonce, ct, sig}`.
  - Key: HKDF-SHA256 over the X25519 result of an ephemeral key and the recipient's key, with salt `eph‖recipient_box` and info `printgui/1 <id>`.
  - Encryption: ChaCha20-Poly1305 with additional data `from|to|id`.
  - `sig`: Ed25519 by `from` over `printgui/1` and the fields `from, to, id, box, eph, nonce, ct`, joined with newlines.
- **Payloads** (JSON inside the envelope):
  - `hello {invite, name, relay}` and `welcome {name}`: making friends;
  - `message {name, sent, png, mm}`: a 1-bit PNG at the sender's paper width;
  - `printed {ref}`: the message was printed;
  - `bye`: the friendship ended.
- **Invitation code.** `pg1:` + base64url of `{r: relay, a: address, b: box key, n: name, s: 16-byte secret, e: expiry}`. The secret is stored only as a SHA-256 hash and is accepted once.
