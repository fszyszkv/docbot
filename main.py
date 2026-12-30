from __future__ import annotations

import atexit
import ctypes
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import winreg
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from ctypes import wintypes
from pathlib import Path

import requests
from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QPoint, QPointF,
    QPropertyAnimation, Qt, QTimer, QThread, Signal)
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QApplication, QGraphicsOpacityEffect, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from dotenv import load_dotenv

APP_NAME = "DocBot"
APP_DIR = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "WyszukiwarkaPlikow"
APP_DIR.mkdir(parents=True, exist_ok=True)
BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

API_URL = "https://api.inferway.ai/v1/chat/completions"
FALLBACK_MODEL = "qwen/qwen4-35b-a3b-uncensored"
MODEL = os.getenv("INFERWAY_MODEL", FALLBACK_MODEL).strip() or FALLBACK_MODEL
API_KEY = os.getenv("INFERWAY_API_KEY", "").strip()

_session = requests.Session()
_ai_expand_cache: dict[str, tuple[list, list]] = {}

LOCAL_MODEL_DEFAULT = r"D:\models\Qwen2.5-Coder-14B-Instruct-abliterated-Q4_K_M.gguf"
LOCAL_PORT = int(os.getenv("LOCAL_MODEL_PORT", "8099"))


def _find_llama_server():
    exe = shutil.which("llama-server") or shutil.which("llama-server.exe")
    if exe:
        return exe
    local = Path(os.getenv("LOCALAPPDATA", ""))
    links = local / "Microsoft" / "WinGet" / "Links" / "llama-server.exe"
    if links.is_file():
        return str(links)
    packages = local / "Microsoft" / "WinGet" / "Packages"
    if packages.is_dir():
        for cand in packages.glob("ggml.llamacpp_*/llama-server.exe"):
            return str(cand)
    return None


