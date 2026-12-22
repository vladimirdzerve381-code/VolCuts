# -*- coding: utf-8 -*-
"""Интерфейс на двух языках / UI in two languages (ru, en).

Исходные тексты программы написаны по-русски. Для английского язык берётся из en.json:
ключ - русская строка, значение - английская. Места, куда подставляются числа и имена, помечены {1}, {2}...
Переводчик вызывается в местах показа (надписи, лог, сообщения), поэтому логику программы он не трогает.
"""
import json
import os
import re
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CY = re.compile("[а-яА-ЯёЁ]")
LANG = "ru"
_exact, _patterns, _loose, _frag, _cache = {}, [], [], None, {}


def detect_language():
    env = os.environ.get("VOLCUTS_LANG", "").lower()
    if env in ("ru", "en"):
        return env
    try:
        v = json.load(open(APP_DIR / "gui_settings.json", encoding="utf-8")).get("lang", "auto")
        if v in ("ru", "en"):
            return v
    except Exception:
        pass
    # автоопределение: русский, украинский, белорусский - по-русски; остальным английский
    try:
        if os.name == "nt":
            import ctypes
            lid = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
            return "ru" if lid in (0x19, 0x22, 0x23) else "en"
    except Exception:
        pass
    loc = (os.environ.get("LC_ALL") or os.environ.get("LANG") or "").lower()
    return "ru" if loc.startswith(("ru", "uk", "be")) else "en"


def _load(lang):
    global LANG, _exact, _patterns, _loose, _frag, _cache
    LANG = lang
    _exact, _patterns, _loose, _frag, _cache = {}, [], [], None, {}
    if lang != "en":
        return
    try:
        data = json.load(open(APP_DIR / "en.json", encoding="utf-8"))
    except Exception:
        return
    for ru, en in data.items():
        if re.search(r"\{\d+\}", ru):
            parts = re.split(r"\{\d+\}", ru)
            nums = re.findall(r"\{(\d+)\}", ru)
            rx = "^" + "(.*?)".join(re.escape(p) for p in parts) + "$"
            _patterns.append((re.compile(rx, re.S), nums, en, sum(len(p) for p in parts)))
            if sum(len(p) for p in parts) >= 12 and "\n" not in ru:
                _loose.append((re.compile("(.{0,40}?)".join(re.escape(p) for p in parts), re.S), nums, en, sum(len(p) for p in parts)))
        else:
            _exact[ru] = en
    _patterns.sort(key=lambda x: -x[3])           # сначала самые «длинные» шаблоны
    _loose.sort(key=lambda x: -x[3])
    frags = sorted((k for k in _exact if len(k.strip()) >= 6), key=len, reverse=True)
    if frags:
        _frag = re.compile("|".join(re.escape(k) for k in frags))


def tr(s):
    """Переводит строку на текущий язык (если она русская и перевод известен)."""
    if LANG != "en" or not isinstance(s, str) or not s or not CY.search(s):
        return s
    r = _cache.get(s)
    if r is not None:
        return r
    r = _tr(s)
    if len(_cache) < 5000:
        _cache[s] = r
    return r


def _tr(s):
    e = _exact.get(s)
    if e is not None:
        return e
    st = s.strip()
    if st != s and st in _exact:                    # те же слова, но с пробелами по краям
        lead, trail = s[:len(s) - len(s.lstrip())], s[len(s.rstrip()):]
        return lead + _exact[st] + trail
    for rx, nums, en, _w in _patterns:
        m = rx.match(s)
        if m:
            vals = {n: tr(g) for n, g in zip(nums, m.groups())}
            return re.sub(r"\{(\d+)\}", lambda mm: vals.get(mm.group(1), mm.group(0)), en)
    if "\n" in s:                                   # многострочное: по строкам
        parts = s.split("\n")
        if any(CY.search(p) for p in parts):
            return "\n".join(tr(p) for p in parts)
    for rx, nums, en, _w in _loose:                 # шаблон внутри более длинной строки (текст склеили из частей)
        m = rx.search(s)
        if m:
            vals = {n: tr(g) for n, g in zip(nums, m.groups())}
            rep = re.sub(r"\{(\d+)\}", lambda mm: vals.get(mm.group(1), mm.group(0)), en)
            return tr(s[:m.start()] + rep + s[m.end():]) if CY.search(s[:m.start()] + s[m.end():]) else s[:m.start()] + rep + s[m.end():]
    if _frag:                                       # запасной путь: заменить известные куски внутри строки
        return _frag.sub(lambda m: _exact[m.group(0)], s)
    return s


