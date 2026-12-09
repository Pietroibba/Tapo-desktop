"""
TapoViewer - visualizzatore desktop per le videocamere Tapo della LAN.

Usa i flussi RTSP delle Tapo:
    rtsp://<utente>:<password>@<ip>:554/stream1   (alta qualità)
    rtsp://<utente>:<password>@<ip>:554/stream2   (bassa qualità)

Utente e password sono quelli dell'"Account videocamera" creato nell'app Tapo
(Impostazioni videocamera > Impostazioni avanzate > Account videocamera),
NON quelli del tuo account TP-Link.

Interfaccia:
  - a sinistra la barra con le miniature delle videocamere aggiunte e di quelle
    trovate in rete (da configurare);
  - a destra la griglia, con disposizione scelta dall'utente (1, 2, 4, 6, 8, 9, 12, 16);
  - le videocamere si mettono nella griglia trascinandole dalla barra, con doppio clic
    sulla miniatura o dal menu del riquadro; i riquadri si scambiano trascinandoli.
"""

import concurrent.futures
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2  # noqa: E402
from PySide6.QtCore import QMimeData, QObject, QPoint, QRect, QRectF, QSize, Qt, QThread, Signal  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QAction, QActionGroup, QColor, QDrag, QFont, QIcon, QImage, QKeySequence, QPainter,
    QPen, QPixmap,
)
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QSpinBox, QSplitter, QToolBar,
    QToolButton, QVBoxLayout, QWidget,
)

try:
    import keyring  # salva le password nel Gestore credenziali di Windows
except Exception:  # pragma: no cover
    keyring = None

APP_NAME = "TapoViewer"
# cartella delle risorse (funziona sia da sorgente sia dall'exe di PyInstaller)
RES_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
KEYRING_SERVICE = "TapoViewer"

# disposizioni della griglia: chiave -> (righe, colonne). "6v" = 6 riquadri in verticale (3x2)
LAYOUTS = {
    "1": (1, 1), "2": (1, 2), "4": (2, 2), "6": (2, 3), "6v": (3, 2),
    "8": (2, 4), "9": (3, 3), "12": (3, 4), "16": (4, 4),
}


def layout_count(key: str) -> int:
    rows, cols = LAYOUTS[key]
    return rows * cols


def layout_tooltip(key: str) -> str:
    rows, cols = LAYOUTS[key]
    n = rows * cols
    if n == 1:
        return "Un solo riquadro (in HD)"
    return f"{n} riquadri: {rows} rig{'a' if rows == 1 else 'he'} × {cols} colonn{'a' if cols == 1 else 'e'}"
MAX_SLOTS = 16
MIME = "application/x-tapoviewer"
THUMB_W, THUMB_H = 192, 108
ROLE_PAYLOAD = Qt.ItemDataRole.UserRole

BG = QColor(11, 11, 13)
ACCENT = QColor(76, 194, 120)


# --------------------------------------------------------------------------- #
#  Configurazione
# --------------------------------------------------------------------------- #
def config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot_dir() -> Path:
    d = Path.home() / "Pictures" / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


class Config:
    def __init__(self):
        self.path = config_dir() / "cameras.json"
        self.cameras: list[dict] = []
        self.grid_quality = "stream2"  # stream2 = SD in griglia, stream1 = HD
        self.layout = "4"
        self.slots: list[str | None] = [None] * MAX_SLOTS
        self.sidebar_visible = True
        self.sizes: dict[str, list[int]] = {}
        self.load()

    def load(self):
        data = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        self.cameras = data.get("cameras", [])
        self.grid_quality = data.get("grid_quality", "stream2")
        self.sidebar_visible = data.get("sidebar_visible", True)
        self.sizes = data.get("sizes", {}) if isinstance(data.get("sizes"), dict) else {}
        ids = {c["id"] for c in self.cameras}
        if "slots" in data:
            slots = [s if s in ids else None for s in data["slots"]][:MAX_SLOTS]
            layout = str(data.get("layout", "4"))  # le versioni precedenti salvavano un numero
            self.layout = layout if layout in LAYOUTS else "4"
        else:
            # configurazione della versione precedente: tutte le videocamere in griglia
            slots = [c["id"] for c in self.cameras][:MAX_SLOTS]
            n = max(1, len(slots))
            self.layout = next((k for k in LAYOUTS if layout_count(k) >= n), "16")
        self.slots = slots + [None] * (MAX_SLOTS - len(slots))

    def save(self):
        data = {
            "cameras": self.cameras,
            "grid_quality": self.grid_quality,
            "layout": self.layout,
            "slots": self.slots,
            "sidebar_visible": self.sidebar_visible,
            "sizes": self.sizes,
        }
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def camera(self, cid: str | None) -> dict | None:
        return next((c for c in self.cameras if c["id"] == cid), None)

    # password ---------------------------------------------------------------
    @staticmethod
    def get_password(cam: dict) -> str:
        if keyring and not cam.get("password_in_file"):
            try:
                return keyring.get_password(KEYRING_SERVICE, cam["id"]) or ""
            except Exception:
                pass
        return cam.get("password", "")

    @staticmethod
    def set_password(cam: dict, pwd: str):
        if keyring:
            try:
                keyring.set_password(KEYRING_SERVICE, cam["id"], pwd)
                cam.pop("password", None)
                cam.pop("password_in_file", None)
                return
            except Exception:
                pass
        cam["password"] = pwd
        cam["password_in_file"] = True

    @staticmethod
    def delete_password(cam: dict):
        if keyring:
            try:
                keyring.delete_password(KEYRING_SERVICE, cam["id"])
            except Exception:
                pass


def rtsp_url(cam: dict, stream: str) -> str:
    user = quote(cam.get("user", ""), safe="")
    pwd = quote(Config.get_password(cam), safe="")
    port = cam.get("port", 554)
    auth = f"{user}:{pwd}@" if user else ""
    return f"rtsp://{auth}{cam['ip']}:{port}/{stream}"


