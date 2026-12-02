#!/usr/bin/env python3
"""Cyberpunk terminal dashboard for collecting similar-site links from sitelike.org."""

from __future__ import annotations

import atexit
import json
import math
import re
import random
import os
import shutil
import subprocess
import sys
import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text
from rich.theme import Theme


# ─────────────────────────────────────────────────────────────────────────────
#  VISUAL CYBERPUNK (somente apresentação: nada aqui altera a lógica do app)
# ─────────────────────────────────────────────────────────────────────────────
VIOLET = "#a78bfa"
PINK = "#f472b6"
CYAN = "#22d3ee"
GREEN = "#34d399"
YEL = "#fbbf24"
RED = "#f87171"
DIM = "#64748b"
TRACK = "#334155"
WHITE = "#e2e8f0"
INK = "#0f172a"

# Remapeia os nomes de cor usados nas marcações [bold bright_cyan] etc. para a
# paleta neon, assim todas as mensagens do app herdam o visual novo.
THEME = Theme({
    "dim": DIM,
    "white": WHITE,
    "red": RED,
    "bold red": f"bold {RED}",
    "green": GREEN,
    "bold green": f"bold {GREEN}",
    "yellow": YEL,
    "bold yellow": f"bold {YEL}",
    "cyan": CYAN,
    "bright_cyan": CYAN,
    "bold bright_cyan": f"bold {CYAN}",
    "bright_magenta": PINK,
    "bold bright_magenta": f"bold {PINK}",
    "bright_green": GREEN,
    "bold bright_green": f"bold {GREEN}",
    "prompt.choices": f"bold {PINK}",
    "prompt.default": f"bold {CYAN}",
    "prompt.invalid": RED,
    "prompt.invalid.choice": RED,
})


def _letters() -> dict[str, list[str]]:
    glyphs = {
        "S": ["███████╗", "██╔════╝", "███████╗", "╚════██║", "███████║", "╚══════╝"],
        "I": ["██╗", "██║", "██║", "██║", "██║", "╚═╝"],
        "T": ["████████╗", "╚══██╔══╝", "   ██║   ", "   ██║   ", "   ██║   ", "   ╚═╝   "],
        "E": ["███████╗", "██╔════╝", "█████╗  ", "██╔══╝  ", "███████╗", "╚══════╝"],
        "L": ["██╗     ", "██║     ", "██║     ", "██║     ", "███████╗", "╚══════╝"],
        "K": ["██╗  ██╗", "██║ ██╔╝", "█████╔╝ ", "██╔═██╗ ", "██║  ██╗", "╚═╝  ╚═╝"],
    }
    for key, rows in glyphs.items():
        width = max(len(row) for row in rows)
        glyphs[key] = [row.ljust(width) for row in rows]
    return glyphs


def build_banner(word: str = "SITELIKE") -> list[str]:
    letters = _letters()
    return ["".join(letters[char][row] for char in word) for row in range(6)]


BANNER = build_banner()


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def grad(c1: str, c2: str, t: float) -> str:
    a, b = hex_to_rgb(c1), hex_to_rgb(c2)
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def make_bar(frac: float, width: int, c1: str = VIOLET, c2: str = CYAN) -> Text:
    """Barra fina com gradiente: ━━━━━━━━━━━━━━━"""
    frac = min(max(frac, 0.0), 1.0)
    width = max(width, 1)
    filled = int(frac * width)
    bar = Text(no_wrap=True)
    for i in range(filled):
        bar.append("━", style=grad(c1, c2, i / max(width - 1, 1)))
    bar.append("━" * (width - filled), style=TRACK)
    return bar


def pill(text: str, color: str) -> Text:
    # Em consoles com poucas cores o INK viraria cinza; usa preto puro nesse caso.
    ink = INK if console.color_system in ("truecolor", "256") else "black"
    return Text(f" {text} ", style=f"bold {ink} on {color}")


def enable_vt_console() -> None:
    """Liga o modo ANSI/VT do console do Windows ANTES de criar o Console do Rich.

    Sem isso o PowerShell/CMD é tratado como console legado (16 cores) e a paleta
    neon sai lavada. Só mexe nos flags de saída e restaura o modo ao sair.
    """
    if os.name != "nt":
        return
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # instância própria: não altera outros usos
        k32.GetStdHandle.restype = wintypes.HANDLE
        k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = k32.GetStdHandle(-11)  # STDOUT
        mode = wintypes.DWORD()
        if k32.GetConsoleMode(handle, ctypes.byref(mode)):
            original = mode.value
            k32.SetConsoleMode(handle, original | 0x0001 | 0x0004)  # PROCESSED_OUTPUT | VT
            atexit.register(lambda: k32.SetConsoleMode(handle, original))
    except Exception:
        pass


# Tamanho mínimo da janela para o banner/dashboard caberem sem quebrar.
CONSOLE_MIN_COLS = 120
CONSOLE_MIN_ROWS = 45


def ensure_console_size(cols: int = CONSOLE_MIN_COLS, rows: int = CONSOLE_MIN_ROWS) -> None:
    """Aumenta a janela do PowerShell/CMD (conhost) para pelo menos cols x rows.

    Só AUMENTA: se a janela já for maior, não mexe. Respeita o tamanho máximo que o
    monitor comporta. No Windows Terminal (que não deixa o app redimensionar a janela)
    a tentativa é ignorada sem erro, e o aviso em main() cobre esse caso.
    """
    if os.name != "nt":
        return
    try:
        class COORD(ctypes.Structure):
            _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

        class SMALL_RECT(ctypes.Structure):
            _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                        ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]

        class CSBI(ctypes.Structure):
            _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD),
                        ("wAttributes", wintypes.WORD), ("srWindow", SMALL_RECT),
                        ("dwMaximumWindowSize", COORD)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetStdHandle.restype = wintypes.HANDLE
        k32.GetLargestConsoleWindowSize.argtypes = [wintypes.HANDLE]
        k32.GetLargestConsoleWindowSize.restype = COORD
        k32.SetConsoleScreenBufferSize.argtypes = [wintypes.HANDLE, COORD]
        k32.SetConsoleWindowInfo.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(SMALL_RECT)]

        handle = k32.GetStdHandle(-11)  # STDOUT
        info = CSBI()
        if not k32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
            return
        win = info.srWindow
        cur_cols = win.Right - win.Left + 1
        cur_rows = win.Bottom - win.Top + 1

        largest = k32.GetLargestConsoleWindowSize(handle)
        want_cols = max(cur_cols, min(cols, largest.X) if largest.X > 0 else cols)
        want_rows = max(cur_rows, min(rows, largest.Y) if largest.Y > 0 else rows)
        if want_cols == cur_cols and want_rows == cur_rows:
            return

        # O buffer precisa ser >= janela. Largura do buffer = largura da janela (sem barra
        # horizontal); altura nunca diminui, para não perder o histórico de rolagem.
        buf_rows = max(info.dwSize.Y, want_rows)
        k32.SetConsoleScreenBufferSize(handle, COORD(want_cols, buf_rows))
        top = max(0, min(win.Top, buf_rows - want_rows))
        rect = SMALL_RECT(0, top, want_cols - 1, top + want_rows - 1)
        k32.SetConsoleWindowInfo(handle, True, ctypes.byref(rect))
    except Exception:
        pass  # best-effort: nunca impede o app de abrir


# Tamanho mínimo da janela para o banner/dashboard caberem sem quebrar.
CONSOLE_MIN_COLS = 120
CONSOLE_MIN_ROWS = 45


def ensure_console_size(cols: int = CONSOLE_MIN_COLS, rows: int = CONSOLE_MIN_ROWS) -> None:
    """Aumenta a janela do PowerShell/CMD (conhost) para pelo menos cols x rows.

    Só AUMENTA: se a janela já for maior, não mexe. Respeita o tamanho máximo que o
    monitor comporta. No Windows Terminal (que não deixa o app redimensionar a janela)
    a tentativa é ignorada sem erro, e o aviso em main() cobre esse caso.
    """
    if os.name != "nt":
        return
    try:
        class COORD(ctypes.Structure):
            _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

        class SMALL_RECT(ctypes.Structure):
            _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                        ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]

        class CSBI(ctypes.Structure):
            _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD),
                        ("wAttributes", wintypes.WORD), ("srWindow", SMALL_RECT),
                        ("dwMaximumWindowSize", COORD)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetStdHandle.restype = wintypes.HANDLE
        k32.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(CSBI)]
        k32.GetLargestConsoleWindowSize.argtypes = [wintypes.HANDLE]
        k32.GetLargestConsoleWindowSize.restype = COORD
        k32.SetConsoleScreenBufferSize.argtypes = [wintypes.HANDLE, COORD]
        k32.SetConsoleWindowInfo.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(SMALL_RECT)]

        handle = k32.GetStdHandle(-11)  # STDOUT
        info = CSBI()
        if not k32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
            return
        win = info.srWindow
        cur_cols = win.Right - win.Left + 1
        cur_rows = win.Bottom - win.Top + 1

        largest = k32.GetLargestConsoleWindowSize(handle)
        want_cols = max(cur_cols, min(cols, largest.X) if largest.X > 0 else cols)
        want_rows = max(cur_rows, min(rows, largest.Y) if largest.Y > 0 else rows)
        if want_cols == cur_cols and want_rows == cur_rows:
            return

        # O buffer precisa ser >= janela. Largura do buffer = largura da janela (sem barra
        # horizontal); altura nunca diminui, para não perder o histórico de rolagem.
        buf_rows = max(info.dwSize.Y, want_rows)
        k32.SetConsoleScreenBufferSize(handle, COORD(want_cols, buf_rows))
        top = max(0, min(win.Top, buf_rows - want_rows))
        rect = SMALL_RECT(0, top, want_cols - 1, top + want_rows - 1)
        k32.SetConsoleWindowInfo(handle, True, ctypes.byref(rect))
    except Exception:
        pass  # best-effort: nunca impede o app de abrir


enable_vt_console()
console = Console(theme=THEME)
BASE_URL = "https://www.sitelike.org"
ROOT = Path(__file__).resolve().parent
PROJECTS_DIR = ROOT / "projetos"
# Lista final com todos os links de todos os projetos (opção "Exportar todos os links").
TODOS_LINKS_DIR = ROOT / "todos_links"
RUN_DIR: Path | None = None
GENERAL_DIR: Path | None = None
BATCH_DIR: Path | None = None
SUBLIME_EXE = Path(r"C:\Program Files\Sublime Text\sublime_text.exe")
# "Iniciar agora" nas configurações segue para o menu "SELECIONE O MODO" (None).
# Para pular esse menu e abrir direto um modo, troque por "1", "2" ou "3".
START_NOW_MODE: str | None = None

# Persistent settings, edited from the arrow-key menu and re-read on every start.
CONFIG_PATH = ROOT / "config.json"
PROFILE_DIR = ROOT / "perfil_navegador"
# Backup dos valores originais (os que o app trazia de fábrica). Criado na 1ª execução.
BACKUP_PATH = ROOT / "config.backup.json"


@dataclass(frozen=True)
class Param:
    """One numeric setting that can be edited in the advanced menu."""
    key: str
    group: str
    label: str
    default: int | float
    kind: str  # "int" or "float"
    low: float
    high: float
    step: float
    unit: str
    description: str


