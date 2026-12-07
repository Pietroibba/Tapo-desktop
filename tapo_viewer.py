"""
TapoViewer - visualizzatore desktop per le videocamere Tapo della LAN.

Usa i flussi RTSP delle Tapo:
    rtsp://<utente>:<password>@<ip>:554/stream1   (alta qualità)
    rtsp://<utente>:<password>@<ip>:554/stream2   (bassa qualità)

Utente e password sono quelli dell'"Account videocamera" creato nell'app Tapo
(Impostazioni videocamera > Impostazioni avanzate > Account videocamera),
NON quelli del tuo account TP-Link.
"""

import concurrent.futures
import ipaddress
import json
import math
import os
import re
import socket
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2  # noqa: E402
from PySide6.QtCore import QRectF, Qt, QThread, Signal  # noqa: E402
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QImage, QKeySequence, QPainter  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QGridLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QMessageBox, QSpinBox, QStackedWidget, QToolBar, QVBoxLayout, QWidget,
)

try:
    import keyring  # salva le password nel Gestore credenziali di Windows
except Exception:  # pragma: no cover
    keyring = None

APP_NAME = "TapoViewer"
# cartella delle risorse (funziona sia da sorgente sia dall'exe di PyInstaller)
RES_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
KEYRING_SERVICE = "TapoViewer"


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
        self.load()

    def load(self):
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.cameras = data.get("cameras", [])
                self.grid_quality = data.get("grid_quality", "stream2")
            except Exception:
                self.cameras = []

    def save(self):
        data = {"cameras": self.cameras, "grid_quality": self.grid_quality}
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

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


# --------------------------------------------------------------------------- #
#  Lettura stream
# --------------------------------------------------------------------------- #
class StreamWorker(QThread):
    frame_ready = Signal(QImage)
    status = Signal(str)

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self.url = url
        self._stop = False

    def stop(self):
        self._stop = True

    def _sleep(self, seconds: float):
        end = time.time() + seconds
        while not self._stop and time.time() < end:
            time.sleep(0.1)

    def run(self):
        params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 6000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 6000]
        while not self._stop:
            self.status.emit("Connessione…")
            try:
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, params)
            except Exception:
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                self.status.emit("Non raggiungibile – nuovo tentativo tra 5 s")
                self._sleep(5)
                continue
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            self.status.emit("")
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
                rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
                h, w, _ = rgb.shape
                qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
                self.frame_ready.emit(qimg)
            cap.release()
            if not self._stop:
                self.status.emit("Connessione persa – riconnessione…")
                self._sleep(2)