class LocalAI:
    """Runs llama.cpp's llama-server locally with a GGUF model (fast, offline).

    The server is started in the background when the window appears; the openai-compatible
    endpoint is then used for AI keyword expansion instead of the slow remote API.
    """

    def __init__(self):
        self.server_exe = _find_llama_server()
        self.model_path = Path(os.getenv("LOCAL_MODEL_PATH", LOCAL_MODEL_DEFAULT))
        self.port = LOCAL_PORT
        self.available = bool(self.server_exe and self.model_path.is_file())
        self.proc = None
        self._lock = threading.Lock()
        self._bg_started = False
        self._log = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def healthy(self) -> bool:
        if not self.available:
            return False
        try:
            return _session.get(self.url + "/health", timeout=1).status_code == 200
        except Exception:
            return False

    def _spawn(self):
        with self._lock:
            if self.healthy():
                return
            if self.proc is not None and self.proc.poll() is None:
                return
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                if self._log is None:
                    self._log = open(APP_DIR / "llama-server.log", "ab")
                self.proc = subprocess.Popen(
                    [
                        self.server_exe,
                        "-m", str(self.model_path),
                        "--host", "127.0.0.1",
                        "--port", str(self.port),
                        "-ngl", "99",
                        "-c", "4096",
                        "--no-webui",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=self._log,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
                atexit.register(self.stop)
            except OSError:
                self.proc = None
                self.available = False

    def ensure_started(self, timeout: float = 150.0) -> bool:
        if not self.available:
            return False
        if self.healthy():
            return True
        self._spawn()
        proc = self.proc
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.healthy():
                return True
            if proc is not None and proc.poll() is not None:
                with self._lock:
                    if self.proc is proc:
                        self.proc = None
                return False
            time.sleep(0.4)
        return False

    def start_background(self):
        if not self.available or self._bg_started:
            return
        self._bg_started = True
        if self.healthy():
            return
        threading.Thread(target=self.ensure_started, daemon=True).start()

    def stop(self):
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def chat(self, messages: list, max_tokens: int, temperature: float, timeout: int = 90) -> str:
        if not self.ensure_started():
            return ""
        try:
            response = _session.post(
                self.url + "/v1/chat/completions",
                json={
                    "model": "local",
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                },
                timeout=timeout,
            )
            response.raise_for_status()
            return (response.json()["choices"][0]["message"].get("content") or "").strip()
        except Exception:
            return ""


LOCAL_AI = LocalAI()


def ai_chat(messages: list, max_tokens: int, temperature: float, timeout: int) -> str:
    """Use the local GGUF model first (fast); fall back to the Inferway API key."""
    global MODEL
    local_text = LOCAL_AI.chat(messages, max_tokens, temperature, timeout=max(timeout, 90))
    if local_text:
        return local_text
    if not API_KEY:
        return ""
    models = [MODEL]
    if MODEL != FALLBACK_MODEL:
        models.append(FALLBACK_MODEL)
    for i, model in enumerate(models):
        response = _session.post(
            API_URL,
            headers={"Authorization": f"Bearer {API_KEY}"},
            json={
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "reasoning_effort": "none",
            },
            timeout=timeout,
        )
        if response.status_code == 402 and i < len(models) - 1:
            MODEL = models[i + 1]  # skip the unpaid model for the rest of the session
            continue
        response.raise_for_status()
        return (response.json()["choices"][0]["message"].get("content") or "").strip()
    return ""

# Search filenames (and file contents, locally only) across all local drives.
SKIP_DIRS = {"$Recycle.Bin", "System Volume Information", ".git", "node_modules", "__pycache__", ".venv", "venv", ".vscode", "AppData"}
INDEX_FILE = APP_DIR / "index.json"
INDEX_MAX_AGE = 6 * 3600  # seconds; index is rebuilt in the background when stale
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "DocBot"

TYPE_BADGES = {
    ".pdf": ("PDF", "#c0392b", "#fdecea"),
    ".doc": ("DOC", "#2b579a", "#eaf1fb"),
    ".docx": ("DOCX", "#2b579a", "#eaf1fb"),
    ".xls": ("XLS", "#1d6f42", "#e8f5ee"),
    ".xlsx": ("XLSX", "#1d6f42", "#e8f5ee"),
    ".ppt": ("PPT", "#d24726", "#fdeee9"),
    ".pptx": ("PPTX", "#d24726", "#fdeee9"),
    ".jpg": ("IMG", "#8e44ad", "#f4ecf7"),
    ".png": ("IMG", "#8e44ad", "#f4ecf7"),
    ".jpeg": ("IMG", "#8e44ad", "#f4ecf7"),
    ".txt": ("TXT", "#7f8c8d", "#f2f3f4"),
    ".zip": ("ZIP", "#e67e22", "#fdf2e3"),
    ".rar": ("RAR", "#e67e22", "#fdf2e3"),
}

TEXT_EXT = {".txt", ".md", ".csv", ".log", ".json", ".xml", ".html", ".htm", ".ini", ".yaml", ".yml"}
CONTENT_EXT = TEXT_EXT | {".pdf", ".docx"}

STOPWORDS = {
    "plik", "pliki", "pliku", "plików", "folder", "folderu", "foldery", "katalog",
    "katalogu", "szukaj", "znajdź", "poszukaj", "the", "and", "for", "with", "from",
}

_index: list = []  # loaded once per process; {"p": path, "n": name, "d": is_dir, "m": mtime}


def drive_roots():
    roots = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = Path(f"{letter}:\\")
        if drive.is_dir():
            roots.append(drive)
    return roots


def _walk_entries():
    for root in drive_roots():
        for base, dirs, files in os.walk(root, onerror=lambda _e: None):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
            for d in dirs:
                yield {"p": str(Path(base) / d), "n": d, "d": 1, "m": 0}
            for f in files:
                p = Path(base) / f
                try:
                    st = p.stat()
                except OSError:
                    continue
                yield {"p": str(p), "n": f, "d": 0, "m": st.st_mtime}


def build_index(progress=None):
    global _index
    entries = []
    last_report = 0
    for entry in _walk_entries():
        entries.append(entry)
        if progress and len(entries) - last_report >= 8000:
            last_report = len(entries)
            progress(len(entries))
        if len(entries) >= 600_000:
            break
    try:
        INDEX_FILE.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    _index = entries
    return entries


def load_index(progress=None) -> list:
    """Return the cached index, rebuilding it when missing or stale."""
    global _index
    if _index:
        return _index
    fresh = False
    try:
        age = time.time() - INDEX_FILE.stat().st_mtime
        if age < INDEX_MAX_AGE:
            _index = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
            return _index
    except (OSError, ValueError):
        pass
    build_index(progress)
    return _index


def local_keywords(query: str) -> list[str]:
    words = re.findall(r"[\wąćęłńóśźż]+", query, re.UNICODE)
    words = [w for w in words if len(w) > 2 and w.casefold() not in STOPWORDS]
    return list(dict.fromkeys(words))[:8] or [query.strip()[:24]]


def ai_expand(query: str):
    """Ask the model for Polish/English filename keywords and content keywords."""
    cache_key = query.strip().casefold()
    if cache_key in _ai_expand_cache:
        kw, ck = _ai_expand_cache[cache_key]
        return list(kw), list(ck)
    system = (
        "Jesteś asystentem wyszukiwania plików. Zwróć WYŁĄCZNIE JSON: "
        "{\"keywords\": [...], \"content\": [...]}. "
        "keywords: 4–10 krótkich słów z NAZWY pliku/folderu (PL i EN, bez ogólników). "
        "content: 3–8 słów ze ŚRODKA plików (np. faktura, NIP, VAT, kwota, invoice). Bez wyjaśnień."
    )
    try:
        text = ai_chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": query},
            ],
            max_tokens=350,
            temperature=0.1,
            timeout=25,
        )
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return [], []
        obj = json.loads(match.group(0))
        kw = [str(w).strip() for w in obj.get("keywords", []) if str(w).strip()][:10]
        ck = [str(w).lower().strip() for w in obj.get("content", []) if str(w).strip()][:8]
        if kw or ck:
            _ai_expand_cache[cache_key] = (kw, ck)
        return kw, ck
    except Exception:
        return [], []


