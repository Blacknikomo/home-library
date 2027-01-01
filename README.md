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

To publish the same service on Tailscale, add the tailnet name during install and then proxy HTTPS to the local port:

```sh
python3 install.py --host "$(scutil --get LocalHostName).local" --host your-device.your-tailnet.ts.net
tailscale serve --bg 3001
```

Open `https://your-device.your-tailnet.ts.net/`. If `tailscale serve` says Serve is not enabled, enable it for the node in the Tailscale admin page and run the command again.

To restore a backup, stop the service (`launchctl bootout gui/$(id -u)/local.homelibrary.web`), move `library.sqlite3` and any `library.sqlite3-wal` and `-shm` files aside, copy a backup to `library.sqlite3`, then run the installer again.

## Scanner

Over HTTPS, or on `localhost`, the page reads the barcode from the live camera. If there is no barcode, it reads an ISBN printed as digits inside the frame. Images are processed on the device and only the ISBN is sent. Over plain HTTP browsers block the camera, so the page offers a photo instead: the Mac reads its barcode, and the page reads printed digits.

## Agents

See [AGENTS.md](AGENTS.md).