# Os valores "default" abaixo são EXATAMENTE os que estavam fixos no código antes.
PARAMS: list[Param] = [
    # ── Janela do navegador ──────────────────────────────────────────────────
    Param("browser_width", "JANELA", "Janela: largura", 800, "int", 300, 3840, 50, "px",
          "Largura do Chromium em pixels."),
    Param("browser_height", "JANELA", "Janela: altura", 800, "int", 300, 2160, 50, "px",
          "Altura do Chromium em pixels."),
    Param("browser_offset_x", "JANELA", "Janela: distância da esquerda", 48, "int", 0, 3000, 10, "px",
          "Distância horizontal a partir do canto do monitor secundário (ou do atual, se só houver um)."),
    Param("browser_offset_y", "JANELA", "Janela: distância do topo", 59, "int", 0, 2000, 10, "px",
          "Distância vertical a partir do canto do monitor secundário (ou do atual, se só houver um)."),
    # ── Pausas ───────────────────────────────────────────────────────────────
    Param("delay_batch_min", "PAUSAS", "Pausa entre domínios do lote: mínimo", 8.0, "float", 0, 600, 1, "s",
          "O app sorteia um tempo entre o mínimo e o máximo antes de cada busca do lote (a partir da 2ª)."),
    Param("delay_batch_max", "PAUSAS", "Pausa entre domínios do lote: máximo", 15.0, "float", 0, 600, 1, "s",
          "Limite superior do sorteio da pausa entre domínios."),
    Param("delay_promisc_min", "PAUSAS", "Pausa do modo promíscuo: mínimo", 2.0, "float", 0, 600, 0.5, "s",
          "Espera antes de tentar o nome sem TLD (aparece no log como 'tentando ... em 2.4s')."),
    Param("delay_promisc_max", "PAUSAS", "Pausa do modo promíscuo: máximo", 4.0, "float", 0, 600, 0.5, "s",
          "Limite superior do sorteio da pausa do modo promíscuo."),
    Param("delay_item_min", "PAUSAS", "Pausa entre itens do AlternativeTo: mínimo", 1.5, "float", 0, 600, 0.5, "s",
          "Espera entre uma página /about/ de item e a próxima."),
    Param("delay_item_max", "PAUSAS", "Pausa entre itens do AlternativeTo: máximo", 3.0, "float", 0, 600, 0.5, "s",
          "Limite superior do sorteio da pausa entre itens."),
    Param("reduce_factor", "PAUSAS", "Fator do 'Reduzir volume de requisições'", 2.5, "float", 1, 10, 0.5, "x",
          "Multiplica todas as pausas acima quando a opção 4 está ligada."),
    Param("slow_mo_alt", "PAUSAS", "Atraso por ação: AlternativeTo", 50, "int", 0, 2000, 10, "ms",
          "slow_mo do Playwright: espera entre cada ação do navegador nessa fonte."),
    Param("slow_mo_sitelike", "PAUSAS", "Atraso por ação: SiteLike", 60, "int", 0, 2000, 10, "ms",
          "slow_mo do Playwright: espera entre cada ação do navegador nessa fonte."),
    # ── Pausa assistida automática ───────────────────────────────────────────
    Param("auto_poll_s", "PAUSA AUTO", "Pausa automática: intervalo entre checagens", 1.5, "float", 0.5, 30, 0.5, "s",
          "De quanto em quanto tempo o app reanalisa o navegador enquanto espera o CAPTCHA ser resolvido."),
    Param("auto_clean_checks", "PAUSA AUTO", "Pausa automática: checagens limpas seguidas", 3, "int", 1, 20, 1, "x",
          "Quantas checagens seguidas sem desafio são exigidas antes de seguir (evita falso 'resolvido')."),
    Param("auto_timeout_s", "PAUSA AUTO", "Pausa automática: tempo máximo de espera", 300.0, "float", 10, 3600, 30, "s",
          "Sem a página liberar nesse tempo, a fonte é pulada (rede de segurança dos modos automático e híbrido)."),
    # ── Timeouts do SiteLike ─────────────────────────────────────────────────
    Param("sl_connect_s", "SITELIKE", "SiteLike: limite de conexão inicial", 15.0, "float", 0.5, 300, 1, "s",
          "Tempo máximo para o servidor responder (mensagem 'conectando ao servidor (limite de 15 s)')."),
    Param("sl_domcontent_s", "SITELIKE", "SiteLike: espera pelo DOM", 8.0, "float", 0.5, 300, 0.5, "s",
          "Quanto esperar o documento carregar depois que o servidor respondeu."),
    Param("sl_load_s", "SITELIKE", "SiteLike: espera pelo 'load'", 6.0, "float", 0.5, 300, 0.5, "s",
          "Quanto esperar o evento 'load' da página."),
    Param("sl_networkidle_s", "SITELIKE", "SiteLike: espera pela rede ociosa", 2.5, "float", 0.5, 300, 0.5, "s",
          "Quanto esperar a rede acalmar (anúncios costumam prender; por isso é curto)."),
    Param("sl_cards_s", "SITELIKE", "SiteLike: espera pelos cartões", 6.0, "float", 0.5, 300, 0.5, "s",
          "Tempo para os cartões de resultado aparecerem antes de seguir mesmo assim."),
    Param("sl_default_s", "SITELIKE", "SiteLike: timeout padrão das ações", 12.0, "float", 0.5, 300, 1, "s",
          "Timeout padrão do Playwright para qualquer ação na página do SiteLike."),
    Param("sl_nav_s", "SITELIKE", "SiteLike: timeout padrão de navegação", 15.0, "float", 0.5, 300, 1, "s",
          "Timeout padrão do Playwright para navegações no SiteLike."),
    # ── Timeouts do AlternativeTo ────────────────────────────────────────────
    Param("alt_goto_s", "ALTERNATIVETO", "AlternativeTo: limite por página", 30.0, "float", 1, 300, 1, "s",
          "Tempo máximo para abrir cada página (busca, software, 'Show more', itens)."),
    Param("alt_section_wait_s", "ALTERNATIVETO", "AlternativeTo: espera pela lista", 15.0, "float", 0.5, 300, 1, "s",
          "Quanto esperar a lista de alternativas aparecer na página do software."),
    Param("alt_section_wait_short_s", "ALTERNATIVETO", "AlternativeTo: espera curta (sem software)", 4.0, "float", 0.5, 300, 0.5, "s",
          "Espera reduzida usada quando a busca nem achou uma página de software para abrir."),
    Param("alt_showmore_s", "ALTERNATIVETO", "AlternativeTo: clique em 'Show more'", 20.0, "float", 1, 300, 1, "s",
          "Tempo máximo para a navegação disparada pelo botão 'Show more'."),
    Param("alt_default_s", "ALTERNATIVETO", "AlternativeTo: timeout padrão das ações", 15.0, "float", 0.5, 300, 1, "s",
          "Timeout padrão do Playwright para qualquer ação na página do AlternativeTo."),
    # ── Estabilização da página (usada pelo AlternativeTo) ───────────────────
    Param("settle_load_s", "GERAL", "Estabilização: espera pelo 'load'", 12.0, "float", 0.5, 300, 1, "s",
          "Espera pelo 'load' depois de abrir páginas do AlternativeTo."),
    Param("settle_networkidle_s", "GERAL", "Estabilização: rede ociosa (listas)", 4.0, "float", 0.5, 300, 0.5, "s",
          "Espera pela rede ociosa nas páginas de busca e de lista."),
    Param("settle_networkidle_detail_s", "GERAL", "Estabilização: rede ociosa (itens)", 5.0, "float", 0.5, 300, 0.5, "s",
          "Espera pela rede ociosa nas páginas /about/ de cada item."),
    # ── Rolagem ──────────────────────────────────────────────────────────────
    Param("sl_scroll_steps", "ROLAGEM", "Rolagem SiteLike: máximo de passos", 35, "int", 1, 300, 5, "",
          "Número máximo de passos de rolagem (o log mostra 'rolagem 10/35')."),
    Param("sl_scroll_min_px", "ROLAGEM", "Rolagem SiteLike: distância mínima", 500, "int", 50, 3000, 50, "px",
          "Cada passo rola pelo menos isso (ou o percentual da altura, o que for maior)."),
    Param("sl_scroll_percent", "ROLAGEM", "Rolagem SiteLike: % da altura da janela", 80, "int", 10, 300, 5, "%",
          "Cada passo rola essa fração da altura visível da janela."),
    Param("sl_scroll_wait_ms", "ROLAGEM", "Rolagem SiteLike: espera entre passos", 220, "int", 0, 5000, 20, "ms",
          "Pausa depois de cada passo para o conteúdo carregar sob demanda."),
    Param("alt_scroll_steps", "ROLAGEM", "Rolagem AlternativeTo: máximo de passos", 35, "int", 1, 300, 5, "",
          "Número máximo de passos de rolagem em cada página da lista."),
    Param("alt_scroll_min_px", "ROLAGEM", "Rolagem AlternativeTo: distância mínima", 450, "int", 50, 3000, 50, "px",
          "Cada passo rola pelo menos isso (ou o percentual da altura, o que for maior)."),
    Param("alt_scroll_percent", "ROLAGEM", "Rolagem AlternativeTo: % da altura", 75, "int", 10, 300, 5, "%",
          "Cada passo rola essa fração da altura visível da janela."),
    Param("alt_scroll_wait_ms", "ROLAGEM", "Rolagem AlternativeTo: espera entre passos", 220, "int", 0, 5000, 20, "ms",
          "Pausa depois de cada passo para o conteúdo carregar sob demanda."),
    Param("alt_max_pages", "ROLAGEM", "AlternativeTo: máx. de páginas ('Show more')", 50, "int", 1, 500, 5, "",
          "Quantas vezes seguir o 'Show more' no máximo, por busca."),
    # ── Detecção de CAPTCHA ──────────────────────────────────────────────────
    Param("thin_page_chars", "DETECÇÃO", "CAPTCHA: tamanho máximo do texto", 2500, "int", 200, 50000, 100, "car.",
          "Páginas com mais caracteres que isso nunca são tratadas como desafio de CAPTCHA."),
]
PARAM_BY_KEY: dict[str, Param] = {param.key: param for param in PARAMS}
BOOL_KEYS: tuple[str, ...] = ("assisted_pause", "persistent_profile", "reduce_requests", "export_all_links")
# Opções que já vêm ligadas de fábrica (as demais começam desligadas).
BOOL_DEFAULTS: dict[str, bool] = {"export_all_links": True}
# Settings with a fixed list of choices: key -> (allowed values, default).
CHOICE_SETTINGS: dict[str, tuple[tuple[str, ...], str]] = {
    "assisted_mode": (("hybrid", "auto", "manual"), "hybrid"),
}
ASSISTED_MODES: tuple[str, ...] = CHOICE_SETTINGS["assisted_mode"][0]
ASSISTED_MODE_SHORT = {"manual": "Manual", "auto": "Automático", "hybrid": "Híbrido"}
ASSISTED_MODE_HELP = {
    "hybrid": "vigia a página e segue sozinho quando liberar; c força continuar e p pula a fonte",
    "auto": "só vigia a página e segue sozinho, sem teclas; se não liberar, pula a fonte no tempo máximo",
    "manual": "espera você apertar c (continuar) ou p (pular), como antes",
}

DEFAULT_CONFIG: dict[str, object] = {key: BOOL_DEFAULTS.get(key, False) for key in BOOL_KEYS}
DEFAULT_CONFIG.update({key: default for key, (_options, default) in CHOICE_SETTINGS.items()})
DEFAULT_CONFIG.update({param.key: param.default for param in PARAMS})
# Cópia congelada dos valores de fábrica: é o conteúdo do config.backup.json.
FACTORY_CONFIG: dict[str, object] = dict(DEFAULT_CONFIG)
CONFIG: dict[str, object] = dict(DEFAULT_CONFIG)


def cfg(key: str):
    """Current value of a setting (falls back to the factory value)."""
    return CONFIG.get(key, FACTORY_CONFIG[key])


def cfg_ms(key: str) -> int:
    """Seconds setting converted to milliseconds for Playwright (never 0 = no timeout)."""
    return max(1, int(round(float(cfg(key)) * 1000)))


def fmt_num(value: object) -> str:
    """Number as shown to the user (pt-BR decimal comma)."""
    return f"{value:g}".replace(".", ",")


def sanitize_value(key: str, value: object):
    """Return ``value`` if valid for a known setting, otherwise None."""
    if key in BOOL_KEYS:
        return value if isinstance(value, bool) else None
    if key in CHOICE_SETTINGS:
        return value if isinstance(value, str) and value in CHOICE_SETTINGS[key][0] else None
    param = PARAM_BY_KEY.get(key)
    if param is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if param.kind == "int":
        if not number.is_integer():
            return None
        result: int | float = int(number)
    else:
        result = round(number, 3)
    return result if param.low <= result <= param.high else None


def parse_user_number(param: Param, text: str):
    """Parse what the user typed (accepts a decimal comma); None if invalid."""
    try:
        number = float(text.strip().replace(",", "."))
    except ValueError:
        return None
    return sanitize_value(param.key, number)
# (config key, menu number, title, description)
SETTING_OPTIONS: list[tuple[str, str, str, str]] = [
    ("assisted_pause", "2", "Pausa assistida",
     "se aparecer CAPTCHA, o app espera você resolver na janela e continua de onde parou"),
    ("persistent_profile", "3", "Perfil persistente do navegador",
     "reaproveita cookies e verificações já resolvidas entre as buscas (pasta perfil_navegador)"),
    ("reduce_requests", "4", "Reduzir volume de requisições",
     "pausas 2,5x maiores e bloqueia imagens, fontes e anúncios durante a coleta"),
    ("export_all_links", "5", "Exportar todos os links ao terminar",
     "junta os links de todos os TXT da pasta projetos em um único TXT em todos_links (só domínios, sem repetição)"),
]


def create_run_directories() -> None:
    """Create one timestamped project folder with general and batch outputs."""
    global RUN_DIR, GENERAL_DIR, BATCH_DIR
    stamp = datetime.now().strftime("%d-%m-%Y_%H-%M-%S")
    candidate = PROJECTS_DIR / f"run_{stamp}"
    suffix = 2
    while candidate.exists():
        candidate = PROJECTS_DIR / f"run_{stamp}_{suffix:02d}"
        suffix += 1
    RUN_DIR = candidate
    GENERAL_DIR = RUN_DIR / "gerais"
    BATCH_DIR = RUN_DIR / "lotes"
    GENERAL_DIR.mkdir(parents=True, exist_ok=False)
    BATCH_DIR.mkdir(parents=True, exist_ok=False)