def score_entries(entries: list, keywords: list[str], limit: int = 100):
    kw = [k.casefold() for k in keywords if k]
    scored = []
    for e in entries:
        name = e["n"].casefold()
        parent = Path(e["p"]).parent.name.casefold()
        s = 0
        for k in kw:
            if k in name:
                s += 4
            if k in parent:
                s += 2
        if s:
            scored.append((s, e))
    scored.sort(key=lambda pair: (pair[0], pair[1].get("m", 0)), reverse=True)
    return scored[:limit]


def content_candidates(entries: list, limit: int = 300):
    supported = []
    for e in entries:
        if e["d"]:
            continue
        path = Path(e["p"])
        if path.suffix.lower() in CONTENT_EXT:
            supported.append(e)
    supported.sort(key=lambda e: e.get("m", 0), reverse=True)
    return supported[:limit]


def pdf_text(path: Path, max_pages: int = 3) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:max_pages])
    except Exception:
        return ""


def docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
        return re.sub(r"<[^>]+>", " ", xml)
    except Exception:
        return ""


def file_has_terms(path: Path, terms: list[str]) -> bool:
    """Local content check: reads the file locally; nothing is sent anywhere."""
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            text = pdf_text(path)
        elif ext == ".docx":
            text = docx_text(path)
        elif ext in TEXT_EXT and path.stat().st_size < 4_000_000:
            text = path.read_bytes()[:400_000].decode("utf-8", errors="ignore")
        else:
            return False
    except OSError:
        return False
    lowered = text.casefold()
    return any(t in lowered for t in terms if len(t) >= 3)


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool):
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, f'"{Path(sys.executable).resolve()}" --startup')
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


