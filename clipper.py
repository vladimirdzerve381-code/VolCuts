#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
clipper.py - автоматическая нарезка клипов для TikTok со стримов Twitch.

Как это работает:
  1. Смотрит на активность чата и громкость стрима, находит "взрывы" (смех, крики, разгон).
  2. Вырезает кусок с запасом ДО момента (чат реагирует с задержкой) и немного после.
  3. Края подгоняет под паузы в речи, чтобы клип не обрывался на полуслове.
  4. Делает вертикальное видео 9:16 с субтитрами:
       - игра / видео: сверху игра, снизу вебка;
       - просто разговор: сверху стример, снизу чат со стрима.

Запуск (см. также .bat файлы):
  py clipper.py vod  https://www.twitch.tv/videos/123456789     - по записи
  py clipper.py live 5opka                                      - пока идёт стрим
  py clipper.py layout кадр.png                                 - проверить, как программа видит кадр
"""

import argparse
import glob
import json
import os
import queue
import random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import math
from datetime import datetime
try:
    import i18n                      # перевод интерфейса (русский / English), см. i18n.py
except Exception:                    # без модуля просто работаем по-русски
    class i18n:                      # noqa
        tr = staticmethod(lambda s: s)
        install_stdout = staticmethod(lambda: None)
        translate_parser = staticmethod(lambda p: None)
from pathlib import Path

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
import numpy as np

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ======================================================================
#                              НАСТРОЙКИ
#   Здесь можно менять числа. Всё остальное трогать не нужно.
# ======================================================================

CHANNEL = "5opka"            # канал на Twitch
OUT_DIR = "clips"            # сюда складываются готовые клипы
WORK_DIR = "work"            # временные файлы

# --- длина клипа и контекст ---
PRE_SECONDS = 35             # сколько секунд ДО пика чата брать (чат реагирует с опозданием)
POST_SECONDS = 12            # сколько секунд ПОСЛЕ пика
MIN_LEN = 25                 # клип не короче (сек)
MAX_LEN = 75                 # клип не длиннее (сек)
# Вторая, КОРОТКАЯ версия без долгого разгона (для алгоритмов TikTok). Поставь None, чтобы не делать.
SHORT_VERSION = {"pre": 12, "post": 10, "min": 12, "max": 30}
CHAT_LAG = 6                 # на сколько секунд чат обычно опаздывает от самого момента

# --- поиск моментов ---
TOP_N = 10                   # запись: сколько лучших клипов вырезать
MIN_GAP = 120                # минимум секунд между двумя клипами
MIN_SCORE = 3.0              # порог "интересности" для записи (меньше = больше клипов)
LIVE_MIN_SCORE = 3.6         # порог для лайва
LIVE_COOLDOWN = 120          # лайв: пауза после клипа (сек)
LAUGH_AUDIO = True           # ловить смех стримера по звуку (смех = ритмичные «ха-ха» с провалами тишины)
LAUGH_WEIGHT = 1.0           # насколько смех добавляет к оценке звука
NEAR_N = 10                  # запись: сколько "почти клипов" (чуть слабее лучших) класть в папку «_почти»
NEAR_FACTOR = 0.7            # "почти клип" - оценка от этой доли порога
LIVE_MAX_PER_HOUR = 10       # лайв: не больше стольких клипов в час (лучшие моменты всё равно пройдут)
LIVE_NEAR_PER_HOUR = 4       # лайв: и стольких «почти клипов» в час (если они включены)
NEAR_KEEP_DAYS = 2           # папка «_почти» сама чистится от клипов старше стольких дней (0 = не чистить)
LIVE_EXT_MAX = 90            # лайв: длинная версия клипа при долгом подъёме не длиннее (сек)
LIVE_TRACK_MAX = 60          # лайв: сколько секунд максимум следить за растущим моментом, чтобы клип был на самом пике
LIVE_BASELINE_SEC = 300      # лайв: за сколько последних секунд считать «обычный» уровень чата и звука
LIVE_NEAR = False            # лайв: слабые, но заметные моменты тоже резать, в папку «_почти»
USE_VIEWER_CLIPS = True      # считать клипы, которые зрители сами сделали на Twitch, сильным признаком момента
CHAT_WEIGHT = 0.65           # вес чата в оценке
AUDIO_WEIGHT = 0.35          # вес громкости в оценке

# --- субтитры ---
DELETE_TEMP = True           # удалять скачанные куски и звук после создания клипов

SUBTITLES = True
WHISPER_MODEL = "small"      # tiny/base/small/medium/large-v3. Больше = точнее, но медленнее
LANGUAGE = "ru"                # язык речи для субтитров: ru, en, uk... или auto (определить самой)
SUB_UPPERCASE = True         # ЗАГЛАВНЫМИ БУКВАМИ
REVIEW_AFTER_VOD = True      # после нарезки записи открыть страницу просмотра клипов
NOTIFY_SOUND = True          # звуковой сигнал, когда клипы готовы
TELEGRAM_TOKEN = ""          # по желанию: токен бота, чтобы получать сообщение "клип готов" в Telegram
TELEGRAM_CHAT_ID = ""        # и твой chat id (число). Если пусто - в Telegram ничего не шлётся
STICKERS_DIR = "стикеры"      # твои картинки: ими закрываются маты (и слова из файла слова.txt)
STICKER_STRETCH = True       # True: картинка растягивается точно под размер слова; False: сохраняет пропорции
INSERT_DIR = "вставки"       # твои видео-вставки для клипов
INSERT_ON = None             # вставка в КАЖДЫЙ клип (и с контекстом, и коротко): True / False; None = если в папке есть видео
INSERT_GREEN_KEY = "auto"    # вырезать зелёный фон у вставок: "auto" (сам поймёт), True (всегда), False (никогда)
INSERT_KEY_SIMILARITY = 0.22 # насколько похожие на фон оттенки вырезать (0.1-0.35; больше = вырезает сильнее)
CHOP_LEN = 60                # режим «минутки»: длина куска, секунд
CHOP_EVERY = 30              # вставка включается через каждые столько секунд видео
INSERT_MODE = "пауза"        # "пауза": кадр замирает и играет вставка; "поверх": видео идёт, а вставка играет по центру
INSERT_CENTER_WIDTH = 1.0    # режим "поверх": ширина вставки в долях ширины кадра (1.0 = во всю ширину)
INSERT_DUCK = 0.2            # режим "поверх": громкость звука основного видео, пока играет вставка (1.0 = не приглушать)
INSERT_MAX_SEC = 30          # дольше этого вставка обрезается
CENSOR = True                # маты в субтитрах: первая и последняя буква, середина звёздочки
SUB_FONT = "Arial"
SUB_SIZE = 78

# --- лайв ---
LIVE_QUALITY = "best"        # качество записи лайва ("best", "720p60", ...)
SEGMENT_SECONDS = 10

# Боты чата, которых не считаем
IGNORE_USERS = {"nightbot", "streamelements", "moobot", "fossabot", "streamlabs", "wizebot", "sery_bot"}

# --- другие стримеры ---
USE_PRESETS = True           # сначала пробовать готовые раскладки 5opka (по цветам комнаты)
AUTO_DETECT = True           # если не подошли - искать лицо и вебку автоматически

# --- раскладка кадра (доли ширины/высоты кадра 1920x1080) ---
# Где на стриме вебка: (x, y, ширина, высота). Измерено по скриншотам.
CAM_RECTS = {
    "game":  (0.013, 0.234, 0.218, 0.293),   # игра: вебка слева, ниже чата
    "video": (0.000, 0.000, 0.233, 0.288),   # видео/реакция: вебка в левом верхнем углу
}
TALK_CHAT_RECT = (0.0, 0.64, 0.30, 0.355)     # чат слева, берём нижнюю часть (свежие сообщения)
TALK_CENTER_RECT = (0.40, 0.15, 0.55, 0.75)   # центр кадра: в разговорной сцене там комната стримера
CAM_MATCH = 0.65                              # насколько рамка похожа на комнату, чтобы считать её вебкой
TALK_FACE_MIN = 0.09                          # лицо шире этой доли кадра = стример крупно (для авто-режима)
TALK_MATCH = 0.40                             # то же для центра кадра (разговорная сцена)
TALK_RIGHT_LIMIT = 1.0                        # 1.0 = не обрезать справа (баннеры стримера оставляем)
TALK_FACE_FALLBACK_CX = 0.66                  # где по ширине стример в разговорной сцене
GAME_CROP_X0 = 0.24                           # откуда по ширине брать игру (чтобы не захватить вебку)

# --- итоговое видео 1080x1920 ---
OUT_W, OUT_H = 1080, 1920
GAME_TOP_H, GAME_CAM_H = 1100, 820
TALK_TOP_H, TALK_CHAT_H = 1200, 720
BALLS_DIR = "залипалки"      # видео-"залипалки" (шарик в кольцах) для нижней части клипа
BALLS_ON = False             # включается галочкой в приложении или флагом --balls
BALLS_H = 640                # высота залипалки в клипах Live/VOD (остальное сжимается)
BALLS_CHOP_H = 800           # то же в "минутках"
BALLS_COUNT, BALLS_SECONDS = 15, 0   # 0 = длина сама (1-3 минуты), кончается на логическом конце

# --- настройки из окна программы (файл settings.json рядом с программой) ---
USER_SETTINGS_FILE = Path(__file__).resolve().parent / "settings.json"
SHORT_ON = SHORT_VERSION is not None
_sv = SHORT_VERSION or {"pre": 12, "post": 10, "min": 12, "max": 30}
SHORT_PRE, SHORT_POST, SHORT_MIN, SHORT_MAX = _sv["pre"], _sv["post"], _sv["min"], _sv["max"]
# какие настройки окно может менять и какого они типа
SETTING_TYPES = {
    "PRE_SECONDS": int, "POST_SECONDS": int, "MIN_LEN": int, "MAX_LEN": int,
    "SHORT_ON": bool, "SHORT_PRE": int, "SHORT_POST": int, "SHORT_MIN": int, "SHORT_MAX": int,
    "NEAR_N": int, "LIVE_NEAR": bool, "LIVE_TRACK_MAX": int, "LIVE_BASELINE_SEC": int, "LIVE_MAX_PER_HOUR": int, "LIVE_NEAR_PER_HOUR": int, "NEAR_KEEP_DAYS": int, "LAUGH_AUDIO": bool, "LANGUAGE": str, "LAUGH_WEIGHT": float, "USE_VIEWER_CLIPS": bool,
    "TOP_N": int, "MIN_GAP": int, "MIN_SCORE": float, "LIVE_MIN_SCORE": float, "LIVE_COOLDOWN": int,
    "SUBTITLES": bool, "WHISPER_MODEL": str, "SUB_UPPERCASE": bool, "CENSOR": bool, "SUB_SIZE": int,
    "STICKER_STRETCH": bool, "BALLS_H": int, "BALLS_CHOP_H": int,
    "INSERT_MAX_SEC": int, "INSERT_GREEN_KEY": str, "INSERT_KEY_SIMILARITY": float,
    "INSERT_CENTER_WIDTH": float, "INSERT_DUCK": float,
    "REVIEW_AFTER_VOD": bool, "NOTIFY_SOUND": bool, "TELEGRAM_TOKEN": str, "TELEGRAM_CHAT_ID": str,
    "LIVE_QUALITY": str, "DELETE_TEMP": bool,
}
SETTING_DEFAULTS = {k: globals()[k] for k in SETTING_TYPES}


def _apply_user_settings():
    """Берёт значения из settings.json (их сохраняет окно программы). Неправильные значения пропускает."""
    try:
        data = json.load(open(USER_SETTINGS_FILE, encoding="utf-8"))
    except Exception:
        return
    g = globals()
    for k, t in SETTING_TYPES.items():
        if k not in data:
            continue
        v = data[k]
        try:
            if t is bool:
                v = bool(v)
            elif t is int:
                v = int(float(v))
                if v < 0:
                    continue
            elif t is float:
                v = float(v)
                if v < 0:
                    continue
            else:
                v = str(v).strip()
        except (TypeError, ValueError):
            continue
        if k == "INSERT_GREEN_KEY":
            v = {"true": True, "false": False}.get(str(v).lower(), "auto")
        g[k] = v
    g["SHORT_VERSION"] = ({"pre": g["SHORT_PRE"], "post": g["SHORT_POST"], "min": g["SHORT_MIN"], "max": g["SHORT_MAX"]}
                          if g["SHORT_ON"] else None)


_apply_user_settings()

# ======================================================================

def _find_ffmpeg():
    """Ищет ffmpeg: сначала в PATH, потом в обычных местах установки через winget."""
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return shutil.which("ffmpeg"), shutil.which("ffprobe")
    la = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", "")
    pats = [
        os.path.join(la, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "ffmpeg-*", "bin"),
        os.path.join(la, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "**", "bin"),
        os.path.join(la, "Microsoft", "WinGet", "Links"),
        os.path.join(pf, "ffmpeg", "bin"),
        r"C:\ffmpeg\bin",
    ]
    for pat in pats:
        for d in glob.glob(pat, recursive=True):
            exe = os.path.join(d, "ffmpeg.exe")
            if os.path.exists(exe):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                probe = os.path.join(d, "ffprobe.exe")
                return exe, (probe if os.path.exists(probe) else "ffprobe")
    return "ffmpeg", "ffprobe"


FFMPEG, FFPROBE = _find_ffmpeg()

LAUGH_RE = re.compile(
    r"kekw|lul|omegalul|lulw|lmao|pog|pepe|ахах|хаха|ахпх|ору|лол|кек|ржу|омг|omg|wtf|вта?ф|"
    r"жесть|пздц|пиздец|ебать|\?\?\?|!!!|ахуе|ауф|рофл|rofl|ничего себе|\)\)\)\)|😂|🤣|💀|"
    r"хах|аха|ха-ха|смешн|угар|вау|wow|не может быть|капец|капец|боже|"
    r"гений|легенд|имба|чт?оо{2,}|xdd|позор",
    re.IGNORECASE,
)
CLIP_RE = re.compile(r"клип|clip|заклип|клипани|клипните|запиши", re.IGNORECASE)   # зрители просят сделать клип


# ----------------------------------------------------------------------
# Вспомогательное
# ----------------------------------------------------------------------

def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def fmt_time(sec):
    sec = int(sec)
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def run(cmd, **kw):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)


def check_tools():
    if not (os.path.isabs(FFMPEG) or shutil.which("ffmpeg")):
        sys.exit("Не найден ffmpeg. Установи: winget install Gyan.FFmpeg, потом закрой окно и открой заново.")


def probe_size(path):
    r = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "csv=p=0", str(path)])
    line = [l for l in r.stdout.decode().splitlines() if l.strip()][0]
    w, h = line.strip().split(",")[:2]
    return int(w), int(h)


def probe_duration(path):
    r = run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)])
    try:
        return float(r.stdout.decode().strip().splitlines()[0])
    except Exception:
        return 0.0


def probe_has_audio(path):
    r = run([FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=codec_type", "-of", "csv=p=0", str(path)])
    return bool(r.stdout.decode().strip())


# ----------------------------------------------------------------------
# Чат: вес сообщений, загрузка
# ----------------------------------------------------------------------

LEARNED_FILE = Path(__file__).resolve().parent / "chat_words.json"
LEARNED_WORDS = set()      # слова, которые программа сама выучила по чатам (см. команду chatstats)
TOKEN_RE = re.compile(r"[^\W\d_]{2,}|[^\w\s\x00-\x7f]|\){3,}|!{2,}|\?{2,}")


def chat_tokens(text):
    import unicodedata
    return [w for w in TOKEN_RE.findall(text.lower())
            if not any(unicodedata.category(c) in ("Cf", "Mn", "Cn", "Zs") or ord(c) > 0xE0000 for c in w)]


def load_learned_words():
    global LEARNED_WORDS
    try:
        d = json.load(open(LEARNED_FILE, encoding="utf-8"))
        ok = isinstance(d, dict) and d.get("v") == 3
        # бонус только словам, которые нашлись минимум в двух РАЗНЫХ записях (иначе это просто тема одного стрима)
        LEARNED_WORDS = {w for w, i in d.get("words", {}).items() if len(i.get("vods", [])) >= 2} if ok else set()
    except Exception:
        LEARNED_WORDS = set()


load_learned_words()


def msg_weight(text):
    w = 1.0
    if LAUGH_RE.search(text):
        w += 1.5
    elif LEARNED_WORDS and LEARNED_WORDS.intersection(chat_tokens(text)):
        w += 1.2                      # слово, которое в ЭТОМ чате обычно кричат на смешных моментах
    if CLIP_RE.search(text):
        w += 2.5                      # "клип!" - зритель сам говорит, что это момент
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 4 and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        w += 0.5
    if re.search(r"(.)\1{4,}", text):
        w += 0.7                      # ААААА, ХАХАХАХА, ))))))
    if "?!" in text or "!?" in text:
        w += 0.3
    return min(w, 6.0)


def load_chat_file(path):
    """JSON, выгруженный TwitchDownloader (--mode ChatDownload)."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for c in data.get("comments", []):
        t = float(c.get("content_offset_seconds", 0))
        body = (c.get("message") or {}).get("body", "")
        user = ((c.get("commenter") or {}).get("name") or "")
        out.append((t, body, user))
    return out


def get_twitch_cli():
    """Находит (или сам скачивает) TwitchDownloaderCLI.exe - надёжная программа для выгрузки чата."""
    here = Path(__file__).resolve().parent
    for d in (here, Path(WORK_DIR) / "tools", Path.cwd()):
        for name in ("TwitchDownloaderCLI.exe", "TwitchDownloaderCLI"):
            if (d / name).exists():
                return str(d / name)
    import urllib.request
    import zipfile
    tools = Path(WORK_DIR) / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    urls = []
    try:
        req = urllib.request.Request("https://api.github.com/repos/lay295/TwitchDownloader/releases/latest",
                                     headers={"User-Agent": "clipper"})
        data = json.load(urllib.request.urlopen(req, timeout=30))
        for a in data.get("assets", []):
            n = a["name"].lower()
            if "cli" in n and "windows-x64" in n and n.endswith(".zip"):
                urls.append(a["browser_download_url"])
    except Exception as e:
        log("Не удалось спросить GitHub:", str(e)[:80])
    urls.append("https://github.com/lay295/TwitchDownloader/releases/download/1.56.5/"
                "TwitchDownloaderCLI-1.56.5-Windows-x64.zip")
    for u in urls:
        try:
            log("Скачиваю программу для чата (один раз):", u.split("/")[-1])
            zp = tools / "cli.zip"
            urllib.request.urlretrieve(u, zp)
            with zipfile.ZipFile(zp) as z:
                z.extractall(tools)
            os.remove(zp)
            for f in tools.rglob("TwitchDownloaderCLI.exe"):
                return str(f)
        except Exception as e:
            log("Не вышло:", str(e)[:80])
    return None


def load_chat_gql(vod_id, max_pages=1500):
    """Запасной способ скачать чат записи напрямую с Twitch (если TwitchDownloaderCLI не справился)."""
    import urllib.request
    h = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"
    msgs, cursor, vid = [], None, re.sub(r"\D", "", vod_id)
    for page in range(max_pages):
        var = {"videoID": vid, "contentOffsetSeconds": 0} if cursor is None else {"videoID": vid, "cursor": cursor}
        body = [{"operationName": "VideoCommentsByOffsetOrCursor", "variables": var,
                 "extensions": {"persistedQuery": {"version": 1, "sha256Hash": h}}}]
        last = None
        for cid in GQL_CLIENT_IDS:
            try:
                req = urllib.request.Request(GQL_URL, data=json.dumps(body).encode(),
                                             headers={"Client-ID": cid, "Content-Type": "application/json"})
                d = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())[0]
                cm = ((d.get("data") or {}).get("video") or {}).get("comments")
                if cm is None:
                    raise RuntimeError(str(d.get("errors") or "чат недоступен")[:100])
                break
            except Exception as e:
                last, cm = e, None
        if cm is None:
            if not msgs:
                raise RuntimeError(str(last)[:100])
            break
        edges = cm.get("edges") or []
        for e in edges:
            n = e.get("node") or {}
            text = "".join(fr.get("text", "") for fr in ((n.get("message") or {}).get("fragments") or []))
            msgs.append((float(n.get("contentOffsetSeconds") or 0), text,
                         ((n.get("commenter") or {}).get("login") or "")))
        if not edges or not (cm.get("pageInfo") or {}).get("hasNextPage"):
            break
        cursor = edges[-1].get("cursor")
        if page and page % 100 == 0:
            log(f"  чат: {len(msgs)} сообщений, дошёл до {fmt_time(int(msgs[-1][0]))}...")
    return msgs


