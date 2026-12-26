"""
Menu inicial minimalista do FaceTracker:
- Seleção de dispositivo de câmera (detecção de câmeras do Windows + modo automático).
- Opções essenciais (espelhar, VRChat OSC).
- Botão para iniciar o FaceTracker.
"""

from __future__ import annotations

import subprocess
import sys
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import List, Optional, Tuple

import cv2

from version import APP_NAME, APP_VERSION


@dataclass
class LaunchConfig:
    camera_index: Optional[int]  # None = detecção automática
    mirror: bool = True
    osc_enabled: bool = True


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
        out = subprocess.check_output(cmd, text=True, timeout=4, creationflags=creation_flags)
        return [line.strip() for line in out.splitlines() if line.strip()]
    except Exception:  # noqa: BLE001
        return []


def list_camera_options(max_indices: int = 5) -> List[Tuple[str, Optional[int]]]:
    """
    Retorna lista de opções (label, camera_index) para o menu.
    Inclui 'Automática (Webcam RGB)' e cada índice funcional encontrado.
    """
    options: List[Tuple[str, Optional[int]]] = [("Automática (Webcam padrão RGB)", None)]
    friendly_names = _list_windows_camera_names()
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY

    found_indices: List[int] = []
    for idx in range(max_indices):
        cap = cv2.VideoCapture(idx, backend)
        if cap.isOpened():
            found_indices.append(idx)
            cap.release()
        else:
            cap.release()

    for idx in found_indices:
        # Tenta associar um nome amigável quando a quantidade bate
        if idx < len(friendly_names):
            label = f"Câmera #{idx} — {friendly_names[idx]}"
        else:
            label = f"Câmera #{idx}"
        options.append((label, idx))

    if not found_indices:
        options.append(("Câmera #0 (padrão)", 0))

    return options


def show_launcher(
    initial_mirror: bool = True,
    initial_osc: bool = True,
    stop_event: Optional["threading.Event"] = None,
) -> Optional[LaunchConfig]:
    """
    Exibe o menu minimalista de seleção de câmera e botão Iniciar.
    Retorna LaunchConfig se o usuário clicar em Iniciar, ou None se fechar a janela.
    """
    result: List[Optional[LaunchConfig]] = [None]

    root = tk.Tk()
    root.title(f"{APP_NAME} v{APP_VERSION}")
    root.resizable(False, False)

    # Paleta minimalista escura
    BG = "#0F1115"
    CARD = "#161920"
    BORDER = "#242935"
    TEXT = "#F3F4F6"
    MUTED = "#9CA3AF"
    ACCENT = "#10B981"
    ACCENT_HOVER = "#059669"
    INPUT_BG = "#1E222C"

    root.configure(bg=BG)

    # Centraliza na tela
    win_w, win_h = 420, 320
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    pos_x = max(0, (screen_w - win_w) // 2)
    pos_y = max(0, (screen_h - win_h) // 2)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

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
        padding=6,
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
    root.option_add("*TCombobox*Listbox.selectForeground", "#0B0D10")

    # Container principal
    outer = tk.Frame(root, bg=BG, padx=24, pady=22)
    outer.pack(fill="both", expand=True)

    # Cabeçalho minimalista
    header = tk.Frame(outer, bg=BG)
    header.pack(fill="x", pady=(0, 18))

    title_lbl = tk.Label(
        header,
        text="FACE TRACKER",
        bg=BG,
        fg=TEXT,
        font=("Segoe UI Semibold", 15),
    )
    title_lbl.pack(side="left")

    ver_lbl = tk.Label(
        header,
        text=f"v{APP_VERSION}",
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 9),
        padx=8,
        pady=2,
    )
    ver_lbl.pack(side="right", pady=2)

    # Card central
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

    cam_options: List[Tuple[str, Optional[int]]] = list_camera_options()
    selected_label = tk.StringVar(value=cam_options[0][0])

    combo = ttk.Combobox(
        card,
        textvariable=selected_label,
        values=[label for label, _ in cam_options],
        state="readonly",
        style="Minimal.TCombobox",
        font=("Segoe UI", 10),
    )
    combo.pack(fill="x", pady=(0, 14))

    def _refresh_cameras() -> None:
        nonlocal cam_options
        refresh_btn.configure(text="...")
        root.update_idletasks()
        cam_options = list_camera_options()
        labels = [label for label, _ in cam_options]
        combo.configure(values=labels)
        if selected_label.get() not in labels and labels:
            selected_label.set(labels[0])
        refresh_btn.configure(text="Atualizar")

    refresh_btn = tk.Button(
        cam_header,
        text="Atualizar",
        command=_refresh_cameras,
        bg=CARD,
        fg=MUTED,
        activebackground=CARD,
        activeforeground=TEXT,
        bd=0,
        cursor="hand2",
        font=("Segoe UI", 8),
    )
    refresh_btn.pack(side="right")

    # Toggles limpos
    mirror_var = tk.BooleanVar(value=initial_mirror)
    osc_var = tk.BooleanVar(value=initial_osc)

    toggles = tk.Frame(card, bg=CARD)
    toggles.pack(fill="x")

    tk.Checkbutton(
        toggles,
        text="Espelhar vídeo",
        variable=mirror_var,
        bg=CARD,
        fg=TEXT,
        selectcolor=INPUT_BG,
        activebackground=CARD,
        activeforeground=TEXT,
        font=("Segoe UI", 9),
        cursor="hand2",
    ).pack(side="left")

    tk.Checkbutton(
        toggles,
        text="VRChat OSC",
        variable=osc_var,
        bg=CARD,
        fg=TEXT,
        selectcolor=INPUT_BG,
        activebackground=CARD,
        activeforeground=TEXT,
        font=("Segoe UI", 9),
        cursor="hand2",
    ).pack(side="right")

    # Botão Iniciar
    def _on_start() -> None:
        chosen_label = selected_label.get()
        chosen_idx: Optional[int] = None
        for label, idx in cam_options:
            if label == chosen_label:
                chosen_idx = idx
                break
        result[0] = LaunchConfig(
            camera_index=chosen_idx,
            mirror=bool(mirror_var.get()),
            osc_enabled=bool(osc_var.get()),
        )
        root.destroy()

    start_btn = tk.Button(
        outer,
        text="Iniciar FaceTracker",
        command=_on_start,
        bg=ACCENT,
        fg="#08110D",
        activebackground=ACCENT_HOVER,
        activeforeground="#FFFFFF",
        bd=0,
        pady=11,
        cursor="hand2",
        font=("Segoe UI Semibold", 10),
    )
    start_btn.pack(fill="x", pady=(18, 8))

    def _on_enter(_event: tk.Event) -> None:
        start_btn.configure(bg=ACCENT_HOVER, fg="#FFFFFF")

    def _on_leave(_event: tk.Event) -> None:
        start_btn.configure(bg=ACCENT, fg="#08110D")

    start_btn.bind("<Enter>", _on_enter)
    start_btn.bind("<Leave>", _on_leave)

    tk.Label(
        outer,
        text="Pressione Q ou ESC na câmera para voltar ao menu",
        bg=BG,
        fg=MUTED,
        font=("Segoe UI", 8),
    ).pack()

    root.bind("<Return>", lambda _e: _on_start())
    root.bind("<Escape>", lambda _e: root.destroy())

    if stop_event is not None:
        def _poll_stop() -> None:
            if stop_event.is_set():
                root.destroy()
            else:
                root.after(150, _poll_stop)
        root.after(150, _poll_stop)

    root.mainloop()

    return result[0]