def to_qimage(bgr) -> QImage:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w, _ = rgb.shape
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


CAP_PARAMS = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 6000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 6000]


def open_capture(url: str):
    try:
        return cv2.VideoCapture(url, cv2.CAP_FFMPEG, CAP_PARAMS)
    except Exception:
        return cv2.VideoCapture(url, cv2.CAP_FFMPEG)


# --------------------------------------------------------------------------- #
#  Lettura stream
# --------------------------------------------------------------------------- #
class StreamWorker(QThread):
    frame_ready = Signal(str, QImage)
    status = Signal(str, str)

    def __init__(self, cam_id: str, url: str, parent=None):
        super().__init__(parent)
        self.cam_id = cam_id
        self.url = url
        self._stop = False

    def stop(self):
        self._stop = True

    def _sleep(self, seconds: float):
        end = time.time() + seconds
        while not self._stop and time.time() < end:
            time.sleep(0.1)

    def run(self):
        cid = self.cam_id
        while not self._stop:
            self.status.emit(cid, "Connessione…")
            cap = open_capture(self.url)
            if not cap.isOpened():
                cap.release()
                self.status.emit(cid, "Non raggiungibile – nuovo tentativo tra 5 s")
                self._sleep(5)
                continue
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            self.status.emit(cid, "")
            failures = 0
            while not self._stop:
                ok, img = cap.read()
                if not ok or img is None:
                    failures += 1
                    if failures > 15:
                        break
                    time.sleep(0.05)
                    continue
                failures = 0
                self.frame_ready.emit(cid, to_qimage(img))
            cap.release()
            if not self._stop:
                self.status.emit(cid, "Connessione persa – riconnessione…")
                self._sleep(2)


_orphans: list[QThread] = []  # thread in chiusura: li teniamo vivi finché finiscono


class StreamManager(QObject):
    """Tiene un solo stream per videocamera, condiviso da griglia e miniature."""

    frame = Signal(str, QImage)
    status = Signal(str, str)

    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        self.workers: dict[str, tuple[str, StreamWorker]] = {}
        self.last: dict[str, QImage] = {}
        self.state: dict[str, str] = {}

    def is_streaming(self, cid: str) -> bool:
        return cid in self.workers

    def stream_of(self, cid: str) -> str | None:
        return self.workers[cid][0] if cid in self.workers else None

    def sync(self, wanted: dict[str, str]):
        for cid in list(self.workers):
            if cid not in wanted or self.workers[cid][0] != wanted[cid]:
                self._stop(cid)
        for cid, stream in wanted.items():
            if cid not in self.workers:
                self._start(cid, stream)

    def restart(self, cid: str):
        if cid in self.workers:
            stream = self.workers[cid][0]
            self._stop(cid)
            self._start(cid, stream)

    def stop_all(self):
        for cid in list(self.workers):
            self._stop(cid)

    def _start(self, cid: str, stream: str):
        cam = self.cfg.camera(cid)
        if not cam:
            return
        w = StreamWorker(cid, rtsp_url(cam, stream))
        w.frame_ready.connect(self._on_frame)
        w.status.connect(self._on_status)
        self.workers[cid] = (stream, w)
        self._on_status(cid, "Connessione…")
        w.start()

    def _stop(self, cid: str):
        _, w = self.workers.pop(cid)
        try:
            w.frame_ready.disconnect(self._on_frame)
            w.status.disconnect(self._on_status)
        except Exception:
            pass
        w.stop()
        _orphans[:] = [o for o in _orphans if o.isRunning()]
        _orphans.append(w)

    def _on_frame(self, cid: str, img: QImage):
        if cid not in self.workers:
            return
        self.last[cid] = img
        self.frame.emit(cid, img)

    def _on_status(self, cid: str, text: str):
        self.state[cid] = text
        self.status.emit(cid, text)


class ThumbWorker(QThread):
    """Aggiorna ogni minuto le miniature delle videocamere che non sono in griglia."""

    thumb = Signal(str, QImage)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._targets: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False

    def set_targets(self, targets: list[tuple[str, str]]):
        with self._lock:
            self._targets = list(targets)

    def refresh(self):
        self._wake.set()

    def stop(self):
        self._stop = True
        self._wake.set()

    def run(self):
        while not self._stop:
            with self._lock:
                targets = list(self._targets)
            for cid, url in targets:
                if self._stop:
                    break
                with self._lock:
                    if (cid, url) not in self._targets:
                        continue
                cap = open_capture(url)
                good = None
                if cap.isOpened():
                    ok_count = 0
                    for _ in range(25):
                        ok, img = cap.read()
                        if ok and img is not None:
                            good = img
                            ok_count += 1
                            if ok_count >= 5:  # i primi fotogrammi possono essere grigi
                                break
                cap.release()
                if good is not None and not self._stop:
                    h, w = good.shape[:2]
                    scale = 320 / w
                    small = cv2.resize(good, (320, int(h * scale)), interpolation=cv2.INTER_AREA)
                    self.thumb.emit(cid, to_qimage(small))
            self._wake.wait(60)
            self._wake.clear()


# --------------------------------------------------------------------------- #
#  Disegni (miniature e icone)
# --------------------------------------------------------------------------- #
def draw_camera_glyph(p: QPainter, rect: QRect, color: QColor):
    """Piccola videocamera stilizzata, usata come segnaposto."""
    w = rect.width() * 0.34
    h = w * 0.62
    x = rect.center().x() - w / 2 - w * 0.12
    y = rect.center().y() - h / 2
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(QRectF(x, y, w, h), h * 0.18, h * 0.18)
    tri = [QPoint(int(x + w + 2), int(y + h * 0.5)),
           QPoint(int(x + w + w * 0.3), int(y + h * 0.15)),
           QPoint(int(x + w + w * 0.3), int(y + h * 0.85))]
    p.drawPolygon(tri)
    p.setBrush(BG)
    r = h * 0.28
    p.drawEllipse(QRectF(x + w * 0.5 - r, y + h * 0.5 - r, 2 * r, 2 * r))


