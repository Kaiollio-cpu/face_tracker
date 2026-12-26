"""
Menu inicial minimalista do FaceTracker:
- Abertura e troca de janelas instantâneas (cache de câmeras + detecção assíncrona).
- Logo minimalista animada + ícone próprio na barra de tarefas.
- Switches animados modernos, fade-in suave e efeitos sonoros leves.
"""

from __future__ import annotations

import math
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk
from typing import Callable, List, Optional, Tuple

import cv2

from sounds import play_sound, set_sounds_enabled
from version import APP_NAME, APP_VERSION

# Cache em memória para tornar a troca entre menu e câmera instantânea
_CACHED_CAMERA_OPTIONS: Optional[List[Tuple[str, Optional[int]]]] = None


@dataclass
class LaunchConfig:
    camera_index: Optional[int]  # None = detecção automática
    mirror: bool = True
    osc_enabled: bool = True
    sounds_enabled: bool = True


def resolve_asset_path(relative_path: str) -> Optional[Path]:
    """Localiza assets tanto em execução Python quanto no executável PyInstaller."""
    candidates: List[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(getattr(sys, "_MEIPASS", "")) / relative_path)
        candidates.append(Path(sys.executable).resolve().parent / relative_path)
    candidates.append(Path(__file__).resolve().parent / relative_path)
    for path in candidates:
        if path.exists():
            return path
    return None


def _list_windows_camera_names() -> List[str]:
    """Obtém os nomes amigáveis das câmeras ativas no Windows via PowerShell (PnP)."""
    if sys.platform != "win32":
        return []
    try:
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-PnpDevice -Class Camera,Image -Status OK -ErrorAction SilentlyContinue "
            "| Select-Object -ExpandProperty FriendlyName",
        ]
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(cmd, text=True, timeout=3, creationflags=creation_flags)
        return [line.strip() for line in out.splitlines() if line.strip()]
    except Exception:  # noqa: BLE001
        return []


def list_camera_options(max_indices: int = 5, force_refresh: bool = False) -> List[Tuple[str, Optional[int]]]:
    """
    Retorna lista de opções (label, camera_index) com cache para trocas instantâneas.
    """
    global _CACHED_CAMERA_OPTIONS
    if _CACHED_CAMERA_OPTIONS is not None and not force_refresh:
        return list(_CACHED_CAMERA_OPTIONS)

    options: List[Tuple[str, Optional[int]]] = [("Automática (Webcam padrão RGB)", None)]
    friendly_names = _list_windows_camera_names()
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY

    found_indices: List[int] = []
    for idx in range(max_indices):
        cap = cv2.VideoCapture(idx, backend)
        if cap.isOpened():
            found_indices.append(idx)
        cap.release()

    for idx in found_indices:
        if idx < len(friendly_names):
            label = f"Câmera #{idx} — {friendly_names[idx]}"
        else:
            label = f"Câmera #{idx}"
        options.append((label, idx))

    if not found_indices:
        options.append(("Câmera #0 (padrão)", 0))

    _CACHED_CAMERA_OPTIONS = list(options)
    return options