def load_chat_twitch(url):
    m = re.search(r"videos/(\d+)", url)
    if not m:
        return []
    out = Path(WORK_DIR) / m.group(1) / "chat_raw.json"
    msgs = []
    exe = get_twitch_cli()
    if exe:
        if out.exists():
            out.unlink()
        log("Скачиваю чат записи (для длинного стрима это несколько минут)...")
        r = subprocess.run([exe, "chatdownload", "--id", m.group(1), "-o", str(out)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode == 0 and out.exists():
            msgs = load_chat_file(out)
            try:
                out.unlink()
            except OSError:
                pass
        else:
            err = (r.stderr or r.stdout or b"").decode(errors="replace")
            why = "Twitch не отдал чат этой записи" if "Invalid VOD" in err else "программа для чата не справилась"
            log(f"Программа для чата не скачала чат ({why}). Пробую другим способом...")
    else:
        log("Программы для чата нет. Пробую скачать чат напрямую...")
    if not msgs:
        try:
            msgs = load_chat_gql(m.group(1))
        except Exception as e:
            log("Напрямую чат тоже не скачался:", str(e)[:100])
    if msgs:
        log(f"Сообщений в чате: {len(msgs)}")
    else:
        log("Чата у этой записи нет (или Twitch его не отдаёт): считаю по звуку и по клипам зрителей.")
    return msgs


def chat_series(msgs, n):
    arr = np.zeros(n)
    for t, text, user in msgs:
        if user.lower() in IGNORE_USERS:
            continue
        i = int(t)
        if 0 <= i < n:
            arr[i] += msg_weight(text)
    return arr


# ----------------------------------------------------------------------
# Клипы, которые зрители сами сделали на Twitch (сильный признак хорошего момента)
# ----------------------------------------------------------------------

GQL_URL = "https://gql.twitch.tv/gql"
GQL_CLIENT_IDS = ("kimne78kx3ncx6brgo4mv6wki5h1ko", "ue6666qo983tsx6so1t0vnawi233wa")


def twitch_gql(query):
    """Запрос к открытому API сайта Twitch (без входа). Бросает RuntimeError, если не вышло."""
    import urllib.request
    last = "нет ответа"
    for cid in GQL_CLIENT_IDS:
        try:
            req = urllib.request.Request(GQL_URL, data=json.dumps({"query": query}).encode("utf-8"),
                                         headers={"Client-ID": cid, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode("utf-8"))
            if d.get("data"):
                return d["data"]
            last = str(d.get("errors") or d)[:120]
        except Exception as e:
            last = str(e)[:120]
    raise RuntimeError(last)


def _login_ok(name):
    return re.sub(r"[^A-Za-z0-9_]", "", name or "")


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def vod_viewer_clips(vod_id):
    """Клипы зрителей, сделанные именно из этой записи: список (секунда_момента, просмотры)."""
    d = twitch_gql('query{video(id:"%s"){id createdAt owner{login}}}' % re.sub(r"\D", "", vod_id))
    v = d.get("video") or {}
    login = _login_ok((v.get("owner") or {}).get("login"))
    if not login:
        raise RuntimeError("не нашёл канал записи")
    age = time.time() - parse_iso(v["createdAt"])
    period = "LAST_DAY" if age < 86400 * 1.5 else "LAST_WEEK" if age < 86400 * 8 else \
        "LAST_MONTH" if age < 86400 * 32 else "ALL_TIME"
    out, after = [], ""
    for _ in range(4):
        q = ('query{user(login:"%s"){clips(first:100%s,criteria:{period:%s,sort:VIEWS_DESC})'
             '{edges{cursor node{id viewCount durationSeconds videoOffsetSeconds video{id}}}'
             'pageInfo{hasNextPage}}}}') % (login, f',after:"{after}"' if after else "", period)
        c = ((twitch_gql(q).get("user") or {}).get("clips")) or {}
        edges = c.get("edges") or []
        for e in edges:
            n = e.get("node") or {}
            if str((n.get("video") or {}).get("id")) == str(v.get("id")) and n.get("videoOffsetSeconds") is not None:
                dur = float(n.get("durationSeconds") or 30)
                out.append((float(n["videoOffsetSeconds"]) + dur * 0.7, int(n.get("viewCount") or 0)))
        if not edges or not (c.get("pageInfo") or {}).get("hasNextPage"):
            break
        after = edges[-1]["cursor"]
    return out


def viewer_bonus(clips, n):
    """Добавка к оценке вокруг каждого клипа зрителей (около 3, растёт с числом клипов и просмотров)."""
    arr = np.zeros(n)
    for t, views in clips:
        a, b = max(int(t) - 10, 0), min(int(t) + 11, n)
        if a < b:
            arr[a:b] += 3.0 + 0.4 * min(math.log10(views + 1), 3)
    return np.minimum(arr, 7.0)


# ----------------------------------------------------------------------
# Разбор чата: какие слова в этом чате кричат на хороших моментах
# ----------------------------------------------------------------------

def _top(counter, k):
    return ", ".join(f"{w}×{c}" for w, c in counter.most_common(k))


def analyze_chat(msgs, moments=None, learn=True):
    """Возвращает (текст_отчёта, выученные_слова). moments - список секунд хороших моментов."""
    from collections import Counter, defaultdict
    msgs = sorted((m for m in msgs if m[2].lower() not in IGNORE_USERS), key=lambda m: m[0])
    L = []
    if not msgs:
        return "Чат пустой - разбирать нечего.", {}
    total = len(msgs)
    n = int(msgs[-1][0]) + 1
    users = {m[2] for m in msgs}
    toks = [chat_tokens(m[1]) for m in msgs]
    tot = Counter()
    tok_users = defaultdict(set)
    for (t, text, u), tk in zip(msgs, toks):
        for w in set(tk):
            tot[w] += 1
            tok_users[w].add(u)
    L.append("ОТЧЁТ ПО ЧАТУ (пришли этот файл Claude)")
    L.append(f"Сообщений: {total}, разных людей: {len(users)}, длина: {fmt_time(n)}, в среднем {total / max(n / 60, 1):.1f} сообщ/мин")
    L.append("")
    L.append("1. Самые частые слова вообще: " + _top(tot, 25))

    # окна по 10 секунд
    nb = n // 10 + 1
    win = np.zeros(nb)
    for t, _, _ in msgs:
        win[int(t) // 10] += 1
    # начало (все здороваются) и конец (все прощаются, рейды) - это не смешные моменты, их не считаем
    edge = 30 if n > 1800 else 0            # 30 окон по 10 сек = 5 минут
    inner = np.zeros(nb, dtype=bool)
    inner[edge:max(nb - edge, edge + 1)] = True
    thr = np.percentile(win[inner], 95) if inner.sum() > 20 else win.max()
    busy = {i for i in range(nb) if inner[i] and win[i] >= max(thr, 3)}
    busy_cnt = Counter()
    for (t, _, _), tk in zip(msgs, toks):
        if int(t) // 10 in busy:
            for w in set(tk):
                busy_cnt[w] += 1
    burst = {}
    for w, c in busy_cnt.items():
        if tot[w] >= 15 and len(tok_users[w]) >= 5:
            share = c / tot[w]
            if share >= 0.3:
                burst[w] = (share, c)
    burst_sorted = sorted(burst.items(), key=lambda kv: -kv[1][0] * math.log(kv[1][1] + 1))
    L.append("")
    L.append("2. Слова, которые чаще всего пишут в самые бурные места (первые и последние 5 минут не считаю: там приветствия и прощания).")
    L.append("   Это только для информации: в бонус они не попадают, потому что бурно бывает и от «пока», а не от смешного.")
    if burst_sorted:
        for w, (sh, c) in burst_sorted[:25]:
            L.append(f"   {w}  - {int(sh * 100)}% этих сообщений пришлись на самые бурные моменты (всего {tot[w]}, людей {len(tok_users[w])})")
    else:
        L.append("   не нашлось (чат маленький или всё пишут ровно)")

    # пики активности
    sm = np.convolve(np.where(inner, win, 0), np.ones(3), mode="same")
    order = np.argsort(-sm)
    peaks = []
    for i in order:
        if sm[i] <= 0 or len(peaks) >= 15:
            break
        if all(abs(i - j) * 10 >= 120 for j in peaks):
            peaks.append(i)
    base = {w: tot[w] / total for w in tot}
    L.append("")
    L.append("3. Самые бурные места чата и что в них писали:")
    for i in sorted(peaks):
        a, b = i * 10 - 10, i * 10 + 20
        c = Counter()
        cnt = 0
        for (t, _, _), tk in zip(msgs, toks):
            if a <= t < b:
                cnt += 1
                for w in set(tk):
                    c[w] += 1
        score = {w: v * (v / cnt / base[w]) ** 0.5 for w, v in c.items() if v >= 3 and tot[w] >= 5}
        best = sorted(score, key=lambda w: -score[w])[:6]
        L.append(f"   {fmt_time(a + 10)}  ({cnt} сообщений за 30 сек): " + (", ".join(f"{w}×{c[w]}" for w in best) or "-"))

    # копипасты
    seen = defaultdict(list)
    for t, text, u in msgs:
        k = re.sub(r"\s+", " ", text.lower().strip())
        if 2 <= len(k) <= 120:
            seen[k].append((t, u))
    pasta = []
    for k, lst in seen.items():
        for i in range(len(lst)):
            grp = [x for x in lst[i:] if x[0] - lst[i][0] <= 20]
            if len({u for _, u in grp}) >= 4:
                pasta.append((len(grp), k, lst[i][0]))
                break
    pasta.sort(reverse=True)
    L.append("")
    L.append("4. Когда чат пишет одно и то же хором (по 4+ человека за 20 сек):")
    if pasta:
        for c, k, t in pasta[:15]:
            L.append(f"   {fmt_time(t)}  «{k}» ×{c}")
    else:
        L.append("   таких мест нет")

    learned = {}

    # хорошие моменты
    if moments:
        mom = sorted(set(int(m) for m in moments if 0 <= m <= n))
        L.append("")
        L.append(f"5. Хорошие моменты, про которые мы точно знаем (клипы зрителей / твой список): {len(mom)} шт.")
        inw = Counter()
        in_total = 0
        users_in = defaultdict(set)
        noticed = 0
        flags = []
        for m in mom:
            ws = 0
            for (t, text, u), tk in zip(msgs, toks):
                if m - 5 <= t < m + 25:
                    in_total += 1
                    for w in set(tk):
                        inw[w] += 1
                        users_in[w].add(u)
                    if LAUGH_RE.search(text):
                        ws += 1
            flags.append(ws >= 3)
            if ws >= 3:
                noticed += 1
        L.append(f"   Из них нынешние слова-смех (кек, ахах, лол...) заметили бы: {noticed} из {len(mom)}")
        if in_total:
            lift = {}
            for w, c in inw.items():
                if (c >= 4 and len(users_in[w]) >= 3 and tot[w] >= 8 and w not in LEARNED_RE_SKIP
                        and tot[w] / total < 0.002 and len(w) >= 3 and (w[0].isalpha() or w[0] in "!?)")):
                    r = (c / in_total) / base[w]
                    if r >= 2.5:
                        lift[w] = (r, c)
            ls = sorted(lift.items(), key=lambda kv: -kv[1][0] * math.log(kv[1][1] + 1))
            L.append("   Слова, которых вокруг хороших моментов в разы больше, чем обычно:")
            for w, (r, c) in ls[:30]:
                L.append(f"   {w}  - в {r:.0f} раз чаще обычного (встретилось {c})")
            for w, (r, c) in ls[:30]:
                learned[w] = max(learned.get(w, 0), round(min(r / 10, 1.0), 2))
            if len(mom) - noticed:
                L.append("")
                L.append(f"   Моменты, которые нынешние слова НЕ заметили ({len(mom) - noticed} шт.) - вот когда они были:")
                L.append("   " + ", ".join(fmt_time(m) for m, ok in zip(mom, flags) if not ok))
    else:
        L.append("")
        L.append("5. Хороших моментов для сравнения нет (у записи нет клипов зрителей). Можно дать свои: chatstats ... --moments 1:23:45,2:10:00")

    L.append("")
    if not learned:
        L.append("Выучено слов: 0 (нужны клипы зрителей или --moments, иначе нечего сравнивать - угадывать по приветствиям не буду).")
    if learned:
        L.append("СЛОВА-КАНДИДАТЫ (бонус начнёт работать, когда слово найдётся ещё в одной записи): " + ", ".join(sorted(learned)))
    return "\n".join(L), learned


LEARNED_RE_SKIP = {"про", "только", "твой", "самый", "ага", "блять", "бля", "хуй", "сука", "нахуй", "еще", "ещё", "будет", "было",
                   "когда", "если", "там", "тут", "его", "ему", "мне", "меня", "тебя", "тебе", "они", "чат", "стример", "стрим","бб", "bb", "bbb", "пока", "пака", "покеда", "удачи", "привет", "здарова", "хай", "hi", "hii", "ку", "куу", "luv",
                   "босс", "боссу", "всем", "давай", "мы", "вам", "нам", "нашим", "наш", "год", "быть", "ни", "не", "да", "нет",
                   "слава", "победа", "энд", "завтра", "спасибо", "gg", "bye", "это", "что", "как", "так", "его", "она", "они", "все", "всё", "ты", "вот", "там", "тут", "уже", "ещё", "еще",
                   "the", "and", "you", "for", "that", "this", "with"}


def save_learned_words(new, vod_name="?"):
    try:
        d = json.load(open(LEARNED_FILE, encoding="utf-8"))
        old = d.get("words", {}) if isinstance(d, dict) and d.get("v") == 3 else {}   # v1/v2 были мусорные
    except Exception:
        old = {}
    for w, v in new.items():
        e = old.setdefault(w, {"score": 0, "vods": []})
        e["score"] = max(e["score"], v)
        if vod_name not in e["vods"]:
            e["vods"].append(vod_name)
    top = dict(sorted(old.items(), key=lambda kv: (-len(kv[1]["vods"]), -kv[1]["score"]))[:200])
    with open(LEARNED_FILE, "w", encoding="utf-8") as f:
        json.dump({"v": 3, "words": top}, f, ensure_ascii=False, indent=1)
    load_learned_words()
    return len(top), len(LEARNED_WORDS)


def run_chatstats(source, moments_arg="", learn=True):
    msgs, moments = [], []
    if source.startswith("http"):
        msgs = load_chat_twitch(source)
        m = re.search(r"videos/(\d+)", source)
        name = m.group(1) if m else "chat"
        if m:
            try:
                moments = [t for t, _ in vod_viewer_clips(m.group(1))]
                log(f"Клипов зрителей из этой записи: {len(moments)}")
            except Exception as e:
                log("Клипы зрителей не получил:", str(e)[:100])
    else:
        msgs = load_chat_file(source)
        name = Path(source).stem
    if moments_arg:
        for x in moments_arg.split(","):
            if x.strip():
                try:
                    moments.append(parse_time(x))
                except ValueError:
                    log("Не понял время:", x)
    if not msgs:
        log("Чат не получен - разбирать нечего.")
        return None
    text, learned = analyze_chat(msgs, moments, learn)
    out = Path("анализ_чата")
    out.mkdir(exist_ok=True)
    path = out / f"{name}.txt"
    path.write_text(i18n.tr(text), encoding="utf-8")
    if learn and learned:
        cnt, act = save_learned_words(learned, name)
        log(f"Запомнил слов из этой записи: {len(learned)}. Всего в памяти {cnt}, из них уже работают (нашлись в 2+ записях): {act}.")
    log("Отчёт готов:", path.resolve())
    return path


# ----------------------------------------------------------------------
# Статистика и поиск пиков
# ----------------------------------------------------------------------

def rolling_z(x, win=300, causal=False, gap=0, floor_abs=1.0, floor_rel=0.0):
    """Насколько значение выше обычного для ближайших `win` секунд."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n == 0:
        return x
    # для "обычного" уровня срезаем самые громкие 10%, чтобы яркие моменты не портили базу
    xs = np.minimum(x, np.percentile(x, 90))
    c1 = np.concatenate(([0.0], np.cumsum(xs)))
    c2 = np.concatenate(([0.0], np.cumsum(xs * xs)))
    i = np.arange(n)
    if causal:
        hi = np.maximum(i - gap, 0)
        lo = np.maximum(i - gap - win, 0)
    else:
        lo = np.maximum(i - win // 2, 0)
        hi = np.minimum(i + win // 2 + 1, n)
    cnt = np.maximum(hi - lo, 1)
    mean = (c1[hi] - c1[lo]) / cnt
    var = np.maximum((c2[hi] - c2[lo]) / cnt - mean ** 2, 0)
    std = np.sqrt(var)
    denom = np.maximum.reduce([std, floor_rel * np.abs(mean), np.full(n, floor_abs)])
    z = (x - mean) / denom
    if causal:
        z[(hi - lo) < 30] = 0
    return z


def box(x, k, centered=True):
    if k <= 1:
        return np.asarray(x, float)
    if centered:
        return np.convolve(x, np.ones(k) / k, mode="same")
    return np.convolve(x, np.ones(k) / k)[: len(x)]


def shift_right(x, k):
    out = np.zeros_like(x)
    if k <= 0:
        return x.copy()
    out[k:] = x[:-k]
    return out


SOLO_WEIGHT = 0.8     # во сколько раз засчитывается сильный сигнал, когда второго нет (крик без чата, чат без крика)


def mix_score(c, a):
    """Общая оценка из чата (c) и звука (a). Раньше звук один мог дать максимум 2.8 и никогда не проходил порог:
    громкий момент при тихом чате пропускался. Теперь сильный одиночный сигнал тоже считается моментом."""
    c = np.clip(c, 0, 8)
    a = np.clip(a, 0, 8)
    both = CHAT_WEIGHT * c + AUDIO_WEIGHT * a + 0.4 * np.minimum(c, a)
    return np.maximum(both, SOLO_WEIGHT * np.maximum(c, a))


def combine_scores(chat_z, audio_z, have_chat):
    audio_z = shift_right(np.clip(audio_z, 0, 8), CHAT_LAG)  # звук - сам момент, чат - реакция
    if have_chat:
        return mix_score(chat_z, audio_z)
    return audio_z


def vod_scores(chat_msgs, audio_db, laugh=None):
    n = len(audio_db)
    chat = box(chat_series(chat_msgs, n), 6) * 6          # сообщений за ~6 сек
    audio = box(audio_db, 3)
    chat_z = rolling_z(chat, 300, floor_abs=2.0, floor_rel=0.3)
    audio_z = np.clip(rolling_z(audio, 300, floor_abs=3.0), 0, 8)
    if LAUGH_AUDIO and laugh is not None and len(laugh) == n:
        audio_z = np.clip(audio_z + laugh_boost(laugh), 0, 8)
    return combine_scores(chat_z, audio_z, have_chat=len(chat_msgs) > 0)


def pick_peaks(score, top_n, min_gap, min_score):
    s = box(score, 3)
    chosen = []
    for i in np.argsort(-s):
        if s[i] < min_score:
            break
        if all(abs(int(i) - j) >= min_gap for j, _ in chosen):
            chosen.append((int(i), float(s[i])))
        if len(chosen) >= top_n:
            break
    return sorted(chosen)


# ----------------------------------------------------------------------
# Звук
# ----------------------------------------------------------------------

ENV_FPS = 50      # кадров огибающей громкости в секунду (по 20 мс)


def env_frames(a):
    """a: звук 8 кГц, кратно 160 отсчётам. Возвращает громкость (дБ) по кадрам 20 мс."""
    r = np.sqrt((a.reshape(-1, 160) ** 2).mean(axis=1))
    return np.maximum(20 * np.log10(r + 1e-5), -80)


def _laugh_window(x):
    """x: громкость (дБ) по кадрам 20 мс на окне ~3 сек. Чем больше похоже на смех - тем ближе к 1.
    Смех: 3+ коротких всплеска голоса подряд с одинаковым шагом 0.12-0.35 сек и глубокими провалами между ними.
    Обычная речь так ровно и так глубоко не «дышит»."""
    if x.mean() < -52 or x.max() < -35:
        return 0.0
    depth = np.percentile(x, 90) - np.percentile(x, 10)
    if depth < 12:
        return 0.0
    e = x - x.mean()
    e = np.convolve(e, np.ones(3) / 3, mode="same")
    den = float((e * e).sum())
    if den <= 1e-6:
        return 0.0
    ac = np.correlate(e, e, mode="full")[len(e) - 1:] / den
    reg = float(ac[6:18].max())                        # шаг 0.12-0.36 сек
    if reg <= 0.2:
        return 0.0
    thr = e.mean() + 0.35 * e.std()
    peaks = int(((e[1:-1] > e[:-2]) & (e[1:-1] >= e[2:]) & (e[1:-1] > thr)).sum())
    if peaks < 3:
        return 0.0
    return float(min(reg, 1.0) * min((depth - 10) / 20, 1.0) * min(peaks / 6, 1.0))


def laugh_index(env_db, n_sec):
    """Индекс смеха по секундам (окно 3 сек вокруг каждой секунды)."""
    env_db = np.asarray(env_db, dtype=np.float32)
    out = np.zeros(n_sec)
    for s_ in range(n_sec):
        a, b = max((s_ - 1) * ENV_FPS, 0), min((s_ + 2) * ENV_FPS, len(env_db))
        if b - a >= 100:
            out[s_] = _laugh_window(env_db[a:b])
    return out


def laugh_gate(smooth_idx):
    """Порог по самому индексу: речь даёт до ~0.4, ровная музыка ~0.45, смех 0.5-0.8."""
    return np.clip((np.asarray(smooth_idx) - 0.45) / 0.3, 0, 1) * 4.0 * LAUGH_WEIGHT


def laugh_boost(idx):
    """Из индекса смеха - добавка к оценке звука (в «сигмах», как у громкости)."""
    return laugh_gate(box(idx, 3))


def audio_levels(path, laugh_out=None):
    """Громкость (дБ) по секундам для всего файла. Если передан список laugh_out, туда кладёт индекс смеха."""
    cmd = [FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    levels, buf, envs = [], b"", []
    while True:
        data = p.stdout.read(16000 * 60)
        if not data:
            break
        buf += data
        k = len(buf) // 16000
        if k:
            a = np.frombuffer(buf[: k * 16000], dtype="<i2").astype(np.float32) / 32768.0
            rms = np.sqrt((a.reshape(k, 8000) ** 2).mean(axis=1))
            levels.extend(np.maximum(20 * np.log10(rms + 1e-5), -70).tolist())
            if laugh_out is not None:
                envs.append(env_frames(a))
            buf = buf[k * 16000:]
    p.wait()
    if laugh_out is not None and levels:
        laugh_out.append(laugh_index(np.concatenate(envs), len(levels)))
    return np.array(levels)


# ----------------------------------------------------------------------
# Субтитры (распознавание речи)
# ----------------------------------------------------------------------

def download_file(url, dst, label=None):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 clipper"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done, last = 0, 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total and done * 10 // total > last:
                last = done * 10 // total
                log(f"  {label or dst.name}: {last * 10}%")
    os.replace(tmp, dst)


WHISPER_REPOS = {"large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo"}
HF_URL = "https://huggingface.co/{repo}/resolve/main/{file}"
WHISPER_FILES = [("config.json", True), ("model.bin", True), ("tokenizer.json", True),
                 ("vocabulary.txt", False), ("vocabulary.json", False), ("preprocessor_config.json", False)]
_WHISPER = {"model": None, "device": None, "failed": False}


def whisper_model_path():
    """Скачивает модель речи напрямую в папку work\\models (в обход кеша huggingface, который глючит)."""
    if os.path.isdir(WHISPER_MODEL):
        return WHISPER_MODEL
    repo = WHISPER_REPOS.get(WHISPER_MODEL, f"Systran/faster-whisper-{WHISPER_MODEL}")
    d = Path(WORK_DIR) / "models" / repo.split("/")[-1]
    for fn, required in WHISPER_FILES:
        dst = d / fn
        absent = d / (fn + ".absent")
        if (dst.exists() and dst.stat().st_size > 0) or absent.exists():
            continue
        try:
            if required:
                log(f"Скачиваю модель речи: {fn}")
            download_file(HF_URL.format(repo=repo, file=fn), dst, label=fn if required else "")
        except Exception as e:
            if required:
                raise
            try:  # необязательного файла нет на сайте - запоминаем и больше не спрашиваем
                d.mkdir(parents=True, exist_ok=True)
                absent.write_text("нет на сайте")
            except Exception:
                pass
    return str(d)


def add_cuda_dlls():
    """Подключает библиотеки CUDA, поставленные через pip (nvidia-cublas-cu12, nvidia-cudnn-cu12)."""
    if os.name != "nt":
        return
    for base in sys.path:
        for sub in glob.glob(os.path.join(base, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(sub)
                os.environ["PATH"] = sub + os.pathsep + os.environ.get("PATH", "")
            except Exception:
                pass


def read_wav_float(path):
    import wave
    with wave.open(path, "rb") as w:
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def transcribe(wav_path):
    """Возвращает список слов [{'w','s','e'}] или None, если распознавание недоступно."""
    if _WHISPER["failed"]:
        return None
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        log("Нет faster-whisper: клип будет без субтитров.")
        _WHISPER["failed"] = True
        return None
    add_cuda_dlls()
    devices = [_WHISPER["device"]] if _WHISPER["device"] else ["cuda", "cpu"]
    for dev in devices:
        try:
            if _WHISPER["model"] is None:
                log(f"Загружаю модель речи ({WHISPER_MODEL}, {dev})...")
                try:
                    path = whisper_model_path()
                except Exception as e:
                    log("Модель не скачалась напрямую:", str(e)[:100])
                    path = WHISPER_MODEL
                _WHISPER["model"] = WhisperModel(
                    path, device=dev, compute_type="float16" if dev == "cuda" else "int8")
            audio = read_wav_float(wav_path)
            segs, _ = _WHISPER["model"].transcribe(
                audio, language=(None if LANGUAGE == "auto" else LANGUAGE), word_timestamps=True, vad_filter=True)
            words = []
            for s in segs:
                for w in (s.words or []):
                    t = w.word.strip()
                    if t:
                        words.append({"w": t, "s": float(w.start), "e": float(w.end)})
            _WHISPER["device"] = dev
            return words
        except Exception as e:
            where = [l.strip() for l in traceback.format_exc().splitlines() if l.strip().startswith("File")][-2:]
            log(f"Распознавание на {dev} не вышло: {str(e)[:120]}")
            for w in where:
                log("   ", w[:160])
            _WHISPER["model"] = None
            _WHISPER["device"] = None
    _WHISPER["failed"] = True
    log("Субтитры отключены до конца запуска (клипы будут без них). Пришли мне строки выше.")
    return None


def extract_wav(video, start, dur, out):
    run([FFMPEG, "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{dur:.2f}",
         "-vn", "-ac", "1", "-ar", "16000", str(out)])


def snap_window(words, s0, e0, peak, lo, hi, v):
    """Двигает границы клипа к паузам в речи, чтобы не резать посреди фразы."""
    if not words:
        return s0, e0
    GAP = 0.45
    starts = [w["s"] for i, w in enumerate(words) if i == 0 or w["s"] - words[i - 1]["e"] >= GAP]
    ends = [w["e"] for i, w in enumerate(words) if i == len(words) - 1 or words[i + 1]["s"] - w["e"] >= GAP]

    def latest_before(vals, t, back):
        c = [v for v in vals if t - back <= v <= t]
        return max(c) if c else None

    def first_after(vals, t, fwd):
        c = [v for v in vals if t <= v <= t + fwd]
        return min(c) if c else None

    s = latest_before(starts, s0 + 1.5, v["snap"]) or first_after(starts, s0, 3) or s0
    e = first_after(ends, e0, v["snap"]) or latest_before(ends, e0, 3) or e0
    s, e = s - 0.25, e + 0.6
    e = max(e, peak + 3)
    if e - s > v["max"]:
        later = first_after(starts, e - v["max"], 15)
        s = (later - 0.25) if later else e - v["max"]
    if e - s < v["min"]:
        earlier = latest_before(starts, e - v["min"], 20)
        s = (earlier - 0.25) if earlier else e - v["min"]
    return max(lo, s), min(hi, e)


def ass_time(t):
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


_PFX = r"(?:на|по|ни|не|за|до|от|вы|об|при|пере|под|раз|съ|у)?"
BAD_RE = re.compile(
    r"^" + _PFX + r"ху[йяеиюо]"          # хуй, хуя, хуе..., нахуй, похуй
    r"|^хули$"
    r"|пизд"                              # пизда, пиздец, ...
    r"|^" + _PFX + r"еб"                  # ебать, заебись, выебываться
    r"|долбо[её]б|бляд|^бля"         # долбоеб, блядь, блять, бля
    r"|^сук(?:а|и|у|ой)$|^сучк|^сучар"    # сука, сучка
    r"|^муд[аио]"                         # мудак, мудила
    r"|^пид[оа]р|^пидр|^гандон|^залуп|^дроч|^шлюх"
)


IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
MAX_STICKERS = 15        # больше картинок на один клип не клеим (дальше обычная цензура звёздочками)


STICKER_PACK = None      # папка стримера внутри «стикеры» (ставится при выборе профиля)
STICKER_KEY = None       # имя профиля для файла группы.txt (5opka / имя профиля / авто)


def _read_rules(d, fallback=None):
    rules = []
    f = d / "слова.txt"
    if not f.exists():
        return rules
    for line in f.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        word, _, img = line.partition("=")
        word, img = word.strip().lower().replace("ё", "е"), img.strip()
        prefix = word.endswith("*")
        word = word.rstrip("*")
        path = None
        if img:
            for base in (d, fallback):
                if base and (base / img).exists():
                    path = str(base / img)
                    break
        rules.append((word, prefix, path))
    return rules


def _images_in(d):
    return sorted(str(p) for p in d.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXT) if d.is_dir() else []


def _pack_groups():
    """Файл стикеры/группы.txt: строки вида  профиль = группа  (профиль берёт ещё и картинки группы)."""
    out = {}
    f = Path(STICKERS_DIR) / "группы.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.split("#")[0].strip()
            if "=" in line:
                a, _, b = line.partition("=")
                out.setdefault(a.strip().lower(), []).extend(x.strip() for x in b.split(",") if x.strip())
    return out


def sticker_data():
    """Картинки и правила: папка выбранного стримера (стикеры/<имя>), его группы (см. группы.txt),
    потом общая папка стикеры. Читается при каждом клипе, можно менять на ходу."""
    root = Path(STICKERS_DIR)
    names = ([STICKER_PACK] if STICKER_PACK else [])
    if STICKER_KEY:
        names += _pack_groups().get(STICKER_KEY.lower(), [])
    packs, seen = [], set()
    for n in names:
        if n.lower() not in seen:
            seen.add(n.lower())
            packs.append(root / n)
    imgs = []
    for pk in packs:
        imgs += _images_in(pk)
    imgs = imgs or _images_in(root)
    rules = []
    for pk in packs:
        rules += _read_rules(pk, root)
    rules += _read_rules(root)
    return imgs, rules


def core_lower(w):
    m = re.match(r"^(\W*)([\w-]+?)(\W*)$", w)
    return m.group(2).lower().replace("ё", "е") if m else ""


def rule_for(low, rules):
    for word, prefix, img in rules or []:
        if word and (low.startswith(word) if prefix else low == word):
            return (True, img)
    return None


def is_hidden(low, rules):
    return bool(BAD_RE.search(low)) or rule_for(low, rules) is not None


def pick_sticker(low, imgs, rules):
    """Картинка для слова: из правила слова.txt, иначе файл с именем слова, иначе случайная."""
    r = rule_for(low, rules)
    if r and r[1]:
        return r[1]
    for p in imgs:
        if Path(p).stem.lower().replace("ё", "е") == low:
            return p
    return random.choice(imgs) if imgs else None


def censor_word(w, rules=None):
    """Оставляет у матерного слова первую и последнюю буквы: блять -> б***ь."""
    m = re.match(r"^(\W*)([\w-]+?)(\W*)$", w)
    if not m:
        return w
    pre, core, post = m.groups()
    low = core.lower().replace("ё", "е")
    if not is_hidden(low, rules):
        return w
    if len(core) <= 2:
        return pre + core[0] + "*" + post
    return pre + core[0] + "*" * (len(core) - 2) + core[-1] + post


def make_ass(words, t0, t1, path, y, stickers_out=None):
    """Субтитры по 2-4 слова с подсветкой. Слова под цензуру - картинкой (stickers_out), если есть стикеры."""
    imgs, rules = sticker_data() if CENSOR else ([], [])
    n_st = 0
    ws = [w for w in words if w["e"] > t0 and w["s"] < t1]
    chunks, cur = [], []
    for w in ws:
        raw = re.sub(r"[{}\\]", "", w["w"])
        sticker, ncore = None, 0
        if CENSOR and imgs and stickers_out is not None and n_st < MAX_STICKERS:
            low = core_lower(raw)
            if low and is_hidden(low, rules):
                sticker = pick_sticker(low, imgs, rules)
                ncore = len(low)
                if sticker:
                    n_st += 1
        txt = censor_word(raw, rules) if CENSOR else raw
        if SUB_UPPERCASE:
            txt = txt.upper()
        item = dict(w, w=txt, sticker=sticker, ncore=ncore)
        if cur:
            gap = item["s"] - cur[-1]["e"]
            chars = sum(len(c["w"]) + 1 for c in cur) + len(txt)
            if (len(cur) >= 4 or chars > 20 or gap > 0.7 or cur[-1]["w"][-1:] in ".!?"
                    or sticker or cur[-1].get("sticker")):
                chunks.append(cur)
                cur = []
        cur.append(item)
    if cur:
        chunks.append(cur)

    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Sub,{font},{size},&H0000E5FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,5,40,40,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ).format(W=OUT_W, H=OUT_H, font=SUB_FONT, size=SUB_SIZE)

    lines = []
    for ci, ch in enumerate(chunks):
        start = ch[0]["s"]
        end = ch[-1]["e"] + 0.2
        st = ch[0].get("sticker") if len(ch) == 1 else None
        if st:
            end = max(end, start + 0.5)
        if ci + 1 < len(chunks):
            end = min(end, chunks[ci + 1][0]["s"])
        if st:
            wpx = int(min(max(ch[0]["ncore"] * SUB_SIZE * 0.66 + 30, SUB_SIZE * 2.4), OUT_W - 100))
            stickers_out.append({"img": st, "s": max(start - t0, 0), "e": max(end - t0, 0.1),
                                 "w": wpx, "h": int(SUB_SIZE * 1.3)})
            continue
        parts = []
        for wi, w in enumerate(ch):
            nxt = ch[wi + 1]["s"] if wi + 1 < len(ch) else w["e"]
            cs = max(int(round((max(nxt, w["e"]) - w["s"]) * 100)), 1)
            parts.append("{\\k%d}%s" % (cs, w["w"]))
        text = "{\\an5\\pos(%d,%d)}" % (OUT_W // 2, y) + " ".join(parts)
        lines.append("Dialogue: 0,%s,%s,Sub,,0,0,0,,%s" % (ass_time(start - t0), ass_time(end - t0), text))
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(head + "\n".join(lines) + "\n")
    return len(chunks)


# ----------------------------------------------------------------------
# Раскладка кадра: игра+вебка или стример+чат
# ----------------------------------------------------------------------

ROOM_HIST = np.array([0.0044, 0.0054, 0.0017, 0.0002, 0.0072, 0.0151, 0.0218, 0.0028, 0.0025, 0.0129, 0.0079, 0.0001, 0.0001, 0.0001, 0.0, 0.0, 0.0022, 0.0025, 0.0002, 0.0, 0.0024, 0.0016, 0.0, 0.0, 0.0003, 0.0001, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0056, 0.0031, 0.0006, 0.0001, 0.0039, 0.0003, 0.0, 0.0, 0.0002, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0048, 0.0056, 0.002, 0.0, 0.015, 0.0014, 0.0, 0.0, 0.0146, 0.0025, 0.0, 0.0, 0.0035, 0.0, 0.0, 0.0, 0.0047, 0.005, 0.0023, 0.0, 0.0122, 0.0072, 0.0003, 0.0, 0.0369, 0.0336, 0.0, 0.0, 0.0216, 0.0142, 0.0, 0.0, 0.0033, 0.0015, 0.0006, 0.0001, 0.0035, 0.001, 0.0, 0.0, 0.0026, 0.0024, 0.0, 0.0, 0.0003, 0.0014, 0.0, 0.0, 0.0058, 0.0015, 0.0013, 0.0017, 0.0046, 0.0018, 0.0005, 0.0003, 0.0008, 0.001, 0.0006, 0.0011, 0.0002, 0.0002, 0.0004, 0.0013, 0.0047, 0.0035, 0.0035, 0.0023, 0.0183, 0.0043, 0.0032, 0.0087, 0.0213, 0.0099, 0.0139, 0.0094, 0.0028, 0.0063, 0.0056, 0.0119, 0.0094, 0.0022, 0.0023, 0.0028, 0.0424, 0.0264, 0.0145, 0.0193, 0.1068, 0.0849, 0.0329, 0.0092, 0.0021, 0.0017, 0.0, 0.0, 0.0032, 0.0031, 0.0013, 0.0027, 0.0104, 0.0123, 0.0052, 0.0032, 0.0129, 0.012, 0.0028, 0.0002, 0.0005, 0.0004, 0.0, 0.0, 0.0046, 0.003, 0.0012, 0.0009, 0.0046, 0.0035, 0.0033, 0.0012, 0.0087, 0.0052, 0.0011, 0.0004, 0.0007, 0.0009, 0.0001, 0.0, 0.0031, 0.003, 0.0024, 0.0002, 0.0061, 0.0036, 0.0057, 0.0003, 0.0178, 0.0041, 0.0007, 0.0003, 0.0031, 0.019, 0.0024, 0.0002])


def _hist(img):
    import cv2
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256]).flatten()
    return h / max(h.sum(), 1e-9)


def room_similarity(img, rect):
    """Насколько кусок кадра похож на комнату стримера (по цветам). 0..1"""
    H, W = img.shape[:2]
    x, y, w, h = rect
    crop = img[int(y * H):int((y + h) * H), int(x * W):int((x + w) * W)]
    if crop.size == 0:
        return 0.0
    return float(np.minimum(_hist(crop), ROOM_HIST).sum())


def region_similarity(img, rect, hist):
    H, W = img.shape[:2]
    x, y, w, h = rect
    crop = img[int(y * H):int((y + h) * H), int(x * W):int((x + w) * W)]
    if crop.size == 0:
        return 0.0
    return float(np.minimum(_hist(crop), hist).sum())


# ---------------- профили других стримеров (в т.ч. PNGtuber/VTuber без лица) ----------------

PROFILE_DIR = Path(__file__).resolve().parent / "profiles"
LAST_FILE = Path(__file__).resolve().parent / "last.json"
SOFT_MATCH = 0.12            # насколько кадр может не дотянуть до порога сцены, чтобы всё равно считать его этой сценой
ACTIVE_PROFILE = None        # None = все профили; иначе только выбранный (для профилей из папки profiles)
BUILTIN = "5opka"
AUTO_KEY = "__auto__"
NEW_KEY = "__new__"
FIX_PROFILE = "_исправления_5opka"   # сцены, которые вы запомнили кнопкой, для встроенного профиля 5opka
FRAMES_DIR = "_кадры"                # в clips/_кадры лежит по кадру от каждого клипа (для кнопки "запомнить сцену")
_PROFILES = {"loaded": False, "scenes": []}


def _tune_scene(sc):
    """Подправляет порог сцены по её цветам, чтобы и не пропускать свои кадры, и не ловить чужие.
    - слишком высокий порог (из-за того, что сцены в профиле похожи) смягчаем до 0.65 - свет в комнате меняется;
    - сцена из одного-двух цветов (почти чёрная заставка, однотонный фон) легко совпадает с любым тёмным/ровным кадром,
      поэтому для неё порог строже и "почти подошла" не разрешаем."""
    h = sc["hist_np"]
    top4 = float(np.sort(h)[-4:].sum())
    if float(h.max()) > 0.35:
        sc["thr_eff"], sc["soft"] = max(sc["thr"], 0.75), 0.0
    elif top4 > 0.6:
        sc["thr_eff"], sc["soft"] = max(min(sc["thr"], 0.65), 0.6), SOFT_MATCH / 2
    else:
        sc["thr_eff"], sc["soft"] = min(sc["thr"], 0.65), SOFT_MATCH


def load_profiles():
    if not _PROFILES["loaded"]:
        _PROFILES["loaded"] = True
        for f in sorted(PROFILE_DIR.glob("*.json")):
            try:
                data = json.load(open(f, encoding="utf-8"))
                for sc in data.get("scenes", []):
                    sc["profile"] = data.get("name", f.stem)
                    sc["hist_np"] = np.array(sc["hist"])
                    sc["fix"] = bool(sc.get("fix", False))
                    _tune_scene(sc)
                    _PROFILES["scenes"].append(sc)
            except Exception as e:
                log("Не прочитался профиль", f.name, str(e)[:60])
    return _PROFILES["scenes"]


def classify_custom(img, soft=True, fix_only=False):
    """Сцена из профилей других стримеров, подходящая к кадру (или None).
    soft=False: только уверенные совпадения (без "почти подошла")."""
    best, near = None, None
    for sc in load_profiles():
        if ACTIVE_PROFILE is not None and sc["profile"] != ACTIVE_PROFILE:
            continue
        if fix_only and not sc["fix"]:
            continue
        sim = region_similarity(img, sc["sig"], sc["hist_np"])
        thr = sc["thr_eff"]
        if sim >= thr:
            key = (1 if sc["fix"] else 0, 1 if sc["type"] == "split" else 0, sim)
            if best is None or key > best[0]:
                best = (key, sc)
        elif soft and sc["soft"] > 0 and sim >= thr - sc["soft"] and (near is None or sim - thr > near[0]):
            near = (sim - thr, sc)      # почти подошла: запасной вариант
            near_sim = sim
    if best:
        return best[1]
    if near:
        near[1]["_near_sim"] = near_sim
        return near[1]
    return None


def _best_shift(img, hist, base, dx_rng, dy_rng, step=0.02):
    """Двигает рамку base=(x,y,w,h) по кадру и ищет место, где цвета больше всего похожи на hist.
    Работает на уменьшенном кадре, поэтому быстро. -> (сходство, рамка)"""
    import cv2
    H, W = img.shape[:2]
    if W > 640:
        img = cv2.resize(img, (640, int(H * 640 / W)))
    x0, y0, w, h = base
    best = (-1.0, base)
    for dy in np.arange(dy_rng[0], dy_rng[1] + 1e-9, step):
        for dx in np.arange(dx_rng[0], dx_rng[1] + 1e-9, step):
            x, y = x0 + dx, y0 + dy
            if x < 0 or y < 0 or x + w > 1.0 or y + h > 1.0:
                continue
            sim = region_similarity(img, (x, y, w, h), hist)
            if sim > best[0]:
                best = (sim, (x, y, w, h))
    if step > 0.0051 and best[0] >= 0:       # уточняем место мелким шагом вокруг найденного
        bx, by = best[1][0] - x0, best[1][1] - y0
        return _best_shift(img, hist, base, (bx - step, bx + step), (by - step, by + step), step=0.005)
    return best


def shift_search(img):
    """Вебка есть, но стоит не там, где ждали (сдвинули, другой чат, другая высота). Ищем рядом.
    -> (метка, рамка) или None. Берём только уверенные совпадения и только если на старом месте её нет."""
    cands = []
    if USE_PRESETS:
        for name, r in CAM_RECTS.items():
            cands.append((f"сдвиг:{name}", r, ROOM_HIST, CAM_MATCH, (0.0, 0.08), (-0.25, 0.45)))
    for sc in load_profiles():
        if ACTIVE_PROFILE is not None and sc["profile"] != ACTIVE_PROFILE:
            continue
        if sc["type"] != "split":
            continue
        cands.append((f"{sc['profile']}:{sc['name']}~", tuple(sc["cam"]), sc["hist_np"],
                      max(sc["thr_eff"] - 0.05, 0.55), (-0.08, 0.08), (-0.45, 0.45)))
    best = None
    for label, base, hist, thr, dxr, dyr in cands:
        here = region_similarity(img, base, hist)
        sim, rect = _best_shift(img, hist, base, dxr, dyr)
        if sim >= thr and sim - here >= 0.12 and (best is None or sim > best[0]):
            best = (sim, label, rect)
    return (best[1], best[2], best[0]) if best else None


def build_profile(name, shots):
    """
    shots: список {"img": кадр, "name": str, "type": "split"|"full", "cam": (x,y,w,h), "chat": (x,y,w,h)|None}
    (рамки в долях кадра). Сохраняет profiles/<name>.json. Порог узнавания каждой сцены подбирается
    по тому, насколько она похожа на остальные.
    """
    scenes = []
    for sh in shots:
        scenes.append({"name": sh["name"], "type": sh["type"], "sig": list(sh["cam"]),
                       "cam": list(sh["cam"]), "chat": list(sh["chat"]) if sh.get("chat") else None,
                       "hist": [round(float(v), 4) for v in _hist(_crop_frac(sh["img"], sh["cam"]))]})
    for i, sc in enumerate(scenes):
        others = [region_similarity(shots[j]["img"], sc["sig"], np.array(sc["hist"]))
                  for j in range(len(scenes)) if j != i]
        m = max(others) if others else 0.3
        sc["thr"] = round(float(min(max(m + 0.15, 0.5), 0.8)), 2)
        if m > 0.7:
            log(f"Внимание: сцена «{sc['name']}» очень похожа на другую (сходство {m:.2f}). "
                "Лучше выбрать рамку, где сцены сильнее отличаются.")
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = PROFILE_DIR / (re.sub(r"[^\w-]+", "_", name) + ".json")
    json.dump({"name": name, "scenes": scenes}, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    _PROFILES["loaded"] = False
    _PROFILES["scenes"] = []
    return path


def _crop_frac(img, rect):
    H, W = img.shape[:2]
    x, y, w, h = rect
    return img[int(y * H):int((y + h) * H), int(x * W):int((x + w) * W)]


def parse_time(t):
    parts = [float(x) for x in t.strip().split(":")]
    sec = 0.0
    for x in parts:
        sec = sec * 60 + x
    return sec


def fetch_frame(source, t, out_png):
    """Один кадр из записи (ссылка Twitch или файл) в момент t секунд."""
    out_png = str(out_png)
    if os.path.exists(out_png):
        os.remove(out_png)
    if source.startswith("http"):
        tmp = Path(WORK_DIR) / "profile_tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        ytdlp(["--no-playlist", "-S", "res:1080", "--download-sections", f"*{int(t)}-{int(t) + 4}",
               "--merge-output-format", "mp4", "-o", str(tmp / "s.%(ext)s"), source])
        files = glob.glob(str(tmp / "s.*"))
        if files:
            run([FFMPEG, "-y", "-v", "error", "-ss", "1.5", "-i", files[0], "-frames:v", "1", out_png])
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        run([FFMPEG, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", source, "-frames:v", "1", out_png])
    return os.path.exists(out_png)


def pick_rect(img, prompt):
    """Просит выделить рамку мышкой. Возвращает (x, y, w, h) в долях кадра или None."""
    import cv2
    print(prompt)
    H, W = img.shape[:2]
    k = min(1.0, 1400 / W, 800 / H)
    disp = cv2.resize(img, (int(W * k), int(H * k))) if k < 1 else img
    try:
        x, y, w, h = cv2.selectROI("Выдели рамку и нажми Enter", disp, showCrosshair=False)
        cv2.destroyAllWindows()
        if w < 5 or h < 5:
            return None
        return (x / disp.shape[1], y / disp.shape[0], w / disp.shape[1], h / disp.shape[0])
    except Exception:
        txt = input("Окно не открылось. Введи рамку в процентах кадра: левый_край верх ширина высота "
                    "(например: 1 23 22 29), Enter - пропустить: ").strip()
        if not txt:
            return None
        a = [float(v) / 100 for v in txt.replace(",", ".").split()[:4]]
        return tuple(a) if len(a) == 4 else None


def run_profile_wizard(name, source):
    import cv2
    check_tools()
    os.makedirs(WORK_DIR, exist_ok=True)
    shots = []
    print("Сейчас по очереди покажем сцены стрима. Для каждой нужно время в записи, где эта сцена видна.")
    while True:
        t = input("\nВремя сцены в записи (например 0:15:30). Пустая строка - закончить: ").strip()
        if not t:
            break
        png = Path(WORK_DIR) / f"profile_{len(shots)}.png"
        try:
            ok = fetch_frame(source, parse_time(t), png)
        except Exception as e:
            ok = False
            log("Ошибка:", str(e)[:80])
        if not ok:
            print("Кадр достать не получилось, попробуй другое время.")
            continue
        img = cv2.imread(str(png))
        typ = input("Какая это сцена?  1 - игра/видео, а стример (аватар) в маленькой рамке;"
                    "  2 - стример крупно на весь кадр:  ").strip()
        typ = "full" if typ == "2" else "split"
        cam = pick_rect(img, "Выдели мышкой " + ("рамку с аватаром/вебкой" if typ == "split"
                                                 else "самого стримера/аватара (главную часть кадра)")
                        + " и нажми Enter.")
        if not cam:
            print("Рамка не выбрана, сцену пропускаю.")
            continue
        chat = None
        if typ == "full":
            chat = pick_rect(img, "Теперь выдели ЧАТ на кадре (нижнюю часть с новыми сообщениями) и нажми Enter. "
                                  "Если чата нет, просто нажми Enter без выделения.")
        sname = input("Короткое название сцены (например: игра, разговор): ").strip() or f"сцена{len(shots) + 1}"
        shots.append({"img": img, "name": sname, "type": typ, "cam": cam, "chat": chat})
        os.remove(png)
    if not shots:
        print("Сцен нет, профиль не создан.")
        return
    path = build_profile(name, shots)
    print(f"\nГотово! Профиль сохранён: {path}")
    print("Теперь запускай запись как обычно, программа сама узнает эти сцены.")


def add_scene(profile, img, name, typ, cam, chat=None):
    """Добавляет одну запомненную сцену в профиль (создаёт профиль, если его ещё нет).
    Эта сцена главнее остальных: ею исправляют неверно распознанную раскладку."""
    pname = FIX_PROFILE if profile == BUILTIN else profile
    path = PROFILE_DIR / (re.sub(r"[^\w-]+", "_", pname) + ".json")
    data = {"name": pname, "scenes": []}
    if path.exists():
        try:
            data = json.load(open(path, encoding="utf-8"))
        except Exception:
            pass
    others = [region_similarity(img, sc["sig"], np.array(sc["hist"])) for sc in data["scenes"] if sc["name"] != name]
    m = max(others) if others else 0.3
    sc = {"name": name, "type": typ, "sig": list(cam), "cam": list(cam),
          "chat": list(chat) if chat else None, "fix": True,
          "hist": [round(float(v), 4) for v in _hist(_crop_frac(img, cam))],
          "thr": round(float(min(max(m + 0.15, 0.6), 0.8)), 2)}
    data["scenes"] = [x for x in data["scenes"] if x["name"] != name] + [sc]
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    json.dump(data, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    _PROFILES["loaded"] = False
    _PROFILES["scenes"] = []
    return path


def run_scene_wizard(image, profile):
    import cv2
    check_tools()
    img = cv2.imread(image)
    if img is None:
        sys.exit("Не могу открыть картинку " + image)
    apply_profile_choice(profile)
    print("Кадр:", image)
    before = decide_layout([img])
    print("Сейчас программа считает так:", before["kind"])
    typ = input("Какая здесь сцена?  1 - игра/видео, а стример (вебка/аватар) в маленькой рамке;"
                "  2 - стример крупно на весь кадр:  ").strip()
    typ = "full" if typ == "2" else "split"
    cam = pick_rect(img, "Выдели мышкой " + ("рамку с вебкой/аватаром" if typ == "split"
                                             else "самого стримера (главную часть кадра)") + " и нажми Enter.")
    if not cam:
        print("Рамка не выбрана, ничего не запомнил.")
        return
    chat = None
    if typ == "full":
        chat = pick_rect(img, "Теперь выдели ЧАТ (нижнюю часть) и нажми Enter. Если чата нет, просто Enter.")
    name = input("Короткое название сцены (например: игра, разговор): ").strip() or "моя сцена"
    path = add_scene(profile, img, name, typ, cam, chat)
    apply_profile_choice(profile)
    after = decide_layout([img])
    print(f"\nЗапомнил сцену «{name}». Файл: {path}")
    print("Теперь на этом кадре программа видит:", after["kind"], "|", after.get("label", ""))
    print("Дальше клипы с такой сценой будут резаться правильно.")


def classify_frame(img):
    """'game' / 'video' (вебка в рамке), 'talk' (стример на весь кадр) или None."""
    sims = {name: room_similarity(img, r) for name, r in CAM_RECTS.items()}
    best = max(sims, key=sims.get)
    if sims[best] >= CAM_MATCH:
        return best
    if room_similarity(img, TALK_CENTER_RECT) >= TALK_MATCH:
        return "talk"
    return None


_FACE = {"init": False, "yunet": None, "haar": None}
YUNET_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
HAAR_URL = "https://raw.githubusercontent.com/opencv/opencv/4.x/data/haarcascades/haarcascade_frontalface_alt2.xml"


def _init_faces():
    import cv2
    if _FACE["init"]:
        return
    _FACE["init"] = True
    tools = Path(WORK_DIR) / "tools"
    try:
        if hasattr(cv2, "FaceDetectorYN"):
            p = tools / "yunet.onnx"
            if not p.exists():
                log("Скачиваю маленькую модель поиска лица (один раз)...")
                download_file(YUNET_URL, p)
            _FACE["yunet"] = str(p)
    except Exception as e:
        log("Модель лица не скачалась:", str(e)[:80])
    if not hasattr(cv2, "CascadeClassifier"):
        # в этой версии OpenCV запасного поиска нет - это нормально, основной (YuNet) работает без него
        if not _FACE["yunet"]:
            log("Поиск лица недоступен в этой версии OpenCV: вебка будет искаться по цвету и рамке.")
        return
    try:
        base = getattr(getattr(cv2, "data", None), "haarcascades", "")
        p = os.path.join(base, "haarcascade_frontalface_alt2.xml") if base else ""
        if not (p and os.path.exists(p)):
            p = str(tools / "haar_alt2.xml")
            if not os.path.exists(p):
                download_file(HAAR_URL, p)
        c = cv2.CascadeClassifier(p)
        if not c.empty():
            _FACE["haar"] = c
    except Exception as e:
        log("Запасной поиск лица не скачался:", str(e)[:80])


def detect_faces_norm(img):
    """Лица на кадре: список (центр x, центр y, ширина) в долях кадра."""
    import cv2
    _init_faces()
    H, W = img.shape[:2]
    if _FACE["yunet"]:
        try:
            det = cv2.FaceDetectorYN.create(_FACE["yunet"], "", (W, H), 0.7, 0.3, 5000)
            det.setInputSize((W, H))
            _, fs = det.detect(img)
            if fs is not None and len(fs):
                return [((x + w / 2) / W, (y + h / 2) / H, w / W) for x, y, w, h in fs[:, :4]]
        except Exception as e:
            log("YuNet не сработал:", str(e)[:80])
    if _FACE["haar"] is not None:
        scale = 1280.0 / W if W > 1280 else 1.0
        small = cv2.resize(img, (int(W * scale), int(H * scale))) if scale != 1.0 else img
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        sh, sw = gray.shape
        fs = _FACE["haar"].detectMultiScale(gray, 1.1, 5, minSize=(int(sw * 0.03), int(sw * 0.03)))
        return [((x + w / 2) / sw, (y + h / 2) / sh, w / sw) for x, y, w, h in fs]
    return []


def refine_cam_rect(img, face):
    """Подбирает рамку вебки вокруг лица по резким границам рамки. -> (x, y, w, h) в долях кадра."""
    import cv2
    H, W = img.shape[:2]
    cx, cy, fw = face
    g = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (3, 3), 0).astype(np.float32)
    dx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3))
    dy = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
    best = None
    for sc in np.arange(2.0, 6.01, 0.25):
        for asp in (4 / 3, 16 / 9, 1.0):
            wpx = sc * fw * W
            hpx = wpx / asp
            if wpx > 0.45 * W or hpx > 0.6 * H:
                continue
            for fx in (0.35, 0.5, 0.65):
                for fy in (0.35, 0.5, 0.65):
                    x0, y0 = cx * W - fx * wpx, cy * H - fy * hpx
                    x1, y1 = x0 + wpx, y0 + hpx
                    if x0 < 0.02 * W: x0 = 0
                    if y0 < 0.02 * H: y0 = 0
                    if x1 > 0.98 * W: x1 = W - 1
                    if y1 > 0.98 * H: y1 = H - 1
                    if x0 < 0 or y0 < 0 or x1 >= W or y1 >= H:
                        continue
                    a, b, c, d = int(x0), int(y0), int(x1), int(y1)
                    if c - a < 40 or d - b < 30:
                        continue
                    sides = []
                    if a > 3: sides.append(dx[b:d, max(a - 1, 0):a + 2].mean())
                    if c < W - 4: sides.append(dx[b:d, c - 1:c + 2].mean())
                    if b > 3: sides.append(dy[max(b - 1, 0):b + 2, a:c].mean())
                    if d < H - 4: sides.append(dy[d - 1:d + 2, a:c].mean())
                    if len(sides) < 2:
                        continue
                    inner = (dx[b:d, a:c].mean() + dy[b:d, a:c].mean()) / 2
                    score = (0.5 * min(sides) + 0.5 * float(np.mean(sides))) / (inner + 8)
                    if best is None or score > best[0]:
                        best = (score, (x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H))
    return tuple(float(v) for v in best[1]) if best else None


def auto_classify(images):
    """Для незнакомого стримера: ищет лицо и по нему решает, где вебка."""
    talk, game = [], []
    for im in images:
        faces = detect_faces_norm(im)
        if not faces:
            continue
        f = max(faces, key=lambda t: t[2])
        if f[2] >= TALK_FACE_MIN:
            talk.append(f)
        else:
            game.append((im, f))
    if not talk and not game:
        return None
    if len(talk) >= len(game):
        return {"kind": "auto_talk", "cx": float(np.median([t[0] for t in talk])),
                "votes": {"auto_talk": len(talk)}}
    rects = [r for r in (refine_cam_rect(im, f) for im, f in game) if r]
    if not rects:
        return None
    return {"kind": "auto_game", "rect": tuple(float(v) for v in np.median(np.array(rects), axis=0)),
            "votes": {"auto_game": len(game)}}


def grab_frames(video, t0, t1, maxn=8):
    import cv2
    n = max(2, min(maxn, int((t1 - t0) / 2.5)))
    times = np.linspace(t0 + 1, max(t1 - 1, t0 + 1.5), n)
    tmp = tempfile.mkdtemp(prefix="frames_")
    imgs = []
    for k, t in enumerate(times):
        p = os.path.join(tmp, f"f{k}.jpg")
        run([FFMPEG, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-q:v", "3", p])
        if not os.path.exists(p):   # запасной вариант: точная перемотка (медленнее, но надёжнее)
            run([FFMPEG, "-y", "-v", "error", "-i", str(video), "-ss", f"{t:.2f}", "-frames:v", "1", "-q:v", "3", p])
        im = cv2.imread(p) if os.path.exists(p) else None
        if im is not None:
            imgs.append(im)
    shutil.rmtree(tmp, ignore_errors=True)
    return imgs


def _face_in(face, rect, pad=0.12):
    cx, cy, _ = face
    x, y, w, h = rect
    return x - pad * w <= cx <= x + w * (1 + pad) and y - pad * h <= cy <= y + h * (1 + pad)


def verify_split(images, info):
    """Страховка: проверяет, что в выбранной рамке на кадрах правда вебка (похожие цвета или лицо).
    Если нет - ищет вебку по лицу в другом месте, а если и так не нашли, делает безопасный обзорный вариант
    (вместо клипа, где внизу вместо вебки чат)."""
    ref = info.get("ref")
    if not ref or len(images) < 2:
        return info
    hist, thr = ref
    rect = tuple(CAM_RECTS[info["kind"]]) if info["kind"] in CAM_RECTS else tuple(info["rect"])
    oks, outside = [], []
    for im in images:
        if region_similarity(im, rect, hist) >= thr:
            oks.append(True)
            continue
        try:
            faces = detect_faces_norm(im)
        except Exception:
            faces = []
        if any(_face_in(f, rect) for f in faces):
            oks.append(True)
        else:
            oks.append(False)
            if faces:
                outside.append((max(faces, key=lambda t: t[2]), im))
    if sum(oks) / len(oks) >= 0.6:
        return info
    log(f"Проверка: в выбранной рамке вебки не видно ({len(oks) - sum(oks)} кадров из {len(oks)}).")
    if len(outside) >= 2:
        med = np.median(np.array([f[:2] for f, _ in outside]), axis=0)
        agree = [(f, im) for f, im in outside if abs(f[0] - med[0]) < 0.06 and abs(f[1] - med[1]) < 0.08]
        if len(agree) >= 2:
            f, im = min(agree, key=lambda t: abs(t[0][0] - med[0]) + abs(t[0][1] - med[1]))
            ow, oh = rect[2], rect[3]
            nx = min(max(f[0] - ow / 2, 0.0), 1.0 - ow)
            ny = min(max(f[1] - oh * 0.45, 0.0), 1.0 - oh)
            new = (nx, ny, ow, oh)
            try:      # уточняем по цветам комнаты: рамка чуть сдвигается туда, где похоже на вебку
                sim, better = _best_shift(im, hist, new, (-0.05, 0.05), (-0.06, 0.06), step=0.01)
                if sim >= thr:
                    new = better
            except Exception:
                pass
            log("Нашёл вебку по лицу в другом месте кадра и взял её.")
            return {"kind": "auto_game", "rect": tuple(float(v) for v in new), "votes": info.get("votes", {}),
                    "label": "по лицу"}
    log("Вебку найти не удалось: делаю обзорный вариант (кадр целиком по центру, сверху и снизу размытие).")
    return {"kind": "fit", "votes": info.get("votes", {})}


def decide_layout(images, forced="auto"):
    """Смотрит на несколько кадров и решает, какая раскладка нужна."""
    votes, scenes, shifted = {}, {}, []
    for im in images:
        kind = classify_frame(im) if USE_PRESETS else None
        if kind and classify_custom(im, soft=False, fix_only=True):
            kind = None            # вы сами запомнили здесь другую сцену: она главнее встроенных рамок
        if kind:
            votes[kind] = votes.get(kind, 0) + 1
            continue
        sc = classify_custom(im, soft=False)
        if sc:
            label = f"{sc['profile']}:{sc['name']}"
            votes[label] = votes.get(label, 0) + 1
            scenes[label] = sc
            continue
        try:
            sh = shift_search(im)
        except Exception as e:
            log("Поиск со сдвигом не сработал:", str(e)[:60])
            sh = None
        sc = classify_custom(im)       # "почти подошла"
        if sh and not (sc and sc.get("_near_sim", 0) >= sh[2] - 0.08):
            votes[sh[0]] = votes.get(sh[0], 0) + 1
            shifted.append(sh[:2])
            continue
        if sc:
            label = f"{sc['profile']}:{sc['name']}"
            votes[label] = votes.get(label, 0) + 1
            scenes[label] = sc
    best = max(votes, key=votes.get) if votes else None
    if best and forced == "auto" and any(l == best for l, _ in shifted):
        rect = tuple(float(v) for v in np.median(np.array([r for l, r in shifted if l == best]), axis=0))
        log(f"Вебка стоит не на привычном месте, нашёл её рядом ({best})")
        hist, thr = (ROOM_HIST, CAM_MATCH - 0.15)
        for sc in load_profiles():
            if best == f"{sc['profile']}:{sc['name']}~":
                hist, thr = sc["hist_np"], sc["thr_eff"] - 0.12
        return {"kind": "custom_split", "rect": rect, "votes": votes, "label": best, "ref": (hist, thr)}
    if best in scenes and forced == "auto":
        sc = scenes[best]
        if sc["type"] == "split":
            info = {"kind": "custom_split", "rect": tuple(sc["cam"]), "votes": votes, "label": best,
                    "ref": (sc["hist_np"], sc["thr_eff"] - 0.12)}
            return verify_split(images, info) if forced == "auto" else info
        x, y, w, h = sc["cam"]
        return {"kind": "custom_full", "cx": x + w / 2, "chat": tuple(sc["chat"]) if sc.get("chat") else None,
                "votes": votes, "label": best}
    if best is None and forced == "auto" and AUTO_DETECT:
        auto = auto_classify(images)
        if auto:
            return auto
    if forced == "talk":
        best = "talk"
    elif forced == "game" and best not in ("game", "video"):
        best = "game"
    elif best is None and forced == "auto":
        return {"kind": "fit", "votes": votes}
    elif best is None or best in scenes:
        best = "game"
    info = {"kind": best, "votes": votes, "cx": TALK_FACE_FALLBACK_CX}
    if best in CAM_RECTS and forced == "auto":
        info["ref"] = (ROOM_HIST, CAM_MATCH - 0.15)
        return verify_split(images, info)
    return info


def cam_rect_for(info, vw, vh):
    """Прямоугольник вебки в пикселях."""
    kind = info["kind"]
    if kind in ("auto_game", "custom_split"):
        x, y, w, h = info["rect"]
        return int(x * vw), int(y * vh), int(w * vw), int(h * vh)
    if kind in CAM_RECTS:
        x, y, w, h = CAM_RECTS[kind]
        return int(x * vw), int(y * vh), int(w * vw), int(h * vh)
    x, y, w, h = CAM_RECTS["game"]
    return int(x * vw), int(y * vh), int(w * vw), int(h * vh)


def balls_files():
    d = Path(BALLS_DIR)
    return sorted(str(p) for p in d.iterdir() if p.suffix.lower() in VIDEO_EXT) if d.is_dir() else []


def ensure_balls():
    """Если папка залипалок пуста, рисует их сама (один раз, пара минут)."""
    if balls_files():
        return True
    try:
        import balls as _balls
        log(f"Папка «{BALLS_DIR}» пуста. Рисую {BALLS_COUNT} разных залипалок (один раз, несколько минут)...")
        _balls.generate(BALLS_DIR, BALLS_COUNT, BALLS_SECONDS or None, FFMPEG, log)
    except Exception as e:
        log("Залипалки нарисовать не получилось:", str(e)[:150])
    return bool(balls_files())


_BALLS_META = {}


def balls_meta(f):
    """Длина залипалки и моменты, где начинаются её раунды (файл .json рядом, его пишет генератор)."""
    if f not in _BALLS_META:
        meta = {"dur": 0.0, "rounds": [0.0]}
        try:
            side = os.path.splitext(f)[0] + ".json"
            if os.path.exists(side):
                meta.update(json.load(open(side, encoding="utf-8")))
        except Exception:
            pass
        if not meta.get("dur"):
            meta["dur"] = probe_duration(f) or 10.0
        _BALLS_META[f] = meta
    return _BALLS_META[f]


class BallsReel:
    """Залипалки идут одна за другой: когда одна кончилась (на логическом конце), сразу начинается следующая.
    Состояние помнится, поэтому в "минутках" следующий кусок продолжает с того места, где кончился прошлый."""

    def __init__(self, random_start=True):
        self.files = balls_files()
        random.shuffle(self.files)
        self.i, self.off = 0, 0.0
        if random_start and self.files:
            self.off = random.choice(balls_meta(self.files[0])["rounds"][:-1] or [0.0])

    def plan(self, dur):
        """Список (файл, с какой секунды) на dur секунд и сдвиг позиции вперёд."""
        n = len(self.files)
        segs, need, i, off = [], dur + 0.5, self.i, self.off
        while need > 0 and len(segs) < 14:
            f = self.files[i % n]
            segs.append((f, off))
            need -= balls_meta(f)["dur"] - off
            i, off = i + 1, 0.0
        pos, i = self.off + dur, self.i
        while True:
            d = balls_meta(self.files[i % n])["dur"]
            if pos < d:
                break
            pos, i = pos - d, i + 1
        self.i, self.off = i % n, pos
        return segs


def balls_inputs(segs):
    out = []
    for f, off in segs:
        out += ["-ss", f"{off:.2f}", "-i", os.path.abspath(f)]
    return out


def balls_chain(first, n, w, h):
    """Куски графа: n входов залипалок (с номера first) склеиваются подряд в [bl] размером w x h."""
    parts = [f"[{first + k}:v]fps=30,scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1[bs{k}]"
             for k in range(n)]
    if n == 1:
        return parts[0].replace("[bs0]", "[bl]")
    return ";".join(parts) + ";" + "".join(f"[bs{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0[bl]"


def append_balls(graph, first, n, h):
    """Дописывает к графу залипалку под картинкой (граф должен заканчиваться на [stack])."""
    head, sep, tail = graph.rpartition("[stack]")
    assert sep and not tail
    return head + "[stk0];" + balls_chain(first, n, OUT_W, h) + ";[stk0][bl]vstack=inputs=2[stack]"


def layout_graph(info, vw, vh, balls=False):
    """С balls=True все полосы раскладки сжимаются, чтобы внизу осталось BALLS_H для залипалки.
    Картинку залипалки потом дописывает append_balls."""
    if not balls:
        return _layout_graph(info, vw, vh)
    global OUT_H, GAME_TOP_H, GAME_CAM_H, TALK_TOP_H, TALK_CHAT_H
    keep = (OUT_H, GAME_TOP_H, GAME_CAM_H, TALK_TOP_H, TALK_CHAT_H)
    k = (OUT_H - BALLS_H) / OUT_H
    try:
        OUT_H = (keep[0] - BALLS_H) // 2 * 2
        GAME_TOP_H = int(keep[1] * k) // 2 * 2
        GAME_CAM_H = OUT_H - GAME_TOP_H
        TALK_TOP_H = int(keep[3] * k) // 2 * 2
        TALK_CHAT_H = OUT_H - TALK_TOP_H
        g, seam = _layout_graph(info, vw, vh)
    finally:
        OUT_H, GAME_TOP_H, GAME_CAM_H, TALK_TOP_H, TALK_CHAT_H = keep
    if seam in (1470, 1350):          # у этих раскладок шов задан числом, а не высотой полосы
        seam = int(seam * k)
    return g, seam


def chop_balls_graph(info, vw, vh, first=1, n=1):
    """Для "минуток" с залипалкой: сверху лицо (если вебка найдена), посередине всё видео целиком,
    снизу залипалка. Без вебки: видео сверху на размытом фоне, снизу залипалка."""
    kind = info.get("kind")
    cam = None
    if kind in ("game", "video", "custom_split", "auto_game"):
        try:
            cam = cam_rect_for(info, vw, vh)
        except Exception:
            cam = None
    if cam:
        mid_h = min(int(OUT_W * vh / vw) // 2 * 2, 900)
        cam_h = 480
        bal_h = OUT_H - cam_h - mid_h
        if bal_h < 500:
            cam_h = max(320, cam_h - (500 - bal_h) // 2 * 2)
            bal_h = OUT_H - cam_h - mid_h
        cx, cy, cw, ch = cam
        g = (f"[0:v]split=2[a][b];"
             f"[a]scale={OUT_W}:{mid_h}:force_original_aspect_ratio=decrease,pad={OUT_W}:{mid_h}:(ow-iw)/2:(oh-ih)/2[mid];"
             f"[b]crop={cw}:{ch}:{cx}:{cy},scale={OUT_W}:{cam_h}:force_original_aspect_ratio=increase,"
             f"crop={OUT_W}:{cam_h}[cam];[cam][mid]vstack=inputs=2[top];")
    else:
        bal_h = BALLS_CHOP_H
        top_h = OUT_H - bal_h
        g = (f"[0:v]split=2[bg][fg];"
             f"[bg]scale={OUT_W}:{top_h}:force_original_aspect_ratio=increase,crop={OUT_W}:{top_h},boxblur=30:5[b];"
             f"[fg]scale={OUT_W}:{top_h}:force_original_aspect_ratio=decrease[f];[b][f]overlay=(W-w)/2:(H-h)/2[top];")
    g += balls_chain(first, n, OUT_W, bal_h) + ";[top][bl]vstack=inputs=2[stack]"
    return g, OUT_H - bal_h + 90          # субтитры ложатся на верх залипалки


def _layout_graph(info, vw, vh):
    """Кусок filter_complex: из входа [0:v] делает [stack] 1080x1920. Возвращает (граф, y_шва)."""
    if info["kind"] == "fit":
        g = (f"[0:v]split=2[bg][fg];"
             f"[bg]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{OUT_H},boxblur=30:5[b];"
             f"[fg]scale={OUT_W}:-2[f];[b][f]overlay=(W-w)/2:(H-h)/2[stack]")
        return g, 1470
    if info["kind"] == "auto_talk" or (info["kind"] == "custom_full" and not info.get("chat")):
        cw = int(vh * OUT_W / OUT_H)
        x0 = int(min(max(info["cx"] * vw - cw / 2, 0), vw - cw))
        return f"[0:v]crop={cw}:{vh}:{x0}:0,scale={OUT_W}:{OUT_H}[stack]", 1350
    if info["kind"] == "custom_full" and info.get("chat"):
        cw = int(vh * OUT_W / TALK_TOP_H)
        x0 = int(min(max(info["cx"] * vw - cw / 2, 0), vw - cw))
        rx, ry, rw, rh = info["chat"]
        g = (f"[0:v]split=2[a][b];"
             f"[a]crop={cw}:{vh}:{x0}:0,scale={OUT_W}:{TALK_TOP_H}[top];"
             f"[b]crop={max(int(rw * vw), 16)}:{max(int(rh * vh), 16)}:{int(rx * vw)}:{int(ry * vh)},"
             f"scale={OUT_W}:{TALK_CHAT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{TALK_CHAT_H}[bot];"
             f"[top][bot]vstack=inputs=2[stack]")
        return g, TALK_TOP_H
    if info["kind"] in ("auto_game", "custom_split"):
        cw = int(vh * OUT_W / GAME_TOP_H)
        rx, ry, rw, rh = info["rect"]
        if rx + rw / 2 < 0.5:
            x0 = min(int((rx + rw + 0.03) * vw), vw - cw)
        else:
            x0 = max(int((rx - 0.03) * vw) - cw, 0)
        cx, cy, cwid, chei = cam_rect_for(info, vw, vh)
        g = (f"[0:v]split=2[a][b];"
             f"[a]crop={cw}:{vh}:{x0}:0,scale={OUT_W}:{GAME_TOP_H}[top];"
             f"[b]crop={cwid}:{chei}:{cx}:{cy},"
             f"scale={OUT_W}:{GAME_CAM_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{GAME_CAM_H}[bot];"
             f"[top][bot]vstack=inputs=2[stack]")
        return g, GAME_TOP_H
    if info["kind"] == "talk":
        cw = int(vh * OUT_W / TALK_TOP_H)
        x0 = int(min(max(info.get("cx", TALK_FACE_FALLBACK_CX) * vw - cw / 2, 0), vw - cw, TALK_RIGHT_LIMIT * vw - cw))
        rx, ry, rw, rh = TALK_CHAT_RECT
        g = (f"[0:v]split=2[a][b];"
             f"[a]crop={cw}:{vh}:{x0}:0,scale={OUT_W}:{TALK_TOP_H}[top];"
             f"[b]crop={int(rw * vw)}:{int(rh * vh)}:{int(rx * vw)}:{int(ry * vh)},"
             f"scale={OUT_W}:{TALK_CHAT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{TALK_CHAT_H}[bot];"
             f"[top][bot]vstack=inputs=2[stack]")
        return g, TALK_TOP_H
    cw = int(vh * OUT_W / GAME_TOP_H)
    x0 = int(min(GAME_CROP_X0 * vw, vw - cw))
    cx, cy, cwid, chei = cam_rect_for(info, vw, vh)
    g = (f"[0:v]split=2[a][b];"
         f"[a]crop={cw}:{vh}:{x0}:0,scale={OUT_W}:{GAME_TOP_H}[top];"
         f"[b]crop={cwid}:{chei}:{cx}:{cy},"
         f"scale={OUT_W}:{GAME_CAM_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{GAME_CAM_H}[bot];"
         f"[top][bot]vstack=inputs=2[stack]")
    return g, GAME_TOP_H


# ----------------------------------------------------------------------
# Сборка одного клипа
# ----------------------------------------------------------------------

def versions():
    v = [{"name": "с-контекстом", "pre": PRE_SECONDS, "post": POST_SECONDS, "min": MIN_LEN,
          "max": MAX_LEN, "snap": 10}]
    if SHORT_VERSION:
        v.append({"name": "коротко", "pre": SHORT_VERSION["pre"], "post": SHORT_VERSION["post"],
                  "min": SHORT_VERSION["min"], "max": SHORT_VERSION["max"], "snap": 4})
    return v


VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")


def pick_insert():
    """Случайное видео из папки вставок или None, если папка пуста или вставки выключены."""
    if INSERT_ON is False:
        return None
    d = Path(INSERT_DIR)
    if not d.is_dir():
        return None
    files = sorted(str(p) for p in d.iterdir() if p.suffix.lower() in VIDEO_EXT)
    return random.choice(files) if files else None


def insert_point(words, s, dur):
    """Где остановить клип: пауза в речи ближе всего к середине, иначе ровно середина."""
    mid = dur / 2
    best = None
    if words:
        ws = [w for w in words if w["e"] > s and w["s"] < s + dur]
        for a, b in zip(ws, ws[1:]):
            if b["s"] - a["e"] >= 0.25:
                t = (a["e"] + b["s"]) / 2 - s
                if 2 <= t <= dur - 2 and abs(t - mid) <= 6 and (best is None or abs(t - mid) < abs(best - mid)):
                    best = t
    return best if best is not None else mid


def detect_green_bg(path):
    """Если по углам видео зелёный фон, возвращает его цвет '0xRRGGBB', иначе None."""
    try:
        r = subprocess.run([FFMPEG, "-v", "error", "-ss", "0.3", "-i", str(path), "-frames:v", "1",
                            "-vf", "scale=40:40", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        a = np.frombuffer(r.stdout, dtype=np.uint8)
        if a.size != 40 * 40 * 3:
            return None
        a = a.reshape(40, 40, 3).astype(float)
        corners = [a[:4, :4], a[:4, -4:], a[-4:, :4], a[-4:, -4:]]
        cols = [c.reshape(-1, 3).mean(axis=0) for c in corners]
        green = [c for c in cols if c[1] > 90 and c[1] > c[0] + 40 and c[1] > c[2] + 40]
        if len(green) < 3:       # зелёные минимум три угла из четырёх
            return None
        m = np.mean(green, axis=0)
        return "0x%02X%02X%02X" % tuple(int(round(v)) for v in m)
    except Exception:
        return None


def insert_video(clip, ins, t, out_path, mode=None):
    """Две формы вставки.
    "пауза": клип идёт до секунды t, кадр замирает, играет твоё видео, потом клип продолжается.
    "поверх": клип не останавливается, твоё видео играет по центру кадра поверх него.
    Возвращает, на сколько секунд ролик стал длиннее (в режиме "поверх" на 0)."""
    mode = mode or INSERT_MODE
    d = min(probe_duration(ins), INSERT_MAX_SEC)
    if mode == "поверх":
        d = min(d, max(0.5, probe_duration(clip) - t - 0.1))
    if d <= 0.2:
        raise RuntimeError("видео вставки не читается")
    clip_audio, ins_audio = probe_has_audio(clip), probe_has_audio(ins)
    W, H = OUT_W, OUT_H
    key = None
    if INSERT_GREEN_KEY is True:
        key = detect_green_bg(ins) or "0x00FF00"
    elif INSERT_GREEN_KEY == "auto":
        key = detect_green_bg(ins)
    if key:
        log(f"Во вставке вырезаю зелёный фон ({key}).")
    for despill in ((True, False) if key else (False,)):
        try:
            if mode == "поверх":
                return _insert_overlay_run(clip, ins, t, out_path, d, clip_audio, ins_audio, key, despill)
            return _insert_run(clip, ins, t, out_path, d, clip_audio, ins_audio, key, despill)
        except RuntimeError:
            if not (key and despill):
                raise
    return d


def _key_filter(key, despill):
    if not key:
        return ""
    f = f",chromakey=color={key}:similarity={INSERT_KEY_SIMILARITY}:blend=0.08"
    if despill:
        f += ",despill=type=green"
    return f + ",format=yuva420p"


def _insert_overlay_run(clip, ins, t, out_path, d, clip_audio, ins_audio, key, despill):
    W, H = OUT_W, OUT_H
    tw = max(2, int(W * INSERT_CENTER_WIDTH) // 2 * 2)
    g = (f"[0:v]fps=30,setsar=1[base];"
         f"[1:v]fps=30,scale={tw}:{H}:force_original_aspect_ratio=decrease,"
         f"scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,trim=end={d:.3f},"
         f"setpts=PTS-STARTPTS+{t:.3f}/TB{_key_filter(key, despill)}[iv];"
         f"[base][iv]overlay=(W-w)/2:(H-h)/2:eof_action=pass:enable='between(t,{t:.3f},{t + d:.3f})',"
         f"format=yuv420p[v]")
    maps = ["-map", "[v]"]
    if clip_audio:
        fmt = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
        if ins_audio:
            ms = int(t * 1000)
            g += (f";[0:a]{fmt},volume={INSERT_DUCK}:enable='between(t,{t:.3f},{t + d:.3f})'[am];"
                  f"[1:a]{fmt},atrim=end={d:.3f},asetpts=PTS-STARTPTS,adelay={ms}|{ms}[ai];"
                  f"[am][ai]amix=inputs=2:duration=first:normalize=0[a]")
        else:
            g += f";[0:a]{fmt}[a]"
        maps += ["-map", "[a]"]
    cmd = [FFMPEG, "-y", "-v", "error", "-i", os.path.abspath(clip), "-i", os.path.abspath(ins),
           "-filter_complex", g] + maps + [
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", os.path.abspath(out_path)]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr.decode(errors="replace")[-500:])
    return 0


def _insert_run(clip, ins, t, out_path, d, clip_audio, ins_audio, key, despill):
    W, H = OUT_W, OUT_H
    keyf = ""
    if key:
        keyf = f",chromakey=color={key}:similarity={INSERT_KEY_SIMILARITY}:blend=0.08"
        if despill:
            keyf += ",despill=type=green"
        keyf += ",format=yuva420p"
    g = (f"[0:v]fps=30,setsar=1,split=3[a][b][c];"
         f"[a]trim=end={t:.3f},setpts=PTS-STARTPTS[v1];"
         f"[b]trim=start={t:.3f}:end={t + 0.2:.3f},setpts=PTS-STARTPTS,"
         f"tpad=stop_mode=clone:stop_duration={d:.3f},trim=end={d:.3f},setpts=PTS-STARTPTS[fz];"
         f"[1:v]fps=30,scale={W}:{H}:force_original_aspect_ratio=decrease,"
         f"scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,trim=end={d:.3f},setpts=PTS-STARTPTS{keyf}[iv];"
         f"[fz][iv]overlay=(W-w)/2:(H-h)/2:eof_action=repeat,format=yuv420p[v2];"
         f"[c]trim=start={t:.3f},setpts=PTS-STARTPTS[v3];"
         f"[v1][v2][v3]concat=n=3:v=1:a=0[v]")
    maps = ["-map", "[v]"]
    if clip_audio:
        fmt = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
        g += (f";[0:a]{fmt},asplit=2[x][y];"
              f"[x]atrim=end={t:.3f},asetpts=PTS-STARTPTS[a1];"
              f"[y]atrim=start={t:.3f},asetpts=PTS-STARTPTS[a3];")
        if ins_audio:
            g += f"[1:a]{fmt},atrim=end={d:.3f},asetpts=PTS-STARTPTS,apad=whole_dur={d:.3f}[a2];"
        else:
            g += f"anullsrc=r=48000:cl=stereo,atrim=end={d:.3f},asetpts=PTS-STARTPTS[a2];"
        g += "[a1][a2][a3]concat=n=3:v=0:a=1[a]"
        maps += ["-map", "[a]"]
    cmd = [FFMPEG, "-y", "-v", "error", "-i", os.path.abspath(clip), "-i", os.path.abspath(ins),
           "-filter_complex", g] + maps + [
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", os.path.abspath(out_path)]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr.decode(errors="replace")[-500:])
    return d


def save_source_frame(frames, out_base):
    """Кладёт в clips/_кадры один кадр из исходного видео. Если раскладка распознана неверно,
    этот кадр можно выбрать в приложении кнопкой "Запомнить сцену"."""
    try:
        import cv2
        if not frames:
            return
        im = frames[len(frames) // 2]
        H, W = im.shape[:2]
        if W > 1280:
            im = cv2.resize(im, (1280, int(1280 * H / W)))
        d = os.path.join(os.path.dirname(os.path.abspath(out_base)), FRAMES_DIR)
        os.makedirs(d, exist_ok=True)
        cv2.imwrite(os.path.join(d, os.path.basename(out_base) + ".jpg"), im, [cv2.IMWRITE_JPEG_QUALITY, 88])
        old = sorted(Path(d).glob("*.jpg"), key=lambda p: p.stat().st_mtime)
        for p in old[:-60]:          # храним последние 60
            p.unlink()
    except Exception as e:
        log("Кадр для запоминания сцены не сохранился:", str(e)[:60])


def save_layout_debug(frames, info, out_base):
    """Кладёт в clips/_отладка картинку: кадры из клипа и рамка, которую выбрала программа (зелёная).
    Если клип вышел странным, достаточно прислать эту картинку."""
    try:
        import cv2
        if not frames:
            return
        kind = info.get("kind", "x")
        rect = None
        if kind in CAM_RECTS:
            rect = CAM_RECTS[kind]
        elif info.get("rect"):
            rect = info["rect"]
        tiles = []
        for im in frames[:8]:
            H, W = im.shape[:2]
            t = cv2.resize(im, (480, int(480 * H / W)))
            if rect:
                h2, w2 = t.shape[:2]
                x, y, w, h = rect
                cv2.rectangle(t, (int(x * w2), int(y * h2)), (int((x + w) * w2), int((y + h) * h2)), (0, 255, 0), 3)
            tiles.append(t)
        while len(tiles) % 4:
            tiles.append(np.zeros_like(tiles[0]))
        rows = [np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)]
        d = os.path.join(os.path.dirname(os.path.abspath(out_base)), "_отладка")
        os.makedirs(d, exist_ok=True)
        r = "" if not rect else "_" + "-".join(f"{int(v * 100)}" for v in rect)
        cv2.imwrite(os.path.join(d, f"{os.path.basename(out_base)}__{kind}{r}.jpg"), np.vstack(rows),
                    [cv2.IMWRITE_JPEG_QUALITY, 80])
    except Exception as e:
        log("Отладочная картинка не сохранилась:", str(e)[:60])


def make_clip(video, peak, out_base, layout="auto", subs=True, ext=None):
    """
    video - файл с видео (t=0 это начало файла), peak - время пика в секундах от начала файла.
    Делает все версии клипа (с контекстом и короткую). Возвращает список описаний.
    """
    video = str(video)
    dur_total = probe_duration(video)
    vw, vh = probe_size(video)
    vers = versions()
    if ext:       # растущий момент: длинная версия охватывает весь подъём до пика и спад после (короткая остаётся короткой)
        v0 = vers[0]
        v0["pre"] = max(v0["pre"], min(ext.get("pre", 0), LIVE_EXT_MAX - 10))
        v0["post"] = max(v0["post"], min(ext.get("post", 0), 40))
        v0["max"] = max(v0["max"], min(v0["pre"] + v0["post"] + 4, LIVE_EXT_MAX))
    ins = pick_insert() if INSERT_ON is not False else None     # одна вставка на все версии клипа
    if INSERT_ON is True and ins is None:
        log("Вставка включена, но в папке «вставки» нет видео: клипы будут без вставки.")

    # речь распознаём один раз на самом длинном окне
    words = None
    if subs:
        a0 = max(0.0, peak - max(v["pre"] for v in vers) - 12)
        a1 = min(dur_total, peak + max(v["post"] for v in vers) + 12)
        wav = os.path.join(tempfile.gettempdir(), f"clip_{os.getpid()}_{int(time.time() * 1000)}.wav")
        extract_wav(video, a0, a1 - a0, wav)
        words = transcribe(wav)
        try:
            os.remove(wav)
        except OSError:
            pass
        if words:
            for w in words:
                w["s"] += a0
                w["e"] += a0

    frames = grab_frames(video, max(0.0, peak - max(v["pre"] for v in vers)), min(dur_total, peak + POST_SECONDS),
                         maxn=10)
    info = decide_layout(frames, layout)
    save_layout_debug(frames, info, out_base)
    save_source_frame(frames, out_base)
    use_balls = BALLS_ON is True and bool(balls_files())
    if BALLS_ON is True and not use_balls:
        log(f"Залипалки включены, но в папке «{BALLS_DIR}» нет видео: клип будет без них.")
    graph0, seam_y = layout_graph(info, vw, vh, balls=use_balls)

    results = []
    for v in vers:
        s0 = max(0.0, peak - v["pre"])
        e0 = min(dur_total, peak + v["post"])
        s, e = s0, e0
        if words:
            s, e = snap_window(words, s0, e0, peak, 0.0, dur_total, v)
        s, e = max(0.0, s), min(dur_total, e)
        dur = e - s
        out_path = f"{out_base}_{v['name']}.mp4"

        tmpdir = tempfile.mkdtemp(prefix="render_")
        graph, final, n_sub = graph0, "[stack]", 0
        stk, segs = [], []
        if use_balls:
            segs = BallsReel().plan(dur)          # у каждой версии своя залипалка с начала раунда
            graph = append_balls(graph0, 1, len(segs), BALLS_H)
        if words:
            n_sub = make_ass(words, s, e, os.path.join(tmpdir, "subs.ass"), seam_y - 70, stk)
        if n_sub:
            graph += ";[stack]subtitles=subs.ass[v]"
            final = "[v]"
        extra_in = balls_inputs(segs)
        for i, st in enumerate(stk, 1 + len(segs)):
            extra_in += ["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}", "-i", os.path.abspath(st["img"])]
            sc = f"scale={st['w']}:{st['h']}" if STICKER_STRETCH else f"scale=-2:{st['h']}"
            graph += f";[{i}:v]{sc},format=rgba[st{i}]"
            graph += (f";{final}[st{i}]overlay=x=(W-w)/2:y={seam_y - 70}-h/2:"
                      f"enable='gte(t,{st['s']:.2f})*lt(t,{st['e']:.2f})'[o{i}]")
            final = f"[o{i}]"
        cmd = [FFMPEG, "-y", "-v", "error", "-ss", f"{s:.2f}", "-i", os.path.abspath(video)] + extra_in + [
               "-t", f"{dur:.2f}",
               "-filter_complex", graph, "-map", final, "-map", "0:a?",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", os.path.abspath(out_path)]
        r = subprocess.run(cmd, cwd=tmpdir, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        shutil.rmtree(tmpdir, ignore_errors=True)
        if r.returncode != 0:
            raise RuntimeError("ffmpeg: " + r.stderr.decode(errors="replace")[-600:])
        results.append({"start": s, "end": e, "dur": dur, "layout": info["kind"], "votes": info["votes"],
                        "subs": n_sub, "path": out_path})
        if ins:
            try:
                tmp_out = out_path + ".ins.mp4"
                t_ins = insert_point(words, s, dur)
                d_ins = insert_video(out_path, ins, t_ins, tmp_out)
                os.replace(tmp_out, out_path)
                results[-1]["dur"] = dur + d_ins
                results[-1]["insert"] = os.path.basename(ins)
            except Exception as ex:
                log("Вставку добавить не удалось, оставляю клип без неё:", str(ex)[:300])
                try:
                    os.remove(out_path + ".ins.mp4")
                except OSError:
                    pass
    return results


def describe(info):
    names = {"talk": "разговор: стример + чат", "game": "игра + вебка", "video": "видео + вебка",
             "custom": "игра + вебка", "auto_talk": "стример крупно (авто)",
             "auto_game": "игра + вебка (авто-поиск вебки)",
             "fit": "обзорный (сцену не узнал)", "custom_split": "игра + аватар (профиль)", "custom_full": "стример крупно (профиль)"}
    ins = f", со вставкой ({info['insert']})" if info.get("insert") else ""
    return f"{names.get(info['layout'], info['layout'])}, {info['dur']:.0f} сек, субтитров: {info['subs']}{ins}"


def append_list(tag, idx, peak, score, info):
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "_список.txt"), "a", encoding="utf-8") as f:
        f.write(f"{os.path.basename(info['path'])} | момент {fmt_time(peak)} | оценка {score:.1f} | {describe(info)}\n")


# ----------------------------------------------------------------------
# Уведомления и страница просмотра клипов
# ----------------------------------------------------------------------

def notify(text):
    """Сигнал и (по желанию) сообщение в Telegram. Любые сбои тихо игнорируются."""
    if NOTIFY_SOUND:
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            try:
                print("\a", end="", flush=True)
            except Exception:
                pass
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            import urllib.parse
            data = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text}).encode()
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", data=data, timeout=15).read()
        except Exception as e:
            log("Telegram не отправил сообщение:", str(e)[:80])


def _review_items():
    """Список клипов, сгруппированных по моменту (длинная и короткая версии рядом)."""
    info = {}
    lst = os.path.join(OUT_DIR, "_список.txt")
    if os.path.exists(lst):
        for line in open(lst, encoding="utf-8", errors="replace"):
            parts = [x.strip() for x in line.split("|")]
            if len(parts) >= 4:
                info[parts[0]] = parts
    groups = {}
    for f in sorted(os.listdir(OUT_DIR)):
        if not f.lower().endswith(".mp4"):
            continue
        m = re.match(r"^(.*)_(с-контекстом|коротко|со-вставкой)\.mp4$", f)
        base, ver = (m.group(1), m.group(2)) if m else (f[:-4], "")
        parts = info.get(f)
        label = ver or "клип"
        if parts:
            label += " · " + parts[3]
        groups.setdefault(base, []).append({"name": f, "label": label})
    out = []
    for base, files in groups.items():
        parts = info.get(files[0]["name"])
        title = base + ((" · " + parts[1] + ", " + parts[2]) if parts else "")
        out.append({"title": title, "files": files})
    return out


def _thumb_png(path):
    """Кадр из середины клипа в виде PNG (для превью), либо None."""
    try:
        import cv2
        cap = cv2.VideoCapture(path)
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if n > 2:
            cap.set(cv2.CAP_PROP_POS_FRAMES, n // 2)
        ok, fr = cap.read()
        cap.release()
        if not ok:
            return None
        h, w = fr.shape[:2]
        k = 170.0 / h
        fr = cv2.resize(fr, (max(1, int(w * k)), 170), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".png", fr)
        return bytes(buf) if ok else None
    except Exception:
        return None


def _play_clip(path):
    """Открывает клип со звуком: через ffplay (идёт вместе с ffmpeg), иначе обычным плеером."""
    ff = shutil.which("ffplay")
    try:
        if ff:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen([ff, "-autoexit", "-loglevel", "quiet", "-x", "405", "-y", "720",
                              "-window_title", os.path.basename(path), path], creationflags=flags)
        else:
            os.startfile(path)
    except Exception as e:
        log("Не удалось открыть клип:", e)


def run_review():
    """Окно программы: превью клипов, кнопки «Смотреть» и «Удалить» (в папку _удалённые)."""
    if not os.path.isdir(OUT_DIR) or not any(f.lower().endswith(".mp4") for f in os.listdir(OUT_DIR)):
        log("В папке clips пока нет клипов.")
        return
    try:
        import tkinter as tk
        import base64
    except ImportError:
        log("Окно просмотра не открылось (нет tkinter). Клипы лежат в папке", OUT_DIR)
        return

    out_abs = os.path.abspath(OUT_DIR)
    root = tk.Tk()
    root.title("Готовые клипы")
    root.geometry("760x720")
    top = tk.Frame(root)
    top.pack(fill="x", padx=10, pady=8)
    tk.Label(top, text="Смотри клипы, ненужные удаляй. Удалённые уходят в папку «_удалённые».",
             anchor="w").pack(side="left")
    tk.Button(top, text="Закончить", command=root.destroy, padx=12).pack(side="right")

    wrap = tk.Frame(root)
    wrap.pack(fill="both", expand=True)
    canvas = tk.Canvas(wrap, highlightthickness=0)
    sb = tk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    inner = tk.Frame(canvas)
    canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    root.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

    images = []   # чтобы картинки не пропали из памяти

    def make_row(name, label, title):
        path = os.path.join(out_abs, name)
        row = tk.Frame(inner, bd=1, relief="groove")
        row.pack(fill="x", padx=10, pady=4)
        png = _thumb_png(path)
        if png:
            img = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
            images.append(img)
            lbl = tk.Label(row, image=img, cursor="hand2")
        else:
            lbl = tk.Label(row, text="(нет\nпревью)", width=12, height=8)
        lbl.pack(side="left", padx=6, pady=6)
        lbl.bind("<Button-1>", lambda e: _play_clip(path))
        txt = tk.Frame(row)
        txt.pack(side="left", fill="both", expand=True, padx=6)
        tk.Label(txt, text=title, anchor="w", font=("Segoe UI", 10, "bold")).pack(fill="x", pady=(10, 0))
        tk.Label(txt, text=label, anchor="w", justify="left", wraplength=380).pack(fill="x")
        status = tk.Label(txt, text="", anchor="w", fg="#b3261e")
        status.pack(fill="x")
        btns = tk.Frame(row)
        btns.pack(side="right", padx=8)
        b_play = tk.Button(btns, text="▶ Смотреть", width=14, command=lambda: _play_clip(path))
        b_play.pack(pady=4)

        def delete():
            try:
                trash = os.path.join(out_abs, "_удалённые")
                os.makedirs(trash, exist_ok=True)
                dst = os.path.join(trash, name)
                if os.path.exists(dst):
                    os.remove(dst)
                shutil.move(path, dst)
                status.config(text="удалён")
                b_play.config(state="disabled")
                b_del.config(state="disabled")
                log("Убран клип:", name)
            except Exception as e:
                status.config(text=f"не удалось: {e}")

        b_del = tk.Button(btns, text="Удалить", width=14, command=delete)
        b_del.pack(pady=4)

    for it in _review_items():
        for f in it["files"]:
            make_row(f["name"], f["label"], it["title"])

    log("Окно с клипами открыто. Когда закончишь, нажми «Закончить».")
    root.mainloop()


# ----------------------------------------------------------------------
# Режим записи (VOD)
# ----------------------------------------------------------------------

YTDLP_SAFE = ["--fragment-retries", "20", "--retry-sleep", "fragment:exp=1:30",
              "--abort-on-unavailable-fragments", "--no-warnings"]


def ytdlp(args):
    return subprocess.run([sys.executable, "-m", "yt_dlp"] + YTDLP_SAFE + args)


def run_vod(source, chat_file=None, top_n=None, layout="auto", subs=True, near=False):
    check_tools()
    top_n = top_n or TOP_N
    is_url = source.startswith("http")
    m = re.search(r"videos/(\d+)", source)
    tag = m.group(1) if m else Path(source).stem
    work = Path(WORK_DIR) / tag
    work.mkdir(parents=True, exist_ok=True)
    os.makedirs(OUT_DIR, exist_ok=True)

    # 1. звук для анализа
    levels_file = work / "levels.npy"
    laugh_file = work / "laugh.npy"
    laugh = None
    if levels_file.exists():
        levels = np.load(levels_file)
        if laugh_file.exists():
            laugh = np.load(laugh_file)
        log(f"Звук уже проанализирован ({fmt_time(len(levels))}).")
    else:
        if is_url:
            done = [f for f in glob.glob(str(work / "audio.*")) if not f.endswith((".part", ".ytdl"))]
            if not done:
                try:
                    q = subprocess.run([sys.executable, "-m", "yt_dlp", "--no-playlist", "--skip-download", "--no-warnings",
                                        "--print", "%(is_live)s", source], capture_output=True, text=True, timeout=90)
                    if q.stdout.strip().splitlines()[:1] == ["True"]:
                        sys.exit("\nЭта запись ещё идёт: стример сейчас в эфире, и запись растёт вместе со стримом.\n"
                                 "Дождись конца стрима и запусти снова, либо используй live.bat (лайв-режим).")
                except (subprocess.TimeoutExpired, OSError, IndexError):
                    pass
                log("Скачиваю только звук записи для анализа...")
                r = ytdlp(["--no-playlist", "-q", "--progress", "-f", "audio_only/worst",
                           "-o", str(work / "audio.%(ext)s"), source])
                done = [f for f in glob.glob(str(work / "audio.*")) if not f.endswith((".part", ".ytdl"))]
                if r.returncode != 0 or not done:
                    sys.exit("\nСкачивание звука прервалось (скорее всего пропал интернет).\n"
                             "Просто запусти программу ещё раз: она докачает с того же места.")
            analyze_src = done[0]
        else:
            analyze_src = source
        log("Анализирую громкость...")
        lo = []
        levels = audio_levels(analyze_src, lo if LAUGH_AUDIO else None)
        np.save(levels_file, levels)
        if lo:
            laugh = lo[0]
            np.save(laugh_file, laugh)
            log(f"Смех стримера по звуку: найдено мест {int((laugh > 0.45).sum() // 3)}.")
        if is_url and DELETE_TEMP:
            for old in glob.glob(str(work / "audio.*")):
                os.remove(old)
        log(f"Длина записи: {fmt_time(len(levels))}")

    # 2. чат
    chat_cache = work / "chat.json"
    if chat_file:
        msgs = load_chat_file(chat_file)
    elif chat_cache.exists() and chat_cache.stat().st_size > 5:
        msgs = [tuple(x) for x in json.load(open(chat_cache, encoding="utf-8"))]
    elif is_url:
        msgs = load_chat_twitch(source)
        if msgs:          # пустой результат не запоминаем, чтобы при следующем запуске попробовать снова
            json.dump(msgs, open(chat_cache, "w", encoding="utf-8"), ensure_ascii=False)
    else:
        msgs = []
        log("Чат не указан (--chat-file), оценка только по звуку.")

    # 3. пики
    score = vod_scores(msgs, levels, laugh)
    if USE_VIEWER_CLIPS and is_url and m:
        vc_file = work / "viewer_clips.json"
        vclips = None
        try:
            if vc_file.exists():
                vclips = [tuple(x) for x in json.load(open(vc_file, encoding="utf-8"))]
            else:
                vclips = vod_viewer_clips(m.group(1))
                json.dump(vclips, open(vc_file, "w", encoding="utf-8"))
        except Exception as e:
            log("Клипы зрителей с Twitch не получил (это не страшно, считаю как обычно):", str(e)[:100])
        if vclips:
            log(f"Клипов, которые зрители сделали из этой записи: {len(vclips)}. Эти места получают прибавку к оценке.")
            score = score + viewer_bonus(vclips, len(score))
        elif vclips is not None:
            log("Зрители не делали клипов из этой записи (или Twitch их уже удалил).")
    n_near = max(NEAR_N, 0) if near else 0        # «почти клипы» только если вы их попросили
    allp = pick_peaks(score, top_n + n_near, MIN_GAP, MIN_SCORE * (NEAR_FACTOR if n_near > 0 else 1.0))
    by_score = sorted(allp, key=lambda x: -x[1])
    peaks = sorted([x for x in by_score if x[1] >= MIN_SCORE][:top_n])
    near = sorted([x for x in by_score if x not in peaks][:n_near])
    if not peaks and not near:
        log("Ярких моментов не нашёл. Попробуй снизить MIN_SCORE в настройках.")
        return
    log(f"Найдено моментов: {len(peaks)}" + (f" и ещё {len(near)} «почти» (папка _почти)" if near else ""))
    for p, sc in peaks:
        log(f"  {fmt_time(p)}  оценка {sc:.1f}")
    for p, sc in near:
        log(f"  {fmt_time(p)}  оценка {sc:.1f} (почти)")

    # 4. клипы: сначала лучшие, потом «почти» в отдельную папку
    unknown = 0
    todo = [(p, sc, False) for p, sc in peaks] + [(p, sc, True) for p, sc in near]
    if near:
        os.makedirs(os.path.join(OUT_DIR, "_почти"), exist_ok=True)
    for k, (p, sc, is_near) in enumerate(todo, 1):
        log(f"--- Клип {k}/{len(todo)}{' (почти)' if is_near else ''} (момент {fmt_time(p)}) ---")
        out = os.path.join(OUT_DIR, "_почти" if is_near else "", f"{tag}_{k:02d}_{fmt_time(p).replace(':', '-')}")
        try:
            if is_url:
                s_dl = max(0, p - PRE_SECONDS - 14)
                e_dl = p + POST_SECONDS + 14
                sec = work / f"section_{k:02d}.mp4"
                if not sec.exists():
                    log("Качаю нужный кусок видео...")
                    ytdlp(["--no-playlist", "-q", "--progress", "-S", "res:1080", "-N", "4", "--download-sections",
                           f"*{int(s_dl)}-{int(e_dl)}", "--merge-output-format", "mp4",
                           "-o", str(sec), source])
                if not sec.exists():
                    cands = [f for f in glob.glob(str(work / f"section_{k:02d}.*")) if not f.endswith((".part", ".ytdl"))]
                    if not cands:
                        log("Кусок не скачался, пропускаю.")
                        continue
                    sec = Path(cands[0])
                infos = make_clip(sec, p - s_dl, out, layout, subs)
            else:
                infos = make_clip(source, p, out, layout, subs)
            for info in infos:
                log("Готово:", info["path"], "|", describe(info))
                append_list(tag, k, p, sc, info)
            if infos and infos[0]["layout"] == "fit":
                unknown += 1
            if is_url and DELETE_TEMP:
                for old in glob.glob(str(work / f"section_{k:02d}.*")):
                    os.remove(old)
        except Exception as e:
            log("Ошибка на этом клипе:", e)
    log(f"Все клипы лежат в папке {OUT_DIR}" + (" (слабее лучших: подпапка _почти)" if near else ""))
    notify(f"Клипы готовы: {len(peaks)} моментов, запись {tag}")
    if unknown:
        log(f"В {unknown} клипах программа не узнала сцену и сделала обзорный вариант (весь кадр по центру).")
        log("Чтобы клипы были аккуратнее, добавь этого стримера: запусти novyi_strimer.bat")
    if REVIEW_AFTER_VOD:
        run_review()


# ----------------------------------------------------------------------
# Режим «минутки»: длинное видео -> куски по минуте со вставкой на 30-й секунде
# ----------------------------------------------------------------------

def run_chop(source, length=None, every=None, use_profile=False, mode=None, subs=False):
    check_tools()
    length, every = length or CHOP_LEN, every or CHOP_EVERY
    is_url = source.startswith("http")
    m = re.search(r"videos/(\d+)", source)
    tag = m.group(1) if m else (re.sub(r"\W+", "_", Path(source).stem)[:40] or "video")
    work = Path(WORK_DIR) / f"chop_{tag}"
    outdir = Path(OUT_DIR) / f"minuty_{tag}"
    work.mkdir(parents=True, exist_ok=True)
    outdir.mkdir(parents=True, exist_ok=True)
    if INSERT_ON is False:
        log("Вставки выключены: куски получатся без вставки.")
    elif pick_insert() is None:
        log(f"Папка «{INSERT_DIR}» пуста: куски получатся без вставки. Положи туда своё видео и запусти снова.")

    # 1. видео (по ссылке скачиваем целиком в 1080p, потом удалим)
    if is_url:
        done = [f for f in glob.glob(str(work / "video.*")) if not f.endswith((".part", ".ytdl"))]
        if not done:
            try:
                q = subprocess.run([sys.executable, "-m", "yt_dlp", "--no-playlist", "--skip-download", "--no-warnings",
                                    "--print", "%(is_live)s", source], capture_output=True, text=True, timeout=90)
                if q.stdout.strip().splitlines()[:1] == ["True"]:
                    sys.exit("\nЭта запись ещё идёт (стример в эфире). Дождись конца стрима и запусти снова.")
            except (subprocess.TimeoutExpired, OSError, IndexError):
                pass
            log("Скачиваю видео целиком. Это может быть долго и занять много места; после нарезки файл удалится.")
            r = ytdlp(["--no-playlist", "-q", "--progress", "-S", "res:1080", "-N", "4",
                       "--merge-output-format", "mp4", "-o", str(work / "video.%(ext)s"), source])
            done = [f for f in glob.glob(str(work / "video.*")) if not f.endswith((".part", ".ytdl"))]
            if r.returncode != 0 or not done:
                sys.exit("\nСкачивание прервалось (скорее всего пропал интернет).\n"
                         "Просто запусти программу ещё раз: она докачает с того же места.")
        video = done[0]
    else:
        video = source.strip('"')
        if not os.path.exists(video):
            sys.exit(f"Файл не найден: {video}")

    # 2. нарезка
    total = probe_duration(video)
    if total <= 0:
        sys.exit("Не удалось прочитать видео.")
    n = int(total // length) + (1 if total % length >= 5 else 0)
    vw, vh = probe_size(video)
    fit_graph, fit_seam = layout_graph({"kind": "fit"}, vw, vh)
    has_audio = probe_has_audio(video)
    if subs and not has_audio:
        log("В этом видео нет звука: субтитров не будет.")
    if subs and has_audio:
        log("Субтитры включены: на каждый кусок распознаётся речь, маты заменяются стикерами.")
    log(f"Длина видео {fmt_time(total)}, будет кусков: {n}")
    use_balls = BALLS_ON is True and bool(balls_files())
    if BALLS_ON is True and not use_balls:
        log(f"Залипалки включены, но в папке «{BALLS_DIR}» нет видео: куски получатся без них.")
    if use_balls:
        log("Раскладка: " + ("сверху лицо стримера (если вебка найдена), " if use_profile else "")
            + "посередине всё видео, снизу залипалка.")
    elif use_profile:
        log("Раскладка каждого куска выбирается по профилю стримера (игра + вебка, разговор и т.д.).")
    else:
        log("Раскладка: видео по центру, сверху и снизу его размытая копия.")
    made = 0
    reel = BallsReel() if use_balls else None
    for i in range(n):
        s0 = i * length
        dur = min(length, total - s0)
        final = outdir / f"{tag}_часть_{i + 1:03d}.mp4"
        if final.exists():
            if reel:
                reel.plan(dur)            # пропущенный кусок тоже двигает залипалки вперёд
            continue
        log(f"--- Часть {i + 1}/{n} ({fmt_time(s0)}) ---")
        tmp = outdir / f"{tag}_часть_{i + 1:03d}_tmp.mp4"
        graph, ysub = fit_graph, fit_seam - 70
        info = {"kind": "fit"}
        if use_profile:
            try:
                info = decide_layout(grab_frames(video, s0, s0 + dur, maxn=4))
                if not use_balls:
                    graph, seam = layout_graph(info, vw, vh)
                    ysub = seam - 70
                log("Раскладка:", describe({"layout": info["kind"], "dur": dur, "subs": 0}).split(",")[0])
            except Exception as ex:
                info = {"kind": "fit"}
                log("Раскладку определить не удалось, делаю с размытым фоном:", str(ex)[:120])
        balls_in = []
        if use_balls:
            try:
                segs = reel.plan(dur)
                graph, ysub = chop_balls_graph(info, vw, vh, 1, len(segs))
                balls_in = balls_inputs(segs)
            except Exception as ex:
                log("Залипалку подставить не получилось, делаю без неё:", str(ex)[:120])
                graph, balls_in, ysub = fit_graph, [], fit_seam - 70
        final_lbl, sub_in, tmpdir, n_sub = "[stack]", [], None, 0
        if subs and has_audio:
            try:
                wav = os.path.join(tempfile.gettempdir(), f"chop_{os.getpid()}_{i}.wav")
                extract_wav(video, s0, dur, wav)
                words = transcribe(wav)
                try:
                    os.remove(wav)
                except OSError:
                    pass
                if words:
                    stk = []
                    tmpdir = tempfile.mkdtemp(prefix="subs_")
                    n_sub = make_ass(words, 0.0, dur, os.path.join(tmpdir, "subs.ass"), ysub, stk)
                    if n_sub:
                        graph += ";[stack]subtitles=subs.ass[v]"
                        final_lbl = "[v]"
                    first = 1 + len(balls_in) // 4
                    for k, st in enumerate(stk, first):
                        sub_in += ["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}", "-i", os.path.abspath(st["img"])]
                        sc = f"scale={st['w']}:{st['h']}" if STICKER_STRETCH else f"scale=-2:{st['h']}"
                        graph += f";[{k}:v]{sc},format=rgba[st{k}]"
                        graph += (f";{final_lbl}[st{k}]overlay=x=(W-w)/2:y={ysub}-h/2:"
                                  f"enable='gte(t,{st['s']:.2f})*lt(t,{st['e']:.2f})'[o{k}]")
                        final_lbl = f"[o{k}]"
                    log(f"Субтитры: {n_sub} фраз, стикеров вместо матов: {len(stk)}")
                else:
                    log("Речь в этом куске не найдена: без субтитров.")
            except Exception as ex:
                log("Субтитры не получились, делаю без них:", str(ex)[:150])
                graph = graph.split(";[stack]subtitles")[0]
                final_lbl, sub_in, n_sub = "[stack]", [], 0
        cmd = [FFMPEG, "-y", "-v", "error", "-ss", f"{s0:.2f}", "-i", os.path.abspath(video)] + balls_in + sub_in + ["-t", f"{dur:.2f}",
               "-filter_complex", graph, "-map", final_lbl, "-map", "0:a?",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp.resolve())]
        r = subprocess.run(cmd, cwd=tmpdir, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if r.returncode != 0:
            log("Ошибка на этой части:", r.stderr.decode(errors="replace")[-300:])
            continue
        times = [k * every for k in range(1, int(dur // every) + 1) if k * every <= dur - 3]
        if times and pick_insert():
            cur, n_done = tmp, 0
            try:
                for t_ins in reversed(times):          # с конца, чтобы ранние моменты не сдвигались
                    ins = pick_insert()
                    nxt = outdir / f"{tag}_часть_{i + 1:03d}_s{n_done}.mp4"
                    insert_video(str(cur), ins, t_ins, str(nxt), mode)
                    os.remove(cur)
                    cur, n_done = nxt, n_done + 1
                os.replace(cur, final)
                log(f"Готово, вставок: {len(times)} (на секундах {', '.join(str(t) for t in times)})")
            except Exception as ex:
                log("Вставку сделать не удалось, оставляю часть как есть:", str(ex)[:200])
                os.replace(cur, final)
        else:
            os.replace(tmp, final)
            log("Готово (без вставки: часть короткая или нет роликов во вставках).")
        made += 1

    if is_url and DELETE_TEMP:
        shutil.rmtree(work, ignore_errors=True)
    log(f"Готово: {made} новых кусков, папка {outdir}")
    notify(f"Минутки готовы: {made} кусков")
    try:
        os.startfile(str(outdir.resolve()))     # открыть папку (Windows)
    except Exception:
        pass


# ----------------------------------------------------------------------
# Режим лайва
# ----------------------------------------------------------------------

def force_flag(channel):
    """Файл-кнопка: приложение кладёт его, когда нажата «Сделать клип сейчас»."""
    return Path(WORK_DIR) / f"force_clip_{channel.lower().lstrip('#')}.flag"


class Live:
    def __init__(self, channel, layout="auto", subs=True):
        self.channel = channel.lower().lstrip("#")
        self.layout, self.subs = layout, subs
        self.lock = threading.Lock()
        self.chat_w = {}      # секунда -> вес сообщений
        self.chat_n = {}
        self.audio_db = {}    # секунда -> дБ
        self.env_buf = {}     # секунда -> 50 кадров громкости (для поиска смеха)
        self.laugh_idx = {}   # секунда -> индекс смеха
        self.jobs = queue.Queue()
        self.viewer_clips = []       # когда зрители сделали клипы на Twitch (время в секундах)
        self.seen_clip_ids = None
        self.enq_peaks = []          # моменты, которые уже поставлены в работу
        self.stop = False
        self.seg_dir = Path(WORK_DIR) / f"live_segments_{self.channel}"
        self.seg_dir.mkdir(parents=True, exist_ok=True)
        for f in self.seg_dir.glob("*.ts"):
            f.unlink()
        os.makedirs(OUT_DIR, exist_ok=True)
        try:
            force_flag(self.channel).unlink()      # старая нажатая кнопка не должна сработать сама
        except OSError:
            pass
        self.procs = []

    # --- чат (анонимное подключение к IRC Twitch, логин не нужен) ---
    def chat_thread(self):
        while not self.stop:
            try:
                ctx = ssl.create_default_context()
                raw = socket.create_connection(("irc.chat.twitch.tv", 6697), timeout=30)
                s = ctx.wrap_socket(raw, server_hostname="irc.chat.twitch.tv")
                s.settimeout(330)
                s.sendall(f"PASS SCHMOOPIIE\r\nNICK justinfan{random.randint(10000, 99999)}\r\n"
                          f"JOIN #{self.channel}\r\n".encode())
                buf = ""
                log("Чат подключён.")
                while not self.stop:
                    data = s.recv(4096)
                    if not data:
                        raise ConnectionError("closed")
                    buf += data.decode("utf-8", "ignore")
                    while "\r\n" in buf:
                        line, buf = buf.split("\r\n", 1)
                        if line.startswith("PING"):
                            s.sendall(("PONG" + line[4:] + "\r\n").encode())
                        elif " PRIVMSG " in line:
                            user = line.split("!", 1)[0].lstrip(":")
                            text = line.split(" PRIVMSG ", 1)[1].split(" :", 1)[-1]
                            if user.lower() in IGNORE_USERS:
                                continue
                            sec = int(time.time())
                            with self.lock:
                                self.chat_w[sec] = self.chat_w.get(sec, 0) + msg_weight(text)
                                self.chat_n[sec] = self.chat_n.get(sec, 0) + 1
            except Exception as e:
                if not self.stop:
                    log("Чат отвалился, переподключаюсь...", str(e)[:60])
                    time.sleep(5)

    # --- запись стрима: сегменты по 10 сек + звук для анализа ---
    def record_thread(self):
        pattern = str(self.seg_dir / "%Y%m%d_%H%M%S.ts")
        warned = False
        while not self.stop:
            sl = subprocess.Popen(
                [sys.executable, "-m", "streamlink", "--stdout", "--twitch-low-latency",
                 f"twitch.tv/{self.channel}", LIVE_QUALITY],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            ff = subprocess.Popen(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                 "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-f", "segment",
                 "-segment_time", str(SEGMENT_SECONDS), "-segment_format", "mpegts",
                 "-strftime", "1", "-reset_timestamps", "1", pattern,
                 "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1"],
                stdin=sl.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            sl.stdout.close()
            self.procs = [sl, ff]
            got_any, buf = False, b""
            while not self.stop:
                data = ff.stdout.read(16000)
                if not data:
                    break
                if not got_any:
                    log("Стрим пошёл, записываю.")
                    notify(f"Стрим {self.channel} начался, начинаю резать клипы")
                    got_any, warned = True, False
                buf += data
                while len(buf) >= 16000:
                    a = np.frombuffer(buf[:16000], dtype="<i2").astype(np.float32) / 32768.0
                    buf = buf[16000:]
                    db = max(20 * np.log10(float(np.sqrt((a ** 2).mean())) + 1e-5), -70)
                    with self.lock:
                        self.audio_db[int(time.time())] = db
                        if LAUGH_AUDIO:
                            ts_ = int(time.time())
                            self.env_buf[ts_] = env_frames(a)
                            for k_ in [k_ for k_ in self.env_buf if k_ < ts_ - 8]:
                                del self.env_buf[k_]
                            c_ = ts_ - 1            # центр окна: уже есть секунды c_-1, c_, c_+1
                            if all(x_ in self.env_buf for x_ in (c_ - 1, c_, c_ + 1)):
                                self.laugh_idx[c_] = _laugh_window(np.concatenate(
                                    [self.env_buf[c_ - 1], self.env_buf[c_], self.env_buf[c_ + 1]]))
            for p in (ff, sl):
                try:
                    p.kill()
                except Exception:
                    pass
            if self.stop:
                break
            if not warned:
                log("Стрим не идёт или оборвался. Проверяю каждые 30 сек...")
                warned = True
            time.sleep(30)

    # --- поиск моментов ---
    def current_score(self, now):
        N = 600
        ts = range(now - N + 1, now + 1)
        with self.lock:
            chat = np.array([self.chat_w.get(t, 0.0) for t in ts])
            audio = np.array([self.audio_db.get(t, -70.0) for t in ts])
            nmsg = sum(self.chat_n.get(t, 0) for t in range(now - 9, now + 1))
            laugh = np.array([self.laugh_idx.get(t, 0.0) for t in ts]) if LAUGH_AUDIO else None
            for d in (self.chat_w, self.chat_n, self.audio_db, self.laugh_idx):
                for k in [k for k in d if k < now - N - 30]:
                    del d[k]
        chat_s = box(chat, 6, centered=False) * 6
        audio_s = box(audio, 3, centered=False)
        bw = max(60, min(int(LIVE_BASELINE_SEC), N - 40))
        cz = rolling_z(chat_s, bw, causal=True, gap=20, floor_abs=2.0, floor_rel=0.3)
        az = rolling_z(audio_s, bw, causal=True, gap=20, floor_abs=3.0)
        c = float(np.clip(cz[-1], 0, 8))
        a = float(np.clip(az[-1 - CHAT_LAG], 0, 8))
        if laugh is not None and laugh.any():
            lg = laugh_gate(box(laugh, 3, centered=False))
            a = float(np.clip(a + lg[-1 - CHAT_LAG], 0, 8))
        return float(mix_score(c, a)), nmsg

    def enqueue(self, peak, score, kind="main", ext=None):
        """Ставит момент в работу, если рядом (в пределах 45 сек) такого ещё нет. kind: main или near."""
        with self.lock:
            if any(abs(peak - q) < 45 for q in self.enq_peaks):
                return False
            nowt = time.time()
            self.enq_log = [(t, k) for t, k in getattr(self, "enq_log", []) if nowt - t < 3600]
            made = sum(1 for _, k in self.enq_log if k == kind)
            cap = LIVE_NEAR_PER_HOUR if kind == "near" else LIVE_MAX_PER_HOUR
            if cap > 0 and made >= cap and not (kind == "main" and score >= LIVE_MIN_SCORE * 1.6):
                if nowt - getattr(self, "cap_warned", 0) > 600:
                    self.cap_warned = nowt
                    log(f"Уже {made} клипов за час ({'почти' if kind == 'near' else 'обычных'}): лимит. "
                        "Пропускаю слабые, возьму только очень сильные. Лимит меняется в «Параметрах».")
                return False
            self.enq_log.append((nowt, kind))
            self.enq_peaks = [q for q in self.enq_peaks if time.time() - q < 600] + [peak]
        self.jobs.put((peak, score, kind, ext))
        return True

    def clips_thread(self):
        """Раз в 25 сек смотрит, не сделали ли зрители новые клипы этого канала на Twitch."""
        if not USE_VIEWER_CLIPS:
            return
        login = _login_ok(self.channel)
        q = ('query{user(login:"%s"){clips(first:20,criteria:{period:LAST_DAY,sort:CREATED_AT_DESC})'
             '{edges{node{id createdAt}}}}}') % login
        warned = False
        while not self.stop:
            try:
                edges = (((twitch_gql(q).get("user") or {}).get("clips")) or {}).get("edges") or []
                nodes = [e["node"] for e in edges if e.get("node")]
                if self.seen_clip_ids is None:
                    self.seen_clip_ids = {n["id"] for n in nodes}       # старые клипы не считаем
                    log("Слежу и за клипами зрителей на Twitch (это сильный признак момента).")
                else:
                    for n in nodes:
                        if n["id"] not in self.seen_clip_ids:
                            self.seen_clip_ids.add(n["id"])
                            t = parse_iso(n["createdAt"])
                            if time.time() - t < 240:
                                self.viewer_clips.append(t)
                warned = False
            except Exception as e:
                if not warned:
                    log("Клипы зрителей с Twitch сейчас не получаю (считаю по чату и звуку):", str(e)[:80])
                    warned = True
            time.sleep(25)

    def detect_loop(self):
        state, cooldown_until, near_cooldown, last_print = None, 0, 0, 0
        hist = []
        while not self.stop:
            time.sleep(1)
            now = int(time.time())
            fl = force_flag(self.channel)
            if fl.exists():
                try:
                    fl.unlink()
                except OSError:
                    pass
                live_now = any(time.time() - f.stat().st_mtime < 90 for f in self.seg_dir.glob("*.ts"))
                if live_now:
                    log("Кнопка «Сделать клип сейчас»: беру последние секунды эфира, клип будет через полминуты.")
                    self.enqueue(now - 6, 99.0)
                    cooldown_until = max(cooldown_until, now + 20)
                    state = None
                else:
                    log("Кнопка «Сделать клип сейчас»: стрим на этом канале не идёт, клип делать не из чего.")
            if not self.audio_db:
                continue
            score, nmsg = self.current_score(now)
            if now - last_print >= 15:
                log(f"Слежу: оценка {score:.1f} (порог {LIVE_MIN_SCORE}), сообщений за 10 сек: {nmsg}")
                last_print = now
            hist = [h for h in hist if now - h[0] < 90] + [(now, score)]
            # клипы зрителей: один клип при хоть какой-то активности или два клипа подряд = момент
            recent = [t for t in self.viewer_clips if now - t < 90]
            self.viewer_clips = [t for t in self.viewer_clips if now - t < 240]
            if recent and now >= cooldown_until:
                best_recent = max(sc for _, sc in hist)
                if len(recent) >= 2 or best_recent >= 1.5:
                    peak = int(min(recent)) - 12
                    if self.enqueue(peak, max(best_recent, LIVE_MIN_SCORE)):
                        log(f"Зрители сделали клип на Twitch ({len(recent)} шт.): беру этот момент.")
                    self.viewer_clips.clear()
                    cooldown_until = now + 45
                    state = None
                    continue
            near_thr = LIVE_MIN_SCORE * NEAR_FACTOR if LIVE_NEAR else LIVE_MIN_SCORE
            if state is None:
                if score >= near_thr and now >= (cooldown_until if score >= LIVE_MIN_SCORE else
                                                  max(cooldown_until, near_cooldown)):
                    state = {"start": now, "best": score, "best_t": now}
                    if score >= LIVE_MIN_SCORE:
                        log(f"Что-то происходит! (оценка {score:.1f})")
            else:
                if score > state["best"]:
                    state["best"], state["best_t"] = score, now
                if score >= state["best"] * 0.6:
                    state["last_high"], state["low_n"] = now, 0
                else:
                    state["low_n"] = state.get("low_n", 0) + 1
                # конец: оценка упала и не возвращается 4 сек подряд, либо слишком долго следим
                if state.get("low_n", 0) >= 4 or now - state["start"] >= max(LIVE_TRACK_MAX, 20):
                    peak = state["best_t"]
                    # если момент рос/держался долго, клип должен охватить весь подъём до пика и спад после
                    ext = {"pre": max(0, peak - state["start"] + 8), "post": max(0, state.get("last_high", peak) - peak + 6)}
                    if ext["pre"] + ext["post"] <= 30:
                        ext = None
                    if state["best"] >= LIVE_MIN_SCORE:
                        if self.enqueue(peak, state["best"], "main", ext):
                            log(f"Момент зафиксирован (оценка {state['best']:.1f}). Через полминуты будет клип.")
                        cooldown_until = now + LIVE_COOLDOWN
                    else:
                        if self.enqueue(peak, state["best"], "near", ext):
                            log(f"Слабый, но заметный момент (оценка {state['best']:.1f}): клип пойдёт в папку «_почти».")
                        near_cooldown = now + max(LIVE_COOLDOWN // 2, 30)
                    state = None

    # --- сборка клипа из сегментов ---
    def build_source(self, peak, ext=None):
        ext = ext or {}
        lo = peak - max(PRE_SECONDS, ext.get("pre", 0)) - 14
        hi = peak + max(POST_SECONDS, ext.get("post", 0)) + 14
        allsegs = []
        for f in sorted(self.seg_dir.glob("*.ts")):
            try:
                allsegs.append((datetime.strptime(f.stem, "%Y%m%d_%H%M%S").timestamp(), f))
            except ValueError:
                continue
        segs = []
        for i, (st, f) in enumerate(allsegs):
            end = allsegs[i + 1][0] if i + 1 < len(allsegs) else st + SEGMENT_SECONDS
            if st <= hi and end >= lo:
                segs.append((st, f))
        if not segs:
            return None, 0
        lst = Path(WORK_DIR) / f"live_list_{self.channel}.txt"
        with open(lst, "w", encoding="utf-8") as fh:
            for _, f in segs:
                fh.write("file '%s'\n" % str(f.resolve()).replace("\\", "/"))
        out = Path(WORK_DIR) / f"live_{self.channel}_{int(peak)}.ts"
        run([FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
        return out, segs[0][0]

    def worker_thread(self):
        n = 0
        while not self.stop:
            try:
                job = self.jobs.get(timeout=1)
            except queue.Empty:
                continue
            peak, score, kind = job[:3]
            ext = job[3] if len(job) > 3 else None
            post_need = max(POST_SECONDS, (ext or {}).get("post", 0))
            wait = peak + post_need + SEGMENT_SECONDS + 5 - time.time()
            if wait > 0:
                time.sleep(wait)
            try:
                src, t0 = self.build_source(peak, ext)
                if not src:
                    log("Сегментов нет, клип пропущен.")
                    continue
                n += 1
                stamp = datetime.fromtimestamp(peak).strftime("%Y%m%d_%H%M%S")
                sub = "_почти" if kind == "near" else ""
                if sub:
                    os.makedirs(os.path.join(OUT_DIR, sub), exist_ok=True)
                out = os.path.join(OUT_DIR, sub, f"live_{self.channel}_{stamp}")
                for info in make_clip(src, peak - t0, out, self.layout, self.subs, ext=ext):
                    log("КЛИП ГОТОВ:", info["path"], "|", describe(info))
                    append_list("live", n, peak, score, info)
                if kind != "near":
                    notify(f"Клип готов ({self.channel}), момент {datetime.fromtimestamp(peak).strftime('%H:%M:%S')}")
                try:
                    os.remove(src)
                except OSError:
                    pass
            except Exception as e:
                log("Ошибка при создании клипа:", e)

    def clean_near(self):
        if NEAR_KEEP_DAYS <= 0:
            return
        d = Path(OUT_DIR) / "_почти"
        if not d.is_dir():
            return
        n = 0
        for f in d.glob("*.mp4"):
            try:
                if time.time() - f.stat().st_mtime > NEAR_KEEP_DAYS * 86400:
                    f.unlink()
                    n += 1
            except OSError:
                pass
        if n:
            log(f"Убрал {n} старых «почти клипов» (старше {NEAR_KEEP_DAYS} дн.) из папки _почти.")

    def cleanup_thread(self):
        self.clean_near()
        k = 0
        while not self.stop:
            time.sleep(60)
            k += 1
            if k % 60 == 0:
                self.clean_near()
            for f in self.seg_dir.glob("*.ts"):
                try:
                    if time.time() - f.stat().st_mtime > 15 * 60:
                        f.unlink()
                except OSError:
                    pass

    def run(self):
        check_tools()
        log(f"Лайв-режим: канал {self.channel}. Если стрим ещё не идёт, программа сама дождётся его начала "
            "(проверка каждые 30 сек) и после конца будет ждать следующий. Остановить: Ctrl+C")
        for fn in (self.chat_thread, self.record_thread, self.detect_loop,
                   self.worker_thread, self.cleanup_thread, self.clips_thread):
            threading.Thread(target=fn, daemon=True).start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            log("Останавливаюсь...")
            self.stop = True
            for p in self.procs:
                try:
                    p.kill()
                except Exception:
                    pass


# ----------------------------------------------------------------------
# Проверка раскладки на одном кадре
# ----------------------------------------------------------------------

def run_layout_test(image, forced="auto"):
    import cv2
    check_tools()
    im = cv2.imread(image)
    if im is None:
        sys.exit("Не могу открыть картинку " + image)
    vh, vw = im.shape[:2]
    info = decide_layout([im], forced)
    log("Программа видит:", info["kind"], "| голоса:", info["votes"])
    graph, _ = layout_graph(info, vw, vh)
    out = Path(image).with_name(Path(image).stem + "_превью.png")
    r = run([FFMPEG, "-y", "-v", "error", "-i", image, "-filter_complex", graph, "-map", "[stack]",
             "-frames:v", "1", str(out)])
    if r.returncode:
        sys.exit(r.stderr.decode(errors="replace")[-500:])
    log("Превью сохранено:", out)


# ----------------------------------------------------------------------


def load_last():
    try:
        return json.load(open(LAST_FILE, encoding="utf-8"))
    except Exception:
        return {}


def save_last(**kw):
    d = load_last()
    d.update(kw)
    try:
        json.dump(d, open(LAST_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except OSError:
        pass


def custom_profile_names():
    names = []
    for f in sorted(PROFILE_DIR.glob("*.json")):
        try:
            n = json.load(open(f, encoding="utf-8")).get("name", f.stem)
            if not n.startswith("_"):
                names.append(n)
        except Exception:
            pass
    return names


def apply_profile_choice(key):
    """Настраивает программу под выбранный профиль."""
    global USE_PRESETS, AUTO_DETECT, ACTIVE_PROFILE, STICKER_PACK
    global STICKER_KEY
    STICKER_PACK = "5opka" if key == BUILTIN else (None if key == AUTO_KEY else key)
    STICKER_KEY = "авто" if key == AUTO_KEY else STICKER_PACK
    if STICKER_PACK:
        try:
            d = Path(STICKERS_DIR) / STICKER_PACK
            d.mkdir(parents=True, exist_ok=True)
            f = d / "как пользоваться.txt"
            if not f.exists():
                f.write_text(i18n.tr(README_PACK).format(name=STICKER_PACK), encoding="utf-8")
        except OSError:
            pass
    # AUTO_DETECT включён всегда: если сцену из профиля узнать не удалось, пробуем найти вебку с лицом сами
    if key == BUILTIN:
        USE_PRESETS, AUTO_DETECT, ACTIVE_PROFILE = True, True, FIX_PROFILE
    elif key == AUTO_KEY:
        USE_PRESETS, AUTO_DETECT, ACTIVE_PROFILE = False, True, "\0нет"
    else:
        USE_PRESETS, AUTO_DETECT, ACTIVE_PROFILE = False, True, key


def choose_profile(source_hint=None, channel=None):
    """Спрашивает, какой профиль стримера использовать. Можно сразу добавить нового."""
    while True:
        _PROFILES["loaded"] = False
        _PROFILES["scenes"] = []
        opts = [(BUILTIN, "5opka (встроенный)")]
        opts += [(n, n) for n in custom_profile_names()]
        opts += [(AUTO_KEY, "Автоопределение (для стримера с лицом на вебке)"),
                 (NEW_KEY, "+ Добавить нового стримера")]
        keys = [k for k, _ in opts]
        last = load_last().get("profile")
        default = channel if channel in keys else (last if last in keys else BUILTIN)
        print("\nКакой профиль использовать?")
        for i, (k, label) in enumerate(opts, 1):
            print(f"  {i}) {label}" + ("   <- по умолчанию" if k == default else ""))
        ans = input("Номер (Enter = по умолчанию): ").strip()
        if not ans:
            key = default
        elif ans.isdigit() and 1 <= int(ans) <= len(opts):
            key = keys[int(ans) - 1]
        else:
            print("Не понял, попробуй ещё раз.")
            continue
        if key == NEW_KEY:
            name = input("Название нового стримера (например pugod): ").strip()
            if not name:
                continue
            src = source_hint or input("Ссылка на ЗАПИСЬ этого стримера (где видны его сцены) или файл: ").strip()
            if not src:
                continue
            run_profile_wizard(name, src)
            continue   # вернёмся в меню, новый профиль уже в списке
        save_last(profile=key)
        return key


def ask_channel():
    last = load_last().get("channel") or CHANNEL
    ch = input(f"\nКакой канал на Twitch нарезать? (например pwgood) [Enter = {last}]: ").strip()
    ch = ch.replace("https://www.twitch.tv/", "").replace("https://twitch.tv/", "").strip("/ ")
    ch = ch or last
    save_last(channel=ch)
    return ch


README_STICKERS = """Сюда кладёшь свои картинки (png лучше всего, можно jpg/webp).
Ими программа закрывает маты в субтитрах: слово исчезает, а на его месте появляется картинка,
растянутая под размер слова. Если картинок несколько, берётся случайная.

У каждого стримера могут быть свои картинки: при выборе профиля программа сама создаёт папку
стикеры/<имя стримера> (для 5opka - стикеры/5opka). Картинки оттуда берутся только для его клипов,
а общие картинки из этой папки - для всех остальных.

Хочешь свою картинку для конкретного слова - назови файл этим словом (например: блять.png).

Хочешь закрывать картинкой ещё какие-то слова (имена, названия) - создай рядом файл слова.txt
и впиши по одному слову на строке. Можно указать картинку: слово = файл.png
Звёздочка в конце значит "любое окончание": пример  гоблин* = кот.png
Строки, начинающиеся с #, программа пропускает.

Если папка пуста, маты в субтитрах просто закрываются звёздочками (б***ь).
"""

README_INSERTS = """Сюда кладёшь свои видео (mp4, mov, mkv, webm).
Если включить вставку (галочка в окне программы), она добавляется в КАЖДЫЙ клип (и с контекстом, и коротко),
отдельных файлов не появляется. На середине клип замирает,
кадр остаётся на экране, играет твоё видео (со своим звуком), а потом клип продолжается с того же места.
Есть второй режим: видео не останавливается, а твоя вставка играет по центру кадра поверх него
(звук основного видео на это время тише). Режим выбирается в окне программы.
Если видео несколько, берётся случайное. Если папка пуста, вставка не добавляется.
Длинное видео обрезается до INSERT_MAX_SEC секунд (настройка в начале clipper.py).
"""


README_PACK = """Папка стримера «{name}».
Сюда клади картинки, которыми закрываются маты именно в клипах этого стримера:
его мемы, локальные шутки, смешные лица. Если картинок несколько, берётся случайная.
Если папка пуста, берутся картинки из общей папки «стикеры».

Свои слова и мемы этого стримера - в файле слова.txt (создай его здесь же), по одному на строке:
    слово = картинка.png
Звёздочка в конце значит "любое окончание". Строки с # пропускаются.
Картинку для слова можно положить сюда или в общую папку «стикеры».
"""


def install_starter_stickers():
    """При первом запуске кладёт готовые картинки из starter_stickers в папки стикеров (один раз)."""
    src = Path(__file__).resolve().parent / "starter_stickers"
    if not src.is_dir():
        return
    for sub in sorted(p for p in src.iterdir() if p.is_dir()):
        dst = Path(STICKERS_DIR) if sub.name == "common" else Path(STICKERS_DIR) / sub.name
        marker = dst / ".starter_done"
        try:
            if marker.exists():
                continue
            dst.mkdir(parents=True, exist_ok=True)
            if not _images_in(dst):
                for f in sub.glob("*.png"):
                    shutil.copy(f, dst / f.name)
            marker.write_text("1")
        except OSError:
            pass


def list_meme_groups(exclude=None):
    root = Path(STICKERS_DIR)
    if not root.is_dir():
        return []
    return sorted((p.name for p in root.iterdir()
                   if p.is_dir() and not p.name.startswith((".", "_")) and p.name.lower() != (exclude or "").lower()),
                  key=str.lower)


def save_pack_groups(key, groups):
    f = Path(STICKERS_DIR) / "группы.txt"
    lines = f.read_text(encoding="utf-8-sig", errors="replace").splitlines() if f.exists() else []
    new = f"{key} = {', '.join(groups)}"
    out, done = [], False
    for ln in lines:
        body = ln.split("#")[0]
        if "=" in body and body.partition("=")[0].strip().lower() == key.lower():
            if not done:
                out.append(new)
                done = True
            continue
        out.append(ln)
    if not done:
        out.append(new)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("\n".join(out) + "\n", encoding="utf-8")


def choose_meme_groups():
    """Спрашивает, какие группы мемов-картинок ставить для выбранного стримера. Enter = как в прошлый раз."""
    key = STICKER_KEY
    if not key:
        return
    while True:
        groups = list_meme_groups(exclude=STICKER_PACK)
        saved = [g for g in _pack_groups().get(key.lower(), []) if g.lower() != (STICKER_PACK or "").lower()]
        saved_l = {g.lower() for g in saved}
        print(f"\nКакие мемы-картинки ставить в клипы для «{key}»?")
        if STICKER_PACK:
            print(f"  (картинки из папки стикеры/{STICKER_PACK} используются всегда)")
        for i, g in enumerate(groups, 1):
            n = len(_images_in(Path(STICKERS_DIR) / g))
            mark = "   <- выбрано" if g.lower() in saved_l else ""
            print(f"  {i}) {g} ({n} картинок){mark}")
        print(f"  {len(groups) + 1}) + создать новую группу мемов")
        print("Номера через запятую (например 1,2). 0 = никакие, только общие картинки. Enter = оставить как есть.")
        try:
            ans = input("Выбор: ").strip()
        except EOFError:
            return
        if not ans:
            return
        if ans == str(len(groups) + 1):
            name = re.sub(r'[\\/:*?"<>|,=]+', "", input("Название группы (например kaktus): ").strip())
            if name:
                d = Path(STICKERS_DIR) / name
                d.mkdir(parents=True, exist_ok=True)
                f = d / "как пользоваться.txt"
                if not f.exists():
                    f.write_text(i18n.tr(README_PACK).format(name=name), encoding="utf-8")
                print(f"Создал папку стикеры/{name}. Положи туда картинки (можно и потом).")
            continue
        picked = []
        for part in re.split(r"[,\s]+", ans):
            if part == "0":
                picked = []
                break
            if part.isdigit() and 1 <= int(part) <= len(groups):
                picked.append(groups[int(part) - 1])
        if not picked and ans != "0":
            print("Не понял, попробуй ещё раз.")
            continue
        save_pack_groups(key, picked)
        print("Запомнил:", ", ".join(picked) if picked else "только общие картинки")
        return


OLD_README_GROUPS = """# Какие профили берут картинки из каких групп.
# Формат:  профиль = группа
# Профиль XAH0B (Пугод) берёт ещё и картинки из папки стикеры/mineshield.
# Если этот профиль у тебя называется иначе, поменяй имя слева. Новых стримеров майншилда добавляй строками ниже.
XAH0B = mineshield
"""


def install_groups_file():
    """Один раз создаёт стикеры/группы.txt (кто из профилей берёт картинки майншилда)."""
    f = Path(STICKERS_DIR) / "группы.txt"
    try:
        has_starter = (Path(__file__).resolve().parent / "starter_stickers" / "mineshield").is_dir()
        old = f.exists() and f.read_text(encoding="utf-8-sig", errors="replace").strip() == OLD_README_GROUPS.strip()
        if has_starter and (not f.exists() or old):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(README_GROUPS, encoding="utf-8")
    except OSError:
        pass


README_GROUPS = """# Какие профили берут картинки из каких групп (группа - это папка внутри «стикеры»).
# Формат:  профиль = группа1, группа2
# Меняется само: при запуске программа спрашивает, какие группы поставить стримеру, и запоминает ответ здесь.
5opka = 5opka
XAH0B = 5opka
pwgood = mineshield
secbi = mineshield
"""


def ensure_user_folders():
    install_starter_stickers()
    install_groups_file()
    for d, text in ((STICKERS_DIR, README_STICKERS), (INSERT_DIR, README_INSERTS)):
        try:
            os.makedirs(d, exist_ok=True)
            f = os.path.join(d, "как пользоваться.txt")
            if not os.path.exists(f):
                open(f, "w", encoding="utf-8").write(i18n.tr(text))
        except OSError:
            pass


# ----------------------------------------------------------------------
# Мемы из экспорта Telegram-канала: берём самые залайканные картинки, уменьшаем и кладём в группу стикеров
# ----------------------------------------------------------------------

BAD_REACTIONS = ("\U0001F44E", "\U0001F4A9", "\U0001F92E")     # дизлайк, какашка, тошнит - не считаем


def import_tg_memes(path, group, top=60, size=512):
    """path - папка экспорта Telegram (в ней result.json и папка photos) или сам result.json."""
    import cv2
    p = Path(str(path).strip().strip('"'))
    jf = p if p.is_file() else p / "result.json"
    if not jf.exists():
        raise SystemExit(f"Не нашёл result.json в {p}. Выберите папку, которую создал экспорт Telegram.")
    base = jf.parent
    data = json.load(open(jf, encoding="utf-8"))
    items = []
    for m in data.get("messages", []):
        ph = m.get("photo")
        if not ph or m.get("width", 999) < 200 or m.get("height", 999) < 200:
            continue
        score = sum(r.get("count", 0) for r in m.get("reactions", []) if r.get("emoji") not in BAD_REACTIONS)
        txt = m.get("text", "")
        if isinstance(txt, list):
            txt = "".join(x if isinstance(x, str) else x.get("text", "") for x in txt)
        items.append((score, ph, txt.strip().replace("\n", " ")[:80]))
    if not items:
        raise SystemExit("В экспорте нет картинок. Чтобы они были, при экспорте включите «Photos».")
    items.sort(key=lambda t: -t[0])
    dest = Path(STICKERS_DIR) / group
    dest.mkdir(parents=True, exist_ok=True)
    log(f"В экспорте {len(items)} картинок. Беру {top} самых популярных (по реакциям) в группу «{group}»...")
    n, notes = 0, []
    for score, ph, txt in items:
        if n >= top:
            break
        src = base / ph
        if not src.exists():
            continue
        try:
            img = cv2.imdecode(np.fromfile(str(src), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            h, w = img.shape[:2]
            k = size / max(h, w)
            if k < 1:
                img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
            n += 1
            name = f"мем_{n:03d}.png"
            ok, buf = cv2.imencode(".png", img)
            buf.tofile(str(dest / name))
            notes.append(f"{name} | реакций {score} | {txt}")
        except Exception as e:
            log("Пропускаю картинку:", str(e)[:80])
    (dest / "подписи.txt").write_text("\n".join(notes), encoding="utf-8")
    log(f"Готово: {n} картинок положено в папку «{dest}». Лишние можно удалить вручную, подписи в файле подписи.txt.")
    return n


# ----------------------------------------------------------------------
# Субтитры (с мемами вместо матов) на любое видео: файл или ссылка, формат кадра не меняется
# ----------------------------------------------------------------------

def keep_awake(on=True):
    """Windows: не даёт компьютеру уснуть, пока идёт работа. На других системах ничего не делает."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    except Exception:
        pass


def subs_folder(folder, pos="low", watch=False):
    """Субтитры на все видео из папки. С watch=True программа остаётся работать и сама берёт каждый новый
    клип, который вы скачали в эту папку. Готовые лежат в подпапке «с_субтитрами»."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    outdir = folder / "с_субтитрами"
    outdir.mkdir(exist_ok=True)
    skipped, seen = set(), {}
    if watch:
        log(f"Слежу за папкой: {folder.resolve()}\nСкачивайте клипы в неё: субтитры добавятся сами, "
            f"готовые будут в подпапке «с_субтитрами». Остановить: кнопка «Стоп».")
    done_n = 0
    while True:
        todo = []
        files = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXT
                 and not f.stem.endswith("_субтитры")]
        for f in sorted(files, key=lambda x: x.stat().st_mtime):
            out = outdir / (f.stem + "_субтитры.mp4")
            if out.exists() or f in skipped:
                continue
            st = f.stat()
            key = (st.st_size, st.st_mtime)
            if watch and (seen.get(f) != key or time.time() - st.st_mtime < 5):
                seen[f] = key          # файл ещё докачивается: ждём, пока перестанет расти
                continue
            todo.append((f, out))
        for f, out in todo:
            log(f"Новый клип: {f.name}")
            try:
                subtitle_video(str(f), pos, str(out))
                done_n += 1
                notify(f"Субтитры готовы: {f.name}")
            except SystemExit as e:
                log("Пропускаю", f.name, "-", str(e)[:150])
                skipped.add(f)
            except Exception as e:
                log("Ошибка на", f.name, "-", str(e)[:150])
                skipped.add(f)
        if not watch:
            log(f"Готово: клипов с субтитрами {done_n}. Папка: {outdir.resolve()}" if todo else
                "В папке нет новых видео для субтитров.")
            return
        time.sleep(4)


def subtitle_video(source, pos="low", out=None):
    global OUT_W, OUT_H, SUB_SIZE, MAX_STICKERS
    check_tools()
    src = str(source).strip().strip('"')
    if src.startswith("http"):
        work = Path(WORK_DIR) / "subs_dl"
        work.mkdir(parents=True, exist_ok=True)
        tag = re.sub(r"\W+", "_", src)[-30:].strip("_") or "video"
        log("Скачиваю видео...")
        r = subprocess.run([sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings", "-f",
                            "bv*[height<=1080]+ba/b", "--merge-output-format", "mp4", "-o",
                            str(work / f"{tag}.%(ext)s"), src])
        files = [f for f in glob.glob(str(work / f"{tag}.*")) if not f.endswith((".part", ".ytdl"))]
        if r.returncode or not files:
            sys.exit("Не получилось скачать видео по ссылке.")
        video = files[0]
        os.makedirs(OUT_DIR, exist_ok=True)
        out = out or str(Path(OUT_DIR) / f"{tag}_субтитры.mp4")
    else:
        video = src
        if not os.path.exists(video):
            sys.exit(f"Не нашёл файл: {video}")
        out = out or str(Path(video).with_name(Path(video).stem + "_субтитры.mp4"))
    if not probe_has_audio(video):
        sys.exit("В этом видео нет звука: субтитры делать не из чего.")
    dur = probe_duration(video)
    vw, vh = probe_size(video)
    vw, vh = vw // 2 * 2, vh // 2 * 2

    log("Распознаю речь (для длинных видео это может занять много времени)...")
    wav = os.path.join(tempfile.gettempdir(), f"subs_{os.getpid()}_{int(time.time() * 1000)}.wav")
    extract_wav(video, 0, dur, wav)
    words = transcribe(wav)
    try:
        os.remove(wav)
    except OSError:
        pass
    if not words:
        sys.exit("Речь в видео не найдена.")
    log(f"Нашёл слов: {len(words)}.")

    scale = min(vw, vh) / 1080.0                      # шрифт считаем от короткой стороны кадра
    OUT_W, OUT_H = vw, vh
    SUB_SIZE = max(24, int(SUB_SIZE * scale))
    MAX_STICKERS = 60
    frac = {"low": (0.70 if vh > vw else 0.82), "mid": 0.5}.get(pos, 0.82)
    y = int(vh * frac)
    tmpdir = tempfile.mkdtemp(prefix="subs_")
    try:
        stk = []
        n_sub = make_ass(words, 0.0, dur, os.path.join(tmpdir, "subs.ass"), y, stk)
        graph = "[0:v]scale=%d:%d,subtitles=subs.ass[v0]" % (vw, vh)
        final, extra_in = "[v0]", []
        for i, st in enumerate(stk, 1):
            extra_in += ["-loop", "1", "-framerate", "30", "-t", f"{st['e'] - st['s'] + 0.1:.2f}", "-i",
                         os.path.abspath(st["img"])]
            sc = f"scale={st['w']}:{st['h']}" if STICKER_STRETCH else f"scale=-2:{st['h']}"
            graph += f";[{i}:v]{sc},format=rgba,setpts=PTS+{st['s']:.3f}/TB[st{i}]"
            graph += (f";{final}[st{i}]overlay=x=(W-w)/2:y={y}-h/2:eof_action=pass:"
                      f"enable='gte(t,{st['s']:.2f})*lt(t,{st['e']:.2f})'[o{i}]")
            final = f"[o{i}]"
        log(f"Накладываю субтитры: {n_sub} фраз, картинок вместо матов: {len(stk)}. Это может занять время...")
        cmd = [FFMPEG, "-y", "-v", "error", "-i", os.path.abspath(video)] + extra_in + [
               "-filter_complex", graph, "-map", final, "-map", "0:a?",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", os.path.abspath(out)]
        r = subprocess.run(cmd, cwd=tmpdir, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode != 0:
            raise RuntimeError("ffmpeg: " + r.stderr.decode(errors="replace")[-600:])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    log(f"Готово: {out}")
    notify("Субтитры готовы")
    return out


def run_multi_live(pairs, extra):
    """Следит сразу за несколькими каналами: на каждый запускается свой Live, их вывод собирается вместе.
    pairs - список (канал, профиль). Работают только те, у кого идёт стрим, остальные просто ждут."""
    import threading as _th
    procs = []
    log("Слежу за каналами: " + ", ".join(f"{c} ({p})" for c, p in pairs))
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")

    def pump(tag, proc):
        for line in proc.stdout:
            print(f"[{tag}] {line.rstrip()}", flush=True)

    for ch, prof in pairs:
        cmd = [sys.executable, "-u", os.path.abspath(__file__), "live", ch, "--profile", prof] + extra
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             encoding="utf-8", errors="replace", env=env)
        procs.append(p)
        _th.Thread(target=pump, args=(ch, p), daemon=True).start()
    try:
        while any(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    for p in procs:
        try:
            p.kill()
        except Exception:
            pass


def main():
    i18n.install_stdout()
    ensure_user_folders()
    ap = argparse.ArgumentParser(description="Авто-нарезка клипов для TikTok")
    sub = ap.add_subparsers(dest="cmd")
    v = sub.add_parser("vod", help="нарезать запись стрима (ссылка Twitch или файл)")
    v.add_argument("source", nargs="?", help="ссылка Twitch или файл (если не указать - спросит)")
    v.add_argument("--profile", help="профиль стримера (если не указать - спросит)")
    v.add_argument("--chat-file", help="чат в JSON из TwitchDownloader (если нужен свой)")
    v.add_argument("--top", type=int, help="сколько клипов")
    v.add_argument("--layout", default="auto", choices=["auto", "game", "talk"])
    v.add_argument("--no-subs", action="store_true")
    v.add_argument("--insert", action="store_true", help="добавить вставку из папки вставки в каждый клип")
    v.add_argument("--no-insert", action="store_true", help="без вставки")
    v.add_argument("--balls", action="store_true", help="залипалка (шарик) снизу")
    v.add_argument("--near", action="store_true", help="ещё несколько «почти клипов» в папку _почти")
    v.add_argument("--insert-mode", choices=["пауза", "поверх"], help="как включать вставку")
    v.add_argument("--auto", action="store_true", help="другой стример: искать вебку автоматически")
    l = sub.add_parser("live", help="следить за стримом и резать клипы сразу")
    l.add_argument("channel", nargs="?", help="канал Twitch (если не указать - спросит)")
    l.add_argument("--profile", help="профиль стримера (если не указать - спросит)")
    l.add_argument("--layout", default="auto", choices=["auto", "game", "talk"])
    l.add_argument("--no-subs", action="store_true")
    l.add_argument("--insert", action="store_true", help="добавить вставку из папки вставки в каждый клип")
    l.add_argument("--no-insert", action="store_true", help="без вставки")
    l.add_argument("--balls", action="store_true", help="залипалка (шарик) снизу")
    l.add_argument("--insert-mode", choices=["пауза", "поверх"], help="как включать вставку")
    l.add_argument("--auto", action="store_true", help="другой стример: искать вебку автоматически")
    t = sub.add_parser("layout", help="проверить раскладку на скриншоте кадра")
    t.add_argument("image")
    t.add_argument("--layout", default="auto", choices=["auto", "game", "talk"])
    t.add_argument("--auto", action="store_true", help="другой стример: искать вебку автоматически")
    c = sub.add_parser("chop", help="разбить длинное видео на минутные куски со вставкой каждые 30 секунд")
    c.add_argument("source", nargs="?", help="ссылка (Twitch, YouTube и др.) или файл (если не указать - спросит)")
    c.add_argument("--len", type=int, help="длина куска в секундах (по умолчанию 60)")
    c.add_argument("--profile", help="профиль стримера (для ссылок Twitch; если не указать - спросит)")
    c.add_argument("--fit", action="store_true", help="не искать раскладку, всегда видео по центру с размытым фоном")
    c.add_argument("--mode", choices=["пауза", "поверх"], help="как включать вставку (если не указать - спросит)")
    c.add_argument("--every", type=int, help="вставка через каждые столько секунд (по умолчанию 30)")
    c.add_argument("--insert", action="store_true", help="добавлять вставки")
    c.add_argument("--no-insert", action="store_true", help="без вставок")
    c.add_argument("--balls", action="store_true", help="залипалка (шарик) снизу")
    c.add_argument("--subs", action="store_true", help="субтитры (маты заменяются стикерами)")
    tg = sub.add_parser("tgmemes", help="взять самые популярные картинки из экспорта Telegram-канала в группу стикеров")
    tg.add_argument("folder", help="папка экспорта Telegram (в ней result.json и photos)")
    tg.add_argument("--group", default="мемы", help="название группы стикеров")
    tg.add_argument("--top", type=int, default=60, help="сколько картинок взять")
    tg.add_argument("--size", type=int, default=512, help="длинная сторона картинки в пикселях")
    sb = sub.add_parser("subs", help="добавить субтитры (и мемы вместо матов) на любое видео")
    sb.add_argument("source", help="файл, ссылка или папка с клипами")
    sb.add_argument("--pos", choices=["low", "mid"], default="low", help="где субтитры: внизу или по центру")
    sb.add_argument("--profile", help="для какого стримера брать картинки-мемы")
    sb.add_argument("--watch", action="store_true", help="если source - папка: не выходить, брать новые клипы сами")
    sc_ = sub.add_parser("scene", help="запомнить сцену по кадру (если раскладка распозналась неверно)")
    sc_.add_argument("image", help="картинка-кадр (лежат в clips/_кадры)")
    sc_.add_argument("--profile", default=BUILTIN, help="для какого профиля запомнить")
    bl = sub.add_parser("balls", help="нарисовать новые залипалки (шарик в кольцах) в папку «залипалки»")
    bl.add_argument("--count", type=int, default=BALLS_COUNT, help="сколько видео нарисовать")
    bl.add_argument("--seconds", type=int, default=BALLS_SECONDS, help="длина каждого видео (0 = сама, 1-3 минуты)")
    cs = sub.add_parser("chatstats", help="разобрать чат записи: какие слова кричат на хороших моментах")
    cs.add_argument("source", help="ссылка на запись Twitch или chat.json от TwitchDownloader")
    cs.add_argument("--moments", default="", help="свои хорошие моменты через запятую, например 1:23:45,2:10:00")
    cs.add_argument("--no-learn", action="store_true", help="только отчёт, слова не запоминать")
    sub.add_parser("view", help="открыть страницу просмотра готовых клипов")
    pr = sub.add_parser("profile", help="добавить нового стримера (в т.ч. PNGtuber без лица)")
    pr.add_argument("name", help="название профиля, например pugod")
    pr.add_argument("source", help="ссылка на запись Twitch или видеофайл, где видны его сцены")
    i18n.translate_parser(ap)
    a = ap.parse_args()
    global USE_PRESETS, INSERT_ON, INSERT_MODE, BALLS_ON
    if getattr(a, "balls", False):
        BALLS_ON = True
        if a.cmd in ("vod", "chop"):
            check_tools()
            ensure_balls()
    if a.cmd in ("live", "vod", "chop", "subs"):
        keep_awake(True)          # компьютер не уснёт, пока идёт работа
    if getattr(a, "insert", False):
        INSERT_ON = True
    elif getattr(a, "no_insert", False):
        INSERT_ON = False
    if getattr(a, "insert_mode", None):
        INSERT_MODE = a.insert_mode
    if getattr(a, "auto", False):
        a.profile = AUTO_KEY

    if a.cmd == "vod":
        source = a.source or input("Ссылка на запись (twitch.tv/videos/...) или путь к файлу: ").strip().strip('"')
        key = a.profile or choose_profile(source_hint=source)
        apply_profile_choice(key)
        if not a.profile:
            choose_meme_groups()
        run_vod(source, a.chat_file, a.top, a.layout, SUBTITLES and not a.no_subs, getattr(a, "near", False))
    elif a.cmd == "live":
        channel = a.channel or ask_channel()
        if "=" in channel or "," in channel:        # несколько каналов: "канал=профиль,канал=профиль"
            pairs = []
            for part in channel.split(","):
                part = part.strip()
                if part:
                    ch, _, pr = part.partition("=")
                    pairs.append((ch.strip().lstrip("#").lower(), (pr.strip() or a.profile or BUILTIN)))
            extra = (["--no-subs"] if a.no_subs else []) + (["--insert"] if getattr(a, "insert", False) else []) + (
                ["--no-insert"] if getattr(a, "no_insert", False) else []) + (
                ["--insert-mode", a.insert_mode] if getattr(a, "insert_mode", None) else []) + (
                ["--balls"] if getattr(a, "balls", False) else [])
            if getattr(a, "balls", False):
                check_tools()
                ensure_balls()          # рисуем один раз заранее, а не в каждом дочернем процессе
            run_multi_live(pairs, extra)
            return
        key = a.profile or choose_profile(channel=channel.lower())
        apply_profile_choice(key)
        if not a.profile:
            choose_meme_groups()
        if BALLS_ON:
            check_tools()
            ensure_balls()
        Live(channel, a.layout, SUBTITLES and not a.no_subs).run()
    elif a.cmd == "chop":
        source = a.source or input("Ссылка на видео или путь к файлу: ").strip().strip('"')
        use_profile = False
        if "twitch.tv" in source.lower() and not a.fit:
            key = a.profile or choose_profile(source_hint=source)
            apply_profile_choice(key)
            if not a.profile:
                choose_meme_groups()
            use_profile = True
        elif BALLS_ON and a.profile and not a.fit:
            apply_profile_choice(a.profile)       # с залипалкой ищем вебку и у файла (лицо сверху)
            use_profile = True
        else:
            log("Это не запись Twitch (или выбран --fit): делаю видео по центру с размытым фоном сверху и снизу.")
        mode = a.mode
        if not mode and pick_insert():
            print("\nКак включать вставку?")
            print("  1 - кадр замирает, играет вставка, потом видео продолжается" + (" (по умолчанию)" if INSERT_MODE == "пауза" else ""))
            print("  2 - видео идёт, а вставка играет по центру поверх него" + (" (по умолчанию)" if INSERT_MODE == "поверх" else ""))
            ans = input("Номер (Enter = по умолчанию): ").strip()
            mode = {"1": "пауза", "2": "поверх"}.get(ans, INSERT_MODE)
        run_chop(source, a.len, a.every, use_profile, mode, getattr(a, "subs", False))
    elif a.cmd == "balls":
        check_tools()
        import balls as _balls
        _balls.generate(BALLS_DIR, a.count, a.seconds or None, FFMPEG, log)
    elif a.cmd == "subs":
        apply_profile_choice(a.profile or BUILTIN)
        if os.path.isdir(str(a.source).strip().strip('"')):
            subs_folder(str(a.source).strip().strip('"'), a.pos, getattr(a, "watch", False))
        else:
            subtitle_video(a.source, a.pos)
    elif a.cmd == "tgmemes":
        import_tg_memes(a.folder, a.group, a.top, a.size)
    elif a.cmd == "chatstats":
        run_chatstats(a.source, a.moments, not a.no_learn)
    elif a.cmd == "view":
        run_review()
    elif a.cmd == "profile":
        run_profile_wizard(a.name, a.source)
    elif a.cmd == "scene":
        run_scene_wizard(a.image, a.profile)
    elif a.cmd == "layout":
        if getattr(a, "auto", False):
            apply_profile_choice(AUTO_KEY)
        run_layout_test(a.image, a.layout)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