def require_output_dir(path: Path | None, label: str) -> Path:
    if path is None:
        raise RuntimeError(f"A pasta de saída '{label}' ainda não foi inicializada.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_config() -> None:
    """Write the settings atomically so a crash can't leave a half-written file."""
    try:
        tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
        tmp.write_text(json.dumps(CONFIG, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
    except OSError as exc:
        console.print(f"[bold red]Não consegui salvar {CONFIG_PATH}: {exc}[/bold red]")


def write_backup() -> None:
    """Write the factory values to config.backup.json (atomically)."""
    try:
        tmp = BACKUP_PATH.with_name(BACKUP_PATH.name + ".tmp")
        tmp.write_text(json.dumps(FACTORY_CONFIG, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, BACKUP_PATH)
    except OSError as exc:
        console.print(f"[bold red]Não consegui salvar {BACKUP_PATH}: {exc}[/bold red]")


def ensure_backup() -> None:
    """Create the backup of the original parameters on the first run."""
    if not BACKUP_PATH.is_file():
        write_backup()
        console.print(f"[dim]Backup dos parâmetros originais criado em {BACKUP_PATH.name}.[/dim]")


def restore_backup(ask: bool = True) -> bool:
    """Put every option and parameter back to the backup (original) values."""
    if ask and not Confirm.ask(
        "[bold bright_yellow]Restaurar o backup? Isso troca TODAS as opções e parâmetros pelos valores originais[/bold bright_yellow]",
        default=False,
    ):
        return False
    restored = dict(FACTORY_CONFIG)
    try:
        raw = json.loads(BACKUP_PATH.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("o JSON precisa ser um objeto")
        for key in FACTORY_CONFIG:
            valid = sanitize_value(key, raw.get(key))
            if valid is not None:
                restored[key] = valid
    except (OSError, ValueError) as exc:
        console.print(
            f"[yellow]{BACKUP_PATH.name} ausente ou ilegível ({exc}). Usando os valores originais "
            "embutidos no app e recriando o arquivo de backup.[/yellow]"
        )
        write_backup()
    previous = CONFIG_PATH.with_name("config.antes_do_restore.json")
    try:
        if CONFIG_PATH.is_file():
            shutil.copyfile(CONFIG_PATH, previous)
    except OSError:
        previous = None
    changed = sum(1 for key, value in restored.items() if CONFIG.get(key) != value)
    CONFIG.update(restored)
    save_config()
    note = f" Cópia do estado anterior: {previous.name}." if previous else ""
    console.print(f"[bright_green]Backup restaurado: {changed} valor(es) voltaram ao original.{note}[/bright_green]")
    return True


def load_config() -> None:
    """Read config.json (creating/normalizing it) at the start of every run."""
    CONFIG.clear()
    CONFIG.update(DEFAULT_CONFIG)
    ensure_backup()
    existed = CONFIG_PATH.is_file()
    if existed:
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError("o JSON precisa ser um objeto")
        except (OSError, ValueError) as exc:
            backup = CONFIG_PATH.with_name("config.invalid.json")
            console.print(
                f"[yellow]config.json inválido ({exc}). Usando os padrões; "
                f"o arquivo antigo foi guardado como {backup.name}.[/yellow]"
            )
            try:
                CONFIG_PATH.replace(backup)
            except OSError:
                pass
            loaded = {}
        rejected: list[str] = []
        for key, value in loaded.items():
            if key in DEFAULT_CONFIG:
                # Booleans must be real booleans; numbers must be valid and inside their range.
                valid = sanitize_value(key, value)
                if valid is None:
                    rejected.append(key)
                else:
                    CONFIG[key] = valid
            else:
                CONFIG[key] = value  # keep unknown keys untouched
        console.print(f"[dim]Configurações carregadas de {CONFIG_PATH}[/dim]")
        if rejected:
            console.print(
                f"[yellow]Valores inválidos no config.json voltaram ao padrão: {', '.join(rejected)}. "
                f"Para voltar tudo ao original, use B no menu de configurações.[/yellow]"
            )
    else:
        console.print(f"[dim]Arquivo de configuração criado em {CONFIG_PATH} (valores padrão).[/dim]")
    save_config()


def all_options_active() -> bool:
    """True when every switchable option (2, 3, 4) is on."""
    return all(bool(CONFIG.get(key)) for key, _number, _title, _desc in SETTING_OPTIONS)


def toggle_all_options() -> bool:
    """Turn every switchable option on, or all off if they already are. Saves right away."""
    new_value = not all_options_active()
    for key, _number, _title, _desc in SETTING_OPTIONS:
        CONFIG[key] = new_value
    save_config()
    return new_value


def active_options_label() -> str:
    names = []
    for key, _number, title, _desc in SETTING_OPTIONS:
        if CONFIG.get(key):
            if key == "assisted_pause":
                title += f" ({ASSISTED_MODE_SHORT.get(str(CONFIG.get('assisted_mode')), '?').lower()})"
            names.append(title)
    return ", ".join(names) if names else "nenhuma (comportamento padrão)"


def cycle_assisted_mode(direction: int = 1) -> None:
    """Switch the assisted-pause mode (hybrid → automático → manual → ...). Saves right away."""
    current = CONFIG.get("assisted_mode")
    index = ASSISTED_MODES.index(current) if current in ASSISTED_MODES else 0
    CONFIG["assisted_mode"] = ASSISTED_MODES[(index + direction) % len(ASSISTED_MODES)]
    save_config()


def read_key() -> str:
    """Block until one key is pressed; returns up/down/left/right/enter/space or the character."""
    if sys.platform == "win32":
        import msvcrt

        char = msvcrt.getwch()
        if char in ("\x00", "\xe0"):
            return {"H": "up", "P": "down", "K": "left", "M": "right", "I": "pgup", "Q": "pgdn"}.get(msvcrt.getwch(), "")
        if char == "\x03":
            raise KeyboardInterrupt
        if char == "\r":
            return "enter"
        if char == " ":
            return "space"
        return char.lower()

    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)
    try:
        # Raw mode only while reading, so Rich output keeps normal newlines.
        tty.setraw(fd)
        char = os.read(fd, 1).decode(errors="ignore")
        if char == "\x1b":
            if select.select([fd], [], [], 0.05)[0]:
                sequence = os.read(fd, 2).decode(errors="ignore")
                if sequence in ("[5", "[6"):
                    os.read(fd, 1)  # the trailing "~" of PgUp/PgDn
                    return "pgup" if sequence == "[5" else "pgdn"
                return {"[A": "up", "[B": "down", "[C": "right", "[D": "left"}.get(sequence, "")
            return "esc"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, previous)
    if char == "\x03":
        raise KeyboardInterrupt
    if char in ("\r", "\n"):
        return "enter"
    if char == " ":
        return "space"
    return char.lower()


def changed_params_count() -> int:
    """How many numeric parameters differ from the original (backup) values."""
    return sum(1 for param in PARAMS if CONFIG.get(param.key) != param.default)


def render_settings(cursor: int) -> Panel:
    # Text objects (not markup strings) so "[X]" / "[ ]" are printed literally.
    body = Text()
    body.append("  [X]", style=f"bold {GREEN}")
    body.append(" 1. Detecção de CAPTCHA melhorada (sempre ativa)\n\n", style=DIM)
    for index, (key, number, title, description) in enumerate(SETTING_OPTIONS):
        selected = cursor == index
        mark = "[X]" if CONFIG.get(key) else "[ ]"
        if selected:
            body.append(f"► {mark} {number}. {title}\n", style=f"bold {INK} on {CYAN}")
        else:
            body.append("  ")
            body.append(mark, style=f"bold {GREEN}" if mark == "[X]" else DIM)
            body.append(f" {number}. {title}\n", style=f"bold {WHITE}")
        body.append(f"        {description}\n\n", style=DIM)
    numbers = ", ".join(number for _key, number, _title, _desc in SETTING_OPTIONS)
    row_all = len(SETTING_OPTIONS)
    selected = cursor == row_all
    mark = "[X]" if all_options_active() else "[ ]"
    if selected:
        body.append(f"► {mark} A. Selecionar todas as opções\n", style=f"bold {INK} on {YEL}")
    else:
        body.append("  ")
        body.append(mark, style=f"bold {GREEN}" if mark == "[X]" else DIM)
        body.append(" A. Selecionar todas as opções\n", style=f"bold {WHITE}")
    body.append(f"        liga ou desliga as opções {numbers} de uma vez (atalho: tecla A)\n\n", style=DIM)

    selected = cursor == row_all + 1
    current_mode = str(CONFIG.get("assisted_mode", "hybrid"))
    off_note = "" if CONFIG.get("assisted_pause") else "  (só vale com a opção 2 ligada)"
    body.append(
        f"{'► ' if selected else '  '}M. Modo da pausa assistida{off_note}\n",
        style=f"bold {INK} on {CYAN}" if selected else f"bold {WHITE}",
    )
    body.append("        ")
    for mode_key in ("manual", "auto", "hybrid"):
        active = mode_key == current_mode
        body.append(f"({'•' if active else ' '}) {ASSISTED_MODE_SHORT[mode_key]}   ", style=f"bold {GREEN}" if active else DIM)
    body.append("\n")
    body.append(f"        {ASSISTED_MODE_HELP.get(current_mode, '')} (tecla M ou ←→)\n\n", style=DIM)

    selected = cursor == row_all + 2
    body.append(
        f"{'► ' if selected else '  '}P. Parâmetros avançados ({len(PARAMS)})\n",
        style=f"bold {INK} on {PINK}" if selected else f"bold {PINK}",
    )
    body.append(
        f"        janela, pausas, timeouts, rolagem e detecção; {changed_params_count()} alterado(s) em relação ao padrão (atalho: tecla P)\n\n",
        style=DIM,
    )
    selected = cursor == row_all + 3
    body.append(
        f"{'► ' if selected else '  '}B. Restaurar backup (valores originais)\n",
        style=f"bold {INK} on {RED}" if selected else f"bold {RED}",
    )
    body.append(
        f"        volta TODAS as opções e parâmetros ao original, guardado em {BACKUP_PATH.name} (atalho: tecla B)\n\n",
        style=DIM,
    )
    selected = cursor == row_all + 4
    body.append(
        f"{'► ' if selected else '  '}» 6. Continuar como está\n",
        style=f"bold {INK} on {GREEN}" if selected else f"bold {GREEN}",
    )
    selected = cursor == row_all + 5
    body.append(
        f"{'► ' if selected else '  '}▶ 7. Iniciar agora\n",
        style=f"bold {INK} on {YEL}" if selected else f"bold {YEL}",
    )
    body.append(
        "        sai das configurações e segue para o menu de modos (atalho: tecla I)\n",
        style=DIM,
    )
    body.append("\n")
    body.append_text(pill("↑↓", CYAN))
    body.append(" navegar  ", style=DIM)
    body.append_text(pill("ESPAÇO", PINK))
    body.append(" marcar/desmarcar  ", style=DIM)
    body.append_text(pill("A", YEL))
    body.append(" todas  ", style=DIM)
    body.append_text(pill("M", CYAN))
    body.append(" modo  ", style=DIM)
    body.append_text(pill("P", PINK))
    body.append(" parâmetros  ", style=DIM)
    body.append_text(pill("B", RED))
    body.append(" backup  ", style=DIM)
    body.append_text(pill("I", YEL))
    body.append(" iniciar agora  ", style=DIM)
    body.append_text(pill("ENTER", GREEN))
    body.append(" continuar\n", style=DIM)
    body.append(f"Tudo é salvo na hora em {CONFIG_PATH.name}", style=DIM)
    return Panel(
        body,
        title=Text(" CONFIGURAÇÕES ", style=f"bold {PINK}"),
        title_align="left",
        box=box.ROUNDED,
        border_style=VIOLET,
    )


def scroll_top(cursor: int, top: int, visible: int, total: int) -> int:
    """Keep ``cursor`` inside the window [top, top + visible)."""
    if cursor < top:
        top = cursor
    elif cursor >= top + visible:
        top = cursor - visible + 1
    return max(0, min(top, max(0, total - visible)))


def render_advanced(cursor: int, top: int, visible: int, notice: str = "") -> Panel:
    count = len(PARAMS)
    total = count + 2  # rows: parameters, "Restaurar backup", "Voltar"
    body = Text(no_wrap=True, overflow="ellipsis")
    shown = 0
    for index in range(top, min(top + visible, total)):
        selected = index == cursor
        arrow = "► " if selected else "  "
        if index < count:
            param = PARAMS[index]
            value = CONFIG.get(param.key, param.default)
            changed = value != param.default
            if selected:
                line = f"{arrow}{param.label:<46} {fmt_num(value):>7} {param.unit:<4}{'*' if changed else ' '} {param.group}"
                body.append(line + "\n", style=f"bold {INK} on {CYAN}")
            else:
                body.append(f"{arrow}{param.label:<46} ", style=WHITE)
                body.append(f"{fmt_num(value):>7} ", style=f"bold {YEL}" if changed else f"bold {GREEN}")
                body.append(f"{param.unit:<4}", style=DIM)
                body.append("*" if changed else " ", style=f"bold {YEL}")
                body.append(f" {param.group}\n", style=DIM)
        elif index == count:
            body.append(f"{arrow}B. Restaurar backup (volta TUDO ao original)\n",
                        style=f"bold {INK} on {RED}" if selected else f"bold {RED}")
        else:
            body.append(f"{arrow}« Voltar às configurações\n",
                        style=f"bold {INK} on {GREEN}" if selected else f"bold {GREEN}")
        shown += 1
    for _ in range(visible - shown):
        body.append("\n")
    body.append("\n")
    if cursor < count:
        param = PARAMS[cursor]
        body.append(f"{param.description}\n", style=WHITE)
        body.append(
            f"Padrão: {fmt_num(param.default)} {param.unit}  ·  faixa: {fmt_num(param.low)} a {fmt_num(param.high)}  ·  "
            f"←/→ mudam de {fmt_num(param.step)} em {fmt_num(param.step)}  ·  *: diferente do padrão\n",
            style=DIM,
        )
    elif cursor == count:
        body.append(f"Volta todas as opções e parâmetros aos valores de {BACKUP_PATH.name}.\n", style=WHITE)
        body.append(f"Uma cópia do estado atual fica em config.antes_do_restore.json.\n", style=DIM)
    else:
        body.append("Sai deste menu e volta às configurações.\n", style=WHITE)
        body.append("Tudo que você mudou já está salvo.\n", style=DIM)
    body.append(f"{notice}\n", style=f"bold {YEL}")
    body.append_text(pill("↑↓", CYAN))
    body.append(" navegar  ", style=DIM)
    body.append_text(pill("←→", PINK))
    body.append(" ajustar  ", style=DIM)
    body.append_text(pill("ENTER", GREEN))
    body.append(" digitar valor  ", style=DIM)
    body.append_text(pill("D", YEL))
    body.append(" padrão  ", style=DIM)
    body.append_text(pill("B", RED))
    body.append(" backup  ", style=DIM)
    body.append_text(pill("Q", VIOLET))
    body.append(" voltar\n", style=DIM)
    last = min(top + visible, total)
    body.append(f"linhas {top + 1}-{last} de {total}  ·  PgUp/PgDn pulam página  ·  salvo na hora em {CONFIG_PATH.name}", style=DIM)
    return Panel(
        body,
        title=Text(" PARÂMETROS AVANÇADOS ", style=f"bold {PINK}"),
        title_align="left",
        box=box.ROUNDED,
        border_style=VIOLET,
    )


def step_param(param: Param, direction: int) -> str:
    """Nudge a parameter by its step (clamped to its range). Returns a notice."""
    current = CONFIG.get(param.key, param.default)
    new = current + direction * param.step
    new = int(round(new)) if param.kind == "int" else round(float(new), 3)
    new = min(max(new, param.low), param.high)
    if new == current:
        return f"{param.label}: já está no limite ({fmt_num(current)} {param.unit})."
    CONFIG[param.key] = new
    save_config()
    return ""


def reset_param(param: Param) -> str:
    CONFIG[param.key] = param.default
    save_config()
    return f"{param.label}: voltou ao padrão ({fmt_num(param.default)} {param.unit})."


def edit_param(param: Param) -> str:
    """Ask for a typed value. Returns a notice for the menu."""
    current = CONFIG.get(param.key, param.default)
    console.print(Text.assemble(
        (param.label, f"bold {CYAN}"),
        (f"  atual: {fmt_num(current)} {param.unit} · padrão: {fmt_num(param.default)} · "
         f"faixa: {fmt_num(param.low)} a {fmt_num(param.high)}", DIM),
    ))
    raw = Prompt.ask(
        "[bold bright_cyan]Novo valor[/bold bright_cyan] [dim](Enter mantém; aceita vírgula)[/dim]",
        default="",
        show_default=False,
    )
    if not raw.strip():
        return "Sem alteração."
    value = parse_user_number(param, raw)
    if value is None:
        kind = "inteiro" if param.kind == "int" else "numérico"
        return f"Valor inválido: use um número {kind} de {fmt_num(param.low)} a {fmt_num(param.high)}."
    CONFIG[param.key] = value
    save_config()
    return f"{param.label}: {fmt_num(value)} {param.unit} (salvo)."


def advanced_menu() -> None:
    """Scrolling list of every numeric parameter; each change is saved immediately."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        console.print(f"[dim]Terminal não interativo: edite os parâmetros direto em {CONFIG_PATH.name}.[/dim]")
        return
    count = len(PARAMS)
    total = count + 2
    cursor = 0
    top = 0
    notice = ""
    while True:
        visible = max(5, min(14, console.size.height - 13))
        top = scroll_top(cursor, top, visible, total)
        action = ""
        with Live(render_advanced(cursor, top, visible, notice), console=console, auto_refresh=False, transient=True) as live:
            while True:
                key = read_key()
                notice = ""
                if key == "up":
                    cursor = (cursor - 1) % total
                elif key == "down":
                    cursor = (cursor + 1) % total
                elif key == "pgup":
                    cursor = max(0, cursor - visible)
                elif key == "pgdn":
                    cursor = min(total - 1, cursor + visible)
                elif key in ("left", "right") and cursor < count:
                    notice = step_param(PARAMS[cursor], 1 if key == "right" else -1)
                elif key == "d" and cursor < count:
                    notice = reset_param(PARAMS[cursor])
                elif key == "b":
                    action = "restore"
                    break
                elif key in ("q", "esc"):
                    action = "back"
                    break
                elif key in ("enter", "space"):
                    action = "edit" if cursor < count else "restore" if cursor == count else "back"
                    break
                top = scroll_top(cursor, top, visible, total)
                live.update(render_advanced(cursor, top, visible, notice), refresh=True)
        if action == "edit":
            notice = edit_param(PARAMS[cursor])
        elif action == "restore":
            notice = "Backup restaurado." if restore_backup() else "Restauração cancelada."
        elif action == "back":
            break
    console.print(f"[dim]Parâmetros alterados em relação ao padrão: {changed_params_count()}[/dim]")


def settings_menu() -> bool:
    """Arrow-key checklist. Every toggle is written to config.json immediately.

    Devolve True se o usuário escolheu "Iniciar agora" (pular o menu de modos e começar a busca)."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        console.print(f"[dim]Terminal não interativo: usando {CONFIG_PATH.name} como está ({active_options_label()}).[/dim]")
        return False
    row_all = len(SETTING_OPTIONS)
    row_mode = row_all + 1
    row_advanced = row_all + 2
    row_restore = row_all + 3
    row_start = row_all + 5
    total = row_all + 6  # rows: options, "Selecionar todas", "Modo da pausa", "Parâmetros avançados", "Restaurar backup", "Continuar", "Iniciar agora"
    cursor = 0
    while True:
        action = ""
        with Live(render_settings(cursor), console=console, auto_refresh=False, transient=True) as live:
            while True:
                key = read_key()
                if key == "up":
                    cursor = (cursor - 1) % total
                elif key == "down":
                    cursor = (cursor + 1) % total
                elif key == "a":
                    toggle_all_options()
                elif key == "m":
                    cycle_assisted_mode(1)
                elif key in ("left", "right") and cursor == row_mode:
                    cycle_assisted_mode(1 if key == "right" else -1)
                elif key == "p":
                    action = "advanced"
                    break
                elif key == "b":
                    action = "restore"
                    break
                elif key == "i":
                    action = "start"
                    break
                elif key == "space":
                    if cursor < row_all:
                        setting = SETTING_OPTIONS[cursor][0]
                        CONFIG[setting] = not CONFIG.get(setting)
                        save_config()
                    elif cursor == row_all:
                        toggle_all_options()
                    elif cursor == row_mode:
                        cycle_assisted_mode(1)
                    elif cursor == row_advanced:
                        action = "advanced"
                        break
                    elif cursor == row_restore:
                        action = "restore"
                        break
                    elif cursor == row_start:
                        action = "start"
                        break
                    else:
                        break
                elif key == "enter":
                    if cursor == row_mode:
                        cycle_assisted_mode(1)
                    else:
                        if cursor == row_advanced:
                            action = "advanced"
                        elif cursor == row_restore:
                            action = "restore"
                        elif cursor == row_start:
                            action = "start"
                        break
                live.update(render_settings(cursor), refresh=True)
        if action == "advanced":
            advanced_menu()
        elif action == "restore":
            restore_backup()
        else:
            break
    console.print(render_settings(cursor))
    console.print(f"[dim]Opções ativas: {active_options_label()}[/dim]\n")
    return action == "start"


def grad3(c1: str, c2: str, c3: str, t: float) -> str:
    t = min(max(t, 0.0), 1.0)
    return grad(c1, c2, t * 2) if t < 0.5 else grad(c2, c3, (t - 0.5) * 2)


def neon_rule(width: int) -> Text:
    """Faixa com gradiente e bordas em fade: ░▒▓━━━━━━━━━━▓▒░"""
    width = max(width, 12)
    inner = width - 6
    rule = Text(justify="center", no_wrap=True)
    for char, color in zip("░▒▓", (TRACK, DIM, PINK)):
        rule.append(char, style=color)
    for i in range(inner):
        rule.append("━", style=grad3(PINK, VIOLET, CYAN, i / max(inner - 1, 1)))
    for char, color in zip("▓▒░", (CYAN, DIM, TRACK)):
        rule.append(char, style=color)
    return rule


def splash() -> None:
    """Abertura do app: nome em ASCII com gradiente 2D, tagline e linha de status."""
    width = console.size.width
    status = Text(justify="center", no_wrap=True)
    status.append("● ", style=f"bold {GREEN}")
    status.append("ONLINE", style=f"bold {GREEN}")
    status.append("  ·  ", style=DIM)
    status.append(datetime.now().strftime("%d/%m/%Y %H:%M"), style=DIM)
    status.append("  ·  ", style=DIM)
    status.append("Chromium + Playwright", style=DIM)

    pills = Text(justify="center", no_wrap=True)
    pills.append_text(pill("SITELIKE", CYAN))
    pills.append(" ")
    pills.append_text(pill("ALTERNATIVETO", PINK))
    pills.append(" ")
    pills.append_text(pill("MODO PROMÍSCUO", VIOLET))

    if width < 64:
        compact = Text(justify="center", no_wrap=True)
        compact.append("SITELIKE", style=f"bold {PINK}")
        compact.append(" // ", style=DIM)
        compact.append("LINK HUNTER", style=f"bold {CYAN}")
        console.print(Panel(Group(compact, pills, status), box=box.DOUBLE, border_style=VIOLET))
        return

    art = Text(justify="center", no_wrap=True)
    for row, line in enumerate(BANNER):
        for col, char in enumerate(line):
            t = (col / max(len(line) - 1, 1)) * 0.85 + (row / 5) * 0.15
            art.append(char, style=f"bold {grad3(PINK, VIOLET, CYAN, t)}")
        art.append("\n")
    art.rstrip()

    word = "L I N K   H U N T E R"
    tagline = Text(justify="center", no_wrap=True)
    tagline.append("━━━  ", style=PINK)
    for i, char in enumerate(word):
        tagline.append(char, style=f"bold {grad3(PINK, VIOLET, CYAN, i / (len(word) - 1))}")
    tagline.append("  ━━━", style=CYAN)

    rule = neon_rule(min(width - 8, 66))
    console.print(Panel(
        Group(rule, Text(""), art, Text(""), tagline, Text(""), pills, Text(""), status, rule),
        box=box.DOUBLE,
        border_style=VIOLET,
        padding=(1, 2),
    ))


def banner() -> None:
    strip = Text(justify="center", no_wrap=True)
    strip.append("SITELIKE", style=f"bold {PINK}")
    strip.append(" // ", style=DIM)
    strip.append("LINK HUNTER", style=f"bold {CYAN}")
    strip.append("   ")
    strip.append_text(pill("SITELIKE", CYAN))
    strip.append(" ")
    strip.append_text(pill("ALTERNATIVETO", PINK))
    console.print(Panel(strip, box=box.ROUNDED, border_style=VIOLET))


def choose_mode() -> str:
    menu = Table(box=None, border_style=VIOLET, show_header=False, padding=(0, 1))
    menu.add_column("OPÇÃO", width=8)
    menu.add_column("MODO", style="white")
    menu.add_row(pill("1", CYAN), "Buscar um domínio no SiteLike + AlternativeTo")
    menu.add_row(pill("2", PINK), "Lote colado: SiteLike + AlternativeTo + relatórios consolidados")
    menu.add_row(pill("3", GREEN), "Lote de arquivo .txt: SiteLike + AlternativeTo + relatórios consolidados")
    menu.add_row(pill("4", YEL), "Configurações (opções, parâmetros avançados e backup)")
    console.print(Panel(menu, title=Text(" SELECIONE O MODO ", style=f"bold {PINK}"), title_align="left", box=box.ROUNDED, border_style=VIOLET))
    return Prompt.ask("[bold bright_cyan]Modo de busca[/bold bright_cyan]", choices=["1", "2", "3", "4"], default="1")


def make_search_target(raw: str) -> tuple[str, str]:
    """Return the SiteLike slug and URL. Bare names follow the requested .io example."""
    value = raw.strip()
    if not value:
        raise ValueError("Digite um domínio ou nome de site.")
    if "://" in value:
        value = urlsplit(value).netloc or urlsplit(value).path
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].strip().lower()
    value = value.removeprefix("www.").rstrip(".")
    if not value:
        raise ValueError("Não consegui reconhecer o domínio informado.")
    if "." not in value:
        value += ".io"
    slug = value
    # Always construct a clean URL; advertising fragments such as #google_vignette
    # are never included in the navigation target.
    return slug, f"{BASE_URL}/similar/{slug}/"


def clean_link(href: str, page_url: str) -> str | None:
    absolute = urljoin(page_url, href.strip())
    parts = urlsplit(absolute)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    # Strip tracking query strings and ad fragments while preserving any real path.
    path = parts.path.rstrip("/")
    clean = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))
    return clean


