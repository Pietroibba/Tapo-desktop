# Tapo Desktop

A lightweight Windows desktop viewer for TP-Link Tapo cameras on your local network.
It shows every camera's live RTSP stream in one window, with no cloud and no subscription.

## Download

**[⬇ Download the latest version](https://github.com/Pietroibba/tapo-desktop/releases/latest)**

Two files are available:

- **`TapoDesktop-Setup-x.y.z.exe`**: the installer, recommended for most people. Double-click it and follow the steps. No administrator rights are needed. The app appears in the Start menu and can be uninstalled from *Settings › Apps*.
- **`TapoDesktop-Portable-x.y.z.zip`**: nothing to install. Unzip it anywhere and run `TapoViewer.exe`.

> **Windows SmartScreen warning:** the app is not code-signed, so Windows may show a
> "Windows protected your PC" message. Click **More info › Run anyway**.
> On first launch Windows may also ask to allow network access. Allow it on
> **private networks**, because camera discovery needs it.

You do **not** need Python or anything else.

## Features

- **Camera sidebar**: on the left, live thumbnails of every camera you have added, plus the ones found on your network that are not configured yet.
- **Grid of your choice**: pick 1, 2, 4, 6, 8, 9, 12 or 16 tiles from the toolbar. Six tiles come in two shapes: 2 rows × 3 columns or 3 rows × 2 columns.
- **Drag & drop**: drag a thumbnail onto a tile to show that camera there. Drag one tile onto another to swap them. You can also double-click a thumbnail, or click an empty tile and choose from the list.
- **HD detail view**: double-click a tile to open that camera alone in HD. Double-click again or press Esc to go back to the grid.
- **Remembers your setup**: the grid layout and the position of each camera are saved and restored on the next launch.
- **Network discovery** using ONVIF WS-Discovery and an RTSP port scan of your /24 subnet. It runs automatically at startup.
- **Auto-reconnect** when a camera reboots or drops off the network
- **Snapshots** saved as PNG files to `Pictures\TapoViewer`
- **Secure credentials**: passwords are stored in the Windows Credential Manager (via `keyring`), never in plain text
- SD/HD toggle for the grid, Ctrl+B to hide the sidebar, F11 for fullscreen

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

## For developers

### Run from source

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

### Build locally

```bat
"Crea eseguibile.bat"
```

The build ends up in `dist\TapoViewer\TapoViewer.exe`. Keep the `_internal` folder next to it.

### Publish a release

Push a version tag. GitHub Actions then builds the installer and the portable zip
and attaches both to a new GitHub release:

```bat
git tag v1.0.1
git push origin v1.0.1
```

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