class SearchWorker(QThread):
    status = Signal(str)
    progress = Signal(int)
    finished = Signal(str, list)

    def __init__(self, query: str):
        super().__init__()
        self.query = query

    def run(self):
        keywords, content_terms = [], []
        used_ai = False
        if API_KEY or LOCAL_AI.available:
            if LOCAL_AI.available and not LOCAL_AI.healthy():
                self.status.emit("Ładuję lokalny model AI…")
            else:
                self.status.emit("Analizuję zapytanie (AI)…")
            keywords, content_terms = ai_expand(self.query)
            used_ai = bool(keywords or content_terms)
        if not keywords:
            keywords = local_keywords(self.query)
        if not content_terms:
            content_terms = keywords

        self.status.emit("Skanuję dyski…")
        entries = load_index(progress=lambda n: self.progress.emit(n))

        self.status.emit("Dopasowuję pliki…")
        matches = score_entries(entries, keywords)

        # AI-search: inspect a bounded, recent set of supported files locally, even
        # when unrelated filename matches exist. Their contents never leave this PC.
        content_hits = []
        candidates = content_candidates(entries, limit=140)
        if content_terms and candidates:
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = {
                    pool.submit(file_has_terms, Path(e["p"]), content_terms): e
                    for e in candidates
                }
                for fut in as_completed(futures):
                    e = futures[fut]
                    try:
                        hit = fut.result()
                    except Exception:
                        hit = False
                    if hit:
                        content_hits.append((7, e))
                        parent = Path(e["p"]).parent
                        folder_entry = {"p": str(parent), "n": parent.name, "d": 1, "m": e.get("m", 0)}
                        content_hits.append((5, folder_entry))
                        if len(content_hits) >= 40:
                            for pending in futures:
                                pending.cancel()
                            break
        matches = sorted(matches + content_hits, key=lambda pair: (pair[0], pair[1].get("m", 0)), reverse=True)

        if not matches:
            self.finished.emit("Nie znalazłem nic pasującego. Spróbuj inaczej opisać, czego szukasz.", [])
            return

        results = matches[:60]
        note = f"Znaleziono {len(results)} wyników" + (" (AI)" if used_ai else "") + "."
        self.finished.emit(note, results)

    def summarize(self, results) -> str:
        listing = [
            {"typ": "folder" if e["d"] else "plik", "nazwa": Path(e["p"]).name, "folder": str(Path(e["p"]).parent)}
            for _s, e in results[:25]
        ]
        system = (
            "Jesteś asystentem wyszukiwania plików. Otrzymujesz zapytanie użytkownika i listę "
            "kandydatów (tylko nazwy i foldery). Wskaż krótko, które najlepiej odpowiadają na zapytanie. "
            "Odpowiedz po polsku, jedno–dwa zdania, bez pełnych ścieżek i bez formatowania Markdown. "
            "Nigdy nie sugeruj, że czytałeś zawartość plików — znasz tylko ich nazwy."
        )
        user = f"Zapytanie: {self.query}\nKandydaci: {listing}"
        try:
            note = ai_chat(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=500,
                temperature=0.2,
                timeout=30,
            )
            return note or "Oto najlepsze dopasowania:"
        except Exception:
            return "Oto najlepsze dopasowania:"


def badge_for(suffix: str):
    return TYPE_BADGES.get(suffix.lower(), (suffix[1:4].upper() or "PLIK", "#6b7280", "#f3f4f6"))