def link_domain_key(link: str) -> str:
    """Canonical comparison key: ignore scheme, www, path, query, and fragment."""
    parts = urlsplit(link.strip())
    host = (parts.hostname or "").lower().removeprefix("www.").rstrip(".")
    try:
        port = parts.port
    except ValueError:
        port = None
    if port and not ((parts.scheme.lower() == "http" and port == 80) or
                     (parts.scheme.lower() == "https" and port == 443)):
        host = f"{host}:{port}"
    return host


def unique_links_by_domain(links: list[str]) -> list[str]:
    """Keep the first URL for each host, preserving discovery order."""
    unique: list[str] = []
    seen: set[str] = set()
    for link in links:
        key = link_domain_key(link)
        if key and key not in seen:
            seen.add(key)
            unique.append(link)
    return unique


def clean_report_link(link: str) -> str | None:
    """Remove URL paths for clean reports, retaining paths that identify a hosted product."""
    parts = urlsplit(link.strip())
    host = (parts.hostname or "").lower().removeprefix("www.").rstrip(".")
    path = parts.path.rstrip("/")

    # A generic Play Store details URL with no app identifier is not a destination.
    if host == "play.google.com" and path == "/store/apps/details":
        return None

    # These paths identify the actual project/tool, not just the hosting platform.
    keep_path = host.endswith(".github.io") or (
        host == "postman.com" and path.startswith("/tools/")
    )
    clean_path = path if keep_path else ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), clean_path, "", ""))


def clean_report_links(links: list[str]) -> tuple[list[str], int]:
    """Normalize links for clean reports and deduplicate them by destination host."""
    cleaned: list[str] = []
    seen: set[str] = set()
    discarded = 0
    for link in links:
        clean = clean_report_link(link)
        if clean is None:
            discarded += 1
            continue
        key = link_domain_key(clean)
        if key and key not in seen:
            seen.add(key)
            cleaned.append(clean)
    return cleaned, discarded


# Best-effort exclusions for outputs intended to contain business/product sites.
# This is deliberately conservative and easy to extend: it filters known
# repository, package, app-store, documentation, and hosted-project platforms.
NON_COMMERCIAL_HOSTS = {
    "play.google.com",
    "github.com",
    "postman.com",
    "jsondoc.org",
    "sourceforge.net",
    "bitbucket.org",
    "codeberg.org",
    "npmjs.com",
    "pypi.org",
    "crates.io",
    "readthedocs.org",
    "readthedocs.io",
    "gitlab.com",
}
NON_COMMERCIAL_SUFFIXES = (
    ".github.io",
    ".gitlab.io",
    ".js.org",
    ".readthedocs.io",
    ".readthedocs.org",
    ".pages.dev",
    ".vercel.app",
    ".netlify.app",
    ".web.app",
    ".firebaseapp.com",
)


def is_commercial_candidate(link: str) -> bool:
    """Heuristically reject known code, docs, app-store, and hosting platforms."""
    host = (urlsplit(link.strip()).hostname or "").lower().removeprefix("www.").rstrip(".")
    if host in NON_COMMERCIAL_HOSTS:
        return False
    if any(host.endswith(suffix) for suffix in NON_COMMERCIAL_SUFFIXES):
        return False
    return True


def filter_commercial_links(links: list[str]) -> tuple[list[str], int]:
    """Keep one cleaned link per host after applying the commercial-site heuristic."""
    filtered: list[str] = []
    seen: set[str] = set()
    removed = 0
    for link in links:
        if not is_commercial_candidate(link):
            removed += 1
            continue
        key = link_domain_key(link)
        if key and key not in seen:
            seen.add(key)
            filtered.append(link)
        elif key:
            removed += 1
    return filtered, removed


def alternativeto_search_term(domain: str) -> str:
    """Return only the host for AlternativeTo; SiteLike keeps its own URL format."""
    value = domain.strip().lower()
    if "://" in value:
        value = urlsplit(value).netloc or urlsplit(value).path
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    value = value.removeprefix("www.").strip(".")
    return value


def alternativeto_target_url(domain: str) -> str:
    """Search AlternativeTo with a plain domain, then resolve its real software slug."""
    term = alternativeto_search_term(domain)
    return f"https://alternativeto.net/browse/search/?{urlencode({'q': term})}"


def domain_name_without_tld(value: str) -> str:
    """Return the brand label of a host: midjourney.com -> midjourney, site.co.uk -> site."""
    host = value.strip().lower()
    if "://" in host:
        host = urlsplit(host).netloc or urlsplit(host).path
    host = host.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    host = host.removeprefix("www.").strip(".")
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 1:
        return labels[0] if labels else ""
    # Second-level public suffixes such as co.uk, com.br, org.au.
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in {
        "co", "com", "org", "net", "gov", "edu", "ac"
    }:
        return labels[-3]
    return labels[-2]


def search_term_attempts(domain: str) -> list[str]:
    """Search terms in order: the full domain, then the 'promiscuous' name without TLD."""
    full = alternativeto_search_term(domain)
    attempts = [full]
    short_name = domain_name_without_tld(full)
    if short_name and short_name != full:
        attempts.append(short_name)
    return attempts


def alternativeto_software_url_from_search(page, domain: str, strict: bool = False) -> str | None:
    """Find the best software listing URL in AlternativeTo's search results.

    With ``strict`` only listings whose slug matches the searched name are accepted,
    so an empty result page cannot send us to an unrelated software link.
    """
    anchors = page.locator('a[href^="/software/"]')
    root = re.sub(r"[^a-z0-9]", "", domain_name_without_tld(alternativeto_search_term(domain)))
    candidates: list[tuple[int, str]] = []
    for anchor in anchors.all():
        href = anchor.get_attribute("href") or ""
        path = urlsplit(href).path
        if not re.fullmatch(r"/software/[^/]+/?", path, flags=re.IGNORECASE):
            continue
        try:
            label = anchor.inner_text(timeout=1_500).strip()
        except PlaywrightError:
            label = ""
        slug = path.rstrip("/").rsplit("/", 1)[-1]
        normalized_slug = re.sub(r"[^a-z0-9]", "", slug.lower())
        # AlternativeTo slugs can insert word breaks (cakewallet -> cake-wallet).
        score = (10 if root and (root in normalized_slug or normalized_slug in root) else 0)
        score += 1 if label else 0
        candidates.append((score, urljoin("https://alternativeto.net", href.rstrip("/") + "/")))
    if strict:
        candidates = [item for item in candidates if item[0] >= 10]
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def settle_page(page, network_timeout: int | None = None) -> None:
    if network_timeout is None:
        network_timeout = cfg_ms("settle_networkidle_s")
    try:
        page.wait_for_load_state("load", timeout=cfg_ms("settle_load_s"))
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=network_timeout)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(500)


def scroll_to_bottom(page, step_limit: int | None = None, label: str = "") -> None:
    if step_limit is None:
        step_limit = int(cfg("alt_scroll_steps"))
    scroll_min = int(cfg("alt_scroll_min_px"))
    scroll_fraction = float(cfg("alt_scroll_percent")) / 100
    scroll_wait = int(cfg("alt_scroll_wait_ms"))
    previous_height = 0
    for step in range(step_limit):
        if page.is_closed():
            return
        height = page.evaluate("document.documentElement.scrollHeight")
        current_y = page.evaluate("window.scrollY")
        viewport = page.evaluate("window.innerHeight")
        if current_y + viewport >= height and height == previous_height:
            break
        previous_height = height
        page.evaluate(f"window.scrollBy(0, Math.max({scroll_min}, Math.floor(window.innerHeight * {scroll_fraction:g})))")
        page.wait_for_timeout(scroll_wait)
        if label and (step + 1) % 10 == 0:
            console.print(f"[dim]{label}: página percorrida ({step + 1}/{step_limit} passos).[/dim]")
    if not page.is_closed():
        page.wait_for_timeout(500)


# Hosts of CAPTCHA/anti-bot widgets. Never blocked, even with "reduzir requisições",
# because image challenges (hCaptcha, reCAPTCHA) need their images to be solvable.
CAPTCHA_URL_PARTS = (
    "challenges.cloudflare.com", "/recaptcha/", "recaptcha.net", "hcaptcha.com",
    "captcha-delivery.com", "arkoselabs.com", "funcaptcha.com",
)
# Frames that, on a nearly empty page, mean the visitor is being challenged.
CHALLENGE_FRAME_PARTS = (
    "challenges.cloudflare.com", "hcaptcha.com", "captcha-delivery.com",
    "arkoselabs.com", "funcaptcha.com",
)
CHALLENGE_URL_PARTS = ("/cdn-cgi/challenge", "__cf_chl")
CHALLENGE_TITLE_RE = re.compile(
    r"just a moment|attention required|access denied|security check|checking your browser|"
    r"are you a robot|um momento|acesso negado",
    re.IGNORECASE,
)
CHALLENGE_TEXT_RE = re.compile(
    r"captcha|verify\s+(?:that\s+)?you\s+are\s+(?:a\s+)?human|verifying\s+you\s+are\s+human|"
    r"unusual\s+traffic|access\s+denied|too\s+many\s+requests|checking\s+your\s+browser|"
    r"just\s+a\s+moment|robot\s+check|are\s+you\s+a\s+robot|security\s+check|"
    r"n[aã]o\s+sou\s+(?:um\s+)?rob[oô]|verificando\s+se\s+voc[eê]",
    re.IGNORECASE,
)
# Real result pages are long; challenge pages are tiny. Body-text and frame
# signals only count on short pages, so a legitimate listing that merely
# mentions "captcha" (e.g. reCAPTCHA alternatives) is not mistaken for a block.
AD_TRACKER_HOSTS = (
    "doubleclick.net", "googlesyndication.com", "google-analytics.com", "googletagmanager.com",
    "googleadservices.com", "adservice.google.com", "facebook.net", "scorecardresearch.com",
    "adnxs.com", "taboola.com", "outbrain.com",
)


def page_has_access_challenge(page) -> bool:
    """Detect CAPTCHA/anti-bot interstitials via URL, title, short body text or challenge frames."""
    try:
        url = page.url.lower()
        if any(part in url for part in CHALLENGE_URL_PARTS):
            return True
        try:
            title = page.title() or ""
        except PlaywrightError:
            title = ""
        if CHALLENGE_TITLE_RE.search(title):
            return True
        body_text = page.locator("body").inner_text(timeout=3_000)
    except PlaywrightError:
        return False
    if len(body_text) > int(cfg("thin_page_chars")):
        return False
    if CHALLENGE_TEXT_RE.search(body_text):
        return True
    try:
        return any(
            part in frame.url.lower() for frame in page.frames for part in CHALLENGE_FRAME_PARTS
        )
    except PlaywrightError:
        return False


