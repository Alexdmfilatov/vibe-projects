# Hik-Connect camera service (no Home Assistant)

Private service for Alexandr's dacha recorder. It logs into the Russian
Hik-Connect API (`apiirus.hik-connectru.com`), lists channels and serves
snapshots / MJPEG live streams to the home dashboard.

## Run on the laptop

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
HIK_USER='...' HIK_PASSWORD='...' .venv/bin/python app.py
```

Or start without credentials and POST them once from the same machine:

```bash
curl -X POST localhost:8765/setup -H 'Content-Type: application/json' \
  -d '{"username":"...","password":"..."}'
```

Credentials are stored only in `config.json` next to `app.py` (mode 0600).
Never put them in the public dashboard or repository.

## Endpoints

- `GET /api/status` — connection state and channels 1–4 (no serial numbers)
- `GET /api/cameras/{channel}/snapshot.jpg` — cloud snapshot, cached 60 s
- `GET /api/cameras/{channel}/mjpeg` — live MJPEG, auto-reconnects

## Exposure

Default bind is `127.0.0.1`. For the wall tablet set
`CAMERA_SERVICE_HOST=0.0.0.0` on the home LAN and
`CAMERA_SERVICE_TOKEN=<random>`; the dashboard sends it as `?token=`.
Prefer Tailscale HTTPS so the public dashboard page can call the service
without mixed-content blocking.

## Verified 2026-12-20

- Login to the Russian API succeeds; recorder reports online, 9 channels
  (Camera 01–04 plus unused 5–9).
- Cloud snapshots for channels 2–4 returned API error 2009
  ("device network abnormal") in both libraries; this recorder does not
  serve cloud snapshots. Live video in the official app works (HD).
- The `hikconnect` library (ysproto, as used by the Home Assistant
  integration) logs in and lists cameras. Its live stream could not be
  verified from Muse's VM: raw TCP egress there is proxied (the relay
  connection returned a proxy banner instead of stream frames), so the
  service must run on the home laptop with direct internet. That is the
  next verification step. Camera 01 has no video signal.