class MinimalSwitch(tk.Canvas):
    """Toggle switch minimalista com animação deslizante suave."""

    def __init__(
        self,
        parent: tk.Widget,
        initial: bool = True,
        on_change: Optional[Callable[[bool], None]] = None,
        bg_color: str = "#161920",
        off_color: str = "#2A303E",
        on_color: str = "#10B981",
        knob_color: str = "#F9FAFB",
    ) -> None:
        super().__init__(
            parent,
            width=40,
            height=22,
            bg=bg_color,
            highlightthickness=0,
            cursor="hand2",
        )
        self._value = bool(initial)
        self._pos = 1.0 if self._value else 0.0
        self._target = self._pos
        self._on_change = on_change
        self._off_color = off_color
        self._on_color = on_color
        self._knob_color = knob_color
        self._animating = False

        self.bind("<Button-1>", self._toggle)
        self._draw()

    @property
    def value(self) -> bool:
        return self._value

    def _toggle(self, _event: tk.Event) -> None:
        self._value = not self._value
        self._target = 1.0 if self._value else 0.0
        if self._on_change:
            self._on_change(self._value)
        play_sound("click")
        if not self._animating:
            self._animating = True
            self._animate()

    def _animate(self) -> None:
        diff = self._target - self._pos
        if abs(diff) < 0.08:
            self._pos = self._target
            self._animating = False
            self._draw()
            return
        self._pos += diff * 0.38
        self._draw()
        self.after(16, self._animate)

    def _draw(self) -> None:
        self.delete("all")
        track_color = self._on_color if self._pos >= 0.5 else self._off_color
        # Pílula do fundo
        self.create_oval(1, 1, 21, 21, fill=track_color, outline="")
        self.create_oval(19, 1, 39, 21, fill=track_color, outline="")
        self.create_rectangle(11, 1, 29, 21, fill=track_color, outline="")
        # Botão circular deslizante
        knob_x = 3 + self._pos * 18
        self.create_oval(knob_x, 3, knob_x + 16, 19, fill=self._knob_color, outline="")