def flush_keys() -> None:
    """Discard keys typed earlier so a stray 'c'/'p' can't answer the watch prompt."""
    try:
        if not sys.stdin.isatty():
            return
        if sys.platform == "win32":
            import msvcrt

            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except Exception:
        pass


def poll_key(timeout: float) -> str:
    """Wait up to ``timeout`` s for ONE key without blocking longer; returns it lowercase, or ""."""
    if not sys.stdin.isatty():
        time.sleep(timeout)
        return ""
    if sys.platform == "win32":
        import msvcrt

        end = time.monotonic() + timeout
        while True:
            if msvcrt.kbhit():
                char = msvcrt.getwch()
                if char in ("\x00", "\xe0"):
                    msvcrt.getwch()  # arrow/function key: swallow its second code
                elif char == "\x03":
                    raise KeyboardInterrupt
                else:
                    return char.lower()
            if time.monotonic() >= end:
                return ""
            time.sleep(0.03)

    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)  # Ctrl+C still works in cbreak mode
        if select.select([fd], [], [], timeout)[0]:
            char = os.read(fd, 1).decode(errors="ignore")
            if char == "\x1b":  # arrow key: drain "[C" so it isn't read later as a 'c'
                while select.select([fd], [], [], 0.01)[0]:
                    os.read(fd, 1)
                return ""
            return char.lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, previous)
    return ""


def watch_challenge_clear(page, source: str, mode: str) -> bool:
    """Watch the browser until the challenge is gone (automático / híbrido).

    Returns True when the page is free, False when the source must be skipped
    (window closed, 'p' pressed, or the maximum wait elapsed). The app only
    observes the page: it never solves or bypasses the challenge.
    """
    hybrid = mode == "hybrid"
    interval = float(cfg("auto_poll_s"))
    needed = max(1, int(cfg("auto_clean_checks")))
    timeout = float(cfg("auto_timeout_s"))
    try:
        page.bring_to_front()
    except PlaywrightError:
        return False
    console.bell()
    if hybrid:
        help_line = (
            "O app vigia a página e segue sozinho quando ela liberar.\n"
            "[bold bright_cyan]c[/bold bright_cyan] = continuar agora   |   "
            "[bold bright_cyan]p[/bold bright_cyan] = pular esta fonte   "
            "[dim](clique neste terminal antes de apertar)[/dim]"
        )
        title = "PAUSA ASSISTIDA · HÍBRIDA"
    else:
        help_line = (
            "O app vigia a página e segue sozinho quando ela liberar (sem teclas).\n"
            "[dim]Se não liberar a tempo, esta fonte é pulada.[/dim]"
        )
        title = "PAUSA ASSISTIDA · AUTOMÁTICA"
    console.print(Panel(
        f"[bold yellow]{source} pediu uma verificação (CAPTCHA).[/bold yellow]\n"
        "Resolva na janela do Chromium.\n"
        f"{help_line}\n"
        f"[dim]Checagem a cada {fmt_num(interval)} s · {needed} checagem(ns) limpa(s) seguida(s) · "
        f"tempo máximo {fmt_num(timeout)} s[/dim]",
        title=f"[bold yellow]{title}[/bold yellow]",
        border_style="yellow",
    ))
    if hybrid:
        flush_keys()
    started = time.monotonic()
    last_note = started
    clean = 0
    while True:
        try:
            if page.is_closed():
                return False
        except PlaywrightError:
            return False
        elapsed = time.monotonic() - started
        if elapsed >= timeout:
            console.print(f"[yellow]Tempo máximo ({fmt_num(timeout)} s) esgotado em {source}; pulando esta fonte.[/yellow]")
            return False
        if page_has_access_challenge(page):
            clean = 0
        else:
            clean += 1
            if clean >= needed:
                settle_page(page)
                if not page_has_access_challenge(page):
                    console.print("[bright_green]Verificação concluída (detectada automaticamente); seguindo...[/bright_green]")
                    return True
                clean = 0
        if time.monotonic() - last_note >= 15:
            console.print(f"[dim]{source}: aguardando a verificação... {int(elapsed)} s de {fmt_num(timeout)} s[/dim]")
            last_note = time.monotonic()
        wait_until = time.monotonic() + interval
        while time.monotonic() < wait_until:
            slice_s = max(0.0, min(0.2, wait_until - time.monotonic()))
            if not hybrid:
                time.sleep(slice_s)
                continue
            key = poll_key(slice_s)
            if key == "p":
                console.print(f"[yellow]Fonte {source} pulada por você.[/yellow]")
                return False
            if key == "c":
                settle_page(page)
                if not page_has_access_challenge(page):
                    console.print("[bright_green]Verificação concluída; seguindo...[/bright_green]")
                    return True
                console.print("[yellow]A verificação ainda parece ativa; continuo vigiando.[/yellow]")
                clean = 0
                break


def clear_access_challenge(page, source: str) -> bool:
    """Return True when the page is free of challenges, False when the source must be skipped.

    With "Pausa assistida" the app waits while the person solves the challenge in
    the visible browser. The app never solves or bypasses it.
    """
    if not page_has_access_challenge(page):
        return True
    if not CONFIG.get("assisted_pause"):
        return False
    mode = str(CONFIG.get("assisted_mode", "hybrid"))
    if mode in ("hybrid", "auto"):
        return watch_challenge_clear(page, source, mode)
    # mode == "manual": the original behaviour, waits for c / p.
    while True:
        try:
            if page.is_closed():
                return False
            page.bring_to_front()
        except PlaywrightError:
            return False
        console.bell()
        console.print(Panel(
            f"[bold yellow]{source} pediu uma verificação (CAPTCHA).[/bold yellow]\n"
            "Resolva na janela do Chromium. Quando a página de resultados carregar, volte aqui.\n"
            "[bold bright_cyan]c[/bold bright_cyan] = continuar   |   "
            "[bold bright_cyan]p[/bold bright_cyan] = pular esta fonte",
            title="[bold yellow]PAUSA ASSISTIDA[/bold yellow]",
            border_style="yellow",
        ))
        choice = Prompt.ask("[bold bright_cyan]Ação[/bold bright_cyan]", choices=["c", "p"], default="c")
        if choice == "p":
            return False
        settle_page(page)
        if not page_has_access_challenge(page):
            console.print("[bright_green]Verificação concluída; seguindo...[/bright_green]")
            return True
        console.print("[yellow]A verificação ainda parece ativa.[/yellow]")


def human_delay(low: float, high: float) -> float:
    """Random pause in seconds; 2.5x longer when "Reduzir volume de requisições" is on."""
    factor = float(cfg("reduce_factor")) if CONFIG.get("reduce_requests") else 1.0
    low, high = sorted((float(low), float(high)))
    return random.uniform(low * factor, high * factor)


def block_heavy_requests(route) -> None:
    """Abort images, media, fonts and known ad/tracker hosts, never CAPTCHA widgets."""
    try:
        request = route.request
        url = request.url
        host = (urlsplit(url).hostname or "").lower()
        if any(part in url for part in CAPTCHA_URL_PARTS):
            route.continue_()
        elif request.resource_type in {"image", "media", "font"} or any(
            host == ad or host.endswith("." + ad) for ad in AD_TRACKER_HOSTS
        ):
            route.abort()
        else:
            route.continue_()
    except PlaywrightError:
        pass


def launch_page(playwright, slow_mo: int, window_args: list[str], label: str):
    """Open Chromium and return (page, close_function).

    With "Perfil persistente" the same profile folder is reused on every launch, so
    cookies and already-solved verifications survive between searches and runs.
    """
    page = None
    close = None
    if CONFIG.get("persistent_profile"):
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            context = playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR), headless=False, slow_mo=slow_mo, args=window_args,
                viewport=None, locale="pt-BR",
            )
            page = context.pages[0] if context.pages else context.new_page()
            close = context.close
            console.print(f"[dim]{label}: perfil persistente em {PROFILE_DIR}[/dim]")
        except PlaywrightError as exc:
            console.print(
                f"[yellow]{label}: não consegui abrir o perfil persistente ({exc}). "
                "Usando um navegador temporário nesta busca.[/yellow]"
            )
    if page is None:
        browser = playwright.chromium.launch(headless=False, slow_mo=slow_mo, args=window_args)
        page = browser.new_page(viewport=None, locale="pt-BR")

        def close() -> None:
            if browser.is_connected():
                browser.close()

    if CONFIG.get("reduce_requests"):
        page.context.route("**/*", block_heavy_requests)
    return page, close