class _TrOut:
    """Обёртка над stdout: каждая строка лога переводится по пути на экран (и в консоль, и в окно программы)."""

    def __init__(self, base):
        self._base, self._buf = base, ""

    def write(self, text):
        self._buf += text
        if "\n" in self._buf:
            *lines, self._buf = self._buf.split("\n")
            for ln in lines:
                self._base.write(self._tr_line(ln) + "\n")
        return len(text)

    def _tr_line(self, ln):
        m = re.match(r"^(\[\d\d:\d\d:\d\d\] )(.*)$", ln, re.S)
        return (m.group(1) + tr(m.group(2))) if m else tr(ln)

    def flush(self):
        if self._buf:
            self._base.write(self._tr_line(self._buf))
            self._buf = ""
        self._base.flush()

    def __getattr__(self, name):
        return getattr(self._base, name)


def install_stdout():
    if LANG == "en":
        for name in ("stdout", "stderr"):
            cur = getattr(sys, name, None)
            if cur is not None and not isinstance(cur, _TrOut):
                setattr(sys, name, _TrOut(cur))


def translate_parser(p):
    """Переводит описания и подсказки argparse (для --help)."""
    if LANG != "en":
        return
    import argparse
    if p.description:
        p.description = tr(p.description)
    for a in p._actions:
        if a.help:
            a.help = tr(a.help)
        if isinstance(a, argparse._SubParsersAction):
            for ca in getattr(a, "_choices_actions", []):
                if ca.help:
                    ca.help = tr(ca.help)
            for sp in a.choices.values():
                translate_parser(sp)


def install_tk(tk, messagebox=None, ttk=None):
    """Подключает перевод ко всем надписям tkinter. Вызывается один раз до создания окон."""
    if LANG != "en":
        return

    def wrap_kw(fn, keys=("text",)):
        def inner(self, *a, **k):
            for key in keys:
                if key in k:
                    k[key] = tr(k[key])
            return fn(self, *a, **k)
        return inner

    for cls in (tk.Label, tk.Button, tk.Checkbutton, tk.Radiobutton):
        old = cls.__init__
        cls.__init__ = (lambda o: (lambda self, *a, **k: o(self, *a, **{**k, **({"text": tr(k["text"])} if "text" in k else {})})))(old)
        cls.configure = cls.config = wrap_kw(tk.Misc.configure)
    old_ct = tk.Canvas.create_text
    tk.Canvas.create_text = wrap_kw(old_ct)
    old_ic = tk.Canvas.itemconfigure
    tk.Canvas.itemconfigure = tk.Canvas.itemconfig = wrap_kw(old_ic)
    old_ins = tk.Text.insert

    def text_insert(self, index, chars, *args):
        return old_ins(self, index, tr(chars) if isinstance(chars, str) else chars, *args)
    tk.Text.insert = text_insert
    old_title = tk.Wm.title
    tk.Wm.title = lambda self, s=None: old_title(self, tr(s) if isinstance(s, str) else s)
    if messagebox is not None:
        for name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel", "askquestion"):
            fn = getattr(messagebox, name, None)
            if fn:
                setattr(messagebox, name, (lambda f: (lambda title=None, message=None, **kw: f(tr(title), tr(message), **kw)))(fn))


_load(detect_language())


def set_language(lang):
    _load(lang)