def show_launcher(
    initial_mirror: bool = True,
    initial_osc: bool = True,
    initial_sounds: bool = True,
    initial_camera: Optional[int] = None,
    stop_event: Optional[threading.Event] = None,
) -> Optional[LaunchConfig]:
    """
    Exibe o menu minimalista com abertura instantânea, logo animada e seleção de câmera.
    """
    result: List[Optional[LaunchConfig]] = [None]
    set_sounds_enabled(initial_sounds)

    root = tk.Tk()
    root.title(f"{APP_NAME} v{APP_VERSION}")
    root.resizable(False, False)

    # Ícone personalizado do aplicativo
    icon_path = resolve_asset_path("assets/icon.ico")
    if icon_path is not None:
        try:
            root.iconbitmap(str(icon_path))
        except tk.TclError:
            pass

    # Paleta minimalista escura refinada
    BG = "#0D0F14"
    CARD = "#151922"
    BORDER = "#232938"
    TEXT = "#F3F4F6"
    MUTED = "#8E98A8"
    ACCENT = "#10B981"
    ACCENT_HOVER = "#059669"
    CORAL = "#F43F5E"
    INPUT_BG = "#1C212E"

    root.configure(bg=BG)

    win_w, win_h = 430, 395
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    pos_x = max(0, (screen_w - win_w) // 2)
    pos_y = max(0, (screen_h - win_h) // 2)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

    # Animação suave de fade-in ao abrir o menu
    alpha_state = [0.0]
    try:
        root.attributes("-alpha", 0.0)
    except tk.TclError:
        alpha_state[0] = 1.0

    def _fade_in() -> None:
        if alpha_state[0] >= 1.0:
            return
        alpha_state[0] = min(1.0, alpha_state[0] + 0.16)
        try:
            root.attributes("-alpha", alpha_state[0])
        except tk.TclError:
            return
        if alpha_state[0] < 1.0:
            root.after(16, _fade_in)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(
        "Minimal.TCombobox",
        fieldbackground=INPUT_BG,
        background=INPUT_BG,
        foreground=TEXT,
        bordercolor=BORDER,
        arrowcolor=MUTED,
        padding=7,
    )
    style.map(
        "Minimal.TCombobox",
        fieldbackground=[("readonly", INPUT_BG)],
        selectbackground=[("readonly", INPUT_BG)],
        selectforeground=[("readonly", TEXT)],
    )
    root.option_add("*TCombobox*Listbox.background", INPUT_BG)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#08110D")

    outer = tk.Frame(root, bg=BG, padx=26, pady=22)
    outer.pack(fill="both", expand=True)

    # Cabeçalho com logo minimalista animada
    header = tk.Frame(outer, bg=BG)
    header.pack(fill="x", pady=(0, 18))

    logo_canvas = tk.Canvas(header, width=42, height=42, bg=BG, highlightthickness=0)
    logo_canvas.pack(side="left", padx=(0, 12))

    anim_phase = [0.0]
    is_alive = [True]

    def _draw_animated_logo() -> None:
        if not is_alive[0]:
            return
        logo_canvas.delete("all")
        pulse = (math.sin(anim_phase[0]) + 1.0) * 0.5  # 0.0 -> 1.0
        anim_phase[0] += 0.14

        # Fundo do ícone
        logo_canvas.create_rectangle(2, 2, 40, 40, fill=CARD, outline=BORDER, width=1)
        # Cantoneiras minimalistas
        c = "#E5E7EB"
        logo_canvas.create_line(9, 15, 9, 9, 15, 9, fill=c, width=2)
        logo_canvas.create_line(27, 9, 33, 9, 33, 15, fill=c, width=2)
        logo_canvas.create_line(9, 27, 9, 33, 15, 33, fill=c, width=2)
        logo_canvas.create_line(27, 33, 33, 33, 33, 27, fill=c, width=2)

        # Olhos verdes pulsando suavemente
        halo_r = 4.2 + pulse * 1.4
        for ex in (16, 26):
            ey = 18
            logo_canvas.create_oval(
                ex - halo_r, ey - halo_r, ex + halo_r, ey + halo_r,
                fill="", outline=ACCENT, width=1,
            )
            logo_canvas.create_oval(ex - 2.6, ey - 2.6, ex + 2.6, ey + 2.6, fill=ACCENT, outline="")

        # Arco da boca coral
        logo_canvas.create_arc(14, 20, 28, 30, start=200, extent=140, style="arc", outline=CORAL, width=2)
        root.after(40, _draw_animated_logo)

    title_col = tk.Frame(header, bg=BG)
    title_col.pack(side="left")

    tk.Label(
        title_col,
        text="FACE TRACKER",
        bg=BG,
        fg=TEXT,
        font=("Segoe UI Semibold", 13),
    ).pack(anchor="w")

    tk.Label(
        title_col,
        text="Rastreamento facial & VRChat OSC",
        bg=BG,
        fg=MUTED,
        font=("Segoe UI", 8.5),
    ).pack(anchor="w")

    tk.Label(
        header,
        text=f"v{APP_VERSION}",
        bg=CARD,
        fg=ACCENT,
        font=("Segoe UI Semibold", 8.5),
        padx=9,
        pady=3,
    ).pack(side="right", anchor="center")

    # Card principal de câmera + preferências
    card = tk.Frame(
        outer,
        bg=CARD,
        highlightbackground=BORDER,
        highlightthickness=1,
        padx=18,
        pady=16,
    )
    card.pack(fill="x")

    cam_header = tk.Frame(card, bg=CARD)
    cam_header.pack(fill="x", pady=(0, 6))

    tk.Label(
        cam_header,
        text="Dispositivo de câmera",
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 9),
    ).pack(side="left")

    # Usa cache imediato (abertura instantânea); se vazio, carrega em background sem travar a tela
    if _CACHED_CAMERA_OPTIONS is not None:
        cam_options: List[Tuple[str, Optional[int]]] = list(_CACHED_CAMERA_OPTIONS)
        needs_bg_probe = False
    else:
        cam_options = [("Automática (Webcam padrão RGB)", None)]
        needs_bg_probe = True

    default_label = cam_options[0][0]
    for lbl, idx in cam_options:
        if idx == initial_camera:
            default_label = lbl
            break

    selected_label = tk.StringVar(value=default_label)

    combo = ttk.Combobox(
        card,
        textvariable=selected_label,
        values=[label for label, _ in cam_options],
        state="readonly",
        style="Minimal.TCombobox",
        font=("Segoe UI", 9.5),
    )
    combo.pack(fill="x", pady=(0, 14))

    def _apply_options(new_opts: List[Tuple[str, Optional[int]]]) -> None:
        nonlocal cam_options
        if not is_alive[0]:
            return
        cam_options = new_opts
        labels = [label for label, _ in cam_options]
        combo.configure(values=labels)
        if selected_label.get() not in labels and labels:
            selected_label.set(labels[0])
        refresh_btn.configure(text="Atualizar", state="normal")

    def _probe_async(force: bool = False) -> None:
        if is_alive[0]:
            refresh_btn.configure(text="Buscando...", state="disabled")

        def _worker() -> None:
            opts = list_camera_options(force_refresh=force)
            if is_alive[0]:
                root.after(0, lambda: _apply_options(opts))

        threading.Thread(target=_worker, daemon=True).start()

    refresh_btn = tk.Button(
        cam_header,
        text="Atualizar",
        command=lambda: (play_sound("click"), _probe_async(force=True)),
        bg=CARD,
        fg=MUTED,
        activebackground=CARD,
        activeforeground=TEXT,
        bd=0,
        cursor="hand2",
        font=("Segoe UI", 8.5),
    )
    refresh_btn.pack(side="right")

    # Divisor sutil
    tk.Frame(card, bg=BORDER, height=1).pack(fill="x", pady=(0, 12))

    # Linhas de switches minimalistas
    def _add_switch_row(label_text: str, initial: bool, on_change: Optional[Callable[[bool], None]] = None) -> MinimalSwitch:
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", pady=4)
        tk.Label(row, text=label_text, bg=CARD, fg=TEXT, font=("Segoe UI", 9.5)).pack(side="left")
        sw = MinimalSwitch(row, initial=initial, on_change=on_change, bg_color=CARD)
        sw.pack(side="right")
        return sw

    mirror_sw = _add_switch_row("Espelhar vídeo", initial_mirror)
    osc_sw = _add_switch_row("Enviar para VRChat (OSC)", initial_osc)
    sound_sw = _add_switch_row(
        "Sons da interface",
        initial_sounds,
        on_change=lambda val: set_sounds_enabled(val),
    )

    # Botão principal Iniciar
    def _on_start() -> None:
        chosen_label = selected_label.get()
        chosen_idx: Optional[int] = None
        for label, idx in cam_options:
            if label == chosen_label:
                chosen_idx = idx
                break
        play_sound("start")
        result[0] = LaunchConfig(
            camera_index=chosen_idx,
            mirror=mirror_sw.value,
            osc_enabled=osc_sw.value,
            sounds_enabled=sound_sw.value,
        )
        is_alive[0] = False
        root.destroy()

    start_btn = tk.Button(
        outer,
        text="Iniciar FaceTracker",
        command=_on_start,
        bg=ACCENT,
        fg="#07130E",
        activebackground=ACCENT_HOVER,
        activeforeground="#FFFFFF",
        bd=0,
        pady=11,
        cursor="hand2",
        font=("Segoe UI Semibold", 10.5),
    )
    start_btn.pack(fill="x", pady=(18, 8))

    start_btn.bind("<Enter>", lambda _e: start_btn.configure(bg=ACCENT_HOVER, fg="#FFFFFF"))
    start_btn.bind("<Leave>", lambda _e: start_btn.configure(bg=ACCENT, fg="#07130E"))

    tk.Label(
        outer,
        text="Q ou ESC na câmera retorna instantaneamente ao menu",
        bg=BG,
        fg=MUTED,
        font=("Segoe UI", 8),
    ).pack()

    def _on_close() -> None:
        is_alive[0] = False
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    root.bind("<Return>", lambda _e: _on_start())
    root.bind("<Escape>", lambda _e: _on_close())

    if stop_event is not None:
        def _poll_stop() -> None:
            if not is_alive[0]:
                return
            if stop_event.is_set():
                _on_close()
            else:
                root.after(100, _poll_stop)
        root.after(100, _poll_stop)

    if needs_bg_probe:
        root.after(50, lambda: _probe_async(force=False))

    root.after(10, _fade_in)
    root.after(20, _draw_animated_logo)
    root.mainloop()

    return result[0]
