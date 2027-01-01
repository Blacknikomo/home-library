# home-library

A catalogue of the paper books at home. Scan the barcode, check the record, save. Agents add short reviews and recommend what to read.

## Run locally

Python 3.10 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m library.app        # http://localhost:3001
.venv/bin/python -m pytest -q
```

Data is stored in `data/`. A daily copy goes to `data/backups/`, the last 14 are kept. Each copy is complete, including covers.

## Install on a Mac

```sh
python3 install.py
```

The installer detects the Mac's address, network prefix and `.local` name. Override them with `--lan 192.168.0.10/24` and `--host my-mac.local`. Run it again if the router gives the Mac a new address. The service accepts requests only from that subnet and from the Mac itself. There are no logins, so everyone on the home network can edit the catalogue. Data lives in `~/Library/Application Support/HomeLibrary/data`.

Open the printed address on a phone. Add `?kiosk` for a touch-only, read-only layout.

To use the service over HTTPS or a private VPN, put its extra host names into `.env`, which git ignores:

```sh
cp .env.example .env   # then set LIBRARY_HOSTS
python3 install.py
```

Point an HTTPS proxy on the Mac at `http://127.0.0.1:3001` and let it keep the original `Host` header. The proxy must be reachable only from your private network. Requests through it arrive from the Mac itself, so the subnet check does not apply to them.

To restore a backup, stop the service (`launchctl bootout gui/$(id -u)/local.homelibrary.web`), move `library.sqlite3` and any `library.sqlite3-wal` and `-shm` files aside, copy a backup to `library.sqlite3`, then run the installer again.

## Scanner

Over HTTPS, or on `localhost`, the page reads the barcode from the live camera. If there is no barcode, it reads an ISBN printed as digits inside the frame. Images are processed on the device and only the ISBN is sent. Over plain HTTP browsers block the camera, so the page offers a photo instead: the Mac reads its barcode, and the page reads printed digits.

## MCP server

The service is also an MCP server at `/mcp` (Streamable HTTP). It needs Python 3.11 or newer.

1. Install or update the service on the Mac. A plain restart is not enough, because the installer also adds new packages:

   ```sh
   python3 install.py
   ```

   For other devices, first set `LIBRARY_HOSTS` in `.env`, as shown in [Install on a Mac](#install-on-a-mac).

2. Set `LIBRARY_URL` in the shell of the device where the agent runs. Keep private names out of files in the repository.

   | Agent runs | `LIBRARY_URL` |
   | --- | --- |
   | On the same Mac | `http://localhost:3001` |
   | In a container on that Mac | `http://host.docker.internal:3001` |
   | On another device | `https://` and a name from `LIBRARY_HOSTS` |

3. Add it to the agent:

   ```sh
   claude mcp add --scope user --transport http home-library "$LIBRARY_URL/mcp"
   codex mcp add home-library --url "$LIBRARY_URL/mcp"
   ```

4. Check with `claude mcp list` or `codex mcp list`, then ask: "What is in my home library?"

Tools: `library_overview`, `search_books`, `get_book`, `set_reading`, `save_review`. Prompts: `what_to_read` and `sync_reading_notes`, which compares a folder of reading notes with the catalogue.

If it does not connect:

- `404`: the MCP package is missing. Look for `MCP is off` in `~/Library/Application Support/HomeLibrary/web.log` and run the installer again with Python 3.11 or newer.
- `403`: the host name is missing from `LIBRARY_HOSTS`, or the device is outside the private network. Run the installer again after changing `.env`.

There is no login: every device that can open the page can also use the tools. Do not expose the service to the internet. The claude.ai website and mobile apps cannot connect even over a VPN, because their requests come from Anthropic's servers.

## Agents

See [AGENTS.md](AGENTS.md) for the command-line client and the working rules.
