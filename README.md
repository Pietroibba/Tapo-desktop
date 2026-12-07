# Tapo Desktop

A lightweight Windows desktop viewer for TP-Link Tapo cameras on your local network.
It shows every camera's live RTSP stream in one window, with no cloud and no subscription.

## Features

- **Live grid** that adapts to the number of cameras (2×2, 3×3, …)
- **Network discovery** using ONVIF WS-Discovery and an RTSP port scan of your /24 subnet
- **HD fullscreen view**: double-click a camera to open it in HD. The other streams pause to save bandwidth.
- **Auto-reconnect** when a camera reboots or drops off the network
- **Snapshots** saved as PNG files to `Pictures\TapoViewer`
- **Secure credentials**: passwords are stored in the Windows Credential Manager (via `keyring`), never in plain text
- SD/HD toggle for the grid, F11 fullscreen, Esc to go back

## Camera setup

Each camera needs a **camera account** for local streaming. In the Tapo mobile app open
*Camera Settings › Advanced Settings › Camera Account* and set a username and password.
These are not your TP-Link cloud credentials.

The app reads the standard Tapo RTSP streams:

```
rtsp://<user>:<password>@<camera-ip>:554/stream1   # HD
rtsp://<user>:<password>@<camera-ip>:554/stream2   # SD
```

Some battery-powered models do not support RTSP.

## Run from source

You need Python 3.10 or later.

```bat
"Avvia TapoViewer.bat"
```

On first launch the script creates a virtual environment and installs the dependencies
(PySide6, OpenCV, keyring). Later launches start the app straight away.

To run it manually instead:

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pythonw tapo_viewer.py
```

## Build a standalone .exe

```bat
"Crea eseguibile.bat"
```

The build ends up in `dist\TapoViewer\TapoViewer.exe`. Keep the `_internal` folder next to it.

## Where data is stored

| What | Where |
|---|---|
| Camera list | `%APPDATA%\TapoViewer\cameras.json` |
| Passwords | Windows Credential Manager (service `TapoViewer`) |
| Snapshots | `%USERPROFILE%\Pictures\TapoViewer` |

## Troubleshooting

- **"Non raggiungibile" (unreachable)**: check the IP address and the camera-account credentials. Make sure no VPN is routing your LAN traffic elsewhere.
- **Discovery finds nothing**: add the camera manually by IP. Multicast discovery can be blocked by VPNs or by some routers.
- **Testing a stream**: try the RTSP URL in VLC (*Media › Open Network Stream*).

## Disclaimer

This is an unofficial project. It is not affiliated with, endorsed by or sponsored by TP-Link.
"Tapo" and "TP-Link" are trademarks of TP-Link Corporation Limited.