# --------------------------------------------------------------------------- #
#  Riquadro videocamera
# --------------------------------------------------------------------------- #
class CameraTile(QWidget):
    double_clicked = Signal(object)
    edit_requested = Signal(object)
    remove_requested = Signal(object)

    def __init__(self, cam: dict, parent=None):
        super().__init__(parent)
        self.cam = cam
        self.image: QImage | None = None
        self.status_text = "Connessione…"
        self.worker: StreamWorker | None = None
        self.current_stream = None
        self.setMinimumSize(160, 90)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    # stream -----------------------------------------------------------------
    def start(self, stream: str):
        if self.worker and self.current_stream == stream and self.worker.isRunning():
            return
        self.stop()
        self.current_stream = stream
        self.status_text = "Connessione…"
        self.worker = StreamWorker(rtsp_url(self.cam, stream))
        self.worker.frame_ready.connect(self._on_frame)
        self.worker.status.connect(self._on_status)
        self.worker.start()
        self.update()

    def stop(self):
        if self.worker:
            w = self.worker
            self.worker = None
            try:
                w.frame_ready.disconnect()
                w.status.disconnect()
            except Exception:
                pass
            w.stop()
            # non blocchiamo la UI: il thread termina da solo entro il timeout di lettura
            _orphans[:] = [o for o in _orphans if o.isRunning()]
            _orphans.append(w)

    def _on_frame(self, img: QImage):
        self.image = img
        self.update()

    def _on_status(self, text: str):
        self.status_text = text
        self.update()

    # interazione ------------------------------------------------------------
    def mouseDoubleClickEvent(self, e):
        self.double_clicked.emit(self)

    def _menu(self, pos):
        m = QMenu(self)
        a_full = m.addAction("Schermo intero / Torna alla griglia")
        a_snap = m.addAction("Salva istantanea")
        m.addSeparator()
        a_edit = m.addAction("Modifica…")
        a_del = m.addAction("Rimuovi")
        chosen = m.exec(self.mapToGlobal(pos))
        if chosen == a_full:
            self.double_clicked.emit(self)
        elif chosen == a_snap:
            self.snapshot()
        elif chosen == a_edit:
            self.edit_requested.emit(self)
        elif chosen == a_del:
            self.remove_requested.emit(self)

    def snapshot(self):
        if self.image is None:
            QMessageBox.information(self, APP_NAME, "Nessuna immagine disponibile.")
            return
        safe = re.sub(r"[^\w\- ]", "", self.cam.get("name", "cam")).strip() or "cam"
        path = snapshot_dir() / f"{safe}_{datetime.now():%Y%m%d_%H%M%S}.png"
        self.image.save(str(path))
        self.status_text = f"Istantanea salvata in {path.name}"
        self.update()
        if self.window():
            self.window().statusBar().showMessage(f"Istantanea salvata: {path}", 6000)

    # disegno ----------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(12, 12, 14))
        if self.image is not None:
            iw, ih = self.image.width(), self.image.height()
            scale = min(self.width() / iw, self.height() / ih)
            w, h = iw * scale, ih * scale
            target = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(target, self.image)

        # etichetta nome
        f = QFont(self.font())
        f.setPointSize(10)
        f.setBold(True)
        p.setFont(f)
        name = self.cam.get("name") or self.cam["ip"]
        label = f"{name}  ·  {'HD' if self.current_stream == 'stream1' else 'SD'}"
        fm = p.fontMetrics()
        bw = fm.horizontalAdvance(label) + 16
        p.fillRect(QRectF(8, self.height() - 30, bw, 22), QColor(0, 0, 0, 150))
        p.setPen(QColor(235, 235, 235))
        p.drawText(QRectF(8, self.height() - 30, bw, 22), Qt.AlignmentFlag.AlignCenter, label)

        if self.status_text:
            f.setBold(False)
            p.setFont(f)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(self.status_text) + 24
            r = QRectF((self.width() - tw) / 2, (self.height() - 28) / 2, tw, 28)
            p.fillRect(r, QColor(0, 0, 0, 170))
            p.setPen(QColor(255, 200, 80))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.status_text)

        # bordo sottile
        p.setPen(QColor(40, 40, 46))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()


_orphans: list[QThread] = []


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
        results: dict[str, str] = {}
        self.progress.emit("Ricerca ONVIF in corso…")
        for ip in ws_discovery():
            results[ip] = "ONVIF"
            self.found.emit(ip, "risponde a ONVIF")

        nets = set()
        for ip in local_ipv4s():
            nets.add(ipaddress.ip_network(f"{ip}/24", strict=False))
        hosts = [str(h) for n in nets for h in n.hosts() if str(h) not in results]
        self.progress.emit(f"Scansione porte RTSP su {len(hosts)} indirizzi…")

        def check(ip):
            if port_open(ip, 554):
                tapo = port_open(ip, 2020)
                return ip, "RTSP + ONVIF:2020 (probabile Tapo)" if tapo else "RTSP (porta 554)"
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=128) as ex:
            for r in ex.map(check, hosts):
                if r:
                    self.found.emit(*r)
        self.progress.emit("Ricerca completata.")
        self.done.emit()


