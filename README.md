<!--
# Creator - Michael McCLure
# Maintainer - 0hex01
# Email - inbox@primarymail.org
-->
# 0hex01 Remote Radio

Android app (API 26+) for remote control of the 0hex01 RADIO streaming system.

## Server Setup

On the Linux machine:

```bash
cd ~/CascadeProjects/remote_radio/server
chmod +x api-server.py
python3 api-server.py
```

First run generates an auth token and prints it — save this token into the Android app.

To run as a service (autostart on boot):

```bash
sudo cp ~/CascadeProjects/remote_radio/server/api-server.py /usr/local/bin/remote-radio-api
sudo chmod +x /usr/local/bin/remote-radio-api

# Create systemd service
sudo tee /etc/systemd/system/remote-radio-api.service <<EOF
[Unit]
Description=0hex01 Remote Radio API Server
After=network.target

[Service]
Type=simple
User=user
ExecStart=/usr/local/bin/remote-radio-api
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable remote-radio-api
sudo systemctl start remote-radio-api
```

Retrieve the token:

```bash
cat ~/.remote-radio-token
```

## Android Setup

1. Open Android Studio, open this project (`android/` directory)
2. Build APK (Build → Build Bundle(s) / APK(s) → Build APK(s))
3. Install on phone (API 26+ / Android 8.0+)
4. Enter the server address and the token from `~/.remote-radio-token`, then tap Connect.
5. Open **Browse PC Music**. Check any songs and/or folders (selection stays checked while browsing), then tap **Play selected songs and folders**. The server starts the stream pipeline and special VLC playlist window when needed, then replaces its queue and plays the selection. The stream-silence item stays in the queue to keep the stream alive.
6. Use Play, Pause, Stop, In order, and Random to control playback.

## API Endpoints

All endpoints require `Authorization: Bearer <token>` header.

- `GET /api/status` - Returns `{"listeners":N,"active":bool}`
- `POST /api/command` - Send stream command:
  ```json
  {"command":"stream-micon"}
  ```
  Commands: `stream`, `stream-off`, `stream-micon`, `stream-micoff`, `stream-michp`,
  `stream-nospk`, `stream-spk`, `stream-all`, `stream-phone`, `stream-micbt`
- `GET /api/playlist` - Current queue and VLC playback/random state.
- `POST /api/playlist` - Select songs and folders from `~/Music`, replacing the
  queue while keeping `stream-silence.wav` in the special VLC window:
  ```json
  {"action":"replace","selections":[{"type":"directory","path":"Album"},{"type":"file","path":"Single/song.mp3"}]}
  ```
  Other actions: `play`, `pause`, `stop`, `order`, `random`, `clear`.
  Selections accept audio files inside `~/Music`; folders include nested audio.
  Paths outside the music library and selections above 500 tracks are rejected.

## Limitations

- Songs must be on the PC's filesystem — the Android app cannot upload files to the PC directly.
- Port 8082 must be open on the local network; for remote access, configure Cloudflare Tunnel or use a VPN.