class BotIcon(QWidget):
    """Static, all-blue robot with white eyes."""

    def __init__(self):
        super().__init__()
        self._thinking = False

    def set_thinking(self, on: bool):
        # The icon is static by design — kept as a no-op for existing callers.
        self._thinking = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        blue = QColor("#3b82f6")
        white = QColor("#ffffff")
        w, h = self.width(), self.height()
        s = min(w, h) / 64.0
        cx = w / 2
        cy = h / 2

        # antenna
        p.setPen(QPen(blue, 2.8 * s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(cx, cy - 16 * s), QPointF(cx, cy - 12 * s))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(blue)
        p.drawEllipse(QPointF(cx, cy - 18.5 * s), 3.0 * s, 3.0 * s)

        # head (solid blue)
        p.setBrush(blue)
        p.drawRoundedRect(cx - 17 * s, cy - 12 * s, 34 * s, 24 * s, 8 * s, 8 * s)

        # eyes (white, static)
        p.setBrush(white)
        p.drawEllipse(QPointF(cx - 6.5 * s, cy - 1 * s), 3.1 * s, 3.1 * s)
        p.drawEllipse(QPointF(cx + 6.5 * s, cy - 1 * s), 3.1 * s, 3.1 * s)

        # mouth (white)
        p.setPen(QPen(white, 2.2 * s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(cx - 5 * s, cy + 6.5 * s), QPointF(cx + 5 * s, cy + 6.5 * s))

        # body (solid blue)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(blue)
        p.drawRoundedRect(cx - 12 * s, cy + 14 * s, 24 * s, 14 * s, 6 * s, 6 * s)
        p.end()


class ResultRow(QWidget):
    """One row: type badge, file name, muted date underneath."""

    def __init__(self, modified: float, path: Path):
        super().__init__()
        self.path = str(path)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 7, 4, 7)
        layout.setSpacing(11)

        is_dir = path.is_dir()
        label_text, fg, bg = ("DIR", "#2563eb", "#eaf1fb") if is_dir else badge_for(path.suffix)
        badge = QLabel(label_text)
        badge.setFixedWidth(44)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"background:{bg};color:{fg};font-size:9px;font-weight:600;"
            "border-radius:4px;padding:3px 0;"
        )
        layout.addWidget(badge)

        column = QVBoxLayout()
        column.setSpacing(2)
        name = QLabel(path.name)
        name.setStyleSheet("font-size:13px;color:#1f2328;")
        date_text = time.strftime("%d.%m.%Y", time.localtime(modified)) if modified else ""
        date = QLabel(date_text + ("  ·  " if date_text else "") + str(path.parent))
        date.setStyleSheet("font-size:11px;color:#9a9fa5;")
        column.addWidget(name)
        column.addWidget(date)
        layout.addLayout(column, 1)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setFixedSize(680, 560)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("""
            QMainWindow { background:transparent; }
            QWidget { background:#ffffff; color:#1f2328;
                      font-family:'Segoe UI'; font-size:13px; }
            QWidget#root { background:#ffffff; border:1.5px solid #dbe3f0;
                           border-radius:26px; }
            QLineEdit { border:1.5px solid #e4e7ec; border-radius:24px;
                        padding:13px 20px; font-size:15px; background:#fbfbfc; }
            QLineEdit:focus { border-color:#3b82f6; background:#ffffff; }
            QScrollArea { border:0; background:transparent; }
            QLabel { background:transparent; }
            QLabel#brand { font-size:20px; font-weight:700; color:#111827;
                           letter-spacing:1px; }
            QLabel#note { color:#8a8f95; font-size:12px; }
            QPushButton#autostart { background:#ffffff; border:1.5px solid #3b82f6;
                         border-radius:18px; color:#3b82f6;
                         font-size:12px; font-weight:600; }
            QPushButton#autostart:hover { background:#eff6ff; border-color:#2563eb;
                         color:#2563eb; }
            QPushButton#autostart:checked { background:#ffffff; border:1.5px solid #2563eb;
                         color:#2563eb; }
        """)

        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(30, 20, 30, 18)
        layout.setSpacing(8)

        layout.addStretch(1)

        self.bot = BotIcon()
        self.bot.setFixedSize(88, 88)
        icon_row = QHBoxLayout()
        icon_row.addStretch()
        icon_row.addWidget(self.bot)
        icon_row.addStretch()
        layout.addLayout(icon_row)

        brand = QLabel(APP_NAME)
        brand.setObjectName("brand")
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(brand)
        layout.addSpacing(4)

        self.input = QLineEdit()
        self.input.setPlaceholderText("Wyszukaj plik..")
        self.input.setFixedHeight(50)
        self.input.returnPressed.connect(self.search)
        layout.addWidget(self.input)

        self.results = QWidget()
        results_layout = QVBoxLayout(self.results)
        results_layout.setContentsMargins(0, 8, 0, 0)
        results_layout.setSpacing(2)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        inner = QWidget()
        inner.setStyleSheet("background:transparent;")
        self.rows = QVBoxLayout(inner)
        self.rows.setContentsMargins(4, 2, 4, 2)
        self.rows.setSpacing(2)
        self.rows.addStretch(1)
        self.scroll.setWidget(inner)
        results_layout.addWidget(self.scroll)
        self.results.setVisible(False)
        layout.addWidget(self.results, 1)

        self.note = QLabel("")
        self.note.setObjectName("note")
        self.note.setWordWrap(True)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.note)

        layout.addSpacing(4)
        bottom = QHBoxLayout()
        bottom.addStretch()
        self.autostart_btn = QPushButton()
        self.autostart_btn.setObjectName("autostart")
        self.autostart_btn.setFixedSize(230, 36)
        self.autostart_btn.setToolTip("Uruchamiaj przy starcie komputera")
        self.autostart_btn.setCheckable(True)
        self.autostart_btn.setChecked(autostart_enabled())
        self.autostart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_autostart_text(self.autostart_btn.isChecked())
        self.autostart_btn.toggled.connect(self._update_autostart_text)
        self.autostart_btn.toggled.connect(set_autostart)
        bottom.addWidget(self.autostart_btn)
        bottom.addStretch()
        layout.addLayout(bottom)

        layout.addStretch(1)

        QShortcut(QKeySequence("Esc"), self).activated.connect(self.close)
        self.worker = None
        self._dots = 0
        self._dots_timer = QTimer(self)
        self._dots_timer.setInterval(350)
        self._dots_timer.timeout.connect(self._tick_dots)

    def _update_autostart_text(self, checked: bool):
        self.autostart_btn.setText(("✓  " if checked else "") + "Uruchamiaj przy starcie")

    def _tick_dots(self):
        self._dots = (self._dots + 1) % 4
        self.note.setText("Szukam" + "." * self._dots)

    def search(self):
        query = self.input.text().strip()
        if not query:
            return
        self.results.setVisible(True)
        self.note.setText("Szukam")
        self._dots_timer.start()
        self.bot.set_thinking(True)
        self.clear_rows()
        self.worker = SearchWorker(query)
        self.worker.status.connect(lambda s: self.note.setText(s))
        self.worker.progress.connect(lambda n: self.note.setText(f"Buduję indeks plików… {n}"))
        self.worker.finished.connect(self.show_results)
        self.worker.start()

    def clear_rows(self):
        while self.rows.count() > 1:
            item = self.rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def show_results(self, note: str, files: list):
        self._dots_timer.stop()
        self.bot.set_thinking(False)
        self.note.setText(note)
        self.clear_rows()
        for idx, (modified, entry) in enumerate(files):
            path = Path(entry["p"])
            row = ResultRow(entry.get("m", 0), path)
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.mouseDoubleClickEvent = lambda _e, p=str(path): os.startfile(p)
            self.rows.insertWidget(self.rows.count() - 1, row)
            self._animate_row(row, idx)
        if not files:
            empty = QLabel("Nic nie znaleziono. Spróbuj inaczej opisać, czego szukasz.")
            empty.setStyleSheet("color:#9a9fa5;padding:10px 2px;")
            self.rows.insertWidget(0, empty)

    def _animate_row(self, row, idx: int):
        effect = QGraphicsOpacityEffect(row)
        row.setGraphicsEffect(effect)
        effect.setOpacity(0.0)
        final = row.pos()
        row.move(final + QPoint(0, 16))
        fade = QPropertyAnimation(effect, b"opacity", row)
        fade.setDuration(260)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        slide = QPropertyAnimation(row, b"pos", row)
        slide.setDuration(280)
        slide.setStartValue(final + QPoint(0, 16))
        slide.setEndValue(final)
        slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
        slide.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _center_pos(self) -> QPoint:
        cursor = self.cursor().pos()
        screen = QApplication.screenAt(cursor) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        return QPoint(
            area.x() + (area.width() - self.width()) // 2,
            area.y() + (area.height() - self.height()) // 2,
        )

    def bring_up(self):
        """Show the window with a slide-in from the bottom (F6 / app launch)."""
        LOCAL_AI.start_background()
        target = self._center_pos()
        start = QPoint(target.x(), target.y() + 90)
        if not self.isVisible():
            self.move(start)
            self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(340)
        anim.setStartValue(start)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)


class HotkeyThread(QThread):
    triggered = Signal()

    def run(self):
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(None, 1, 0, 0x75):  # F6
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                self.triggered.emit()
        user32.UnregisterHotKey(None, 1)


def main():
    app = QApplication([])
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    window = Window()
    hotkeys = HotkeyThread()
    hotkeys.triggered.connect(window.bring_up)
    hotkeys.start()

    try:
        # Started at login (autostart): keep running in the background without a window.
        if "--startup" in sys.argv:
            app.exec()
            return

        window.bring_up()  # also warms up the local AI model in the background
        app.exec()
    finally:
        LOCAL_AI.stop()


if __name__ == "__main__":
    main()