def second_monitor_window_args() -> tuple[list[str], str]:
    """Position Chromium near the upper-left corner of the selected monitor."""
    browser_width = int(cfg("browser_width"))
    browser_height = int(cfg("browser_height"))
    offset_x = int(cfg("browser_offset_x"))
    offset_y = int(cfg("browser_offset_y"))
    size_arg = f"--window-size={browser_width},{browser_height}"
    fallback_position = f"--window-position={offset_x},{offset_y}"
    if sys.platform != "win32":
        return [size_arg], ""

    class RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                    ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

    try:
        user32 = ctypes.windll.user32
        found: list[tuple[int, int, int, int, bool]] = []

        enum_proc_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(RECT), wintypes.LPARAM
        )

        def callback(monitor, _dc, _rect, _data):
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                rect = info.rcMonitor
                found.append((rect.left, rect.top, rect.right - rect.left,
                              rect.bottom - rect.top, bool(info.dwFlags & 1)))
            return True

        enum_proc = enum_proc_type(callback)
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.EnumDisplayMonitors.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, enum_proc_type, wintypes.LPARAM
        ]
        user32.EnumDisplayMonitors.restype = wintypes.BOOL
        if not user32.EnumDisplayMonitors(None, None, enum_proc, 0):
            return [fallback_position, size_arg], ""

        if len(found) < 2:
            return [fallback_position, size_arg], (
                f"janela {browser_width}×{browser_height}, posição {offset_x},{offset_y}"
            )

        secondary = sorted((m for m in found if not m[4]), key=lambda m: (m[0], m[1]))
        target = secondary[0] if secondary else sorted(found, key=lambda m: (m[0], m[1]))[1]
        x, y, width, height, _primary = target
        pos_x = x + min(offset_x, max(0, width - browser_width))
        pos_y = y + min(offset_y, max(0, height - browser_height))
        args = [f"--window-position={pos_x},{pos_y}", size_arg]
        return args, (
            f"janela {browser_width}×{browser_height}, posição {offset_x},{offset_y} "
            "no segundo monitor"
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return [fallback_position, size_arg], (
            f"janela {browser_width}×{browser_height}, posição {offset_x},{offset_y}"
        )


ALTERNATIVETO_BLOCK_MESSAGE = (
    "BLOQUEIO: AlternativeTo apresentou uma verificação ou bloqueio. Esta fonte será pausada no restante do lote."
)
SITELIKE_BLOCK_MESSAGE = (
    "BLOQUEIO: SiteLike apresentou uma verificação ou bloqueio. Esta fonte será pausada no restante do lote."
)


def alternativeto_attempt(
    page,
    term: str,
    strict: bool,
    metrics: dict[str, int],
) -> tuple[list[str], str, str | None, bool]:
    """Run one AlternativeTo search for ``term``.

    Returns (links, final_url, error, no_results). ``no_results`` is True only when
    the search itself came back empty, which lets the caller fall back to the next
    term. Blocks, timeouts and other failures are never treated as "no results".
    """
    start_url = alternativeto_target_url(term)
    final_url = start_url
    alt_goto_ms = cfg_ms("alt_goto_s")
    console.print(f"[dim]AlternativeTo: buscando '{term}' (limite de {fmt_num(cfg('alt_goto_s'))} s)...[/dim]")
    page.goto(start_url, wait_until="domcontentloaded", timeout=alt_goto_ms)
    settle_page(page)
    final_url = page.url.split("#", 1)[0]
    if not clear_access_challenge(page, "AlternativeTo"):
        return [], final_url, ALTERNATIVETO_BLOCK_MESSAGE, False

    section_selector = 'section#alternative-list[aria-labelledby="alternatives-heading"]'
    section_wait_ms = cfg_ms("alt_section_wait_s")
    # AlternativeTo's real product slug is not reliably derivable from a domain
    # (cakewallet.com -> cake-wallet), so resolve it from the search results.
    if page.locator(section_selector).count() == 0:
        software_url = alternativeto_software_url_from_search(page, term, strict=strict)
        if software_url:
            console.print("[dim]AlternativeTo: abrindo a página do software...[/dim]")
            page.goto(software_url, wait_until="domcontentloaded", timeout=alt_goto_ms)
            settle_page(page)
            final_url = page.url.split("#", 1)[0]
            if not clear_access_challenge(page, "AlternativeTo"):
                return [], final_url, ALTERNATIVETO_BLOCK_MESSAGE, False
        else:
            # Nothing to open: don't burn 15 s waiting for a list that won't come.
            section_wait_ms = cfg_ms("alt_section_wait_short_s")
    try:
        page.locator(section_selector).wait_for(state="attached", timeout=section_wait_ms)
    except PlaywrightTimeoutError:
        return [], final_url, (
            "AlternativeTo não encontrou uma página de software para "
            f"'{alternativeto_search_term(term)}'."
        ), True

    detail_urls: list[str] = []
    seen_details: set[str] = set()
    visited_pages: set[str] = {final_url}

    # Gather card URLs and follow the visible "Show more" link to each page.
    for _page_number in range(1, int(cfg("alt_max_pages")) + 1):
        console.print(f"[dim]AlternativeTo: percorrendo a lista (página {_page_number})...[/dim]")
        scroll_to_bottom(page, label="AlternativeTo")
        section = page.locator(section_selector)
        items = section.locator('li[data-testid^="item-"]')
        for item in items.all():
            detail_anchor = item.locator('a[href*="/software/"][href*="/about/"]').first
            if detail_anchor.count() == 0:
                continue
            href = detail_anchor.get_attribute("href") or ""
            detail_url = urljoin("https://alternativeto.net", href)
            if urlsplit(detail_url).netloc.lower().endswith("alternativeto.net") and detail_url not in seen_details:
                seen_details.add(detail_url)
                detail_urls.append(detail_url)

        show_more = page.locator('nav[aria-label="Pagination Navigation"] a').filter(
            has_text=re.compile(r"show more", re.IGNORECASE)
        ).first
        if show_more.count() == 0:
            break
        next_href = show_more.get_attribute("href") or ""
        next_url = urljoin(page.url, next_href)
        if not next_href or next_url in visited_pages:
            break
        visited_pages.add(next_url)
        current_url = page.url
        try:
            with page.expect_navigation(wait_until="domcontentloaded", timeout=cfg_ms("alt_showmore_s")):
                show_more.scroll_into_view_if_needed()
                show_more.click()
        except PlaywrightTimeoutError:
            if page.url == current_url:
                page.goto(next_url, wait_until="domcontentloaded", timeout=alt_goto_ms)
        settle_page(page)
        final_url = page.url.split("#", 1)[0]
        if not clear_access_challenge(page, "AlternativeTo"):
            return [], final_url, ALTERNATIVETO_BLOCK_MESSAGE, False

    if not detail_urls:
        # The software page exists but listed zero alternatives: also "0 found".
        return [], final_url, None, True

    official_links: list[str] = []
    seen_links: set[str] = set()
    for index, detail_url in enumerate(detail_urls, 1):
        if index > 1:
            delay = human_delay(cfg("delay_item_min"), cfg("delay_item_max"))
            console.print(f"[dim]AlternativeTo item {index}/{len(detail_urls)} — pausa {delay:.1f}s[/dim]")
            time.sleep(delay)
        console.print(f"[dim]AlternativeTo item {index}/{len(detail_urls)}[/dim]")
        page.goto(detail_url, wait_until="domcontentloaded", timeout=alt_goto_ms)
        settle_page(page, network_timeout=cfg_ms("settle_networkidle_detail_s"))
        final_url = page.url.split("#", 1)[0]
        if not clear_access_challenge(page, "AlternativeTo"):
            return official_links, final_url, ALTERNATIVETO_BLOCK_MESSAGE, False

        official_anchors = page.locator('a[data-testid="external-link"][href]').filter(
            has_text=re.compile(r"official website", re.IGNORECASE)
        )
        for anchor in official_anchors.all():
            link = clean_link(anchor.get_attribute("href") or "", final_url)
            key = link_domain_key(link) if link else ""
            if link and not urlsplit(link).netloc.lower().endswith("alternativeto.net"):
                metrics["link_candidates"] = metrics.get("link_candidates", 0) + 1
            if link and not urlsplit(link).netloc.lower().endswith("alternativeto.net") and key not in seen_links:
                seen_links.add(key)
                official_links.append(link)
            elif link and not urlsplit(link).netloc.lower().endswith("alternativeto.net"):
                metrics["source_duplicates_removed"] = metrics.get("source_duplicates_removed", 0) + 1

    return official_links, final_url, None, False


def collect_alternativeto_links(
    domain: str,
    metrics: dict[str, int] | None = None,
) -> tuple[list[str], str, str | None]:
    """Collect official URLs from AlternativeTo cards across all Show more pages.

    Searches the full domain first (midjourney.com). If that finds nothing, the
    "promiscuous mode" retries with the name without TLD (midjourney) in the
    same browser window. If that is empty too, the source simply returns 0.
    """
    if metrics is None:
        metrics = {}
    terms = search_term_attempts(domain)
    final_url = alternativeto_target_url(terms[0])
    with sync_playwright() as playwright:
        window_args, monitor_message = second_monitor_window_args()
        if monitor_message:
            console.print(f"[dim]AlternativeTo: {monitor_message}[/dim]")
        page, close_browser = launch_page(playwright, int(cfg("slow_mo_alt")), window_args, "AlternativeTo")
        page.bring_to_front()
        page.set_default_timeout(cfg_ms("alt_default_s"))
        try:
            last_links: list[str] = []
            last_error: str | None = None
            for attempt, term in enumerate(terms):
                final_url = alternativeto_target_url(term)
                if attempt > 0:
                    metrics["promiscuous_attempts"] = metrics.get("promiscuous_attempts", 0) + 1
                    pause = human_delay(cfg("delay_promisc_min"), cfg("delay_promisc_max"))
                    console.print(
                        f"[yellow]AlternativeTo: 0 resultados com '{terms[0]}'. "
                        f"Modo promíscuo: tentando '{term}' em {pause:.1f}s.[/yellow]"
                    )
                    time.sleep(pause)
                # Strict matching on the full-domain attempt: a "no results" page
                # may still show unrelated /software/ links that must not be opened.
                last_links, final_url, last_error, no_results = alternativeto_attempt(
                    page, term, strict=(attempt == 0 and len(terms) > 1), metrics=metrics
                )
                if not no_results:
                    if attempt > 0 and last_links:
                        metrics["promiscuous_hits"] = metrics.get("promiscuous_hits", 0) + 1
                        console.print(f"[bright_green]AlternativeTo: modo promíscuo encontrou resultados com '{term}'.[/bright_green]")
                    return last_links, final_url, last_error
            if last_error and len(terms) > 1:
                last_error = (
                    f"AlternativeTo não encontrou resultados para '{terms[0]}' "
                    f"nem no modo promíscuo ('{terms[-1]}')."
                )
            return last_links, final_url, last_error
        except (PlaywrightTimeoutError, PlaywrightError) as exc:
            return [], final_url, f"Falha ao coletar AlternativeTo: {exc}"
        finally:
            try:
                close_browser()
            except PlaywrightError:
                pass


def sitelike_attempt(
    page,
    target_url: str,
    metrics: dict[str, int],
) -> tuple[list[str], str, str | None, bool]:
    """Load one SiteLike URL and collect its similar-site links.

    Returns (links, page_url, error, no_results). ``no_results`` is True when the
    page loaded but had nothing to extract (redirect to /new-site, or no result
    panels/links). Blocks and load failures are never "no results".
    """
    page_url = target_url
    console.print(f"[dim]SiteLike: conectando ao servidor (limite de {fmt_num(cfg('sl_connect_s'))} s)...[/dim]")
    response = page.goto(target_url, wait_until="commit", timeout=cfg_ms("sl_connect_s"))
    if response is not None:
        console.print(f"[dim]SiteLike: resposta HTTP {response.status}; aguardando o conteúdo...[/dim]")
    # Do not let advertising or analytics requests hold up the batch.
    # Wait briefly for the document and result cards, then inspect what
    # actually rendered in the visible browser.
    try:
        page.wait_for_load_state("domcontentloaded", timeout=cfg_ms("sl_domcontent_s"))
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state("load", timeout=cfg_ms("sl_load_s"))
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=cfg_ms("sl_networkidle_s"))
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(400)

    page_url = page.url.split("#", 1)[0]
    path = urlsplit(page_url).path.rstrip("/").lower()
    if path.endswith("/new-site"):
        return [], page_url, None, True

    # Check for a challenge right away (title/URL/frames), before the long wait for cards.
    if not clear_access_challenge(page, "SiteLike"):
        return [], page_url, SITELIKE_BLOCK_MESSAGE, False
    page_url = page.url.split("#", 1)[0]

    try:
        page.locator("div.panel.panel-default.rowP").first.wait_for(
            state="attached", timeout=cfg_ms("sl_cards_s")
        )
    except PlaywrightTimeoutError:
        console.print("[dim]SiteLike: cartões ainda não apareceram; verificando a página atual...[/dim]")

    # Stop before scrolling or extracting if the site explicitly presents
    # an access challenge. Bulk mode will stop the remaining queue too.
    if not clear_access_challenge(page, "SiteLike"):
        return [], page_url, SITELIKE_BLOCK_MESSAGE, False

    # Walk the whole document in viewport-sized steps. This triggers lazy
    # content and gives the visible browser time to render each section.
    console.print("[dim]SiteLike: verificando resultados e rolando a página...[/dim]")
    scroll_steps = int(cfg("sl_scroll_steps"))
    scroll_min = int(cfg("sl_scroll_min_px"))
    scroll_fraction = float(cfg("sl_scroll_percent")) / 100
    scroll_wait = int(cfg("sl_scroll_wait_ms"))
    previous_height = 0
    for step in range(scroll_steps):
        if page.is_closed():
            raise PlaywrightError("A janela do Chromium foi fechada durante a rolagem.")
        height = page.evaluate("document.documentElement.scrollHeight")
        current_y = page.evaluate("window.scrollY")
        viewport = page.evaluate("window.innerHeight")
        if current_y + viewport >= height and height == previous_height:
            break
        previous_height = height
        page.evaluate(f"window.scrollBy(0, Math.max({scroll_min}, Math.floor(window.innerHeight * {scroll_fraction:g})))")
        page.wait_for_timeout(scroll_wait)
        if (step + 1) % 10 == 0:
            console.print(f"[dim]SiteLike: rolagem {step + 1}/{scroll_steps}...[/dim]")
    page.wait_for_timeout(500)
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(250)
    console.print("[dim]SiteLike: rolagem concluída; localizando os painéis de resultado...[/dim]")

    # Follow SiteLike's result hierarchy: .row > .col-md-12.col-xs-12
    # > .panel.panel-default.rowP. The inline style attributes vary, so
    # use the stable classes while keeping the requested parent structure.
    containers = page.locator("div.row > div.col-md-12.col-xs-12")
    container = None
    panels = None
    for candidate in containers.all():
        candidate_panels = candidate.locator("div.panel.panel-default.rowP")
        if candidate_panels.count():
            container = candidate
            panels = candidate_panels
            break

    # Compatibility fallback in case SiteLike adds a wrapper between the
    # two named levels; still collect only from result panels.
    if panels is None:
        panels = page.locator("div.panel.panel-default.rowP")

    links: list[str] = []
    seen: set[str] = set()
    console.print(f"[dim]SiteLike: {panels.count()} painel(is) de resultado; extraindo os links...[/dim]")

    def add_anchors(anchors) -> None:
        for anchor in anchors.all():
            # Timeout curto: se um anúncio/script remover o elemento no meio da leitura, o Playwright
            # esperaria 30 s POR link (parece travado). Aqui o link é pulado depois de 3 s.
            try:
                href = anchor.get_attribute("href", timeout=3000) or ""
            except (PlaywrightTimeoutError, PlaywrightError):
                continue
            link = clean_link(href, page_url)
            if not link or urlsplit(link).netloc.endswith("sitelike.org"):
                continue
            key = link_domain_key(link)
            if key:
                metrics["link_candidates"] = metrics.get("link_candidates", 0) + 1
            if key and key not in seen:
                seen.add(key)
                links.append(link)
            elif key:
                metrics["source_duplicates_removed"] = metrics.get("source_duplicates_removed", 0) + 1

    if panels.count():
        for panel in panels.all():
            # The primary anchor is the site's external destination button.
            anchors = panel.locator('a[aria-label="Navigate to website"][href]')
            if anchors.count() == 0:
                anchors = panel.locator('a.btn.btn-link.btn-lg[href]')
            add_anchors(anchors)

    if not links:
        # SiteLike has changed wrappers on some pages; its labeled result
        # links remain a reliable fallback anywhere in the document.
        add_anchors(page.locator('a[aria-label="Navigate to website"][href]'))

    if not links:
        return [], page_url, (
            "A página abriu, mas o app não encontrou os painéis/links de similares. "
            "Isso não confirma que o domínio tenha zero similares; pode ser uma "
            "mudança no HTML, bloqueio ou página incompleta."
        ), True
    return links, page_url, None, False


def collect_links(
    domain: str,
    metrics: dict[str, int] | None = None,
) -> tuple[list[str], str, str | None]:
    """Load SiteLike and collect external links from its similar-site rows.

    Tries /similar/midjourney.com/ first. If that yields nothing, the
    "promiscuous mode" retries /similar/midjourney/ in the same window.
    """
    if metrics is None:
        metrics = {}
    slug, target_url = make_search_target(domain)
    attempts = [target_url]
    short_name = domain_name_without_tld(slug)
    if short_name and short_name != slug:
        attempts.append(f"{BASE_URL}/similar/{short_name}/")
    with sync_playwright() as playwright:
        window_args, monitor_message = second_monitor_window_args()
        if monitor_message:
            console.print(f"[dim]Chromium: {monitor_message}[/dim]")
        else:
            console.print(f"[dim]Segundo monitor não detectado; Chromium abrirá em {cfg("browser_width")}×{cfg("browser_height")} na posição padrão.[/dim]")
        # Visible Chromium makes SiteLike's actual response observable and helps
        # diagnose interstitials, CAPTCHA, consent banners, and layout changes.
        page, close_browser = launch_page(playwright, int(cfg("slow_mo_sitelike")), window_args, "SiteLike")
        page.bring_to_front()
        page.set_default_timeout(cfg_ms("sl_default_s"))
        page_url = target_url
        try:
            page.set_default_navigation_timeout(cfg_ms("sl_nav_s"))
            links: list[str] = []
            error: str | None = None
            for attempt, url in enumerate(attempts):
                page_url = url
                if attempt > 0:
                    metrics["promiscuous_attempts"] = metrics.get("promiscuous_attempts", 0) + 1
                    pause = human_delay(cfg("delay_promisc_min"), cfg("delay_promisc_max"))
                    console.print(
                        f"[yellow]SiteLike: 0 resultados com '{slug}'. "
                        f"Modo promíscuo: tentando '{short_name}' em {pause:.1f}s.[/yellow]"
                    )
                    time.sleep(pause)
                links, page_url, error, no_results = sitelike_attempt(page, url, metrics)
                if not no_results:
                    if attempt > 0 and links:
                        metrics["promiscuous_hits"] = metrics.get("promiscuous_hits", 0) + 1
                        console.print(f"[bright_green]SiteLike: modo promíscuo encontrou resultados com '{short_name}'.[/bright_green]")
                    return links, page_url, error
            if error and len(attempts) > 1:
                error += f" (Modo promíscuo também tentado com '{short_name}'.)"
            return links, page_url, error
        except (PlaywrightTimeoutError, PlaywrightError) as exc:
            return [], page_url, f"Falha ao carregar/coletar a página: {exc}"
        finally:
            # The dashboard must still render if the visible window was closed
            # manually during navigation or scrolling.
            try:
                close_browser()
            except PlaywrightError:
                pass


def render_dashboard(
    domain: str,
    requested_url: str,
    sources: list[tuple[str, str, list[str], str | None]],
    links: list[str],
) -> None:
    source_errors = [f"{name}: {error}" for name, _url, _links, error in sources if error]
    successful_sources = [source for source in sources if not source[3]]
    if source_errors and not successful_sources:
        status = pill("ERRO", RED)
    elif source_errors:
        status = pill("PARCIAL", YEL)
    else:
        status = pill("SCAN CONCLUÍDO", GREEN)

    table = Table(box=None, show_header=True, header_style=f"bold {VIOLET}", padding=(0, 2))
    table.add_column("CAMPO", style=CYAN, no_wrap=True)
    table.add_column("RESULTADO", style="white", overflow="fold")
    table.add_row("Alvo", Text(domain, style=f"bold {PINK}"))
    table.add_row("SiteLike", requested_url)
    max_links = max([len(source[2]) for source in sources] + [1])
    for name, final_url, source_links, _error in sources:
        table.add_row(f"{name} / página final", final_url)
        count = len(source_links)
        table.add_row(
            f"{name} / links",
            Text.assemble((f"{count:<5}", f"bold {WHITE}"), make_bar(count / max_links, 24, VIOLET, CYAN)),
        )
    table.add_row("Status", status)
    table.add_row("Links únicos no total", Text(str(len(links)), style=f"bold {GREEN}"))
    console.print(Panel(
        table,
        title=Text(" DASHBOARD / RESULTADOS ", style=f"bold {CYAN}"),
        title_align="left",
        box=box.ROUNDED,
        border_style=CYAN,
    ))
    for source_error in source_errors:
        console.print(Panel(
            source_error,
            title=Text(" AVISO DA FONTE ", style=f"bold {RED}"),
            title_align="left",
            box=box.ROUNDED,
            border_style=RED,
        ))
    if links:
        preview = Table(box=None, show_header=True, header_style=f"bold {VIOLET}", padding=(0, 1))
        preview.add_column("#", style=PINK, width=4, justify="right")
        preview.add_column("URL", style="white", overflow="fold")
        for idx, link in enumerate(links, 1):
            preview.add_row(str(idx), Text(link, style=CYAN if idx % 2 else WHITE))
        console.print(Panel(
            preview,
            title=Text(f" LINKS EXTRAÍDOS ({len(links)}) ", style=f"bold {PINK}"),
            title_align="left",
            box=box.ROUNDED,
            border_style=PINK,
        ))
    elif not source_errors:
        console.print("[yellow]Nenhum link similar encontrado. Total: 0.[/yellow]")


def save_txt(domain: str, links: list[str]) -> Path:
    output_dir = require_output_dir(GENERAL_DIR, "gerais")
    stamp = datetime.now().strftime("%d-%m-%Y_%H-%M-%S")
    safe_domain = re.sub(r"[^a-zA-Z0-9.-]+", "_", domain).strip("._-") or "dominio"
    path = output_dir / f"{safe_domain}_{stamp}.txt"
    links = unique_links_by_domain(links)
    path.write_text("\n".join(links) + ("\n" if links else ""), encoding="utf-8")
    return path