# --------------------------------------------------------------------------- #
#  Finestre di dialogo
# --------------------------------------------------------------------------- #
class CameraDialog(QDialog):
    def __init__(self, parent=None, cam: dict | None = None, ip: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Videocamera" if cam else "Aggiungi videocamera")
        self.name = QLineEdit(cam.get("name", "") if cam else "")
        self.ip = QLineEdit(cam.get("ip", ip) if cam else ip)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(cam.get("port", 554) if cam else 554)
        self.user = QLineEdit(cam.get("user", "") if cam else "")
        self.pwd = QLineEdit(Config.get_password(cam) if cam else "")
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


class DiscoveryDialog(QDialog):
    def __init__(self, parent=None, known_ips=()):
        super().__init__(parent)
        self.setWindowTitle("Cerca videocamere nella rete")
        self.known = set(known_ips)
        self.list = QListWidget()
        self.info = QLabel("Avvio ricerca…")
        self.user = QLineEdit()
        self.pwd = QLineEdit()
        self.pwd.setEchoMode(QLineEdit.EchoMode.Password)
        form = QFormLayout()
        form.addRow("Utente (account videocamera)", self.user)
        form.addRow("Password", self.pwd)
        bb = QDialogButtonBox()
        self.add_btn = bb.addButton("Aggiungi selezionate", QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton("Chiudi", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.info)
        lay.addWidget(self.list)
        lay.addWidget(QLabel("Le stesse credenziali verranno usate per tutte le videocamere selezionate:"))
        lay.addLayout(form)
        lay.addWidget(bb)
        self.resize(480, 460)
        self._seen = set()
        self.worker = DiscoveryWorker(self)
        self.worker.progress.connect(self.info.setText)
        self.worker.found.connect(self._found)
        self.worker.start()

    def _found(self, ip, desc):
        if ip in self._seen:
            return
        self._seen.add(ip)
        already = ip in self.known
        item = QListWidgetItem(f"{ip}  —  {desc}{'  (già aggiunta)' if already else ''}")
        item.setData(Qt.ItemDataRole.UserRole, ip)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Unchecked if already else Qt.CheckState.Checked)
        self.list.addItem(item)

    def selected(self) -> list[str]:
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out


# --------------------------------------------------------------------------- #
#  Finestra principale
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TapoViewer – Videocamere della rete")
        self.resize(1280, 760)
        self.cfg = Config()
        self.tiles: list[CameraTile] = []
        self.single: CameraTile | None = None

        self.stack = QStackedWidget()
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(4, 4, 4, 4)
        self.grid.setSpacing(4)
        self.single_host = QWidget()
        self.single_lay = QVBoxLayout(self.single_host)
        self.single_lay.setContentsMargins(0, 0, 0, 0)
        self.empty = QLabel("Nessuna videocamera.\n\nUsa «Cerca in rete» oppure «Aggiungi» nella barra in alto.")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setStyleSheet("color: #aaa; font-size: 15px;")
        self.stack.addWidget(self.grid_host)
        self.stack.addWidget(self.single_host)
        self.stack.addWidget(self.empty)
        self.setCentralWidget(self.stack)
        self.setStyleSheet("QMainWindow, QStackedWidget { background: #0b0b0d; }"
                           "QStatusBar { background: #16161a; color: #cfcfd4; }")
        self.grid_host.setStyleSheet("background: #0b0b0d;")
        self.single_host.setStyleSheet("background: #0b0b0d;")

        tb = QToolBar("Principale")
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addAction(self._act("Cerca in rete", self.discover))
        tb.addAction(self._act("Aggiungi", self.add_camera))
        tb.addSeparator()
        tb.addWidget(QLabel(" Qualità griglia: "))
        self.quality = QComboBox()
        self.quality.addItem("SD (più leggero)", "stream2")
        self.quality.addItem("HD", "stream1")
        self.quality.setCurrentIndex(0 if self.cfg.grid_quality == "stream2" else 1)
        self.quality.currentIndexChanged.connect(self._quality_changed)
        tb.addWidget(self.quality)
        tb.addSeparator()
        tb.addAction(self._act("Griglia", self.show_grid, "Esc"))
        tb.addAction(self._act("Schermo intero", self.toggle_fullscreen, "F11"))
        tb.addAction(self._act("Istantanee", self._open_snapshots))

        self.statusBar().showMessage("Doppio clic su una videocamera per ingrandirla (in HD). "
                                     "Tasto destro per altre opzioni.")
        for cam in self.cfg.cameras:
            self._add_tile(cam)
        self._relayout()

    def _act(self, text, slot, shortcut=None):
        a = QAction(text, self)
        a.triggered.connect(slot)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        return a

    # tiles ------------------------------------------------------------------
    def _add_tile(self, cam):
        t = CameraTile(cam)
        t.double_clicked.connect(self.toggle_single)
        t.edit_requested.connect(self.edit_camera)
        t.remove_requested.connect(self.remove_camera)
        self.tiles.append(t)
        t.start(self.cfg.grid_quality)
        return t

    def _relayout(self):
        while self.grid.count():
            self.grid.takeAt(0)
        n = len(self.tiles)
        if n == 0:
            self.stack.setCurrentWidget(self.empty)
            return
        cols = math.ceil(math.sqrt(n))
        rows = math.ceil(n / cols)
        for i, t in enumerate(self.tiles):
            if t is self.single:
                continue
            t.setParent(self.grid_host)
            self.grid.addWidget(t, i // cols, i % cols)
            t.show()
        for c in range(cols):
            self.grid.setColumnStretch(c, 1)
        for r in range(rows):
            self.grid.setRowStretch(r, 1)
        if self.single is None:
            self.stack.setCurrentWidget(self.grid_host)

    def toggle_single(self, tile: CameraTile):
        if self.single is tile:
            self.show_grid()
            return
        if self.single is not None:
            self.show_grid()
        self.single = tile
        self.grid.removeWidget(tile)
        tile.setParent(self.single_host)
        self.single_lay.addWidget(tile)
        tile.show()
        # mettiamo in pausa le altre per liberare banda, e passiamo questa in HD
        for t in self.tiles:
            if t is not tile:
                t.stop()
        tile.start("stream1")
        self.stack.setCurrentWidget(self.single_host)

    def show_grid(self):
        if self.single is None:
            return
        tile = self.single
        self.single = None
        self.single_lay.removeWidget(tile)
        for t in self.tiles:
            t.start(self.cfg.grid_quality)
        self._relayout()

    # azioni -----------------------------------------------------------------
    def add_camera(self, ip=""):
        dlg = CameraDialog(self, ip=ip if isinstance(ip, str) else "")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cam, pwd = dlg.values()
        cam["id"] = str(uuid.uuid4())
        Config.set_password(cam, pwd)
        self.cfg.cameras.append(cam)
        self.cfg.save()
        self._add_tile(cam)
        self._relayout()

    def edit_camera(self, tile: CameraTile):
        dlg = CameraDialog(self, cam=tile.cam)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals, pwd = dlg.values()
        tile.cam.update(vals)
        Config.set_password(tile.cam, pwd)
        self.cfg.save()
        stream = tile.current_stream or self.cfg.grid_quality
        tile.stop()
        tile.start(stream)

    def remove_camera(self, tile: CameraTile):
        name = tile.cam.get("name") or tile.cam["ip"]
        if QMessageBox.question(self, APP_NAME, f"Rimuovere «{name}»?") != QMessageBox.StandardButton.Yes:
            return
        if self.single is tile:
            self.show_grid()
        tile.stop()
        self.tiles.remove(tile)
        self.cfg.cameras = [c for c in self.cfg.cameras if c["id"] != tile.cam["id"]]
        Config.delete_password(tile.cam)
        self.cfg.save()
        tile.setParent(None)
        tile.deleteLater()
        self._relayout()

    def discover(self):
        dlg = DiscoveryDialog(self, known_ips=[c["ip"] for c in self.cfg.cameras])
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        ips = dlg.selected()
        if not ips:
            return
        user, pwd = dlg.user.text().strip(), dlg.pwd.text()
        known = {c["ip"] for c in self.cfg.cameras}
        for ip in ips:
            if ip in known:
                continue
            cam = {"id": str(uuid.uuid4()), "name": f"Tapo {ip}", "ip": ip, "port": 554, "user": user}
            Config.set_password(cam, pwd)
            self.cfg.cameras.append(cam)
            self._add_tile(cam)
        self.cfg.save()
        if self.single:
            self.show_grid()
        self._relayout()

    def _quality_changed(self):
        self.cfg.grid_quality = self.quality.currentData()
        self.cfg.save()
        if self.single is None:
            for t in self.tiles:
                t.start(self.cfg.grid_quality)

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def _open_snapshots(self):
        path = str(snapshot_dir())
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606
        else:
            QMessageBox.information(self, APP_NAME, f"Istantanee in:\n{path}")

    def closeEvent(self, e):
        for t in self.tiles:
            t.stop()
        deadline = time.time() + 3
        for w in _orphans:
            w.wait(max(0, int((deadline - time.time()) * 1000)))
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