def make_thumb(img: QImage | None, *, live=False, note: str = "", new=False) -> QPixmap:
    pm = QPixmap(THUMB_W, THUMB_H)
    pm.fill(QColor(24, 24, 28))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if img is not None and not img.isNull():
        scaled = img.scaled(THUMB_W, THUMB_H, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
        sx = (scaled.width() - THUMB_W) // 2
        sy = (scaled.height() - THUMB_H) // 2
        p.drawImage(0, 0, scaled, sx, sy, THUMB_W, THUMB_H)
    else:
        draw_camera_glyph(p, QRect(0, -8, THUMB_W, THUMB_H), QColor(90, 90, 100))
        f = QFont()
        f.setPointSize(8)
        p.setFont(f)
        p.setPen(QColor(150, 150, 160))
        p.drawText(QRect(0, THUMB_H - 28, THUMB_W, 20), Qt.AlignmentFlag.AlignCenter,
                   note or ("Da configurare" if new else "In attesa dell'immagine…"))
    if live:
        f = QFont()
        f.setPointSize(7)
        f.setBold(True)
        p.setFont(f)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ACCENT)
        p.drawRoundedRect(QRectF(6, 6, 54, 16), 4, 4)
        p.setPen(QColor(10, 30, 15))
        p.drawText(QRectF(6, 6, 54, 16), Qt.AlignmentFlag.AlignCenter, "IN GRIGLIA")
        p.setPen(QPen(ACCENT, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(1.5, 1.5, THUMB_W - 3, THUMB_H - 3))
    if new:
        p.setPen(QPen(QColor(255, 200, 80), 2, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(1, 1, THUMB_W - 2, THUMB_H - 2))
    p.end()
    return pm


def make_layout_icon(key: str) -> QIcon:
    rows, cols = LAYOUTS[key]
    pm = QPixmap(30, 22)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(200, 200, 210))
    gap = 1.5
    cw = (30 - gap * (cols - 1)) / cols
    rh = (22 - gap * (rows - 1)) / rows
    for r in range(rows):
        for c in range(cols):
            p.drawRoundedRect(QRectF(c * (cw + gap), r * (rh + gap), cw, rh), 1.5, 1.5)
    p.end()
    return QIcon(pm)


# --------------------------------------------------------------------------- #
#  Barra laterale
# --------------------------------------------------------------------------- #
class CamList(QListWidget):
    """Elenco di miniature trascinabili nella griglia."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.TopToBottom)
        self.setWrapping(False)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setIconSize(QSize(THUMB_W, THUMB_H))
        self.setGridSize(QSize(THUMB_W + 16, THUMB_H + 34))
        self.setWordWrap(True)
        self.setUniformItemSizes(True)
        self.setSpacing(2)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setFrameShape(QListWidget.Shape.NoFrame)

    def mimeTypes(self):
        return [MIME]

    def mimeData(self, items):
        md = QMimeData()
        if items:
            md.setData(MIME, items[0].data(ROLE_PAYLOAD).encode())
        return md

    def supportedDropActions(self):
        return Qt.DropAction.CopyAction

    def item_by_payload(self, payload: str) -> QListWidgetItem | None:
        for i in range(self.count()):
            if self.item(i).data(ROLE_PAYLOAD) == payload:
                return self.item(i)
        return None


class Sidebar(QWidget):
    add_requested = Signal()
    search_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(THUMB_W + 34)
        self.setStyleSheet(
            "QWidget { background: #141418; color: #dcdce2; }"
            "QLabel[header='true'] { color: #9a9aa6; font-weight: bold; font-size: 11px;"
            " padding: 8px 4px 2px 4px; }"
            "QToolButton { background: #24242b; border: 1px solid #33333c; border-radius: 4px;"
            " padding: 3px 8px; }"
            "QToolButton:hover { background: #2e2e37; }"
            "QListWidget { background: #141418; }"
            "QListWidget::item:selected { background: #2a2a33; border-radius: 4px; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 6)
        outer.setSpacing(2)

        # le due sezioni stanno in uno splitter verticale: il divisorio si trascina
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(7)
        self.split.setStyleSheet(
            "QSplitter::handle { background: #1f1f26; margin: 2px 30px; border-radius: 1px; }"
            "QSplitter::handle:hover { background: #2e2e37; }"
            "QSplitter::handle:pressed { background: #4cc278; }")
        outer.addWidget(self.split, 1)

        top = QWidget()
        lay = QVBoxLayout(top)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        head1 = QHBoxLayout()
        self.mine_label = QLabel("LE MIE VIDEOCAMERE")
        self.mine_label.setProperty("header", True)
        add_btn = QToolButton()
        add_btn.setText("+ Aggiungi")
        add_btn.setToolTip("Aggiungi una videocamera inserendo l'indirizzo IP")
        add_btn.clicked.connect(self.add_requested)
        head1.addWidget(self.mine_label)
        head1.addStretch()
        head1.addWidget(add_btn)
        lay.addLayout(head1)
        self.mine = CamList()
        lay.addWidget(self.mine, 1)
        self.split.addWidget(top)

        bottom = QWidget()
        lay = QVBoxLayout(bottom)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        head2 = QHBoxLayout()
        self.found_label = QLabel("TROVATE IN RETE")
        self.found_label.setProperty("header", True)
        self.search_btn = QToolButton()
        self.search_btn.setText("Cerca")
        self.search_btn.setToolTip("Cerca di nuovo le videocamere nella rete locale")
        self.search_btn.clicked.connect(self.search_requested)
        head2.addWidget(self.found_label)
        head2.addStretch()
        head2.addWidget(self.search_btn)
        lay.addLayout(head2)
        self.found_info = QLabel("")
        self.found_info.setWordWrap(True)
        self.found_info.setStyleSheet("color: #8a8a96; font-size: 11px; padding: 0 4px;")
        lay.addWidget(self.found_info)
        self.found = CamList()
        lay.addWidget(self.found, 1)
        self.split.addWidget(bottom)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)

        hint = QLabel("Trascina una miniatura nella griglia, oppure fai doppio clic.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6f6f7a; font-size: 11px; padding: 4px;")
        outer.addWidget(hint)


# --------------------------------------------------------------------------- #
#  Riquadro della griglia
# --------------------------------------------------------------------------- #
class VideoSlot(QWidget):
    dropped = Signal(int, str)        # indice riquadro, contenuto trascinato
    activated = Signal(int)           # doppio clic
    menu_requested = Signal(int, QPoint)

    def __init__(self, index: int, manager: StreamManager, parent=None):
        super().__init__(parent)
        self.index = index
        self.manager = manager
        self.cam: dict | None = None
        self.image: QImage | None = None
        self.status_text = ""
        self.hd = False
        self._drag_hover = False
        self._press_pos: QPoint | None = None
        self.setAcceptDrops(True)
        self.setMinimumSize(120, 68)
        manager.frame.connect(self._on_frame)
        manager.status.connect(self._on_status)

    def set_camera(self, cam: dict | None, hd: bool):
        self.cam = cam
        self.hd = hd
        if cam:
            self.image = self.manager.last.get(cam["id"])
            self.status_text = self.manager.state.get(cam["id"], "Connessione…")
        else:
            self.image = None
            self.status_text = ""
        self.update()

    def _on_frame(self, cid: str, img: QImage):
        if self.cam and cid == self.cam["id"]:
            self.image = img
            self.update()

    def _on_status(self, cid: str, text: str):
        if self.cam and cid == self.cam["id"]:
            self.status_text = text
            self.update()

    # drag & drop -------------------------------------------------------------
    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat(MIME):
            payload = bytes(e.mimeData().data(MIME)).decode()
            if payload != f"slot:{self.index}":
                e.acceptProposedAction()
                self._drag_hover = True
                self.update()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat(MIME):
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._drag_hover = False
        self.update()

    def dropEvent(self, e):
        self._drag_hover = False
        self.update()
        payload = bytes(e.mimeData().data(MIME)).decode()
        e.acceptProposedAction()
        self.dropped.emit(self.index, payload)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press_pos = e.position().toPoint()

    def mouseMoveEvent(self, e):
        if (self.cam and self._press_pos is not None
                and (e.position().toPoint() - self._press_pos).manhattanLength()
                >= QApplication.startDragDistance()):
            self._press_pos = None
            drag = QDrag(self)
            md = QMimeData()
            md.setData(MIME, f"slot:{self.index}".encode())
            drag.setMimeData(md)
            drag.setPixmap(make_thumb(self.image).scaled(144, 81))
            drag.exec(Qt.DropAction.MoveAction)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._press_pos is not None and not self.cam:
            self.menu_requested.emit(self.index, e.globalPosition().toPoint())
        self._press_pos = None

    def mouseDoubleClickEvent(self, e):
        self._press_pos = None
        self.activated.emit(self.index)

    def contextMenuEvent(self, e):
        self.menu_requested.emit(self.index, e.globalPos())

    # disegno ----------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), BG)
        f = QFont(self.font())
        f.setPointSize(10)

        if not self.cam:
            r = QRectF(self.rect()).adjusted(6, 6, -6, -6)
            p.setPen(QPen(QColor(60, 60, 70), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(QColor(18, 18, 22))
            p.drawRoundedRect(r, 8, 8)
            p.setPen(QColor(120, 120, 132))
            p.setFont(f)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       "Trascina qui una videocamera\noppure fai clic per sceglierla")
        else:
            if self.image is not None:
                iw, ih = self.image.width(), self.image.height()
                scale = min(self.width() / iw, self.height() / ih)
                w, h = iw * scale, ih * scale
                target = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawImage(target, self.image)
            f.setBold(True)
            p.setFont(f)
            label = f"{self.cam.get('name') or self.cam['ip']}  ·  {'HD' if self.hd else 'SD'}"
            fm = p.fontMetrics()
            bw = fm.horizontalAdvance(label) + 16
            box = QRectF(8, self.height() - 30, bw, 22)
            p.fillRect(box, QColor(0, 0, 0, 150))
            p.setPen(QColor(235, 235, 235))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, label)
            if self.status_text:
                f.setBold(False)
                p.setFont(f)
                fm = p.fontMetrics()
                tw = min(fm.horizontalAdvance(self.status_text) + 24, self.width() - 16)
                r = QRectF((self.width() - tw) / 2, (self.height() - 28) / 2, tw, 28)
                p.fillRect(r, QColor(0, 0, 0, 170))
                p.setPen(QColor(255, 200, 80))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.status_text)
            p.setPen(QColor(40, 40, 46))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))

        if self._drag_hover:
            p.setPen(QPen(ACCENT, 3))
            p.setBrush(QColor(76, 194, 120, 40))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 6, 6)
        p.end()


# --------------------------------------------------------------------------- #
#  Ricerca videocamere nella LAN
# --------------------------------------------------------------------------- #
def local_ipv4s() -> list[str]:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    try:  # IP dell'interfaccia con la rotta predefinita
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


def ws_discovery(timeout: float = 3.0) -> set[str]:
    """Sonda ONVIF WS-Discovery (le Tapo rispondono sulla porta 2020)."""
    probe = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        f"<e:Header><w:MessageID>uuid:{uuid.uuid4()}</w:MessageID>"
        '<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
        '<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>'
        "</e:Header><e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe>"
        "</e:Body></e:Envelope>"
    ).encode()
    found: set[str] = set()
    socks = []
    for ip in local_ipv4s() or ["0.0.0.0"]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            s.bind((ip, 0))
            s.setblocking(False)
            s.sendto(probe, ("239.255.255.250", 3702))
            socks.append(s)
        except Exception:
            pass
    end = time.time() + timeout
    while time.time() < end and socks:
        for s in socks:
            try:
                data, addr = s.recvfrom(65535)
            except (BlockingIOError, OSError):
                continue
            text = data.decode(errors="ignore")
            if "ProbeMatch" in text:
                found.add(addr[0])
        time.sleep(0.05)
    for s in socks:
        s.close()
    return found


def port_open(ip: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


class DiscoveryWorker(QThread):
    progress = Signal(str)
    found = Signal(str, str)  # ip, descrizione
    done = Signal()

    def run(self):
        seen: set[str] = set()
        self.progress.emit("Ricerca in corso…")
        for ip in ws_discovery():
            seen.add(ip)
            self.found.emit(ip, "Risponde a ONVIF")

        nets = set()
        for ip in local_ipv4s():
            nets.add(ipaddress.ip_network(f"{ip}/24", strict=False))
        hosts = [str(h) for n in nets for h in n.hosts() if str(h) not in seen]

        def check(ip):
            if port_open(ip, 554):
                tapo = port_open(ip, 2020)
                return ip, "Probabile Tapo (RTSP + ONVIF)" if tapo else "Dispositivo RTSP"
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=128) as ex:
            for r in ex.map(check, hosts):
                if r:
                    self.found.emit(*r)
        self.done.emit()


# --------------------------------------------------------------------------- #
#  Finestra di dialogo videocamera
# --------------------------------------------------------------------------- #
class CameraDialog(QDialog):
    def __init__(self, parent=None, cam: dict | None = None, ip: str = "",
                 default_user: str = "", default_pwd: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Modifica videocamera" if cam else "Aggiungi videocamera")
        self.name = QLineEdit(cam.get("name", "") if cam else "")
        self.name.setPlaceholderText("es. Ingresso, Giardino…")
        self.ip = QLineEdit(cam.get("ip", ip) if cam else ip)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(cam.get("port", 554) if cam else 554)
        self.user = QLineEdit(cam.get("user", "") if cam else default_user)
        self.pwd = QLineEdit(Config.get_password(cam) if cam else default_pwd)
        self.pwd.setEchoMode(QLineEdit.EchoMode.Password)
        show = QCheckBox("Mostra password")
        show.toggled.connect(lambda on: self.pwd.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))

        form = QFormLayout()
        form.addRow("Nome", self.name)
        form.addRow("Indirizzo IP", self.ip)
        form.addRow("Porta RTSP", self.port)
        form.addRow("Utente (account videocamera)", self.user)
        form.addRow("Password", self.pwd)
        form.addRow("", show)
        hint = QLabel("Crea utente e password nell'app Tapo: Impostazioni della videocamera › "
                      "Impostazioni avanzate › Account videocamera.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(bb)
        self.resize(420, 0)
        (self.name if ip or cam else self.ip).setFocus()

    def _accept(self):
        try:
            ipaddress.ip_address(self.ip.text().strip())
        except ValueError:
            QMessageBox.warning(self, APP_NAME, "Indirizzo IP non valido.")
            return
        self.accept()

    def values(self) -> tuple[dict, str]:
        return ({
            "name": self.name.text().strip() or f"Tapo {self.ip.text().strip()}",
            "ip": self.ip.text().strip(),
            "port": self.port.value(),
            "user": self.user.text().strip(),
        }, self.pwd.text())


# --------------------------------------------------------------------------- #
#  Finestra principale
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TapoViewer – Videocamere della rete")
        self.resize(1400, 820)
        self.cfg = Config()
        self.manager = StreamManager(self.cfg)
        self.detail_id: str | None = None      # videocamera ingrandita (doppio clic)
        self.slots: list[VideoSlot] = []
        self.thumbs: dict[str, QImage] = {}    # ultima miniatura per videocamera
        self._thumb_time: dict[str, float] = {}
        self._found: dict[str, str] = {}       # ip -> descrizione
        self.discovery: DiscoveryWorker | None = None

        self.setStyleSheet(
            "QMainWindow { background: #0b0b0d; }"
            "QStatusBar { background: #16161a; color: #cfcfd4; }"
            "QSplitter::handle { background: #1e1e24; }"
        )

        # barra laterale + griglia
        self.sidebar = Sidebar()
        self.sidebar.add_requested.connect(self.add_camera)
        self.sidebar.search_requested.connect(self.start_discovery)
        self.sidebar.mine.itemDoubleClicked.connect(self._mine_double_clicked)
        self.sidebar.mine.customContextMenuRequested.connect(self._mine_menu)
        self.sidebar.found.itemDoubleClicked.connect(self._found_double_clicked)
        self.sidebar.found.customContextMenuRequested.connect(self._found_menu)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.sidebar)
        self.grid_host = QWidget()
        self.splitter.addWidget(self.grid_host)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes(self.cfg.sizes.get("main") or [THUMB_W + 50, 1200])
        if self.cfg.sizes.get("sidebar"):
            self.sidebar.split.setSizes(self.cfg.sizes["sidebar"])
        self.splitter.setCollapsible(1, False)
        self.setCentralWidget(self.splitter)

        self._build_toolbar()
        self.sidebar.setVisible(self.cfg.sidebar_visible)

        self.thumb_worker = ThumbWorker()
        self.thumb_worker.thumb.connect(self._on_thumb)
        self.manager.frame.connect(self._on_live_frame)
        self.manager.status.connect(self._on_status)

        self.refresh_sidebar()
        self.rebuild_grid()
        self.thumb_worker.start()
        self.start_discovery()

        self.statusBar().showMessage(
            "Trascina le videocamere nella griglia. Doppio clic su un riquadro per ingrandirlo in HD.")

    # toolbar -----------------------------------------------------------------
    def _build_toolbar(self):
        tb = QToolBar("Principale")
        tb.setMovable(False)
        tb.setIconSize(QSize(30, 22))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(tb)

        self.act_sidebar = QAction("Barra laterale", self)
        self.act_sidebar.setCheckable(True)
        self.act_sidebar.setChecked(self.cfg.sidebar_visible)
        self.act_sidebar.setShortcut(QKeySequence("Ctrl+B"))
        self.act_sidebar.toggled.connect(self._toggle_sidebar)
        tb.addAction(self.act_sidebar)
        tb.addSeparator()

        tb.addWidget(QLabel(" Griglia: "))
        self.layout_group = QActionGroup(self)
        self.layout_group.setExclusive(True)
        self.layout_actions: dict[str, QAction] = {}
        for n in LAYOUTS:
            a = QAction(make_layout_icon(n), str(layout_count(n)), self)
            a.setCheckable(True)
            a.setToolTip(layout_tooltip(n))
            a.triggered.connect(lambda _=False, n=n: self.set_layout(n))
            self.layout_group.addAction(a)
            tb.addAction(a)
            self.layout_actions[n] = a
        self.layout_actions[self.cfg.layout].setChecked(True)
        tb.addSeparator()

        tb.addWidget(QLabel(" Qualità griglia: "))
        self.quality = QComboBox()
        self.quality.addItem("SD (più leggero)", "stream2")
        self.quality.addItem("HD", "stream1")
        self.quality.setCurrentIndex(0 if self.cfg.grid_quality == "stream2" else 1)
        self.quality.currentIndexChanged.connect(self._quality_changed)
        tb.addWidget(self.quality)
        tb.addSeparator()

        a_clear = QAction("Svuota griglia", self)
        a_clear.triggered.connect(self.clear_grid)
        tb.addAction(a_clear)
        a_back = QAction("Esci dal dettaglio", self)
        a_back.setShortcut(QKeySequence("Esc"))
        a_back.triggered.connect(self.exit_detail)
        self.addAction(a_back)
        a_full = QAction("Schermo intero", self)
        a_full.setShortcut(QKeySequence("F11"))
        a_full.triggered.connect(self.toggle_fullscreen)
        tb.addAction(a_full)
        a_snap = QAction("Istantanee", self)
        a_snap.triggered.connect(self._open_snapshots)
        tb.addAction(a_snap)

    # griglia -----------------------------------------------------------------
    def visible_count(self) -> int:
        return 1 if self.detail_id else layout_count(self.cfg.layout)

    def rebuild_grid(self):
        host = QWidget()
        host.setStyleSheet("background: #0b0b0d;")
        grid = QGridLayout(host)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setSpacing(4)
        if self.detail_id:
            n, (rows, cols) = 1, (1, 1)
            ids = [self.detail_id]
        else:
            rows, cols = LAYOUTS[self.cfg.layout]
            n = rows * cols
            ids = self.cfg.slots[:n]
        hd = n == 1
        stream = "stream1" if hd else self.cfg.grid_quality

        self.slots = []
        for i in range(n):
            s = VideoSlot(i, self.manager)
            s.dropped.connect(self._on_drop)
            s.activated.connect(self._on_activate)
            s.menu_requested.connect(self._slot_menu)
            s.set_camera(self.cfg.camera(ids[i]), hd)
            grid.addWidget(s, i // cols, i % cols)
            self.slots.append(s)
        for c in range(cols):
            grid.setColumnStretch(c, 1)
        for r in range(rows):
            grid.setRowStretch(r, 1)

        old = self.splitter.replaceWidget(1, host)
        if old is not None:
            old.deleteLater()
        self.grid_host = host

        wanted = {cid: stream for cid in ids if cid and self.cfg.camera(cid)}
        self.manager.sync(wanted)
        self._update_thumb_targets()
        self.refresh_sidebar()

    def set_layout(self, n: str):
        self.detail_id = None
        self.cfg.layout = n
        self.cfg.save()
        self.layout_actions[n].setChecked(True)
        self.rebuild_grid()

    def clear_grid(self):
        self.detail_id = None
        self.cfg.slots = [None] * MAX_SLOTS
        self.cfg.save()
        self.rebuild_grid()

    def enter_detail(self, cid: str):
        self.detail_id = cid
        self.layout_group.setExclusive(False)
        for a in self.layout_actions.values():
            a.setChecked(False)
        self.layout_group.setExclusive(True)
        self.rebuild_grid()
        cam = self.cfg.camera(cid)
        self.statusBar().showMessage(
            f"Dettaglio di «{cam['name']}» in HD. Doppio clic o Esc per tornare alla griglia.", 6000)

    def exit_detail(self):
        if self.detail_id:
            self.detail_id = None
            self.layout_actions[self.cfg.layout].setChecked(True)
            self.rebuild_grid()

    def place_camera(self, cid: str, index: int | None = None):
        """Mette una videocamera in un riquadro (o nel primo libero)."""
        if self.detail_id:
            self.detail_id = cid
            self.rebuild_grid()
            return
        n = layout_count(self.cfg.layout)
        slots = self.cfg.slots
        if index is None:
            if cid in slots[:n]:
                self.statusBar().showMessage("Questa videocamera è già nella griglia.", 4000)
                return
            free = [i for i in range(n) if slots[i] is None]
            if not free:
                self.statusBar().showMessage(
                    "La griglia è piena: trascina la videocamera su un riquadro per sostituirlo, "
                    "oppure scegli una griglia più grande.", 6000)
                return
            index = free[0]
        previous = slots[index]
        if cid in slots:  # già presente altrove: scambio di posto
            slots[slots.index(cid)] = previous
        slots[index] = cid
        self.cfg.save()
        self.rebuild_grid()

    def _on_drop(self, index: int, payload: str):
        kind, _, value = payload.partition(":")
        if kind == "cam":
            self.place_camera(value, index)
        elif kind == "slot":
            j = int(value)
            if self.detail_id:
                return
            s = self.cfg.slots
            s[index], s[j] = s[j], s[index]
            self.cfg.save()
            self.rebuild_grid()
        elif kind == "ip":
            cam = self.add_camera(ip=value)
            if cam:
                self.place_camera(cam["id"], index)

    def _on_activate(self, index: int):
        if self.detail_id:
            self.exit_detail()
            return
        cid = self.cfg.slots[index]
        if cid:
            self.enter_detail(cid)

    def _slot_menu(self, index: int, pos: QPoint):
        cid = self.detail_id if self.detail_id else self.cfg.slots[index]
        cam = self.cfg.camera(cid)
        m = QMenu(self)
        if cam:
            if self.detail_id:
                m.addAction("Torna alla griglia", self.exit_detail)
            else:
                m.addAction("Ingrandisci in HD", lambda: self.enter_detail(cid))
            m.addAction("Salva istantanea", lambda: self.snapshot(cid))
            if not self.detail_id:
                m.addAction("Togli dalla griglia", lambda: self._clear_slot(index))
            sub = m.addMenu("Sostituisci con")
            self._fill_camera_menu(sub, index, exclude=cid)
            m.addSeparator()
            m.addAction("Modifica videocamera…", lambda: self.edit_camera(cid))
        else:
            if self.cfg.cameras:
                title = m.addAction("Mostra in questo riquadro:")
                title.setEnabled(False)
                self._fill_camera_menu(m, index)
                m.addSeparator()
            m.addAction("Aggiungi una nuova videocamera…", lambda: self._add_and_place(index))
        m.exec(pos)

    def _fill_camera_menu(self, menu: QMenu, index: int, exclude: str | None = None):
        visible = set(self.cfg.slots[:layout_count(self.cfg.layout)])
        for c in self.cfg.cameras:
            if c["id"] == exclude:
                continue
            label = c["name"] + ("   (già in griglia)" if c["id"] in visible else "")
            menu.addAction(label, lambda cid=c["id"]: self.place_camera(cid, index))

    def _clear_slot(self, index: int):
        self.cfg.slots[index] = None
        self.cfg.save()
        self.rebuild_grid()

    def _add_and_place(self, index: int):
        cam = self.add_camera()
        if cam:
            self.place_camera(cam["id"], index)

    # barra laterale ----------------------------------------------------------
    def refresh_sidebar(self):
        lst = self.sidebar.mine
        visible = {s.cam["id"] for s in self.slots if s.cam}
        current = {lst.item(i).data(ROLE_PAYLOAD): lst.item(i) for i in range(lst.count())}
        wanted = [f"cam:{c['id']}" for c in self.cfg.cameras]
        for payload, item in current.items():
            if payload not in wanted:
                lst.takeItem(lst.row(item))
        for row, c in enumerate(self.cfg.cameras):
            payload = f"cam:{c['id']}"
            item = lst.item_by_payload(payload)
            if item is None:
                item = QListWidgetItem()
                item.setData(ROLE_PAYLOAD, payload)
                lst.insertItem(row, item)
            item.setText(c["name"])
            state = self.manager.state.get(c["id"], "")
            item.setToolTip(f"{c['name']}\n{c['ip']}" + (f"\n{state}" if state else ""))
            note = ""
            if c["id"] not in self.thumbs and c["id"] in visible and state.startswith("Non"):
                note = "Non raggiungibile"
            item.setIcon(QIcon(make_thumb(self.thumbs.get(c["id"]), live=c["id"] in visible,
                                          note=note)))
        self.sidebar.mine_label.setText(f"LE MIE VIDEOCAMERE ({len(self.cfg.cameras)})")
        self._refresh_found()

    def _refresh_found(self):
        lst = self.sidebar.found
        mine_ips = {c["ip"] for c in self.cfg.cameras}
        lst.clear()
        for ip in sorted(self._found, key=lambda s: tuple(int(x) for x in s.split("."))):
            if ip in mine_ips:
                continue
            item = QListWidgetItem(QIcon(make_thumb(None, new=True)), ip)
            item.setData(ROLE_PAYLOAD, f"ip:{ip}")
            item.setToolTip(f"{ip}\n{self._found[ip]}\nDoppio clic o trascina per configurarla.")
            lst.addItem(item)

    def _update_sidebar_icon(self, cid: str):
        item = self.sidebar.mine.item_by_payload(f"cam:{cid}")
        if item is not None:
            live = any(s.cam and s.cam["id"] == cid for s in self.slots)
            item.setIcon(QIcon(make_thumb(self.thumbs.get(cid), live=live)))

    def _on_live_frame(self, cid: str, img: QImage):
        now = time.time()
        if now - self._thumb_time.get(cid, 0) < 2:
            return
        self._thumb_time[cid] = now
        self.thumbs[cid] = img.scaled(320, 180, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation)
        self._update_sidebar_icon(cid)

    def _on_thumb(self, cid: str, img: QImage):
        if self.manager.is_streaming(cid):
            return
        self.thumbs[cid] = img
        self._update_sidebar_icon(cid)

    def _on_status(self, cid: str, text: str):
        item = self.sidebar.mine.item_by_payload(f"cam:{cid}")
        cam = self.cfg.camera(cid)
        if item is not None and cam:
            item.setToolTip(f"{cam['name']}\n{cam['ip']}" + (f"\n{text}" if text else ""))

    def _update_thumb_targets(self):
        targets = [(c["id"], rtsp_url(c, "stream2")) for c in self.cfg.cameras
                   if not self.manager.is_streaming(c["id"])]
        self.thumb_worker.set_targets(targets)
        self.thumb_worker.refresh()

    def _mine_double_clicked(self, item: QListWidgetItem):
        cid = item.data(ROLE_PAYLOAD).split(":", 1)[1]
        self.place_camera(cid)

    def _mine_menu(self, pos: QPoint):
        item = self.sidebar.mine.itemAt(pos)
        if not item:
            m = QMenu(self)
            m.addAction("Aggiungi videocamera…", self.add_camera)
            m.exec(self.sidebar.mine.mapToGlobal(pos))
            return
        cid = item.data(ROLE_PAYLOAD).split(":", 1)[1]
        m = QMenu(self)
        m.addAction("Mostra nella griglia", lambda: self.place_camera(cid))
        m.addAction("Ingrandisci in HD", lambda: self.enter_detail(cid))
        m.addAction("Salva istantanea", lambda: self.snapshot(cid))
        m.addSeparator()
        m.addAction("Modifica…", lambda: self.edit_camera(cid))
        m.addAction("Rimuovi", lambda: self.remove_camera(cid))
        m.exec(self.sidebar.mine.mapToGlobal(pos))

    def _found_double_clicked(self, item: QListWidgetItem):
        ip = item.data(ROLE_PAYLOAD).split(":", 1)[1]
        cam = self.add_camera(ip=ip)
        if cam:
            self.place_camera(cam["id"])

    def _found_menu(self, pos: QPoint):
        item = self.sidebar.found.itemAt(pos)
        if not item:
            return
        m = QMenu(self)
        m.addAction("Configura e aggiungi…", lambda: self._found_double_clicked(item))
        m.exec(self.sidebar.found.mapToGlobal(pos))

    def _toggle_sidebar(self, on: bool):
        if not on:
            self._remember_sizes()
        self.sidebar.setVisible(on)
        self.cfg.sidebar_visible = on
        self.cfg.save()

    # ricerca in rete -------------------------------------------------------
    def start_discovery(self):
        if self.discovery and self.discovery.isRunning():
            return
        self._found.clear()
        self._refresh_found()
        self.sidebar.search_btn.setEnabled(False)
        self.sidebar.found_info.setText("Ricerca delle videocamere nella rete…")
        self.discovery = DiscoveryWorker(self)
        self.discovery.found.connect(self._on_found)
        self.discovery.done.connect(self._discovery_done)
        self.discovery.start()

    def _on_found(self, ip: str, desc: str):
        self._found.setdefault(ip, desc)
        self._refresh_found()

    def _discovery_done(self):
        self.sidebar.search_btn.setEnabled(True)
        mine_ips = {c["ip"] for c in self.cfg.cameras}
        new = [ip for ip in self._found if ip not in mine_ips]
        if new:
            self.sidebar.found_info.setText(
                f"{len(new)} da configurare: doppio clic o trascinala nella griglia.")
        elif self._found:
            self.sidebar.found_info.setText("Tutte le videocamere trovate sono già aggiunte.")
        else:
            self.sidebar.found_info.setText(
                "Nessuna videocamera trovata. Con una VPN attiva la ricerca può non funzionare: "
                "usa «+ Aggiungi».")

    # gestione videocamere ---------------------------------------------------
    def add_camera(self, ip: str = "") -> dict | None:
        last = self.cfg.cameras[-1] if self.cfg.cameras else None
        dlg = CameraDialog(self, ip=ip if isinstance(ip, str) else "",
                           default_user=last.get("user", "") if last else "",
                           default_pwd=Config.get_password(last) if last else "")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        cam, pwd = dlg.values()
        cam["id"] = str(uuid.uuid4())
        Config.set_password(cam, pwd)
        self.cfg.cameras.append(cam)
        self.cfg.save()
        self.refresh_sidebar()
        self._update_thumb_targets()
        return cam

    def edit_camera(self, cid: str):
        cam = self.cfg.camera(cid)
        if not cam:
            return
        dlg = CameraDialog(self, cam=cam)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals, pwd = dlg.values()
        cam.update(vals)
        Config.set_password(cam, pwd)
        self.cfg.save()
        self.manager.restart(cid)
        self.thumbs.pop(cid, None)
        for s in self.slots:
            if s.cam and s.cam["id"] == cid:
                s.set_camera(cam, s.hd)
        self.refresh_sidebar()
        self._update_thumb_targets()

    def remove_camera(self, cid: str):
        cam = self.cfg.camera(cid)
        if not cam:
            return
        if QMessageBox.question(self, APP_NAME, f"Rimuovere «{cam['name']}»?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.cfg.cameras = [c for c in self.cfg.cameras if c["id"] != cid]
        self.cfg.slots = [None if s == cid else s for s in self.cfg.slots]
        if self.detail_id == cid:
            self.detail_id = None
            self.layout_actions[self.cfg.layout].setChecked(True)
        Config.delete_password(cam)
        self.thumbs.pop(cid, None)
        self.cfg.save()
        self.rebuild_grid()

    def snapshot(self, cid: str):
        img = self.manager.last.get(cid)
        if img is None:
            img = self.thumbs.get(cid)
        cam = self.cfg.camera(cid)
        if img is None or cam is None:
            QMessageBox.information(self, APP_NAME, "Nessuna immagine disponibile.")
            return
        safe = re.sub(r"[^\w\- ]", "", cam.get("name", "cam")).strip() or "cam"
        path = snapshot_dir() / f"{safe}_{datetime.now():%Y%m%d_%H%M%S}.png"
        img.save(str(path))
        self.statusBar().showMessage(f"Istantanea salvata: {path}", 6000)

    # varie -------------------------------------------------------------------
    def _quality_changed(self):
        self.cfg.grid_quality = self.quality.currentData()
        self.cfg.save()
        self.rebuild_grid()

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def _open_snapshots(self):
        path = str(snapshot_dir())
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606
        else:
            QMessageBox.information(self, APP_NAME, f"Istantanee in:\n{path}")

    def _remember_sizes(self):
        if self.sidebar.isVisible():
            self.cfg.sizes["main"] = self.splitter.sizes()
            self.cfg.sizes["sidebar"] = self.sidebar.split.sizes()

    def closeEvent(self, e):
        self._remember_sizes()
        self.cfg.save()
        self.manager.stop_all()
        self.thumb_worker.stop()
        deadline = time.time() + 3
        for w in _orphans + [self.thumb_worker]:
            w.wait(max(0, int((deadline - time.time()) * 1000)))
        if self.discovery and self.discovery.isRunning():
            self.discovery.wait(max(0, int((deadline - time.time()) * 1000)))
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    icon_path = RES_DIR / "tapo_viewer.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    if sys.platform.startswith("win"):
        try:  # icona corretta anche sulla barra delle applicazioni
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TapoViewer.App")
        except Exception:
            pass
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