def save_batch_aggregates(
    results: list[tuple[str, list[str], str, Path | None, dict[str, int]]],
    requested_count: int | None = None,
    input_context: dict[str, object] | None = None,
    searched_domains: list[str] | None = None,
) -> list[Path]:
    """Write detailed per-target and flat reports, each with batch statistics."""
    output_dir = require_output_dir(BATCH_DIR, "lotes")
    stamp = datetime.now().strftime("%d-%m-%Y_%H-%M-%S")
    grouped_sections: list[str] = []
    clean_grouped_sections: list[str] = []
    commercial_grouped_sections: list[str] = []
    flat_links: list[str] = []
    clean_flat_links: list[str] = []
    commercial_flat_links: list[str] = []
    seen_links: set[str] = set()
    seen_clean_links: set[str] = set()
    seen_commercial_links: set[str] = set()
    links_by_target = 0
    clean_links_by_target = 0
    clean_discarded = 0
    clean_duplicates_within_targets = 0
    clean_duplicates_between_targets = 0
    commercial_links_by_target = 0
    commercial_filtered = 0
    commercial_duplicates_between_targets = 0

    for domain, links, _status, _output_path, _metrics in results:
        links_by_target += len(links)
        section = f"====\nAlvo: {domain}\n===="
        if links:
            section += "\n" + "\n".join(links)
            for link in links:
                key = link_domain_key(link)
                if key and key not in seen_links:
                    seen_links.add(key)
                    flat_links.append(link)
        grouped_sections.append(section)

        clean_links, discarded = clean_report_links(links)
        clean_discarded += discarded
        clean_links_by_target += len(clean_links)
        clean_duplicates_within_targets += max(0, len(links) - discarded - len(clean_links))
        clean_section = f"====\nAlvo: {domain}\n===="
        if clean_links:
            clean_section += "\n" + "\n".join(clean_links)
            for link in clean_links:
                key = link_domain_key(link)
                if key and key not in seen_clean_links:
                    seen_clean_links.add(key)
                    clean_flat_links.append(link)
                elif key:
                    clean_duplicates_between_targets += 1
        clean_grouped_sections.append(clean_section)

        commercial_links, removed_commercial = filter_commercial_links(clean_links)
        commercial_filtered += removed_commercial
        commercial_links_by_target += len(commercial_links)
        commercial_section = f"====\nAlvo: {domain}\n===="
        if commercial_links:
            commercial_section += "\n" + "\n".join(commercial_links)
            for link in commercial_links:
                key = link_domain_key(link)
                if key and key not in seen_commercial_links:
                    seen_commercial_links.add(key)
                    commercial_flat_links.append(link)
                elif key:
                    commercial_duplicates_between_targets += 1
        commercial_grouped_sections.append(commercial_section)

    successful = sum(status == "OK" for _domain, _links, status, _path, _metrics in results)
    partial = sum(status == "PARCIAL" for _domain, _links, status, _path, _metrics in results)
    failed = sum(status == "ERRO" for _domain, _links, status, _path, _metrics in results)
    with_links = sum(bool(links) for _domain, links, _status, _path, _metrics in results)
    without_links = len(results) - with_links
    source_candidates = sum(metrics.get("source_candidates", 0) for _d, _l, _s, _p, metrics in results)
    source_links_unique = sum(
        metrics.get("sitelike_links", 0) + metrics.get("alternativeto_links", 0)
        for _d, _l, _s, _p, metrics in results
    )
    sources_attempted = sum(metrics.get("sources_attempted", 0) for _d, _l, _s, _p, metrics in results)
    sources_succeeded = sum(metrics.get("sources_succeeded", 0) for _d, _l, _s, _p, metrics in results)
    sources_failed = sum(metrics.get("sources_failed", 0) for _d, _l, _s, _p, metrics in results)
    sources_paused = sum(metrics.get("sources_paused", 0) for _d, _l, _s, _p, metrics in results)
    unexpected_errors = sum(metrics.get("unexpected_errors", 0) for _d, _l, _s, _p, metrics in results)
    promiscuous_attempts = sum(metrics.get("promiscuous_attempts", 0) for _d, _l, _s, _p, metrics in results)
    promiscuous_hits = sum(metrics.get("promiscuous_hits", 0) for _d, _l, _s, _p, metrics in results)
    source_duplicates = sum(metrics.get("source_duplicates_removed", 0) for _d, _l, _s, _p, metrics in results)
    cross_source_duplicates = sum(metrics.get("cross_source_duplicates_removed", 0) for _d, _l, _s, _p, metrics in results)
    cross_target_duplicates = max(0, links_by_target - len(flat_links))
    duplicates_total = source_duplicates + cross_source_duplicates + cross_target_duplicates
    input_context = input_context or {}
    input_items = [str(item) for item in input_context.get("items", [])]
    searched_domains = searched_domains or [domain for domain, *_rest in results]
    input_stats_lines = [
        f"Modo de entrada: {input_context.get('mode', 'Lista de domínios fornecida ao app')}",
        f"Origem: {input_context.get('origin', 'Não informada')}",
        f"Opções ativas: {active_options_label()}",
    ]
    if input_context.get("file_name"):
        input_stats_lines.append(f"Arquivo TXT: {input_context['file_name']}")
    if input_context.get("file_path"):
        input_stats_lines.append(f"Local completo do arquivo: {input_context['file_path']}")
    input_stats_lines.append(f"Entradas originais registradas: {len(input_items)}")
    if input_items:
        input_stats_lines.append("URLs/domínios informados:")
        input_stats_lines.extend(f"  {item}" for item in input_items)
    input_stats_lines.append("Alvos normalizados pesquisados:")
    input_stats_lines.extend(
        f"  {domain} | SiteLike: {BASE_URL}/similar/{domain}/ | AlternativeTo: {alternativeto_target_url(domain)}"
        for domain in searched_domains
    )

    stats_lines = [
        "====",
        "STATS DO LOTE",
        "====",
        *input_stats_lines,
        f"Domínios na lista: {requested_count if requested_count is not None else len(results)}",
        f"Domínios processados: {len(results)}",
        f"Buscas concluídas sem falhas: {successful}",
        f"Buscas parciais: {partial}",
        f"Buscas com falha: {failed}",
        f"Domínios com links: {with_links}",
        f"Domínios sem links: {without_links}",
        f"Fontes consultadas: {sources_attempted}",
        f"Fontes concluídas: {sources_succeeded}",
        f"Falhas em fontes: {sources_failed}",
        f"Fontes pausadas após bloqueio: {sources_paused}",
        f"Falhas inesperadas no processamento: {unexpected_errors}",
        f"Fontes que recorreram ao modo promíscuo (nome sem TLD): {promiscuous_attempts}",
        f"Modo promíscuo que encontrou resultados: {promiscuous_hits}",
        f"Links candidatos encontrados nas fontes: {source_candidates}",
        f"Links únicos por fonte (antes da união): {source_links_unique}",
        f"Links únicos por domínio pesquisado: {links_by_target}",
        f"Links únicos no TXT plano: {len(flat_links)}",
        f"Duplicados removidos dentro das fontes: {source_duplicates}",
        f"Duplicados entre SiteLike e AlternativeTo removidos: {cross_source_duplicates}",
        f"Repetições entre domínios removidas do TXT plano: {cross_target_duplicates}",
        f"Total de duplicados removidos: {duplicates_total}",
        "====",
    ]
    clean_stats_lines = stats_lines[:-1] + [
        f"Links após limpeza por domínio: {clean_links_by_target}",
        f"Links descartados por não identificarem um destino: {clean_discarded}",
        f"Duplicados removidos nos relatórios limpos: {clean_duplicates_within_targets + clean_duplicates_between_targets}",
        f"Repetições entre domínios removidas do TXT limpo: {clean_duplicates_between_targets}",
        f"Links únicos no TXT limpo: {len(clean_flat_links)}",
        "====",
    ]
    commercial_stats_lines = clean_stats_lines[:-1] + [
        f"Links comerciais após filtro por domínio: {commercial_links_by_target}",
        f"Links descartados por serem repositórios, plataformas ou hospedagem técnica: {commercial_filtered}",
        f"Repetições entre domínios removidas do TXT comercial: {commercial_duplicates_between_targets}",
        f"Links comerciais únicos no TXT plano: {len(commercial_flat_links)}",
        "====",
    ]
    stats_text = "\n".join(stats_lines)
    clean_stats_text = "\n".join(clean_stats_lines)
    commercial_stats_text = "\n".join(commercial_stats_lines)

    grouped_path = output_dir / f"sitelike_lote_por_dominio_{stamp}.txt"
    flat_path = output_dir / f"sitelike_lote_todos_os_links_{stamp}.txt"
    clean_grouped_path = output_dir / f"sitelike_lote_por_dominio_limpos_{stamp}.txt"
    clean_flat_path = output_dir / f"sitelike_lote_todos_os_links_limpos_{stamp}.txt"
    commercial_grouped_path = output_dir / f"sitelike_lote_por_dominio_comerciais_{stamp}.txt"
    commercial_flat_path = output_dir / f"sitelike_lote_todos_os_links_comerciais_{stamp}.txt"
    grouped_content = stats_text + ("\n\n" + "\n\n".join(grouped_sections) if grouped_sections else "")
    flat_section = f"LINKS ÚNICOS ({len(flat_links)})"
    flat_content = stats_text + f"\n\n====\n{flat_section}\n====\n"
    flat_content += "\n".join(flat_links) + ("\n" if flat_links else "")
    clean_grouped_content = clean_stats_text + ("\n\n" + "\n\n".join(clean_grouped_sections) if clean_grouped_sections else "")
    clean_flat_section = f"LINKS ÚNICOS LIMPOS ({len(clean_flat_links)})"
    clean_flat_content = clean_stats_text + f"\n\n====\n{clean_flat_section}\n====\n"
    clean_flat_content += "\n".join(clean_flat_links) + ("\n" if clean_flat_links else "")
    commercial_grouped_content = commercial_stats_text + ("\n\n" + "\n\n".join(commercial_grouped_sections) if commercial_grouped_sections else "")
    commercial_flat_section = f"LINKS COMERCIAIS ÚNICOS ({len(commercial_flat_links)})"
    commercial_flat_content = commercial_stats_text + f"\n\n====\n{commercial_flat_section}\n====\n"
    commercial_flat_content += "\n".join(commercial_flat_links) + ("\n" if commercial_flat_links else "")
    grouped_path.write_text(grouped_content + "\n", encoding="utf-8")
    flat_path.write_text(flat_content, encoding="utf-8")
    clean_grouped_path.write_text(clean_grouped_content + "\n", encoding="utf-8")
    clean_flat_path.write_text(clean_flat_content, encoding="utf-8")
    commercial_grouped_path.write_text(commercial_grouped_content + "\n", encoding="utf-8")
    commercial_flat_path.write_text(commercial_flat_content, encoding="utf-8")
    return [grouped_path, flat_path, clean_grouped_path, clean_flat_path, commercial_grouped_path, commercial_flat_path]


def parse_domain_values(text: str) -> list[str]:
    values = re.split(r"[\s,;]+", text.strip())
    domains: list[str] = []
    seen: set[str] = set()
    for value in values:
        value = value.strip()
        if not value:
            continue
        try:
            domain, _url = make_search_target(value)
        except ValueError:
            console.print(f"[yellow]Ignorando entrada inválida:[/yellow] {value}")
            continue
        if domain not in seen:
            seen.add(domain)
            domains.append(domain)
    return domains


def read_pasted_domains() -> tuple[list[str], dict[str, object]]:
    console.print("[dim]Cole URLs/domínios em linhas ou separados por vírgulas. Ao terminar, digite FIM sozinho e pressione Enter.[/dim]")
    lines: list[str] = []
    while True:
        line = console.input("[bright_cyan]> [/bright_cyan]")
        if line.strip().upper() == "FIM":
            break
        lines.append(line)
    raw_items = [item.strip() for item in re.split(r"[\s,;]+", "\n".join(lines)) if item.strip()]
    domains = parse_domain_values("\n".join(lines))
    return domains, {
        "mode": "Lote colado",
        "origin": "Entrada colada no terminal",
        "items": raw_items,
    }


def read_domains_file() -> tuple[list[str], dict[str, object]]:
    while True:
        raw_path = Prompt.ask("[bold bright_cyan]Caminho completo do arquivo .txt[/bold bright_cyan]").strip().strip('"')
        try:
            path = Path(raw_path).expanduser()
            content = path.read_text(encoding="utf-8-sig")
            domains = parse_domain_values(content)
            if not domains:
                console.print("[yellow]O arquivo não contém domínios válidos.[/yellow]")
                continue
            console.print(f"[bright_green]{len(domains)} domínios carregados de {path}[/bright_green]")
            raw_items = [item.strip() for item in re.split(r"[\s,;]+", content) if item.strip()]
            resolved_path = path.resolve()
            return domains, {
                "mode": "Lote de arquivo TXT",
                "origin": str(resolved_path),
                "file_name": path.name,
                "file_path": str(resolved_path),
                "items": raw_items,
            }
        except (OSError, UnicodeError) as exc:
            console.print(f"[bold red]Não consegui ler o arquivo: {exc}[/bold red]")


def search_domain(
    domain: str,
    blocked_sources: set[str] | None = None,
    stats: dict[str, int] | None = None,
) -> tuple[list[str], str | None, Path | None]:
    if blocked_sources is None:
        blocked_sources = set()
    if stats is None:
        stats = {}
    domain, target_url = make_search_target(domain)
    console.print(Panel(f"[bright_cyan]Alvo:[/bright_cyan] {domain}\n[dim]SiteLike + AlternativeTo; o Chromium será aberto para cada fonte. Sem resultados, tenta o nome sem TLD (modo promíscuo). #google_vignette é ignorado.[/dim]", title=Text(" ALVO ", style=f"bold {INK} on {PINK}"), title_align="left", border_style=VIOLET))

    sitelike_metrics: dict[str, int] = {}
    sitelike_ran = "SiteLike" not in blocked_sources
    if "SiteLike" in blocked_sources:
        sitelike_links, sitelike_final_url = [], target_url
        sitelike_error = "Fonte pausada neste lote após um bloqueio anterior do SiteLike."
        console.print("[yellow]SiteLike pausado para este lote após o bloqueio anterior; seguindo com AlternativeTo.[/yellow]")
    else:
        console.print(Text.assemble(pill("FONTE 1/2", PINK), ("  SiteLike — abrindo, aguardando e coletando...", f"bold {WHITE}")))
        try:
            sitelike_links, sitelike_final_url, sitelike_error = collect_links(domain, sitelike_metrics)
        except Exception as exc:
            sitelike_links, sitelike_final_url = [], target_url
            sitelike_error = f"Falha inesperada no SiteLike ({type(exc).__name__}): {exc}"
            console.print(Panel(sitelike_error, title="[bold red]FALHA NO SITELIKE[/bold red]", border_style="red"))
        if sitelike_error and sitelike_error.startswith("BLOQUEIO:"):
            blocked_sources.add("SiteLike")
    sources: list[tuple[str, str, list[str], str | None]] = [
        ("SiteLike", sitelike_final_url, sitelike_links, sitelike_error)
    ]

    alternativeto_final_url = alternativeto_target_url(domain)
    alternativeto_metrics: dict[str, int] = {}
    alternativeto_ran = "AlternativeTo" not in blocked_sources
    if "AlternativeTo" in blocked_sources:
        alternativeto_links = []
        alternativeto_error = "Fonte pausada neste lote após um bloqueio anterior do AlternativeTo."
        console.print("[yellow]AlternativeTo pausado para este lote após o bloqueio anterior; seguindo com SiteLike.[/yellow]")
    else:
        console.print(Text.assemble(pill("FONTE 2/2", PINK), ("  AlternativeTo — percorrendo as páginas e os itens...", f"bold {WHITE}")))
        try:
            alternativeto_links, alternativeto_final_url, alternativeto_error = collect_alternativeto_links(domain, alternativeto_metrics)
        except Exception as exc:
            alternativeto_links, alternativeto_final_url = [], alternativeto_target_url(domain)
            alternativeto_error = f"Falha inesperada no AlternativeTo ({type(exc).__name__}): {exc}"
            console.print(Panel(alternativeto_error, title="[bold red]FALHA NO ALTERNATIVETO[/bold red]", border_style="red"))
        if alternativeto_error and alternativeto_error.startswith("BLOQUEIO:"):
            blocked_sources.add("AlternativeTo")
    sources.append(("AlternativeTo", alternativeto_final_url, alternativeto_links, alternativeto_error))

    links: list[str] = []
    seen: set[str] = set()
    for source_links in (sitelike_links, alternativeto_links):
        for link in source_links:
            key = link_domain_key(link)
            if key and key not in seen:
                seen.add(key)
                links.append(link)
    links_from_sources = len(sitelike_links) + len(alternativeto_links)
    stats.update({
        "sitelike_links": len(sitelike_links),
        "alternativeto_links": len(alternativeto_links),
        "source_candidates": sitelike_metrics.get("link_candidates", 0) + alternativeto_metrics.get("link_candidates", 0),
        "source_duplicates_removed": sitelike_metrics.get("source_duplicates_removed", 0) + alternativeto_metrics.get("source_duplicates_removed", 0),
        "cross_source_duplicates_removed": links_from_sources - len(links),
        "sources_attempted": int(sitelike_ran) + int(alternativeto_ran),
        "sources_succeeded": int(sitelike_ran and not sitelike_error) + int(alternativeto_ran and not alternativeto_error),
        "sources_failed": int(sitelike_ran and bool(sitelike_error)) + int(alternativeto_ran and bool(alternativeto_error)),
        "sources_paused": int(not sitelike_ran) + int(not alternativeto_ran),
        "links_unique_for_target": len(links),
        "promiscuous_attempts": sitelike_metrics.get("promiscuous_attempts", 0) + alternativeto_metrics.get("promiscuous_attempts", 0),
        "promiscuous_hits": sitelike_metrics.get("promiscuous_hits", 0) + alternativeto_metrics.get("promiscuous_hits", 0),
    })
    render_dashboard(domain, target_url, sources, links)

    errors = [error for _name, _url, _source_links, error in sources if error]
    block_error = next((error for error in errors if error.startswith("BLOQUEIO:")), None)
    all_sources_failed = len(errors) == len(sources)
    if block_error:
        error = block_error
    elif all_sources_failed:
        error = "Falha em todas as fontes: " + " | ".join(errors)
    elif errors:
        error = "Resultado parcial: " + " | ".join(errors)
    else:
        error = None
    output_path = None
    if links:
        output_path = save_txt(domain, links)
        console.print(f"[bold bright_green]Arquivo salvo:[/bold bright_green] {output_path}")
    elif not error:
        console.print("[dim]Nenhum TXT criado: não houve links para salvar.[/dim]")
    return links, error, output_path


