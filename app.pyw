# -*- coding: utf-8 -*-
"""
VolCuts - одно окно вместо кучи .bat файлов.
Запуск: двойной клик по "Запуск.bat". Всё, что программа раньше спрашивала в чёрном окне,
теперь выбирается здесь, а сама нарезка работает в фоне (лог виден внизу окна).
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

if sys.stdout is None:                      # pythonw: консоли нет
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

APP_DIR = Path(__file__).resolve().parent
os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import i18n                                   # перевод интерфейса: русский / English
i18n.install_tk(tk, messagebox, ttk)
tr = i18n.tr

IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0
NEW_CONSOLE = 0x00000010 if IS_WIN else 0
CLIPPER_SCRIPT = str(APP_DIR / "clipper.py")
SETTINGS_FILE = APP_DIR / "gui_settings.json"
ERROR_FILE = APP_DIR / "app_error.txt"

# ---------------------------------------------------------------- тема
DONATE_URL = ""   # ссылка на DonationAlerts (например https://www.donationalerts.com/r/ваш_ник). Пусто = ссылка не показывается
BG = "#0b0c0f"
SIDE = "#0b0c0f"
CARD = "#0f1115"
CARD2 = "#181b22"
INPUT = "#15181e"
BORDER = "#1c1f27"
TEXT = "#e8eaf0"
MUTED = "#6f7686"
ACCENT = "#8b5cf6"
ACCENT_H = "#9d78f8"
ACCENT_SOFT = "#221b3d"      # выбранный пункт: приглушённый акцент
ACCENT_TEXT = "#c4b0ff"
SEL_BG = "#14171d"           # выбранный пункт меню
OK = "#34d399"
WARN = "#f5b454"
DANGER = "#f87171"
DANGER_BG = "#2a1a1f"
FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI Semibold", 10)
FONT_H = ("Segoe UI Semibold", 18)
FONT_S = ("Segoe UI", 9)
FONT_MONO = ("Consolas", 9)

try:
    import clipper                          # нужен numpy; если не установлен - покажем кнопку установки
    CLIPPER_ERR = None
except Exception as _e:                     # noqa
    clipper = None
    CLIPPER_ERR = str(_e)

PIP_PACKAGES = ["numpy", "opencv-python", "faster-whisper", "yt-dlp", "streamlink", "chat-downloader"]
GPU_PACKAGES = ["nvidia-cublas-cu12", "nvidia-cudnn-cu12"]


# ---------------------------------------------------------------- мелочи
def python_exe():
    exe = sys.executable or "python"
    base = os.path.basename(exe).lower()
    if base == "pythonw.exe":
        cand = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.exists(cand):
            return cand
    return exe


def load_settings():
    try:
        return json.load(open(SETTINGS_FILE, encoding="utf-8"))
    except Exception:
        return {}


def save_settings(d):
    try:
        json.dump(d, open(SETTINGS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass


def _mk(p):
    Path(p).mkdir(exist_ok=True)
    return p


def open_path(p):
    p = str(p)
    try:
        os.makedirs(p, exist_ok=True) if not os.path.splitext(p)[1] else None
        if IS_WIN:
            os.startfile(p)                 # noqa
        else:
            subprocess.Popen(["xdg-open", p])
    except Exception:
        pass


def build_command(kind, v):
    """Команда запуска clipper.py из значений окна. kind: live | vod | chop."""
    a = ["-u", CLIPPER_SCRIPT, kind]
    if kind == "subs":
        return [python_exe()] + a + [v["source"], "--profile", v["profile"], "--pos", v.get("pos", "low")] + (
            ["--watch"] if v.get("watch") else [])
    if kind == "live":
        a += [v["channel"]]
    else:
        a += [v["source"]]
    a += ["--profile", v["profile"]]
    if kind in ("live", "vod") and v.get("nosubs"):
        a += ["--no-subs"]
    if v.get("balls"):
        a += ["--balls"]
    if kind == "chop" and v.get("subs"):
        a += ["--subs"]
    if kind in ("live", "vod"):
        a += ["--insert" if v.get("insert") else "--no-insert"]
        if v.get("insert"):
            a += ["--insert-mode", v.get("insert_mode", "пауза")]
    if kind == "vod" and v.get("near"):
        a += ["--near"]
    if kind == "vod" and str(v.get("top", "")).strip().isdigit():
        a += ["--top", str(int(v["top"]))]
    if kind == "chop":
        a += ["--insert" if v.get("insert", True) else "--no-insert"]
        a += ["--mode", v.get("mode", "пауза")]
        if str(v.get("len", "")).strip().isdigit():
            a += ["--len", str(int(v["len"]))]
        if str(v.get("every", "")).strip().isdigit():
            a += ["--every", str(int(v["every"]))]
        if v.get("fit"):
            a += ["--fit"]
    return [python_exe()] + a


def short_src(src):
    src = str(src).strip().strip('"')
    if src.startswith("http"):
        return src.replace("https://", "").replace("www.", "")[-46:]
    return Path(src).name[-46:]


def sticker_key(key):
    if clipper is None:
        return key
    if key == clipper.BUILTIN:
        return "5opka"
    if key == clipper.AUTO_KEY:
        return "авто"
    return key


def sticker_pack(key):
    if clipper is None or key == clipper.AUTO_KEY:
        return None
    return "5opka" if key == clipper.BUILTIN else key


# ---------------------------------------------------------------- запуск процесса
class Runner:
    def __init__(self):
        self.proc = None
        self.q = queue.Queue()
        self.stopped = False
        self.started = 0.0

    @property
    def busy(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, argv):
        self.stopped = False
        self.started = time.time()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", VOLCUTS_LANG=i18n.LANG)
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                  cwd=str(APP_DIR), env=env, encoding="utf-8", errors="replace", bufsize=1)
        if IS_WIN:
            kw["creationflags"] = NO_WINDOW
        self.proc = subprocess.Popen(argv, **kw)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self.q.put(("line", line.rstrip("\r\n")))
        except Exception:
            pass
        rc = proc.wait()
        self.q.put(("done", rc))

    def stop(self):
        if not self.busy:
            return
        self.stopped = True
        try:
            if IS_WIN:
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                               creationflags=NO_WINDOW, capture_output=True)
            else:
                self.proc.terminate()
        except Exception:
            pass


# ---------------------------------------------------------------- виджеты
def _bg(w, default=BG):
    try:
        return w.cget("bg") or default
    except Exception:
        return default


class RoundButton(tk.Canvas):
    STYLES = {
        "primary": (ACCENT, ACCENT_H, "#ffffff"),
        "ghost": (CARD2, "#222630", TEXT),
        "danger": (DANGER_BG, DANGER, "#ffffff"),
    }

    def __init__(self, master, text, command=None, kind="primary", width=190, height=38, bg=None):
        super().__init__(master, width=width, height=height, bg=bg or _bg(master), highlightthickness=0, bd=0,
                         cursor="hand2")
        self.text, self.command, self.kind, self.w, self.h = text, command, kind, width, height
        self.enabled, self.hover = True, False
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._click)
        self._draw()

    def _set_hover(self, v):
        self.hover = v
        self._draw()

    def _click(self, e):
        if self.enabled and self.command:
            self.command()

    def set_enabled(self, v):
        self.enabled = v
        self.configure(cursor="hand2" if v else "arrow")
        self._draw()

    def set_text(self, t):
        self.text = t
        self._draw()

    def _draw(self):
        normal, hover, fg = self.STYLES[self.kind]
        fill = (hover if self.hover else normal) if self.enabled else CARD2
        color = fg if self.enabled else MUTED
        self.delete("all")
        x1, y1, x2, y2, r = 1, 1, self.w - 1, self.h - 1, 8
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
               x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        edge = BORDER if (self.kind == "ghost" and self.enabled) else fill
        self.create_polygon(pts, smooth=True, fill=fill, outline=edge)
        self.create_text(self.w // 2, self.h // 2, text=self.text, fill=color, font=FONT_B)


class Card(tk.Frame):
    def __init__(self, master, title=None, hint=None):
        super().__init__(master, bg=CARD, highlightthickness=1, highlightbackground=BORDER, bd=0)
        self.body = tk.Frame(self, bg=CARD)
        self.body.pack(fill="x", padx=22, pady=18)
        if title:
            tk.Label(self.body, text=title, bg=CARD, fg=TEXT, font=FONT_B, anchor="w").pack(fill="x")
        if hint:
            tk.Label(self.body, text=hint, bg=CARD, fg=MUTED, font=FONT_S, anchor="w", justify="left",
                     wraplength=640).pack(fill="x", pady=(2, 0))


def make_entry(parent, var, width=None):
    box = tk.Frame(parent, bg=CARD)
    e = tk.Entry(box, textvariable=var, bg=INPUT, fg=TEXT, insertbackground=TEXT, relief="flat", bd=0,
                 font=FONT, highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                 disabledbackground=INPUT)
    if width:
        e.configure(width=width)
        e.pack(side="left", ipady=8, ipadx=6)
    else:
        e.pack(fill="x", ipady=8, ipadx=6)
    return box, e


def field_label(parent, text):
    tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=FONT_S, anchor="w").pack(fill="x", pady=(12, 4))


class Chip(tk.Label):
    def __init__(self, master, text, selected=False, on_change=None):
        super().__init__(master, text=text, font=FONT, cursor="hand2", padx=12, pady=6)
        self.selected, self.on_change = selected, on_change
        self.bind("<Button-1>", self._toggle)
        self._paint()

    def _toggle(self, e=None):
        self.selected = not self.selected
        self._paint()
        if self.on_change:
            self.on_change()

    def _paint(self):
        if self.selected:
            self.configure(bg=ACCENT_SOFT, fg=ACCENT_TEXT)
        else:
            self.configure(bg=CARD2, fg=MUTED)


class Segmented(tk.Frame):
    """Переключатель из нескольких вариантов (выбран ровно один)."""

    def __init__(self, master, options, var):
        super().__init__(master, bg=CARD)
        self.var, self.items = var, []
        for value, label in options:
            lb = tk.Label(self, text=label, font=FONT, cursor="hand2", padx=14, pady=8)
            lb.pack(side="left", padx=(0, 6))
            lb.bind("<Button-1>", lambda e, v=value: self.var.set(v))
            self.items.append((value, lb))
        self.var.trace_add("write", lambda *a: self._paint())
        self._paint()

    def _paint(self):
        for value, lb in self.items:
            if self.var.get() == value:
                lb.configure(bg=ACCENT_SOFT, fg=ACCENT_TEXT)
            else:
                lb.configure(bg=CARD2, fg=MUTED)


class Check(tk.Frame):
    """Галочка: маленький квадрат с акцентом и подпись."""

    def __init__(self, master, text, var):
        super().__init__(master, bg=_bg(master, CARD), cursor="hand2")
        self.base, self.var = text, var
        self.box = tk.Canvas(self, width=16, height=16, bg=_bg(master, CARD), highlightthickness=0, bd=0, cursor="hand2")
        self.box.pack(side="left", padx=(0, 10), pady=3)
        self.lb = tk.Label(self, text=text, font=FONT, cursor="hand2", anchor="w", bg=_bg(master, CARD))
        self.lb.pack(side="left", fill="x", expand=True)
        for w in (self, self.box, self.lb):
            w.bind("<Button-1>", lambda e: self.var.set(not self.var.get()))
        self.var.trace_add("write", lambda *a: self._paint())
        self._paint()

    def _paint(self):
        on = self.var.get()
        self.box.delete("all")
        if on:
            self.box.create_rectangle(1, 1, 15, 15, fill=ACCENT, outline=ACCENT)
            self.box.create_line(4, 8, 7, 11, 12, 5, fill="#ffffff", width=2)
        else:
            self.box.create_rectangle(1, 1, 15, 15, fill=_bg(self.master, CARD), outline="#3a3f4c", width=1)
        self.lb.configure(fg=(TEXT if on else MUTED))


class Collapse(tk.Frame):
    """Свёрнутый блок «Дополнительно»: нажал заголовок - раскрылся. Нужен, чтобы на главных страницах не было каши."""

    def __init__(self, master, title, opened=False):
        super().__init__(master, bg=_bg(master, CARD))
        self.title, self.opened = title, opened
        self.head = tk.Label(self, bg=_bg(master, CARD), fg=MUTED, font=FONT, anchor="w", cursor="hand2")
        self.head.pack(fill="x", pady=(14, 0))
        self.head.bind("<Button-1>", lambda e: self.toggle())
        self.head.bind("<Enter>", lambda e: self.head.configure(fg=TEXT))
        self.head.bind("<Leave>", lambda e: self.head.configure(fg=MUTED))
        self.body = tk.Frame(self, bg=_bg(master, CARD))
        self._paint()

    def toggle(self):
        self.opened = not self.opened
        self._paint()

    def _paint(self):
        self.head.configure(text=("▾  " if self.opened else "▸  ") + self.title)
        if self.opened:
            self.body.pack(fill="x")
        else:
            self.body.pack_forget()


def setup_ttk(root):
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    st.configure("Dark.TCombobox", fieldbackground=INPUT, background=CARD2, foreground=TEXT,
                 arrowcolor=TEXT, bordercolor=BORDER, lightcolor=INPUT, darkcolor=INPUT,
                 selectbackground=INPUT, selectforeground=TEXT, padding=8)
    st.map("Dark.TCombobox", fieldbackground=[("readonly", INPUT)], foreground=[("readonly", TEXT)],
           selectbackground=[("readonly", INPUT)], selectforeground=[("readonly", TEXT)],
           background=[("active", CARD2)])
    st.configure("Dark.Vertical.TScrollbar", troughcolor=INPUT, background=CARD2, bordercolor=INPUT,
                 arrowcolor=MUTED, lightcolor=CARD2, darkcolor=CARD2)
    root.option_add("*TCombobox*Listbox.background", INPUT)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_SOFT)
    root.option_add("*TCombobox*Listbox.selectForeground", ACCENT_TEXT)
    root.option_add("*TCombobox*Listbox.font", FONT)


# ---------------------------------------------------------------- выбор стримера и мемов
class ProfileBlock(tk.Frame):
    """Профиль стримера + группы мемов (то, что раньше спрашивалось в чёрном окне)."""

    def __init__(self, master, app, key="profile"):
        super().__init__(master, bg=CARD)
        self.app, self.key = app, key
        field_label(self, "Стример (профиль)")
        self.var = tk.StringVar()
        self.combo = ttk.Combobox(self, textvariable=self.var, state="readonly", style="Dark.TCombobox", font=FONT)
        self.combo.pack(fill="x")
        self.combo.bind("<<ComboboxSelected>>", lambda e: self.rebuild_chips())
        field_label(self, "Мемы-картинки вместо матов (нажимай, чтобы включить или выключить)")
        self.chips_box = tk.Frame(self, bg=CARD)
        self.chips_box.pack(fill="x")
        self.chips = []
        self.keys, self.labels = [], []
        self.refresh()

    def refresh(self):
        opts = []
        if clipper is not None:
            _reset_profiles()
            opts = [(clipper.BUILTIN, "5opka (встроенный)")]
            opts += [(n, n) for n in clipper.custom_profile_names()]
            opts += [(clipper.AUTO_KEY, "Автоопределение (для стримера с лицом на вебке)")]
        self.keys = [k for k, _ in opts]
        self.labels = [l for _, l in opts]
        self.combo.configure(values=self.labels)
        want = self.app.settings.get(self.key) or (clipper.BUILTIN if clipper else "")
        if want not in self.keys and self.keys:
            want = self.keys[0]
        if want in self.keys:
            self.var.set(self.labels[self.keys.index(want)])
        self.rebuild_chips()

    def profile_key(self, channel=None):
        try:
            return self.keys[self.labels.index(self.var.get())]
        except Exception:
            return self.keys[0] if self.keys else ""

    def select_key(self, key):
        if key in self.keys:
            self.var.set(self.labels[self.keys.index(key)])
            self.rebuild_chips()

    def rebuild_chips(self):
        for c in self.chips:
            c.destroy()
        self.chips = []
        if clipper is None:
            return
        key = self.profile_key()
        skey = sticker_key(key)
        groups = clipper.list_meme_groups(exclude=sticker_pack(key))
        saved = {g.lower() for g in clipper._pack_groups().get(skey.lower(), [])}
        for i, g in enumerate(groups):
            n = len(clipper._images_in(Path(clipper.STICKERS_DIR) / g))
            chip = Chip(self.chips_box, f"{g}  ·  {n}", selected=g.lower() in saved)
            chip.group = g
            chip.grid(row=i // 4, column=i % 4, padx=(0, 8), pady=(0, 8), sticky="w")
            self.chips.append(chip)
        if not groups:
            lb = tk.Label(self.chips_box, text="Групп мемов пока нет, создайте их во вкладке «Мемы и вставки».",
                          bg=CARD, fg=MUTED, font=FONT_S)
            lb.grid(row=0, column=0, sticky="w")
            self.chips.append(lb)

    def commit(self):
        """Запоминает выбор: профиль и группы мемов (как раньше в консольном меню)."""
        key = self.profile_key()
        self.app.settings[self.key] = key
        if clipper is not None:
            picked = [c.group for c in self.chips if getattr(c, "selected", False)]
            try:
                clipper.save_pack_groups(sticker_key(key), picked)
            except Exception:
                pass
        return key


def _reset_profiles():
    try:
        clipper._PROFILES["loaded"] = False
        clipper._PROFILES["scenes"] = []
    except Exception:
        pass


# ---------------------------------------------------------------- страницы
class Page(tk.Frame):
    title = ""
    subtitle = ""
    scrollable = False

    def __init__(self, master, app):
        super().__init__(master, bg=BG)
        self.app = app
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=44, pady=(30, 18))
        tk.Label(head, text=self.title, bg=BG, fg=TEXT, font=FONT_H, anchor="w").pack(fill="x")
        tk.Label(head, text=self.subtitle, bg=BG, fg=MUTED, font=FONT, anchor="w", justify="left",
                 wraplength=760).pack(fill="x", pady=(6, 0))
        if self.scrollable:
            self.scroll = ScrollFrame(self, active=lambda: self.app.pages.get(self.app.current) is self)
            self.scroll.pack(fill="both", expand=True, padx=(44, 16))
            self.body = self.scroll.inner
        else:
            self.body = tk.Frame(self, bg=BG)
            self.body.pack(fill="both", expand=True, padx=44)

    def on_show(self):
        pass


class SourceRow(tk.Frame):
    """Поле для ссылки/файла с кнопкой выбора файла."""

    def __init__(self, master, var, filetypes=True):
        super().__init__(master, bg=CARD)
        box, self.entry = make_entry(self, var)
        box.pack(side="left", fill="x", expand=True)
        if filetypes:
            RoundButton(self, "Файл...", kind="ghost", width=96, height=38, bg=CARD,
                        command=lambda: self._pick(var)).pack(side="left", padx=(10, 0))

    def _pick(self, var):
        p = filedialog.askopenfilename(title="Выберите видео",
                                       filetypes=[("Видео", "*.mp4 *.mkv *.mov *.webm *.avi *.m4v"), ("Все файлы", "*.*")])
        if p:
            var.set(p)


class InsertBlock(tk.Frame):
    """Галочка «со вставкой» и режим: вставка добавляется в каждый клип, отдельных файлов не будет."""

    def __init__(self, master, app, prefix):
        super().__init__(master, bg=CARD)
        self.app, self.prefix = app, prefix
        self.on = tk.BooleanVar(value=bool(app.settings.get(prefix + "_insert", False)))
        self.mode = tk.StringVar(value=app.settings.get(prefix + "_insert_mode", "пауза"))
        Check(self, "Добавить мою вставку в каждый клип (и с контекстом, и коротко)", self.on).pack(fill="x", pady=(12, 0))
        self.seg = Segmented(self, [("пауза", "Кадр замирает, играет вставка"),
                                    ("поверх", "Вставка по центру поверх видео")], self.mode)
        self.seg.pack(anchor="w", pady=(8, 0))
        tk.Label(self, text="Видео для вставок лежат в папке «вставки» (вкладка «Мемы и вставки»).", bg=CARD, fg=MUTED,
                 font=FONT_S, anchor="w").pack(fill="x", pady=(6, 0))

    def values(self):
        self.app.settings[self.prefix + "_insert"] = self.on.get()
        self.app.settings[self.prefix + "_insert_mode"] = self.mode.get()
        return {"insert": self.on.get(), "insert_mode": self.mode.get()}


class BallsBlock(tk.Frame):
    """Галочка «залипалка снизу» (шарик в кольцах): клип делится на части, а внизу крутится залипалка."""

    def __init__(self, master, app, prefix, hint=None):
        super().__init__(master, bg=CARD)
        self.app, self.prefix = app, prefix
        self.on = tk.BooleanVar(value=bool(app.settings.get(prefix + "_balls", False)))
        Check(self, "Залипалка снизу (шарик в кольцах) - чтобы не листали дальше", self.on).pack(fill="x", pady=(12, 0))
        tk.Label(self, text=hint or "Если в папке «залипалки» пусто, программа нарисует 15 разных сама (один раз, "
                 "минут 5-10). Без галочки клипы такие же, как раньше.", bg=CARD, fg=MUTED, font=FONT_S,
                 anchor="w", justify="left", wraplength=700).pack(fill="x", pady=(6, 0))

    def values(self):
        self.app.settings[self.prefix + "_balls"] = self.on.get()
        return {"balls": self.on.get()}


class ExtraChannels(tk.Frame):
    """Дополнительные каналы для Live: у каждого свой профиль."""

    def __init__(self, master, app, profile_block):
        super().__init__(master, bg=CARD)
        self.app, self.pb = app, profile_block
        self.rows = []
        self.box = tk.Frame(self, bg=CARD)
        self.box.pack(fill="x")
        RoundButton(self, "+  Добавить канал", kind="ghost", command=self.add_row, width=190, height=36, bg=CARD).pack(
            anchor="w", pady=(10, 0))
        for ch, key in app.settings.get("live_extra", []):
            self.add_row(ch, key)

    def add_row(self, ch="", key=None):
        row = tk.Frame(self.box, bg=CARD)
        row.pack(fill="x", pady=(8, 0))
        var = tk.StringVar(value=ch)
        box, _ = make_entry(row, var, width=22)
        box.pack(side="left")
        combo = ttk.Combobox(row, state="readonly", style="Dark.TCombobox", font=FONT, values=self.pb.labels, width=34)
        combo.pack(side="left", padx=(10, 0), ipady=2)
        pv = tk.StringVar()
        combo.configure(textvariable=pv)
        if key in self.pb.keys:
            pv.set(self.pb.labels[self.pb.keys.index(key)])
        elif self.pb.labels:
            pv.set(self.pb.labels[0])
        item = {"row": row, "ch": var, "pv": pv, "combo": combo}
        RoundButton(row, "Убрать", kind="ghost", command=lambda it=item: self.remove(it), width=90, height=36,
                    bg=CARD).pack(side="left", padx=(10, 0))
        self.rows.append(item)

    def remove(self, item):
        item["row"].destroy()
        self.rows.remove(item)

    def refresh(self):
        for it in self.rows:
            it["combo"].configure(values=self.pb.labels)

    def values(self):
        out = []
        for it in self.rows:
            ch = clean_channel(it["ch"].get())
            if not ch:
                continue
            try:
                key = self.pb.keys[self.pb.labels.index(it["pv"].get())]
            except ValueError:
                key = self.pb.keys[0] if self.pb.keys else ""
            out.append((ch, key))
        self.app.settings["live_extra"] = out
        return out


def clean_channel(text):
    return str(text).strip().replace("https://www.twitch.tv/", "").replace("https://twitch.tv/", "").strip("/ ").lower()


class LivePage(Page):
    scrollable = True
    title = "Live"
    subtitle = "Следит за эфиром и режет клипы сразу, пока идёт стрим. Остановить можно кнопкой «Стоп» внизу."

    def __init__(self, master, app):
        super().__init__(master, app)
        card = Card(self.body, "Канал на Twitch")
        card.pack(fill="x")
        last = (clipper.load_last().get("channel") if clipper else None) or (clipper.CHANNEL if clipper else "5opka")
        self.channel = tk.StringVar(value=app.settings.get("channel", last))
        box, _ = make_entry(card.body, self.channel)
        box.pack(fill="x", pady=(10, 0))
        self.profile = ProfileBlock(card.body, app)
        self.profile.pack(fill="x")
        adv = Collapse(card.body, "Дополнительные настройки")
        adv.pack(fill="x")
        self.nosubs = tk.BooleanVar(value=False)
        Check(adv.body, "Без субтитров", self.nosubs).pack(fill="x", pady=(10, 0))
        self.ins = InsertBlock(adv.body, app, "live")
        self.ins.pack(fill="x")
        self.balls = BallsBlock(adv.body, app, "live")
        self.balls.pack(fill="x")
        field_label(adv.body, "Следить ещё за каналами (у каждого свой стример-профиль)")
        self.extra = ExtraChannels(adv.body, app, self.profile)
        self.extra.pack(fill="x")
        self.params = ParamRows(adv.body, LIVE_GROUPS)
        self.params.pack(fill="x")
        tk.Label(card.body, text="Можно запускать заранее: если стрим ещё не идёт, программа сама дождётся его начала "
                 "и начнёт резать клипы, а после конца будет ждать следующий. Компьютер при этом не уснёт. "
                 "Окно программы должно оставаться открытым.", bg=CARD, fg=MUTED, font=FONT_S, anchor="w",
                 justify="left", wraplength=700).pack(fill="x", pady=(14, 0))
        brow = tk.Frame(self.body, bg=BG)
        brow.pack(anchor="w", pady=18)
        RoundButton(brow, "▶  Запустить Live", command=self.go, width=230).pack(side="left")
        RoundButton(brow, "✂  Сделать клип сейчас", kind="ghost", command=self.force_clip, width=270).pack(
            side="left", padx=(14, 0))
        tk.Label(self.body, text="Кнопка «Сделать клип сейчас» вырезает последние секунды эфира сразу, не дожидаясь "
                 "всплеска в чате. Работает, пока запущен Live и идёт стрим.", bg=BG, fg=MUTED, font=FONT_S,
                 anchor="w", justify="left", wraplength=700).pack(fill="x")
        self.live_channels = []

    def force_clip(self):
        if not (self.app.runner.busy and self.app.job_title.startswith("Live")):
            messagebox.showinfo("Сделать клип", "Сначала запустите Live. Кнопка работает, пока идёт запись эфира.")
            return
        d = APP_DIR / "work"
        d.mkdir(exist_ok=True)
        for c in (self.live_channels or [clean_channel(self.channel.get())]):
            try:
                (d / f"force_clip_{c.lower()}.flag").write_text("1", encoding="utf-8")
            except OSError as e:
                messagebox.showerror("Сделать клип", f"Не получилось: {e}")
                return
        self.app.log_line("Кнопка «Сделать клип сейчас» нажата. Если стрим идёт, клип будет примерно через полминуты.")

    def on_show(self):
        self.profile.refresh()
        self.extra.refresh()
        self.params.refresh()

    def go(self):
        if not self.params.apply():
            return
        ch = clean_channel(self.channel.get())
        if not ch:
            messagebox.showwarning("Live", "Впишите название канала, например 5opka.")
            return
        key = self.profile.commit()
        self.app.settings["channel"] = ch
        if clipper:
            try:
                clipper.save_last(channel=ch)
            except Exception:
                pass
        more = self.extra.values()
        title, target = f"Live: {ch}", ch
        if more:
            target = ",".join([f"{ch}={key}"] + [f"{c}={k}" for c, k in more])
            title = "Live: " + ", ".join([ch] + [c for c, _ in more])
        self.live_channels = [ch] + [c for c, _ in more]
        self.app.run_job(title, build_command("live", dict({"channel": target, "profile": key,
                                                           "nosubs": self.nosubs.get()}, **self.ins.values(), **self.balls.values())))


class VodPage(Page):
    scrollable = True
    title = "Запись стрима"
    subtitle = "Берёт готовую запись (ссылка на twitch.tv/videos/... или файл), находит самые яркие моменты и режет клипы."

    def __init__(self, master, app):
        super().__init__(master, app)
        card = Card(self.body, "Откуда брать")
        card.pack(fill="x")
        self.source = tk.StringVar(value=app.settings.get("vod_source", ""))
        field_label(card.body, "Ссылка на запись или файл")
        SourceRow(card.body, self.source).pack(fill="x")
        self.profile = ProfileBlock(card.body, app)
        self.profile.pack(fill="x")
        row = tk.Frame(card.body, bg=CARD)
        row.pack(fill="x")
        field_label(row, "Сколько клипов (пусто = как в настройках)")
        self.top = tk.StringVar(value=app.settings.get("vod_top", ""))
        box, _ = make_entry(row, self.top, width=8)
        box.pack(anchor="w")
        adv = Collapse(card.body, "Дополнительные настройки")
        adv.pack(fill="x")
        self.nosubs = tk.BooleanVar(value=False)
        Check(adv.body, "Без субтитров", self.nosubs).pack(fill="x", pady=(10, 0))
        self.ins = InsertBlock(adv.body, app, "vod")
        self.ins.pack(fill="x")
        self.near = tk.BooleanVar(value=bool(app.settings.get("vod_near", False)))
        Check(adv.body, "Ещё «почти клипы» в папку _почти (дополнительно, сверх выбранного числа)", self.near).pack(
            fill="x", pady=(12, 0))
        self.balls = BallsBlock(adv.body, app, "vod")
        self.balls.pack(fill="x")
        self.params = ParamRows(adv.body, VOD_GROUPS)
        self.params.pack(fill="x")
        btns = tk.Frame(self.body, bg=BG)
        btns.pack(anchor="w", pady=18)
        RoundButton(btns, "▶  Нарезать клипы", command=self.go, width=230).pack(side="left")
        RoundButton(btns, "+  В очередь", kind="ghost", command=lambda: self.go(queue=True), width=160).pack(
            side="left", padx=(12, 0))
        RoundButton(btns, "🔎  Разобрать чат", kind="ghost", command=self.chatstats, width=180).pack(
            side="left", padx=(12, 0))
        RoundButton(btns, "Папка с отчётами", kind="ghost", command=lambda: open_path(
            _mk(APP_DIR / "анализ_чата")), width=170).pack(side="left", padx=(12, 0))

    def chatstats(self):
        src = self.source.get().strip().strip('"')
        if not src:
            messagebox.showwarning("Разбор чата", "Вставьте ссылку на запись (или chat.json).")
            return
        self.app.submit("Разбор чата: " + short_src(src),
                        [python_exe(), "-u", CLIPPER_SCRIPT, "chatstats", src],
                        done_note="Отчёт лежит в папке «анализ_чата». Пришли файл Claude - программа уже выучила слова этого чата.")

    def on_show(self):
        self.profile.refresh()
        self.params.refresh()

    def go(self, queue=False):
        if not self.params.apply():
            return
        src = self.source.get().strip().strip('"')
        if not src:
            messagebox.showwarning("Запись стрима", "Вставьте ссылку на запись или выберите файл.")
            return
        key = self.profile.commit()
        self.app.settings.update({"vod_source": src, "vod_top": self.top.get(), "vod_near": self.near.get()})
        self.app.submit("Запись: " + short_src(src), build_command("vod", dict({
            "source": src, "profile": key, "top": self.top.get(), "nosubs": self.nosubs.get(),
            "near": self.near.get()}, **self.ins.values(),
            **self.balls.values())),
            queue=queue)


class ChopPage(Page):
    scrollable = True
    title = "Минутки"
    subtitle = "Длинное видео режется на куски по минуте в формате телефона, и каждые 30 секунд включается ваша вставка."

    def __init__(self, master, app):
        super().__init__(master, app)
        card = Card(self.body, "Видео")
        card.pack(fill="x")
        self.source = tk.StringVar(value=app.settings.get("chop_source", ""))
        field_label(card.body, "Ссылка (Twitch, YouTube...) или файл")
        SourceRow(card.body, self.source).pack(fill="x")
        self.profile = ProfileBlock(card.body, app)
        self.profile.pack(fill="x")
        tk.Label(card.body, text="Профиль нужен для ссылок Twitch. Для своих видео и других ссылок картинка делается "
                 "по центру с размытым фоном.", bg=CARD, fg=MUTED, font=FONT_S, anchor="w", justify="left",
                 wraplength=700).pack(fill="x")
        card2 = Card(self.body, "Как резать")
        card2.pack(fill="x", pady=(14, 0))
        self.insert = tk.BooleanVar(value=bool(app.settings.get("chop_insert", True)))
        Check(card2.body, "Добавлять мою вставку", self.insert).pack(fill="x", pady=(12, 0))
        field_label(card2.body, "Как включать вставку (если она включена)")
        self.mode = tk.StringVar(value=app.settings.get("chop_mode", "пауза"))
        Segmented(card2.body, [("пауза", "Кадр замирает, играет вставка"),
                               ("поверх", "Вставка по центру поверх видео")], self.mode).pack(anchor="w")
        row = tk.Frame(card2.body, bg=CARD)
        row.pack(fill="x")
        left = tk.Frame(row, bg=CARD)
        left.pack(side="left")
        field_label(left, "Длина куска, сек")
        self.len = tk.StringVar(value=app.settings.get("chop_len", "60"))
        box, _ = make_entry(left, self.len, width=8)
        box.pack(anchor="w")
        right = tk.Frame(row, bg=CARD)
        right.pack(side="left", padx=(30, 0))
        field_label(right, "Вставка каждые, сек")
        self.every = tk.StringVar(value=app.settings.get("chop_every", "30"))
        box, _ = make_entry(right, self.every, width=8)
        box.pack(anchor="w")
        self.fit = tk.BooleanVar(value=False)
        Check(card2.body, "Не искать раскладку: видео по центру с размытием сверху и снизу", self.fit).pack(
            fill="x", pady=(14, 0))
        self.subs = tk.BooleanVar(value=bool(app.settings.get("chop_subs", False)))
        Check(card2.body, "Субтитры на каждом куске (маты заменяются стикерами)", self.subs).pack(
            fill="x", pady=(14, 0))
        self.balls = BallsBlock(card2.body, app, "chop",
                                "Получится так: сверху лицо стримера (если программа найдёт вебку по профилю), "
                                "посередине всё видео, снизу залипалка. Для просмотра видео нужен профиль стримера "
                                "и не включена галочка «Не искать раскладку». Без вебки: видео сверху, залипалка снизу.")
        self.balls.pack(fill="x")
        btns = tk.Frame(self.body, bg=BG)
        btns.pack(anchor="w", pady=18)
        RoundButton(btns, "▶  Нарезать минутки", command=self.go, width=230).pack(side="left")
        RoundButton(btns, "+  В очередь", kind="ghost", command=lambda: self.go(queue=True), width=160).pack(
            side="left", padx=(12, 0))
        self.params = adv_card(self.body, CHOP_GROUPS)

    def on_show(self):
        self.profile.refresh()
        self.params.refresh()

    def save_subs(self):
        self.app.settings["chop_subs"] = self.subs.get()
        return self.subs.get()

    def go(self, queue=False):
        if not self.params.apply():
            return
        src = self.source.get().strip().strip('"')
        if not src:
            messagebox.showwarning("Минутки", "Вставьте ссылку или выберите файл.")
            return
        key = self.profile.commit()
        self.app.settings.update({"chop_source": src, "chop_mode": self.mode.get(), "chop_len": self.len.get(),
                                  "chop_insert": self.insert.get(),
                                  "chop_every": self.every.get()})
        self.app.submit("Минутки: " + short_src(src), build_command("chop", {
            "source": src, "profile": key, "mode": self.mode.get(), "len": self.len.get(), "insert": self.insert.get(),
            "every": self.every.get(), "fit": self.fit.get(), "subs": self.save_subs(), **self.balls.values()}), queue=queue)


class SubsPage(Page):
    scrollable = True
    title = "Субтитры"
    subtitle = "Субтитры на любое видео (файл или ссылка): с подсветкой слов и мемами вместо матов. Формат кадра не меняется."

    def __init__(self, master, app):
        super().__init__(master, app)
        card = Card(self.body, "Видео")
        card.pack(fill="x")
        self.source = tk.StringVar(value=app.settings.get("subs_source", ""))
        field_label(card.body, "Ссылка или файл")
        SourceRow(card.body, self.source).pack(fill="x")
        self.profile = ProfileBlock(card.body, app, key="subs_profile")
        self.profile.pack(fill="x")
        field_label(card.body, "Где показывать субтитры")
        self.pos = tk.StringVar(value=app.settings.get("subs_pos", "low"))
        Segmented(card.body, [("low", "Внизу"), ("mid", "По центру")], self.pos).pack(anchor="w")
        tk.Label(card.body, text="Готовое видео появится рядом с исходным файлом (с припиской _субтитры). "
                 "Для ссылки: в папке clips. Для длинных видео распознавание речи занимает много времени.",
                 bg=CARD, fg=MUTED, font=FONT_S, anchor="w", justify="left", wraplength=700).pack(fill="x", pady=(12, 0))
        btns = tk.Frame(self.body, bg=BG)
        btns.pack(anchor="w", pady=18)
        RoundButton(btns, "▶  Сделать субтитры", command=self.go, width=230).pack(side="left")
        RoundButton(btns, "+  В очередь", kind="ghost", command=lambda: self.go(queue=True), width=160).pack(
            side="left", padx=(12, 0))
        wc = Card(self.body, "Автоматически для папки (для Slay и любых скачанных клипов)",
                  "Скачиваете клипы из Twitch в эту папку, а программа сама добавляет субтитры к каждому новому. "
                  "Готовые лежат внутри, в подпапке «с_субтитрами». Ничего нажимать после запуска не нужно.")
        wc.pack(fill="x", pady=(8, 0))
        default_dir = str(APP_DIR / "клипы_для_субтитров")
        self.watch_dir = tk.StringVar(value=app.settings.get("subs_watch_dir", default_dir))
        field_label(wc.body, "Папка, куда вы скачиваете клипы")
        row = tk.Frame(wc.body, bg=CARD)
        row.pack(fill="x")
        box, _ = make_entry(row, self.watch_dir)
        box.pack(side="left", fill="x", expand=True)
        RoundButton(row, "Папка...", kind="ghost", width=110, height=38, bg=CARD, command=self.pick_dir).pack(
            side="left", padx=(10, 0))
        tk.Label(wc.body, text="Совет: выберите отдельную папку, а не общие «Загрузки», иначе субтитры получат "
                 "вообще все скачанные видео. Субтитры берут стикеры по выбранному выше стримеру.",
                 bg=CARD, fg=MUTED, font=FONT_S, anchor="w", justify="left", wraplength=700).pack(fill="x", pady=(10, 0))
        wb = tk.Frame(wc.body, bg=CARD)
        wb.pack(fill="x", pady=(14, 0))
        RoundButton(wb, "▶  Следить за папкой", command=self.watch, width=250, bg=CARD).pack(side="left")
        RoundButton(wb, "Открыть папку", kind="ghost", width=170, bg=CARD,
                    command=self.open_watch).pack(side="left", padx=(12, 0))
        self.params = adv_card(self.body, SUBS_GROUPS)

    def pick_dir(self):
        d = filedialog.askdirectory(title="Папка с клипами")
        if d:
            self.watch_dir.set(d)

    def open_watch(self):
        d = Path(self.watch_dir.get().strip().strip('"') or ".")
        d.mkdir(parents=True, exist_ok=True)
        open_path(d)

    def watch(self):
        d = self.watch_dir.get().strip().strip('"')
        if not d:
            messagebox.showwarning("Субтитры", "Выберите папку.")
            return
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Субтитры", f"Не получилось создать папку: {e}")
            return
        if not self.params.apply():
            return
        key = self.profile.commit()
        self.app.settings.update({"subs_watch_dir": d, "subs_pos": self.pos.get()})
        self.app.run_job("Субтитры: слежу за папкой", build_command("subs", {
            "source": d, "profile": key, "pos": self.pos.get(), "watch": True}))

    def on_show(self):
        self.profile.refresh()
        self.params.refresh()

    def go(self, queue=False):
        if not self.params.apply():
            return
        src = self.source.get().strip().strip('"')
        if not src:
            messagebox.showwarning("Субтитры", "Вставьте ссылку или выберите файл.")
            return
        key = self.profile.commit()
        self.app.settings.update({"subs_source": src, "subs_pos": self.pos.get()})
        self.app.submit("Субтитры: " + short_src(src), build_command("subs", {
            "source": src, "profile": key, "pos": self.pos.get()}), queue=queue)


class QueuePage(Page):
    title = "Очередь"
    subtitle = ("Поставьте несколько записей, ссылок или видео по очереди (кнопка «В очередь» на других вкладках), "
                "нажмите «Запустить очередь», и программа обработает их одну за другой, пока вас нет. "
                "Live в очередь не ставится: он работает без конца.")

    def __init__(self, master, app):
        super().__init__(master, app)
        bar = tk.Frame(self.body, bg=BG)
        bar.pack(fill="x", pady=(0, 12))
        self.start_btn = RoundButton(bar, "▶  Запустить очередь", command=app.start_queue, width=230)
        self.start_btn.pack(side="left")
        RoundButton(bar, "Очистить", kind="ghost", command=app.clear_queue, width=120).pack(side="left", padx=(12, 0))
        self.card = Card(self.body, "В очереди")
        self.card.pack(fill="x")
        self.box = tk.Frame(self.card.body, bg=CARD)
        self.box.pack(fill="x", pady=(8, 0))

    def on_show(self):
        for w in self.box.winfo_children():
            w.destroy()
        q = self.app.queue
        if not q:
            tk.Label(self.box, text="Пока пусто.", bg=CARD, fg=MUTED, font=FONT).pack(anchor="w")
        for i, job in enumerate(q):
            row = tk.Frame(self.box, bg=CARD)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=f"{i + 1}.  {job['title']}", bg=CARD, fg=TEXT, font=FONT, anchor="w").pack(
                side="left", fill="x", expand=True)
            RoundButton(row, "Убрать", kind="ghost", command=lambda n=i: self.app.remove_from_queue(n), width=90,
                        height=32, bg=CARD).pack(side="right")
        self.start_btn.set_text("▶  Продолжить очередь" if self.app.queue_paused else "▶  Запустить очередь")


class ClipsPage(Page):
    title = "Клипы"
    subtitle = "Просмотр и отбор готовых клипов: смотрите, удаляйте лишнее. Публикация в TikTok остаётся ручной."

    def __init__(self, master, app):
        super().__init__(master, app)
        card = Card(self.body, "Готовые клипы",
                    "Описание для TikTok начинайте с:  twitch: 5opka #5opka")
        card.pack(fill="x")
        row = tk.Frame(card.body, bg=CARD)
        row.pack(fill="x", pady=(14, 0))
        RoundButton(row, "Открыть просмотр и отбор", command=self.view, width=260, bg=CARD).pack(side="left")
        RoundButton(row, "Папка с клипами", kind="ghost", command=lambda: open_path(APP_DIR / "clips"),
                    width=190, bg=CARD).pack(side="left", padx=(12, 0))

        fix = Card(self.body, "Раскладка распозналась неверно?",
                   "Выберите кадр из клипа, обведите мышкой вебку (или стримера) - и программа запомнит эту сцену. "
                   "В следующих клипах она будет резать правильно.")
        fix.pack(fill="x", pady=(14, 0))
        field_label(fix.body, "Кадр (самые свежие сверху)")
        self.frame_var = tk.StringVar()
        self.frame_combo = ttk.Combobox(fix.body, textvariable=self.frame_var, state="readonly",
                                        style="Dark.TCombobox", font=FONT)
        self.frame_combo.pack(fill="x")
        field_label(fix.body, "Для какого стримера запомнить")
        self.prof_var = tk.StringVar()
        self.prof_combo = ttk.Combobox(fix.body, textvariable=self.prof_var, state="readonly",
                                       style="Dark.TCombobox", font=FONT)
        self.prof_combo.pack(fill="x")
        self.prof_keys = []
        frow = tk.Frame(fix.body, bg=CARD)
        frow.pack(fill="x", pady=(16, 0))
        RoundButton(frow, "Запомнить сцену", command=self.remember_scene, width=210, bg=CARD).pack(side="left")
        RoundButton(frow, "Папка с кадрами", kind="ghost", width=180, bg=CARD,
                    command=lambda: open_path(APP_DIR / "clips" / "_кадры")).pack(side="left", padx=(12, 0))

    def on_show(self):
        d = APP_DIR / "clips" / "_кадры"
        files = sorted(d.glob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True) if d.exists() else []
        self.frame_files = files
        self.frame_combo.configure(values=[f.stem for f in files])
        if files and self.frame_var.get() not in [f.stem for f in files]:
            self.frame_var.set(files[0].stem)
        opts = []
        if clipper is not None:
            _reset_profiles()
            opts = [(clipper.BUILTIN, "5opka (встроенный)")] + [(n, n) for n in clipper.custom_profile_names()]
        self.prof_keys = [k for k, _ in opts]
        self.prof_combo.configure(values=[l for _, l in opts])
        want = self.app.settings.get("profile") or (clipper.BUILTIN if clipper else "")
        if want not in self.prof_keys and self.prof_keys:
            want = self.prof_keys[0]
        if want in self.prof_keys:
            self.prof_var.set(opts[self.prof_keys.index(want)][1])

    def remember_scene(self):
        files = getattr(self, "frame_files", [])
        names = [f.stem for f in files]
        if self.frame_var.get() not in names:
            messagebox.showinfo("Запомнить сцену", "Кадров пока нет. Они появляются после первого сделанного клипа.")
            return
        img = files[names.index(self.frame_var.get())]
        labels = list(self.prof_combo.cget("values"))
        try:
            key = self.prof_keys[labels.index(self.prof_var.get())]
        except Exception:
            key = clipper.BUILTIN
        try:
            kw = dict(cwd=str(APP_DIR))
            if IS_WIN:
                kw["creationflags"] = NEW_CONSOLE
            subprocess.Popen([python_exe(), CLIPPER_SCRIPT, "scene", str(img), "--profile", key], **kw)
            messagebox.showinfo("Запомнить сцену", "Открылось чёрное окно. Ответьте на вопросы и обведите рамку "
                                "мышкой (потом Enter). Когда окно закроется, сцена запомнена.")
        except Exception as e:
            messagebox.showerror("Запомнить сцену", f"Не запустилось: {e}")

    def view(self):
        try:
            kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(APP_DIR))
            if IS_WIN:
                kw["creationflags"] = NO_WINDOW
            subprocess.Popen([python_exe(), CLIPPER_SCRIPT, "view"], **kw)
        except Exception as e:
            messagebox.showerror("Клипы", f"Не открылось: {e}")


class StreamersPage(Page):
    title = "Стримеры"
    subtitle = "Профиль учит программу, где у стримера вебка и чат в разных сценах. Свой профиль делается один раз."

    def __init__(self, master, app):
        super().__init__(master, app)
        self.list_card = Card(self.body, "Ваши профили")
        self.list_card.pack(fill="x")
        self.list_box = tk.Frame(self.list_card.body, bg=CARD)
        self.list_box.pack(fill="x", pady=(8, 0))
        card = Card(self.body, "Добавить нового стримера",
                    "Откроется отдельное чёрное окно: там нужно будет выбрать рамку вебки мышкой на кадре записи.")
        card.pack(fill="x", pady=(14, 0))
        field_label(card.body, "Название (например pugod)")
        self.name = tk.StringVar()
        box, _ = make_entry(card.body, self.name)
        box.pack(fill="x")
        field_label(card.body, "Ссылка на запись, где видны его сцены, или файл")
        self.src = tk.StringVar()
        SourceRow(card.body, self.src).pack(fill="x")
        RoundButton(card.body, "Создать профиль", command=self.create, width=200, bg=CARD).pack(anchor="w", pady=(16, 0))

    def on_show(self):
        for w in self.list_box.winfo_children():
            w.destroy()
        names = clipper.custom_profile_names() if clipper else []
        if not names:
            tk.Label(self.list_box, text="Своих профилей пока нет. Для 5opka всё встроено.", bg=CARD, fg=MUTED,
                     font=FONT).pack(anchor="w")
        for n in names:
            tk.Label(self.list_box, text="●  " + n, bg=CARD, fg=TEXT, font=FONT, anchor="w").pack(fill="x", pady=2)

    def create(self):
        name, src = self.name.get().strip(), self.src.get().strip().strip('"')
        if not name or not src:
            messagebox.showwarning("Новый стример", "Нужны название и ссылка (или файл).")
            return
        try:
            kw = dict(cwd=str(APP_DIR))
            if IS_WIN:
                kw["creationflags"] = NEW_CONSOLE
            subprocess.Popen([python_exe(), CLIPPER_SCRIPT, "profile", name, src], **kw)
            messagebox.showinfo("Новый стример", "Открылось чёрное окно. Когда профиль будет готов, вернитесь сюда: "
                                "он появится в списках сам.")
        except Exception as e:
            messagebox.showerror("Новый стример", f"Не запустилось: {e}")


class MemesPage(Page):
    title = "Мемы и вставки"
    subtitle = "Картинки, которые закрывают маты в субтитрах, и ваши видео для вставок в клипы."

    def __init__(self, master, app):
        super().__init__(master, app)
        card = Card(self.body, "Папки",
                    "Кладите картинки (png лучше всего) в папку нужной группы. Видео для вставок кладите в «вставки».")
        card.pack(fill="x")
        row = tk.Frame(card.body, bg=CARD)
        row.pack(fill="x", pady=(14, 0))
        RoundButton(row, "Папка со стикерами", kind="ghost", command=lambda: open_path(APP_DIR / "стикеры"),
                    width=210, bg=CARD).pack(side="left")
        RoundButton(row, "Папка со вставками", kind="ghost", command=lambda: open_path(APP_DIR / "вставки"),
                    width=210, bg=CARD).pack(side="left", padx=(12, 0))
        bl = Card(self.body, "Залипалки (шарик в кольцах)",
                  "Видео, которое крутится внизу клипа. Программа рисует их сама: каждое идёт 1-3 минуты и кончается, когда шарик вырвался, потом сразу начинается следующее. Включается галочкой "
                  "«Залипалка снизу» на вкладках Live, Запись стрима и Минутки. Ваши видео тоже можно положить в папку.")
        bl.pack(fill="x", pady=(14, 0))
        self.balls_info = tk.Label(bl.body, text="", bg=CARD, fg=MUTED, font=FONT_S, anchor="w")
        self.balls_info.pack(fill="x", pady=(10, 0))
        brow = tk.Frame(bl.body, bg=CARD)
        brow.pack(fill="x", pady=(10, 0))
        RoundButton(brow, "Нарисовать ещё 5", command=self.draw_balls, width=210, bg=CARD).pack(side="left")
        RoundButton(brow, "Папка с залипалками", kind="ghost", command=self.open_balls, width=220, bg=CARD).pack(
            side="left", padx=(12, 0))
        tg = Card(self.body, "Мемы из Telegram-канала",
                  "Выберите папку экспорта канала (в ней файл result.json и папка photos). Программа сама возьмёт самые "
                  "популярные картинки по реакциям, уменьшит их и положит в группу. Ничего никуда загружать не нужно.")
        tg.pack(fill="x", pady=(14, 0))
        field_label(tg.body, "Папка экспорта")
        self.tg_folder = tk.StringVar()
        row = tk.Frame(tg.body, bg=CARD)
        row.pack(fill="x")
        box, _ = make_entry(row, self.tg_folder)
        box.pack(side="left", fill="x", expand=True)
        RoundButton(row, "Папка...", kind="ghost", width=100, height=38, bg=CARD,
                    command=self.pick_tg).pack(side="left", padx=(10, 0))
        line = tk.Frame(tg.body, bg=CARD)
        line.pack(fill="x")
        a = tk.Frame(line, bg=CARD)
        a.pack(side="left", fill="x", expand=True)
        field_label(a, "Название группы")
        self.tg_group = tk.StringVar(value="5opka-мемы")
        box, _ = make_entry(a, self.tg_group)
        box.pack(fill="x")
        b = tk.Frame(line, bg=CARD)
        b.pack(side="left", padx=(20, 0))
        field_label(b, "Сколько картинок")
        self.tg_top = tk.StringVar(value="60")
        box, _ = make_entry(b, self.tg_top, width=8)
        box.pack()
        RoundButton(tg.body, "Взять мемы из экспорта", command=self.import_tg, width=250, bg=CARD).pack(
            anchor="w", pady=(16, 0))
        self.groups_card = Card(self.body, "Группы мемов")
        self.groups_card.pack(fill="x", pady=(14, 0))
        self.groups_box = tk.Frame(self.groups_card.body, bg=CARD)
        self.groups_box.pack(fill="x", pady=(8, 0))
        new = Card(self.body, "Новая группа")
        new.pack(fill="x", pady=(14, 0))
        field_label(new.body, "Название (например kaktus)")
        self.name = tk.StringVar()
        box, _ = make_entry(new.body, self.name)
        box.pack(fill="x")
        RoundButton(new.body, "Создать группу", command=self.create, width=190, bg=CARD).pack(anchor="w", pady=(14, 0))

    def draw_balls(self):
        self.app.submit("Рисую залипалки", [python_exe(), "-u", CLIPPER_SCRIPT, "balls", "--count", "5"])

    def open_balls(self):
        d = APP_DIR / "залипалки"
        d.mkdir(exist_ok=True)
        open_path(d)

    def on_show(self):
        d = APP_DIR / "залипалки"
        n = len([f for f in d.iterdir() if f.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")]) if d.is_dir() else 0
        self.balls_info.configure(text=f"Сейчас в папке: {n} видео" + ("" if n else " (при первом включении нарисуется само)"))
        for w in self.groups_box.winfo_children():
            w.destroy()
        if not clipper:
            return
        groups = clipper.list_meme_groups()
        if not groups:
            tk.Label(self.groups_box, text="Пока пусто.", bg=CARD, fg=MUTED, font=FONT).pack(anchor="w")
        for g in groups:
            n = len(clipper._images_in(Path(clipper.STICKERS_DIR) / g))
            tk.Label(self.groups_box, text=f"●  {g}   ·   {n} картинок", bg=CARD, fg=TEXT, font=FONT,
                     anchor="w").pack(fill="x", pady=2)

    def pick_tg(self):
        d = filedialog.askdirectory(title="Папка экспорта Telegram (где лежит result.json)")
        if d:
            self.tg_folder.set(d)

    def import_tg(self):
        folder = self.tg_folder.get().strip().strip('"')
        group = self.tg_group.get().strip() or "мемы"
        top = self.tg_top.get().strip()
        if not folder:
            messagebox.showwarning("Мемы", "Выберите папку экспорта Telegram.")
            return
        if not top.isdigit() or int(top) < 1:
            messagebox.showwarning("Мемы", "В поле «Сколько картинок» нужно целое число, например 60.")
            return
        self.app.run_job("Мемы из Telegram", [python_exe(), "-u", CLIPPER_SCRIPT, "tgmemes", folder,
                                              "--group", group, "--top", top],
                         done_note="Готово. Теперь группа появится в списках мемов у нужных стримеров. Лишние картинки можно удалить в папке.")

    def create(self):
        import re
        name = re.sub(r'[\\/:*?"<>|,=]+', "", self.name.get().strip())
        if not name or not clipper:
            return
        d = Path(clipper.STICKERS_DIR) / name
        d.mkdir(parents=True, exist_ok=True)
        f = d / "как пользоваться.txt"
        if not f.exists():
            f.write_text(clipper.README_PACK.format(name=name), encoding="utf-8")
        self.name.set("")
        self.on_show()
        open_path(d)


class ScrollFrame(tk.Frame):
    """Прокручиваемая область (колёсиком мыши)."""

    def __init__(self, master, active=None):
        super().__init__(master, bg=BG)
        self.active = active or (lambda: True)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.sb = ttk.Scrollbar(self, command=self.canvas.yview, style="Dark.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.sb.set)
        self.sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))
        self.canvas.bind_all("<MouseWheel>", self._wheel, add="+")

    def _wheel(self, e):
        if not self.active():
            return
        self.canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")


# (ключ, тип, название, подсказка, варианты)
PARAM_GROUPS = [
    ("Клипы: длина", [
        ("PRE_SECONDS", "int", "Сколько секунд ДО момента", "Чат реагирует с опозданием, поэтому берём с запасом перед пиком.", None),
        ("POST_SECONDS", "int", "Сколько секунд ПОСЛЕ момента", "Хвост после пика.", None),
        ("MIN_LEN", "int", "Клип не короче, сек", "", None),
        ("MAX_LEN", "int", "Клип не длиннее, сек", "", None),
    ]),
    ("Короткая версия (без долгого разгона)", [
        ("SHORT_ON", "bool", "Делать короткую версию", "Выключите, если нужен только вариант с контекстом.", None),
        ("SHORT_PRE", "int", "Сколько секунд ДО момента", "", None),
        ("SHORT_POST", "int", "Сколько секунд ПОСЛЕ момента", "", None),
        ("SHORT_MIN", "int", "Не короче, сек", "", None),
        ("SHORT_MAX", "int", "Не длиннее, сек", "", None),
    ]),
    ("Поиск моментов", [
        ("TOP_N", "int", "Сколько клипов вырезать из записи", "Для режима «Запись стрима».", None),
        ("MIN_GAP", "int", "Минимум секунд между клипами", "Чтобы не резать один и тот же момент дважды.", None),
        ("MIN_SCORE", "float", "Порог интересности (запись)", "Меньше число: клипов больше, но среди них больше слабых.", None),
        ("LIVE_MIN_SCORE", "float", "Порог интересности (Live)", "То же для эфира.", None),
        ("LIVE_COOLDOWN", "int", "Live: пауза после клипа, сек", "", None),
        ("NEAR_N", "int", "«Почти клипы»: сколько брать из записи", "Только если на вкладке «Запись стрима» включена галочка «Ещё почти клипы». Лежат в подпапке _почти.", None),
        ("LIVE_MAX_PER_HOUR", "int", "Live: не больше клипов в час", "Лимит против лишних клипов. Очень сильные моменты проходят и сверх лимита. 0 - без лимита.", None),
        ("LIVE_NEAR_PER_HOUR", "int", "Live: не больше «почти клипов» в час", "Работает, если включены «слабые моменты». 0 - без лимита.", None),
        ("NEAR_KEEP_DAYS", "int", "Папка _почти: удалять старше, дней", "Сама чистит только папку _почти. 0 - не чистить.", None),
        ("LIVE_TRACK_MAX", "int", "Live: следить за растущим моментом, сек", "Пока оценка растёт, программа ждёт самый пик и режет клип вокруг него (а не на первом всплеске). Больше: терпеливее.", None),
        ("LIVE_BASELINE_SEC", "int", "Live: за сколько секунд считать «обычный» уровень", "Меньше: быстрее привыкает к долгой высокой или низкой активности. Больше: помнит дольше. 300 = 5 минут.", None),
        ("LIVE_NEAR", "bool", "Live: слабые, но заметные моменты тоже резать", "Клипы идут в подпапку _почти, чтобы не смешиваться с лучшими.", None),
        ("USE_VIEWER_CLIPS", "bool", "Учитывать клипы, которые зрители сделали на Twitch", "Если зрители сами нарезали момент, это почти всегда хороший момент. Работает и в Live, и в записи.", None),
        ("LAUGH_AUDIO", "bool", "Ловить смех стримера по звуку", "Ритмичное «ха-ха-ха» добавляет очков моменту. Для стримеров-рассказчиков, где чат молчит. В записи звук разбирается заново (при уже скачанной записи - после удаления её папки в work).", None),
        ("LAUGH_WEIGHT", "float", "Сила смеха в оценке", "1.0 - обычно. Больше: смех важнее. Меньше: ложных срабатываний меньше.", None),
        ("LIVE_QUALITY", "choice", "Live: качество записи эфира", "Ниже качество: легче для компьютера.",
         [("best", "Лучшее"), ("1080p60", "1080p60"), ("720p60", "720p60"), ("480p", "480p")]),
    ]),
    ("Субтитры", [
        ("SUBTITLES", "bool", "Делать субтитры", "", None),
        ("LANGUAGE", "choice", "Язык речи на видео", "На каком языке говорит стример. «Сам» - программа определит язык по голосу (чуть медленнее).",
         [("ru", "Русский"), ("en", "English"), ("uk", "Українська"), ("auto", "Сам")]),
        ("WHISPER_MODEL", "choice", "Точность распознавания речи", "Больше модель: точнее, но медленнее.",
         [("tiny", "tiny"), ("base", "base"), ("small", "small"), ("medium", "medium"), ("large-v3", "large")]),
        ("SUB_UPPERCASE", "bool", "Заглавными буквами", "", None),
        ("CENSOR", "bool", "Цензура матов", "Оставляет первую и последнюю букву. Если есть картинки, маты закрываются ими.", None),
        ("SUB_SIZE", "int", "Размер шрифта", "Обычно 78.", None),
        ("STICKER_STRETCH", "bool", "Растягивать картинку точно под слово", "Выключите, если картинки выглядят искажёнными.", None),
    ]),
    ("Вставки", [
        ("INSERT_MAX_SEC", "int", "Вставка не дольше, сек", "Более длинная обрезается.", None),
        ("INSERT_GREEN_KEY", "choice", "Вырезать зелёный фон", "«Сам» значит: программа смотрит на углы видео.",
         [("auto", "Сам"), ("true", "Всегда"), ("false", "Никогда")]),
        ("INSERT_KEY_SIMILARITY", "float", "Сила вырезания зелёного", "0.1-0.35. Больше: вырезает сильнее.", None),
        ("INSERT_CENTER_WIDTH", "float", "Ширина вставки («поверх»)", "1.0 = во всю ширину кадра.", None),
        ("INSERT_DUCK", "float", "Громкость основного видео во время вставки («поверх»)", "0.2 = тише, 1.0 = не приглушать.", None),
    ]),
    ("Уведомления и порядок", [
        ("REVIEW_AFTER_VOD", "bool", "После записи открывать окно просмотра", "", None),
        ("NOTIFY_SOUND", "bool", "Сигнал, когда клипы готовы", "", None),
        ("TELEGRAM_TOKEN", "str", "Telegram: токен бота", "Необязательно. Чтобы получать сообщение «клип готов».", None),
        ("TELEGRAM_CHAT_ID", "str", "Telegram: ваш chat id", "Число. Если пусто, в Telegram ничего не шлётся.", None),
        ("DELETE_TEMP", "bool", "Удалять временные файлы после работы", "Освобождает место на диске.", None),
    ]),
]


PARAM_SPEC = {it[0]: it for _g, items in PARAM_GROUPS for it in items}


def user_settings():
    try:
        return json.load(open(APP_DIR / "settings.json", encoding="utf-8"))
    except Exception:
        return {}


def param_value(key):
    d = user_settings()
    if key in d:
        return d[key]
    defaults = clipper.SETTING_DEFAULTS if clipper else {}
    return defaults.get(key, "")


def choice_value(key, cur):
    if key == "INSERT_GREEN_KEY":
        return {True: "true", False: "false"}.get(cur, "auto") if not isinstance(cur, str) else cur
    return str(cur)


class ParamRows(tk.Frame):
    """Настройки прямо на странице: те же поля, что во вкладке «Параметры», но только нужные этой странице.
    Значения сохраняются сами при запуске (apply) или кнопкой «Сохранить»."""

    def __init__(self, master, groups):
        super().__init__(master, bg=CARD)
        self.vars, self.kinds, self.labels = {}, {}, {}
        for gi, (gtitle, keys) in enumerate(groups):
            tk.Label(self, text=gtitle, bg=CARD, fg=ACCENT_TEXT, font=FONT_B, anchor="w").pack(
                fill="x", pady=(18 if gi else 8, 0))
            tk.Frame(self, bg=BORDER, height=1).pack(fill="x", pady=(6, 0))
            for key in keys:
                spec = PARAM_SPEC.get(key)
                if not spec:
                    continue
                _k, kind, label, hint, opts = spec
                self.kinds[key], self.labels[key] = kind, label
                row = tk.Frame(self, bg=CARD)
                row.pack(fill="x", pady=(10, 0))
                left = tk.Frame(row, bg=CARD)
                left.pack(side="left", fill="x", expand=True)
                tk.Label(left, text=label, bg=CARD, fg=TEXT, font=FONT, anchor="w").pack(fill="x")
                if hint:
                    tk.Label(left, text=hint, bg=CARD, fg=MUTED, font=FONT_S, anchor="w", justify="left",
                             wraplength=420).pack(fill="x")
                right = tk.Frame(row, bg=CARD)
                right.pack(side="right", padx=(16, 0))
                cur = param_value(key)
                if kind == "bool":
                    var = tk.BooleanVar(value=bool(cur))
                    Check(right, "включено", var).pack()
                elif kind == "choice":
                    var = tk.StringVar(value=choice_value(key, cur))
                    Segmented(right, opts, var).pack()
                else:
                    var = tk.StringVar(value=str(cur))
                    box, _e = make_entry(right, var, width=(28 if key.startswith("TELEGRAM") else 9))
                    box.pack()
                self.vars[key] = var
        bar = tk.Frame(self, bg=CARD)
        bar.pack(fill="x", pady=(18, 0))
        RoundButton(bar, "Сохранить настройки", command=self.save_clicked, width=210, height=34, bg=CARD).pack(side="left")
        RoundButton(bar, "Стандартные", kind="ghost", command=self.reset, width=140, height=34, bg=CARD).pack(
            side="left", padx=(10, 0))
        self.note = tk.Label(bar, text="", bg=CARD, fg=OK, font=FONT_S)
        self.note.pack(side="left", padx=10)
        tk.Label(self, text="Настройки сохраняются сами, когда вы нажимаете запуск, и действуют для следующего запуска. "
                 "Все параметры сразу есть во вкладке «Параметры».", bg=CARD, fg=MUTED, font=FONT_S, anchor="w",
                 justify="left", wraplength=640).pack(fill="x", pady=(10, 0))

    def refresh(self):
        for key, var in self.vars.items():
            cur = param_value(key)
            kind = self.kinds[key]
            try:
                if kind == "bool":
                    var.set(bool(cur))
                elif kind == "choice":
                    var.set(choice_value(key, cur))
                else:
                    var.set(str(cur))
            except Exception:
                pass

    def collect(self):
        out = {}
        for key, var in self.vars.items():
            kind, v = self.kinds[key], var.get()
            if kind in ("int", "float"):
                try:
                    num = float(str(v).replace(",", ".").strip())
                except ValueError:
                    raise ValueError(f"В настройке «{self.labels[key]}» нужно число.")
                if num < 0:
                    raise ValueError(f"В настройке «{self.labels[key]}» число не может быть отрицательным.")
                v = int(num) if kind == "int" else num
            out[key] = v
        return out

    def apply(self):
        """Сохраняет свои настройки (остальные не трогает). True, если всё в порядке."""
        try:
            mine = self.collect()
        except ValueError as e:
            messagebox.showwarning("Настройки", str(e))
            return False
        data = user_settings()
        before = dict(data)
        defaults = clipper.SETTING_DEFAULTS if clipper else {}
        for k, v in mine.items():          # храним только то, что отличается от стандартного (новые версии смогут менять стандарт)
            same = (str(defaults.get(k)) == str(v)) or (defaults.get(k) == v)
            if same:
                data.pop(k, None)
            else:
                data[k] = v
        if data == before:
            return True
        try:
            json.dump(data, open(APP_DIR / "settings.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except OSError as e:
            messagebox.showerror("Настройки", f"Не сохранилось: {e}")
            return False
        return True

    def save_clicked(self):
        if self.apply():
            self.note.configure(text="Сохранено.")

    def reset(self):
        d = clipper.SETTING_DEFAULTS if clipper else {}
        data = user_settings()
        for key, var in self.vars.items():
            data.pop(key, None)
            val = d.get(key, "")
            kind = self.kinds[key]
            if kind == "bool":
                var.set(bool(val))
            elif kind == "choice":
                var.set(choice_value(key, val))
            else:
                var.set(str(val))
        try:
            json.dump(data, open(APP_DIR / "settings.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except OSError:
            pass
        self.note.configure(text="Вернул стандартные.")


SUB_KEYS = ["SUBTITLES", "LANGUAGE", "WHISPER_MODEL", "SUB_UPPERCASE", "CENSOR", "SUB_SIZE", "STICKER_STRETCH"]
INS_KEYS = ["INSERT_MAX_SEC", "INSERT_GREEN_KEY", "INSERT_KEY_SIMILARITY", "INSERT_CENTER_WIDTH", "INSERT_DUCK"]
LEN_KEYS = ["PRE_SECONDS", "POST_SECONDS", "MIN_LEN", "MAX_LEN", "SHORT_ON", "SHORT_PRE", "SHORT_POST", "SHORT_MIN", "SHORT_MAX"]
LIVE_GROUPS = [
    ("Когда резать клип", ["LIVE_MIN_SCORE", "LIVE_COOLDOWN", "LIVE_MAX_PER_HOUR", "LIVE_TRACK_MAX", "LIVE_BASELINE_SEC"]),
    ("Какие моменты считать", ["USE_VIEWER_CLIPS", "LAUGH_AUDIO", "LAUGH_WEIGHT", "LIVE_NEAR", "LIVE_NEAR_PER_HOUR", "NEAR_KEEP_DAYS"]),
    ("Длина клипа", LEN_KEYS),
    ("Субтитры", SUB_KEYS),
    ("Вставки", INS_KEYS),
    ("Запись эфира и уведомления", ["LIVE_QUALITY", "NOTIFY_SOUND", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"]),
]
VOD_GROUPS = [
    ("Сколько клипов и какие", ["TOP_N", "MIN_GAP", "MIN_SCORE", "NEAR_N", "USE_VIEWER_CLIPS", "LAUGH_AUDIO", "LAUGH_WEIGHT"]),
    ("Длина клипа", LEN_KEYS),
    ("Субтитры", SUB_KEYS),
    ("Вставки", INS_KEYS),
    ("После работы", ["REVIEW_AFTER_VOD", "NOTIFY_SOUND", "DELETE_TEMP", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"]),
]
CHOP_GROUPS = [("Вставки", INS_KEYS), ("Субтитры", SUB_KEYS), ("После работы", ["NOTIFY_SOUND", "DELETE_TEMP"])]
SUBS_GROUPS = [("Как выглядят субтитры", SUB_KEYS)]


def adv_card(parent, groups, opened=False):
    """Карточка «Дополнительные настройки ▸» для страницы. Возвращает ParamRows."""
    card = Card(parent)
    card.pack(fill="x", pady=(8, 0))
    col = Collapse(card.body, "Дополнительные настройки", opened)
    col.pack(fill="x")
    rows = ParamRows(col.body, groups)
    rows.pack(fill="x")
    return rows


class ParamsPage(Page):
    title = "Параметры"
    subtitle = "Все настройки программы в одном месте. Нажмите «Сохранить»: изменения применятся при следующем запуске."

    def __init__(self, master, app):
        super().__init__(master, app)
        bar = tk.Frame(self.body, bg=BG)
        bar.pack(fill="x", pady=(0, 10))
        RoundButton(bar, "Сохранить", command=self.save, width=170, height=38).pack(side="left")
        RoundButton(bar, "Сбросить всё", kind="ghost", command=self.reset, width=150, height=38).pack(side="left", padx=10)
        self.note = tk.Label(bar, text="", bg=BG, fg=OK, font=FONT_S)
        self.note.pack(side="left", padx=8)
        self.scroll = ScrollFrame(self.body, active=lambda: self.app.current == "params")
        self.scroll.pack(fill="both", expand=True)
        self.vars, self.kinds, self.labels = {}, {}, {}
        defaults = clipper.SETTING_DEFAULTS if clipper else {}
        for group, items in PARAM_GROUPS:
            card = Card(self.scroll.inner, group)
            card.pack(fill="x", pady=(0, 14), padx=(0, 10))
            for key, kind, label, hint, opts in items:
                self.kinds[key] = kind
                self.labels[key] = label
                row = tk.Frame(card.body, bg=CARD)
                row.pack(fill="x", pady=(12, 0))
                left = tk.Frame(row, bg=CARD)
                left.pack(side="left", fill="x", expand=True)
                tk.Label(left, text=label, bg=CARD, fg=TEXT, font=FONT, anchor="w").pack(fill="x")
                if hint:
                    tk.Label(left, text=hint, bg=CARD, fg=MUTED, font=FONT_S, anchor="w", justify="left",
                             wraplength=430).pack(fill="x")
                right = tk.Frame(row, bg=CARD)
                right.pack(side="right", padx=(16, 0))
                cur = self.current(key, defaults)
                if kind == "bool":
                    var = tk.BooleanVar(value=bool(cur))
                    Check(right, "включено", var).pack()
                elif kind == "choice":
                    var = tk.StringVar(value=self.choice_value(key, cur))
                    Segmented(right, opts, var).pack()
                else:
                    var = tk.StringVar(value=str(cur))
                    box, _ = make_entry(right, var, width=(28 if key.startswith("TELEGRAM") else 9))
                    box.pack()
                self.vars[key] = var

    def on_show(self):
        for key, var in self.vars.items():
            cur = param_value(key)
            kind = self.kinds[key]
            try:
                if kind == "bool":
                    var.set(bool(cur))
                elif kind == "choice":
                    var.set(choice_value(key, cur))
                else:
                    var.set(str(cur))
            except Exception:
                pass

    @staticmethod
    def choice_value(key, cur):
        if key == "INSERT_GREEN_KEY":
            return {True: "true", False: "false"}.get(cur, "auto")
        return str(cur)

    def current(self, key, defaults):
        """Значение, которое действует сейчас (с учётом уже сохранённых настроек)."""
        if clipper is None:
            return defaults.get(key, "")
        if key.startswith("SHORT_") and key != "SHORT_ON":
            return getattr(clipper, key, defaults.get(key, ""))
        return getattr(clipper, key, defaults.get(key, ""))

    def collect(self):
        out = {}
        for key, var in self.vars.items():
            kind = self.kinds[key]
            v = var.get()
            if kind in ("int", "float"):
                try:
                    num = float(str(v).replace(",", ".").strip())
                except ValueError:
                    raise ValueError(f"В поле «{self.labels[key]}» нужно число.")
                if num < 0:
                    raise ValueError(f"В поле «{self.labels[key]}» число не может быть отрицательным.")
                v = int(num) if kind == "int" else num
            out[key] = v
        return out

    def save(self):
        try:
            data = self.collect()
        except ValueError as e:
            messagebox.showwarning("Параметры", str(e))
            return
        try:
            json.dump(data, open(APP_DIR / "settings.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except OSError as e:
            messagebox.showerror("Параметры", f"Не сохранилось: {e}")
            return
        self.note.configure(text="Сохранено. Применится при следующем запуске.")

    def reset(self):
        if not messagebox.askyesno("Сбросить", "Вернуть все параметры к стандартным?"):
            return
        try:
            os.remove(APP_DIR / "settings.json")
        except OSError:
            pass
        d = clipper.SETTING_DEFAULTS if clipper else {}
        for key, var in self.vars.items():
            val = d.get(key, "")
            if self.kinds[key] == "bool":
                var.set(bool(val))
            elif self.kinds[key] == "choice":
                var.set(self.choice_value(key, val))
            else:
                var.set(str(val))
        self.note.configure(text="Сброшено к стандартным.")


class SettingsPage(Page):
    title = "Установка"
    subtitle = "Установка нужных программ и ускорение на видеокарте. Обычно нужно сделать один раз."

    def __init__(self, master, app):
        super().__init__(master, app)
        self.status_card = Card(self.body, "Что установлено")
        self.status_card.pack(fill="x")
        self.status_box = tk.Frame(self.status_card.body, bg=CARD)
        self.status_box.pack(fill="x", pady=(8, 0))
        card = Card(self.body, "Установка")
        card.pack(fill="x", pady=(14, 0))
        RoundButton(card.body, "Установить всё нужное", command=self.install, width=260, bg=CARD).pack(anchor="w")
        tk.Label(card.body, text="Ставит библиотеки Python (один раз, можно повторять для обновления).", bg=CARD,
                 fg=MUTED, font=FONT_S).pack(anchor="w", pady=(4, 12))
        RoundButton(card.body, "Ускорение на видеокарте NVIDIA", kind="ghost", command=self.gpu, width=300,
                    bg=CARD).pack(anchor="w")
        tk.Label(card.body, text="Около 1 ГБ. Субтитры будут считаться заметно быстрее. Без видеокарты NVIDIA не нужно.",
                 bg=CARD, fg=MUTED, font=FONT_S).pack(anchor="w", pady=(4, 12))
        RoundButton(card.body, "Поставить ffmpeg (winget)", kind="ghost", command=self.ffmpeg, width=300,
                    bg=CARD).pack(anchor="w")
        tk.Label(card.body, text="Нужен для видео. Если ffmpeg уже есть, пропустите.", bg=CARD, fg=MUTED,
                 font=FONT_S).pack(anchor="w", pady=(4, 12))
        RoundButton(card.body, "Открыть папку программы", kind="ghost", command=lambda: open_path(APP_DIR),
                    width=300, bg=CARD).pack(anchor="w")

    def on_show(self):
        for w in self.status_box.winfo_children():
            w.destroy()
        rows = [("Python", True, sys.version.split()[0]),
                ("Библиотеки программы", clipper is not None, "готово" if clipper else "не хватает: нажмите «Установить»")]
        ff = False
        if clipper is not None:
            try:
                ff = bool(shutil.which(clipper.FFMPEG) or os.path.exists(clipper.FFMPEG))
            except Exception:
                ff = False
        rows.append(("ffmpeg", ff, "найден" if ff else "не найден"))
        try:
            import importlib.util
            gpu = importlib.util.find_spec("nvidia") is not None
        except Exception:
            gpu = False
        rows.append(("Ускорение на видеокарте", gpu, "установлено" if gpu else "не установлено (необязательно)"))
        for name, ok, text in rows:
            r = tk.Frame(self.status_box, bg=CARD)
            r.pack(fill="x", pady=2)
            tk.Label(r, text="●", bg=CARD, fg=OK if ok else WARN, font=FONT).pack(side="left")
            tk.Label(r, text=f"  {name}:  {text}", bg=CARD, fg=TEXT, font=FONT).pack(side="left")

    def install(self):
        self.app.run_job("Установка библиотек", [python_exe(), "-m", "pip", "install", "--upgrade"] + PIP_PACKAGES,
                         done_note="Готово. Закройте программу и откройте её снова.")

    def gpu(self):
        self.app.run_job("Ускорение на видеокарте", [python_exe(), "-m", "pip", "install"] + GPU_PACKAGES,
                         done_note="Готово. Если в логе потом появится cublas или CUDA, ничего страшного: программа сама перейдёт на процессор.")

    def ffmpeg(self):
        self.app.run_job("Установка ffmpeg", ["winget", "install", "-e", "--id", "Gyan.FFmpeg",
                                              "--accept-source-agreements", "--accept-package-agreements"],
                         done_note="Готово. Закройте программу и откройте её снова.")


# ---------------------------------------------------------------- главное окно
PAGES = [
    ("live", "Live", LivePage),
    ("vod", "Запись стрима", VodPage),
    ("chop", "Минутки", ChopPage),
    ("subs", "Субтитры", SubsPage),
    ("queue", "Очередь", QueuePage),
    ("clips", "Клипы", ClipsPage),
    ("streamers", "Стримеры", StreamersPage),
    ("memes", "Мемы и вставки", MemesPage),
    ("params", "Параметры", ParamsPage),
    ("settings", "Установка", SettingsPage),
]


class App:
    def __init__(self, root):
        self.root = root
        self.settings = load_settings()
        self.runner = Runner()
        self.job_title = ""
        self.done_note = ""
        self.queue = [j for j in self.settings.get("queue", []) if isinstance(j, dict) and j.get("argv")]
        self.queue_running = False
        self.queue_paused = False
        self.live_states = {}
        self.pages, self.nav = {}, {}
        self.current = None
        root.title("VolCuts")
        root.geometry("1120x760")
        root.minsize(940, 640)
        root.configure(bg=BG)
        setup_ttk(root)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self.on_exception

        root.grid_columnconfigure(1, weight=1)
        root.grid_rowconfigure(0, weight=1)
        self.build_sidebar()
        main = tk.Frame(root, bg=BG)
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_rowconfigure(0, weight=1)
        main.grid_columnconfigure(0, weight=1)
        self.stack = tk.Frame(main, bg=BG)
        self.stack.grid(row=0, column=0, sticky="nsew")
        self.stack.grid_rowconfigure(0, weight=1)
        self.stack.grid_columnconfigure(0, weight=1)
        self.build_log(main)
        for key, label, cls in PAGES:
            p = cls(self.stack, self)
            p.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = p
        start = "live"
        if clipper is None:
            start = "settings"
        self.show(start)
        if clipper is None:
            self.log_line("Не хватает библиотек программы (" + str(CLIPPER_ERR)[:120] + ").", "err")
            self.log_line("Нажмите «Установить всё нужное» на этой странице, потом перезапустите программу.", "warn")
        self.poll()
        self.tick()

    # ---- боковое меню
    def build_sidebar(self):
        side = tk.Frame(self.root, bg=SIDE, width=196)
        side.grid(row=0, column=0, sticky="ns")
        side.pack_propagate(False)
        tk.Frame(self.root, bg=BORDER, width=1).grid(row=0, column=0, sticky="nse")
        logo = tk.Frame(side, bg=SIDE)
        logo.pack(fill="x", padx=24, pady=(30, 14))
        lg = tk.Frame(logo, bg=SIDE)
        lg.pack(anchor="w")
        tk.Label(lg, text="Vol", bg=SIDE, fg=TEXT, font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(lg, text="Cuts", bg=SIDE, fg=ACCENT_TEXT, font=("Segoe UI Semibold", 13)).pack(side="left")
        if DONATE_URL:
            dl = tk.Label(side, text="♥  Поддержать проект", bg=SIDE, fg=MUTED, font=FONT_S, cursor="hand2")
            dl.pack(side="bottom", anchor="w", padx=24, pady=22)
            dl.bind("<Button-1>", lambda e: __import__("webbrowser").open(DONATE_URL))
            dl.bind("<Enter>", lambda e: dl.configure(fg=ACCENT_TEXT))
            dl.bind("<Leave>", lambda e: dl.configure(fg=MUTED))
        sw = tk.Frame(side, bg=SIDE)
        sw.pack(side="bottom", anchor="w", padx=24, pady=(0, 6))
        for code, name in (("ru", "RU"), ("en", "EN")):
            on = (i18n.LANG == code)
            lb = tk.Label(sw, text=name, bg=SIDE, fg=(TEXT if on else MUTED), font=(FONT_B if on else FONT_S), cursor="hand2")
            lb.pack(side="left", padx=(0, 10))
            lb.bind("<Button-1>", lambda e, c=code: self.set_language(c))
        groups = {"live": "НАРЕЗКА", "clips": "БИБЛИОТЕКА", "params": "СИСТЕМА"}
        wrap = tk.Frame(side, bg=SIDE)
        wrap.pack(fill="x", padx=12)
        for key, label, _ in PAGES:
            if key in groups:
                tk.Label(wrap, text=groups[key], bg=SIDE, fg="#454b59", font=("Segoe UI Semibold", 8),
                         anchor="w").pack(fill="x", padx=12, pady=(14, 6))
            row = tk.Frame(wrap, bg=SIDE, cursor="hand2")
            row.pack(fill="x", pady=1)
            bar = tk.Frame(row, bg=SIDE, width=0)          # (раньше тут была цветная полоска; оставлено для совместимости)
            lb = tk.Label(row, text=label, bg=SIDE, fg=MUTED, font=FONT, anchor="w", padx=12, pady=8, cursor="hand2")
            lb.pack(side="left", fill="x", expand=True)
            for w in (row, lb):
                w.bind("<Button-1>", lambda e, k=key: self.show(k))
                w.bind("<Enter>", lambda e, k=key: self._nav_hover(k, True))
                w.bind("<Leave>", lambda e, k=key: self._nav_hover(k, False))
            self.nav[key] = (row, bar, lb)

    def set_language(self, code):
        if code == i18n.LANG:
            return
        if self.runner.busy:
            messagebox.showwarning("VolCuts", "Сейчас идёт работа. Дождитесь конца или нажмите «Стоп», потом смените язык.")
            return
        self.settings["lang"] = code
        save_settings(self.settings)
        try:
            subprocess.Popen([sys.executable, str(APP_DIR / "app.pyw")], cwd=str(APP_DIR))
        except OSError as e:
            messagebox.showerror("VolCuts", f"{e}")
            return
        self.root.destroy()

    def _nav_hover(self, key, on):
        if key == self.current:
            return
        row, bar, lb = self.nav[key]
        c = "#101217" if on else SIDE
        row.configure(bg=c)
        lb.configure(bg=c, fg=TEXT if on else MUTED)

    def show(self, key):
        for k, (row, bar, lb) in self.nav.items():
            sel = k == key
            row.configure(bg=SEL_BG if sel else SIDE)
            lb.configure(bg=SEL_BG if sel else SIDE, fg=TEXT if sel else MUTED)
        self.current = key
        page = self.pages[key]
        page.tkraise()
        page.on_show()

    # ---- лог
    def build_log(self, main):
        outer = tk.Frame(main, bg=BG)
        outer.grid(row=1, column=0, sticky="ew")
        tk.Frame(outer, bg=BORDER, height=1).pack(fill="x")
        box = tk.Frame(outer, bg=BG)
        box.pack(fill="x", padx=44, pady=(10, 16))
        head = tk.Frame(box, bg=BG)
        head.pack(fill="x", pady=(0, 8))
        self.dot = tk.Label(head, text="●", bg=BG, fg=MUTED, font=FONT_S)
        self.dot.pack(side="left")
        self.status = tk.Label(head, text="  Ничего не запущено", bg=BG, fg=TEXT, font=FONT_B)
        self.status.pack(side="left")
        self.timer = tk.Label(head, text="", bg=BG, fg=MUTED, font=FONT_S)
        self.timer.pack(side="left", padx=10)
        self.stop_btn = RoundButton(head, "■  Стоп", kind="danger", command=self.stop, width=84, height=30, bg=BG)
        self.stop_btn.pack(side="right")
        self.stop_btn.set_enabled(False)
        RoundButton(head, "Очистить", kind="ghost", command=self.clear_log, width=84, height=30, bg=BG).pack(
            side="right", padx=(0, 8))
        wrap = tk.Frame(box, bg=INPUT)
        wrap.pack(fill="x")
        self.text = tk.Text(wrap, height=8, bg=INPUT, fg="#9aa1b1", font=FONT_MONO, relief="flat", bd=0, wrap="word",
                            highlightthickness=0, padx=10, pady=8, state="disabled", insertbackground=TEXT)
        sb = ttk.Scrollbar(wrap, command=self.text.yview, style="Dark.Vertical.TScrollbar")
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("err", foreground=DANGER)
        self.text.tag_configure("ok", foreground=OK)
        self.text.tag_configure("warn", foreground=WARN)
        self.text.tag_configure("head", foreground=ACCENT_TEXT)

    def log_line(self, s, tag=None):
        low = s.lower()
        if tag is None:
            if any(w in low for w in ("traceback", "ошибка", "error", "не удалось", "не получилось", "failed", "could not", "did not")):
                tag = "err"
            elif any(w in low for w in ("готов", "сохран", "клип готов", "сделал", "ready", "saved", "done:")):
                tag = "ok"
        self.text.configure(state="normal")
        self.text.insert("end", s + "\n", tag or ())
        try:
            lines = int(float(self.text.index("end-1c").split(".")[0]))
            if lines > 3000:
                self.text.delete("1.0", f"{lines - 2500}.0")
        except Exception:
            pass
        self.text.see("end")
        self.text.configure(state="disabled")

    def clear_log(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    # ---- очередь задач
    def save_queue(self):
        self.settings["queue"] = self.queue
        save_settings(self.settings)
        pg = self.pages.get("queue")
        if pg is not None:
            pg.on_show()

    def submit(self, title, argv, queue=False, done_note=""):
        """Запустить сразу или поставить в очередь."""
        if not queue:
            self.run_job(title, argv, done_note)
            return
        self.queue.append({"title": title, "argv": argv, "note": done_note})
        self.save_queue()
        n = len(self.queue)
        self.log_line(f"+ В очередь: {title}  (всего в очереди: {n}). Запустить: вкладка «Очередь».", "head")

    def remove_from_queue(self, i):
        if 0 <= i < len(self.queue):
            del self.queue[i]
            self.save_queue()

    def clear_queue(self):
        self.queue = []
        self.queue_paused = False
        self.save_queue()

    def start_queue(self):
        if self.runner.busy:
            messagebox.showinfo("Очередь", f"Сейчас идёт: {self.job_title}.\nОчередь начнётся, когда оно закончится "
                                "(или нажмите «Стоп»).")
            return
        if not self.queue:
            messagebox.showinfo("Очередь", "Очередь пуста.")
            return
        self.queue_running, self.queue_paused = True, False
        self.next_in_queue()

    def next_in_queue(self):
        if not self.queue_running or self.runner.busy:
            return
        if not self.queue:
            self.queue_running = False
            self.log_line("Очередь закончилась.", "ok")
            self.set_status(False, "  Очередь закончилась", OK)
            self.save_queue()
            try:
                self.root.bell()
            except Exception:
                pass
            return
        job = self.queue.pop(0)
        self.save_queue()
        self.run_job(job["title"], job["argv"], job.get("note", ""), clear=False)

    # ---- запуск задач
    def run_job(self, title, argv, done_note="", clear=True):
        if self.runner.busy:
            messagebox.showinfo("Уже работает", f"Сейчас идёт: {self.job_title}.\nДождитесь конца или нажмите «Стоп».")
            return
        if clipper is None and "-m" not in argv:
            messagebox.showwarning("Не хватает программ", "Сначала установите нужное на странице «Установка».")
            return
        save_settings(self.settings)
        if clear:
            self.clear_log()
        self.live_states = {}
        self.job_title, self.done_note = title, done_note
        self.log_line(f"▶ {title}", "head")
        try:
            self.runner.start(argv)
        except Exception as e:
            self.log_line(f"Не получилось запустить: {e}", "err")
            return
        self.set_status(True, f"  Работает: {title}")

    def stop(self):
        if self.runner.busy:
            if self.queue_running:
                self.queue_running, self.queue_paused = False, True
                self.log_line("Очередь поставлена на паузу (продолжить: вкладка «Очередь»).", "warn")
            self.log_line("Останавливаю...", "warn")
            self.runner.stop()

    def set_status(self, running, text, color=None):
        self.dot.configure(fg=color or (ACCENT_H if running else MUTED))
        self.status.configure(text=text)
        self.stop_btn.set_enabled(running)
        if not running:
            self.timer.configure(text="")

    def poll(self):
        n = 0
        try:
            while n < 300:
                kind, val = self.runner.q.get_nowait()
                n += 1
                if kind == "line":
                    self.log_line(val)
                    self.track_status(val)
                else:
                    self.finish(val)
        except queue.Empty:
            pass
        self.root.after(120, self.poll)

    def track_status(self, line):
        """По строкам лога понимаем, что делает Live: ждёт стрим или уже идёт запись (по каждому каналу)."""
        if not self.job_title.startswith("Live") or not self.runner.busy:
            return
        import re
        m = re.match(r"\[([^\]\s]+)\] ", line)
        ch = m.group(1) if m and not re.match(r"\d\d:\d\d", m.group(1)) else None
        state = None
        if "Проверяю каждые 30 сек" in line:
            state = "wait"
        elif "Стрим пошёл" in line:
            state = "live"
        if not state:
            return
        if ch is None:                      # один канал
            if state == "wait":
                self.set_status(True, f"  Жду начала стрима: {self.job_title}", WARN)
            else:
                self.set_status(True, f"  Идёт стрим, режу клипы: {self.job_title}", OK)
            return
        self.live_states[ch] = state
        waiting = [c for c, v in self.live_states.items() if v == "wait"]
        live = [c for c, v in self.live_states.items() if v == "live"]
        parts = []
        if live:
            parts.append("идёт стрим: " + ", ".join(live))
        if waiting:
            parts.append("жду: " + ", ".join(waiting))
        self.set_status(True, "  " + " · ".join(parts), OK if live else WARN)

    def refresh_lists(self):
        for pg in self.pages.values():
            try:
                if hasattr(pg, "profile"):
                    pg.profile.refresh()
                if pg is self.pages.get(self.current):
                    pg.on_show()
            except Exception:
                pass

    def finish(self, rc):
        self.refresh_lists()
        if self.runner.stopped:
            self.set_status(False, f"  Остановлено: {self.job_title}", WARN)
            self.log_line("Остановлено.", "warn")
        elif rc == 0:
            self.set_status(False, f"  Готово: {self.job_title}", OK)
            self.log_line(self.done_note or "Готово.", "ok")
            try:
                self.root.bell()
            except Exception:
                pass
        else:
            self.set_status(False, f"  Завершилось с ошибкой (код {rc}): {self.job_title}", DANGER)
            self.log_line("Завершилось с ошибкой. Покажите этот лог мне, я разберусь.", "err")
        if self.queue_running:
            self.root.after(1500, self.next_in_queue)

    def tick(self):
        if self.runner.busy:
            s = int(time.time() - self.runner.started)
            self.timer.configure(text=f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}")
        self.root.after(1000, self.tick)

    # ---- служебное
    def on_close(self):
        if self.runner.busy:
            if not messagebox.askyesno("Закрыть?", f"Сейчас идёт: {self.job_title}.\nЗакрыть программу и остановить?"):
                return
            self.runner.stop()
        save_settings(self.settings)
        self.root.destroy()

    def on_exception(self, exc, val, tb):
        text = "".join(traceback.format_exception(exc, val, tb))
        try:
            ERROR_FILE.write_text(text, encoding="utf-8")
        except Exception:
            pass
        try:
            self.log_line("Ошибка в окне программы (записана в app_error.txt):", "err")
            self.log_line(text[-600:], "err")
        except Exception:
            pass


def main():
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    if clipper is not None:
        try:
            clipper.ensure_user_folders()
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        text = traceback.format_exc()
        try:
            ERROR_FILE.write_text(text, encoding="utf-8")
            messagebox.showerror("VolCuts", "Не запустилось. Подробности в файле app_error.txt\n\n" + text[-400:])
        except Exception:
            pass