# ─────────────────────────────────────────────────────────────────────────────
#  EXPORTAÇÃO: todos os links de todos os projetos em um único TXT
# ─────────────────────────────────────────────────────────────────────────────
# Sufixos "públicos" de hospedagem: o subdomínio É o projeto (fulano.github.io),
# então eles contam como parte do sufixo e não são colapsados em github.io.
HOSTING_SUFFIXES = (
    "github.io", "gitlab.io", "js.org", "pages.dev", "vercel.app", "netlify.app",
    "web.app", "firebaseapp.com", "readthedocs.io", "readthedocs.org", "herokuapp.com",
    "blogspot.com", "wordpress.com", "workers.dev", "onrender.com", "surge.sh",
)
# Segundo nível comum em ccTLDs (co.uk, com.br, org.au, ...).
SECOND_LEVEL_LABELS = {"co", "com", "net", "org", "gov", "edu", "ac", "or", "ne", "go", "gob", "mil", "ltd", "plc", "sch"}
HOST_CHARS = re.compile(r"[a-z0-9\u00a1-\uffff.-]+")
IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


def registrable_domain(host: str) -> str:
    """Host sem subdomínios (www.a.b.com → b.com; x.y.co.uk → y.co.uk; fulano.github.io fica)."""
    host = host.lower().strip(".")
    if not host or IPV4.fullmatch(host):
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    for suffix in HOSTING_SUFFIXES:
        if host == suffix:
            return host
        if host.endswith("." + suffix):
            project = host[: -(len(suffix) + 1)].split(".")[-1]
            return f"{project}.{suffix}"
    if len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL_LABELS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def export_link_parts(line: str) -> tuple[str, str] | None:
    """(scheme, domínio) de uma linha que seja um link; None se a linha não for."""
    # Só linhas que COMEÇAM no primeiro caractere: as linhas indentadas dos relatórios de lote
    # ("URLs/domínios informados", "Alvos normalizados") são entrada/estatística, não links coletados.
    text = line.rstrip()
    if not text.lower().startswith(("http://", "https://")):
        return None
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
    except ValueError:
        return None
    host = registrable_domain(host)
    if "." not in host or IPV4.fullmatch(host) or not HOST_CHARS.fullmatch(host):
        return None  # sem ponto, IP puro ou caracteres estranhos: não é domínio
    return parts.scheme.lower(), host


def collect_all_project_links() -> tuple[list[str], int, int]:
    """Varre todos os .txt de projetos/ → (links finais, nº de arquivos lidos, nº de links brutos)."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(path for path in PROJECTS_DIR.rglob("*.txt") if path.is_file())
    found: dict[str, str] = {}  # domínio → esquema (ordem de descoberta preservada)
    raw_count = 0
    read_count = 0
    for path in files:
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            console.print(f"[yellow]Não consegui ler {path}: {exc}[/yellow]")
            continue
        read_count += 1
        for line in text.splitlines():
            parts = export_link_parts(line)
            if parts is None:
                continue
            raw_count += 1
            scheme, domain = parts
            # Se o mesmo domínio aparecer em http e https, vale o https.
            if domain not in found or (scheme == "https" and found[domain] != "https"):
                found[domain] = scheme
    return [f"{scheme}://{domain}" for domain, scheme in found.items()], read_count, raw_count


def export_all_links() -> Path | None:
    """Gera todos_links/todos_links_DD-MM-AAAA_HH-MM-SS.txt (horário local, padrão BR)."""
    if not CONFIG.get("export_all_links"):
        return None
    try:
        TODOS_LINKS_DIR.mkdir(parents=True, exist_ok=True)
        links, read_count, raw_count = collect_all_project_links()
        if not links:
            console.print(
                f"[yellow]Exportação de todos os links: nenhum link encontrado em {PROJECTS_DIR} "
                f"({read_count} TXT lido(s)). Nada foi gravado.[/yellow]"
            )
            return None
        stamp = datetime.now().strftime("%d-%m-%Y_%H-%M-%S")
        path = TODOS_LINKS_DIR / f"todos_links_{stamp}.txt"
        suffix = 2
        while path.exists():
            path = TODOS_LINKS_DIR / f"todos_links_{stamp}_{suffix:02d}.txt"
            suffix += 1
        path.write_text("\n".join(links) + "\n", encoding="utf-8")
        console.print(
            f"[bold bright_green]Todos os links exportados:[/bold bright_green] [cyan]{path}[/cyan]\n"
            f"[dim]{read_count} TXT lido(s) · {raw_count} link(s) encontrado(s) · "
            f"{len(links)} domínio(s) único(s) no arquivo final.[/dim]"
        )
        return path
    except Exception as exc:  # a exportação nunca pode derrubar o app
        console.print(f"[bold red]Não consegui exportar todos os links: {type(exc).__name__}: {exc}[/bold red]")
        return None


def open_txts_in_sublime(paths: list[Path]) -> None:
    if not paths:
        return
    if not SUBLIME_EXE.is_file():
        console.print(f"[bold red]Não encontrei o Sublime Text neste caminho:[/bold red] {SUBLIME_EXE}")
        return
    try:
        subprocess.Popen([str(SUBLIME_EXE), *(str(path) for path in paths)])
        console.print(f"[bold bright_green]{len(paths)} arquivo(s) aberto(s) no Sublime Text.[/bold bright_green]")
    except OSError as exc:
        console.print(f"[bold red]Não consegui abrir o Sublime Text: {exc}[/bold red]")


def open_folders_in_file_manager(paths: list[Path]) -> None:
    folders = [path for path in paths if path.is_dir()]
    for folder in folders:
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except (OSError, AttributeError) as exc:
            console.print(f"[bold red]Não consegui abrir a pasta {folder}: {exc}[/bold red]")
    if folders:
        console.print(f"[bright_green]{len(folders)} pasta(s) aberta(s) no Explorador.[/bright_green]")


def ask_to_open_project_folders() -> None:
    folders = [path for path in (GENERAL_DIR, BATCH_DIR) if path is not None]
    if folders and Confirm.ask(
        "[bold bright_cyan]Abrir as pastas 'gerais' e 'lotes'?[/bold bright_cyan]",
        default=False,
    ):
        open_folders_in_file_manager(folders)


def run_single() -> None:
    while True:
        raw = Prompt.ask("[bold bright_cyan]Domínio para pesquisar similares[/bold bright_cyan]")
        try:
            domain, _target_url = make_search_target(raw)
            break
        except ValueError as exc:
            console.print(f"[bold red]{exc}[/bold red]")
    _links, error, path = search_domain(domain)
    export_all_links()
    if path and Confirm.ask("[bold bright_cyan]Abrir o .txt no Sublime Text?[/bold bright_cyan]", default=False):
        open_txts_in_sublime([path])
    ask_to_open_project_folders()


def run_batch(domains: list[str], input_context: dict[str, object] | None = None) -> None:
    if not domains:
        console.print("[yellow]Nenhum domínio válido para pesquisar.[/yellow]")
        return
    console.print(f"[bold bright_cyan]Lote iniciado: {len(domains)} domínios. Execução sequencial.[/bold bright_cyan]")
    results: list[tuple[str, list[str], str, Path | None, dict[str, int]]] = []
    saved_paths: list[Path] = []
    blocked_sources: set[str] = set()
    for index, domain in enumerate(domains, 1):
        if index > 1:
            delay = human_delay(cfg("delay_batch_min"), cfg("delay_batch_max"))
            console.print(f"[dim]Pausa de {delay:.1f}s antes da próxima busca.[/dim]")
            time.sleep(delay)
        console.print(Text.assemble("\n", pill(f"LOTE {index}/{len(domains)}", PINK)))
        previously_blocked = set(blocked_sources)
        domain_metrics: dict[str, int] = {}
        try:
            links, error, output_path = search_domain(domain, blocked_sources, domain_metrics)
        except Exception as exc:
            links, error, output_path = [], f"Falha inesperada neste domínio: {type(exc).__name__}: {exc}", None
            domain_metrics.update({"sources_attempted": 0, "sources_succeeded": 0, "sources_failed": 0, "sources_paused": 0, "unexpected_errors": 1})
            console.print(Panel(error, title="[bold red]ERRO[/bold red]", border_style="red"))
        status = "ERRO" if error and not links else "PARCIAL" if error else "OK"
        results.append((domain, links, status, output_path, domain_metrics))
        if output_path:
            saved_paths.append(output_path)
        newly_blocked = blocked_sources - previously_blocked
        if newly_blocked:
            source_names = ", ".join(sorted(newly_blocked))
            console.print(
                f"[yellow]Bloqueio em {source_names}: essa fonte será pausada pelo restante do lote. "
                "As outras fontes e os próximos domínios continuarão.[/yellow]"
            )
        if index < len(domains):
            console.print(f"[dim]Busca {index}/{len(domains)} encerrada; preparando o próximo domínio.[/dim]")

    summary = Table(box=box.SIMPLE_HEAVY, border_style=VIOLET, header_style=f"bold {VIOLET}")
    summary.add_column("DOMÍNIO", style=CYAN)
    summary.add_column("STATUS")
    summary.add_column("LINKS", justify="right")
    summary.add_column("VOLUME", no_wrap=True)
    max_links = max([len(result[1]) for result in results] + [1])
    for domain, links, status, _path, _metrics in results:
        status_label = {
            "OK": pill("OK", GREEN),
            "PARCIAL": pill("PARCIAL", YEL),
            "ERRO": pill("ERRO", RED),
        }.get(status, status)
        summary.add_row(domain, status_label, str(len(links)), make_bar(len(links) / max_links, 20, VIOLET, CYAN))
    console.print(Panel(summary, title=Text(" RESUMO DO LOTE ", style=f"bold {CYAN}"), title_align="left", box=box.ROUNDED, border_style=CYAN))
    aggregate_paths = save_batch_aggregates(
        results,
        requested_count=len(domains),
        input_context=input_context,
        searched_domains=domains,
    )
    saved_paths.extend(aggregate_paths)
    console.print("[bright_green]Relatórios consolidados salvos:[/bright_green]")
    for report_path in aggregate_paths:
        console.print(f"[cyan]{report_path}[/cyan]")
    console.print(f"[bright_green]{len(saved_paths)} arquivo(s) TXT salvo(s) no projeto {RUN_DIR}[/bright_green]")
    export_all_links()
    if saved_paths and Confirm.ask("[bold bright_cyan]Abrir os TXT gerados no Sublime Text?[/bold bright_cyan]", default=False):
        open_txts_in_sublime(saved_paths)
    ask_to_open_project_folders()


def main() -> int:
    try:
        if "--restaurar-backup" in sys.argv[1:]:
            # Atalho de emergência: python main.py --restaurar-backup
            load_config()
            restore_backup(ask=False)
            return 0
        ensure_console_size()
        ensure_console_size()
        console.clear()
        splash()
        create_run_directories()
        size = shutil.get_terminal_size()
        if size.columns < CONSOLE_MIN_COLS or size.lines < CONSOLE_MIN_ROWS:
            console.print(
                f"[dim]Janela pequena ({size.columns}x{size.lines}). Para o banner e os menus "
                f"caberem direito, aumente para {CONSOLE_MIN_COLS}x{CONSOLE_MIN_ROWS} "
                f"(ou use Ctrl + scroll para diminuir a fonte).[/dim]"
            )
        size = shutil.get_terminal_size()
        if size.columns < CONSOLE_MIN_COLS or size.lines < CONSOLE_MIN_ROWS:
            console.print(
                f"[dim]Janela pequena ({size.columns}x{size.lines}). Para o banner e os menus "
                f"caberem direito, aumente para {CONSOLE_MIN_COLS}x{CONSOLE_MIN_ROWS} "
                f"(ou use Ctrl + scroll para diminuir a fonte).[/dim]"
            )
        console.print(f"[dim]Pasta desta execução: {RUN_DIR}[/dim]")
        load_config()
        start_now = settings_menu()
        while True:
            if start_now and START_NOW_MODE:
                mode = START_NOW_MODE  # só se START_NOW_MODE estiver definido
            else:
                mode = choose_mode()
            start_now = False
            if mode == "4":
                start_now = settings_menu()
                continue
            banner()
            console.print("[dim]Nome sem extensão recebe .io (ex.: Godex → godex.io).[/dim]\n")
            if mode == "1":
                run_single()
            elif mode == "2":
                domains, input_context = read_pasted_domains()
                run_batch(domains, input_context)
            else:
                domains, input_context = read_domains_file()
                run_batch(domains, input_context)
            if not Confirm.ask("[bold bright_magenta]Deseja pesquisar outro domínio ou lote?[/bold bright_magenta]", default=True):
                break
        console.print("\n[bold bright_cyan]Sessão encerrada. Até a próxima, operador.[/bold bright_cyan]")
        return 0
    except KeyboardInterrupt:
        console.print("\n[yellow]Busca cancelada pelo usuário.[/yellow]")
        return 130
    except Exception as exc:
        console.print(f"[bold red]Erro inesperado: {exc}[/bold red]")
        return 1


if __name__ == "__main__":
    sys.exit(main())
