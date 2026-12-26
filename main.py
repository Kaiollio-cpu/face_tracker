"""
FaceTracker - Rastreamento facial em tempo real (olhos e boca) com OpenCV e MediaPipe.
Todo o processamento ocorre localmente na máquina do usuário.
"""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision as mp_vision

from launcher import resolve_asset_path, show_launcher
from sounds import play_sound, set_sounds_enabled
from tongue_tracker import TongueState, detect_tongue
from updater import launch_gui_updater, start_update_check_async
from version import APP_VERSION
from vrc_osc import VRChatOSCSender

# Referência global de tempo para manter timestamps monotônicos ao reutilizar o FaceLandmarker
_PROCESS_START_TIME = time.perf_counter()
_LAST_TIMESTAMP_MS = -1

# Caminhos do projeto (compatível com execução via Python e executável portátil PyInstaller)
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
else:
    BASE_DIR = Path(__file__).resolve().parent
    BUNDLE_DIR = BASE_DIR

MODELS_DIR = BASE_DIR / "models"
CAPTURES_DIR = BASE_DIR / "captures"
MODEL_PATH = MODELS_DIR / "face_landmarker.task"
BUNDLED_MODEL_PATH = BUNDLE_DIR / "models" / "face_landmarker.task"
MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)

# Índices oficiais do MediaPipe Face Mesh / Face Landmarker
RIGHT_EYE_CONTOUR: Tuple[int, ...] = (
    33, 7, 163, 144, 145, 153, 154, 155,
    133, 173, 157, 158, 159, 160, 161, 246,
)
LEFT_EYE_CONTOUR: Tuple[int, ...] = (
    263, 249, 390, 373, 374, 380, 381, 382,
    362, 398, 384, 385, 386, 387, 388, 466,
)
# Contorno externo completo da boca (lábio inferior + lábio superior com arco do cupido = 20 pontos)
MOUTH_OUTER_CONTOUR: Tuple[int, ...] = (
    61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291,
    409, 270, 269, 267, 0, 37, 39, 40, 185,
)
# Contorno interno simétrico da boca (lábio superior interno + lábio inferior interno = 10 pontos)
# Total: 30 pontos únicos (sem adicionar pontos além dos 31 anteriores)
MOUTH_INNER_CONTOUR: Tuple[int, ...] = (
    78, 80, 82, 13, 312, 310, 308, 318, 14, 88,
)

# Conjuntos deduplicados para desenho de pontos (evitando sobreposição redundante)
RIGHT_EYE_POINTS: Tuple[int, ...] = tuple(dict.fromkeys(RIGHT_EYE_CONTOUR))
LEFT_EYE_POINTS: Tuple[int, ...] = tuple(dict.fromkeys(LEFT_EYE_CONTOUR))
MOUTH_POINTS: Tuple[int, ...] = tuple(
    dict.fromkeys(MOUTH_OUTER_CONTOUR + MOUTH_INNER_CONTOUR)
)

# Índices oficiais das pupilas e íris (MediaPipe Face Landmarker 478 pontos)
RIGHT_PUPIL_INDEX: int = 468
LEFT_PUPIL_INDEX: int = 473
RIGHT_IRIS_RING: Tuple[int, ...] = (469, 470, 471, 472)
LEFT_IRIS_RING: Tuple[int, ...] = (474, 475, 476, 477)

# Cores (BGR)
COLOR_EYE_POINT = (0, 255, 0)         # Verde
COLOR_EYE_CONTOUR = (0, 210, 0)       # Verde suave
COLOR_PUPIL_POINT = (255, 240, 60)    # Ciano vibrante para pupila
COLOR_IRIS_RING = (220, 190, 40)      # Ciano suave para anel da íris
COLOR_TONGUE_POINT = (220, 80, 255)   # Magenta vibrante para língua
COLOR_MOUTH_POINT = (0, 0, 255)       # Vermelho
COLOR_MOUTH_CONTOUR = (0, 0, 210)     # Vermelho suave
COLOR_TEXT = (255, 255, 255)          # Branco
COLOR_SHADOW = (15, 15, 15)           # Sombra escura
COLOR_STATUS_OK = (120, 255, 120)     # Verde claro
COLOR_STATUS_SEARCH = (0, 215, 255)   # Amarelo

WINDOW_NAME = "FACE TRACKER"
INITIAL_WIDTH = 1280
INITIAL_HEIGHT = 720
PROCESS_MAX_WIDTH = 640  # Reduz carga de inferência mantendo desenho na resolução original


def ensure_directories() -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)


def ensure_model(model_path: Path = MODEL_PATH) -> Path:
    """Garante que o modelo oficial face_landmarker.task exista localmente (ou no bundle portátil)."""
    if model_path.exists() and model_path.stat().st_size > 100_000:
        return model_path
    if BUNDLED_MODEL_PATH.exists() and BUNDLED_MODEL_PATH.stat().st_size > 100_000:
        return BUNDLED_MODEL_PATH

    ensure_directories()
    print(f"[INFO] Modelo facial não encontrado em {model_path}.")
    print(f"[INFO] Baixando modelo oficial de: {MODEL_URL}")
    tmp_path = model_path.with_suffix(".task.tmp")
    try:
        urllib.request.urlretrieve(MODEL_URL, tmp_path)
        if not tmp_path.exists() or tmp_path.stat().st_size < 100_000:
            raise RuntimeError("Arquivo baixado está incompleto ou corrompido.")
        tmp_path.replace(model_path)
        print(f"[OK] Modelo salvo em {model_path} ({model_path.stat().st_size / (1024 * 1024):.2f} MB).")
        return model_path
    except (urllib.error.URLError, OSError, RuntimeError) as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise RuntimeError(
            "Falha ao baixar o modelo oficial 'face_landmarker.task'. "
            "Verifique sua conexão com a internet ou baixe manualmente para "
            f"'{model_path}'. Detalhes: {exc}"
        ) from exc


def create_face_landmarker(model_path: Path, prefer_gpu: bool = False) -> Tuple[mp_vision.FaceLandmarker, str]:
    """Inicializa o FaceLandmarker (XNNPACK CPU por padrão; opcionalmente tenta GPU com fallback para CPU)."""
    if prefer_gpu:
        delegates = [
            ("GPU", mp_python.BaseOptions.Delegate.GPU),
            ("CPU (XNNPACK)", mp_python.BaseOptions.Delegate.CPU),
        ]
    else:
        delegates = [
            ("CPU (XNNPACK)", mp_python.BaseOptions.Delegate.CPU),
        ]
    last_error: Exception | None = None

    for delegate_name, delegate in delegates:
        try:
            base_options = mp_python.BaseOptions(
                model_asset_path=str(model_path),
                delegate=delegate,
            )
            options = mp_vision.FaceLandmarkerOptions(
                base_options=base_options,
                running_mode=mp_vision.RunningMode.VIDEO,
                num_faces=1,
                min_face_detection_confidence=0.5,
                min_face_presence_confidence=0.5,
                min_tracking_confidence=0.5,
                output_face_blendshapes=True,
                output_facial_transformation_matrixes=False,
            )
            landmarker = mp_vision.FaceLandmarker.create_from_options(options)
            return landmarker, delegate_name
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if delegate_name == "GPU":
                continue
            break

    raise RuntimeError(
        f"Não foi possível inicializar o MediaPipe Face Landmarker: {last_error}"
    )


def _is_usable_rgb_frame(frame: np.ndarray) -> bool:
    """Detecta se o frame tem sinal de imagem real (evita câmeras IR do Windows Hello ou tela preta)."""
    if frame is None or frame.size == 0:
        return False
    mean_val = float(np.mean(frame))
    std_val = float(np.std(frame))
    # Câmeras IR inativas / virtuais vazias costumam retornar frames quase totalmente pretos/planos
    return mean_val >= 3.0 or std_val >= 3.0


def _try_open_camera_index(camera_index: int) -> Tuple[cv2.VideoCapture | None, bool]:
    """Tenta abrir um índice específico de câmera. Retorna (cap, has_signal)."""
    backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY] if sys.platform == "win32" else [cv2.CAP_ANY]

    for backend in backends:
        cap = cv2.VideoCapture(camera_index, backend)
        if not cap.isOpened():
            cap.release()
            continue

        # Solicita resolução, baixa latência (buffer=1) e taxa de quadros ideais
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, INITIAL_WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, INITIAL_HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, 60)

        # Lê até 3 frames de aquecimento para validar sinal real
        frame = None
        ret = False
        for _ in range(3):
            ret, frame = cap.read()
            if ret and _is_usable_rgb_frame(frame):
                return cap, True

        if ret and frame is not None and frame.size > 0:
            return cap, False

        cap.release()

    return None, False


def open_webcam(camera_index: int | None = None) -> Tuple[cv2.VideoCapture, int]:
    """Abre a webcam padrão do Windows, ignorando automaticamente câmeras IR/pretas quando houver webcam RGB."""
    if camera_index is not None:
        cap, _ = _try_open_camera_index(camera_index)
        if cap is not None:
            return cap, camera_index
    else:
        fallback_cap: cv2.VideoCapture | None = None
        fallback_idx = 0
        for idx in range(5):
            cap, has_signal = _try_open_camera_index(idx)
            if cap is None:
                continue
            if has_signal:
                if fallback_cap is not None:
                    fallback_cap.release()
                return cap, idx
            if fallback_cap is None:
                fallback_cap = cap
                fallback_idx = idx
            else:
                cap.release()

        if fallback_cap is not None:
            return fallback_cap, fallback_idx

    raise RuntimeError(
        "Não foi possível abrir ou ler a webcam padrão do Windows.\n"
        "Possíveis causas:\n"
        "  - Nenhuma webcam conectada ao computador.\n"
        "  - A câmera está sendo usada por outro aplicativo (Zoom, Teams, OBS, navegador, etc.).\n"
        "  - Permissão de acesso à câmera negada nas Configurações de Privacidade do Windows."
    )


def draw_text_with_shadow(
    image: np.ndarray,
    text: str,
    org: Tuple[int, int],
    font_scale: float = 0.62,
    color: Tuple[int, int, int] = COLOR_TEXT,
    thickness: int = 1,
) -> None:
    """Desenha texto com sombra para alta legibilidade sobre qualquer fundo."""
    font = cv2.FONT_HERSHEY_SIMPLEX
    x, y = org
    cv2.putText(image, text, (x + 2, y + 2), font, font_scale, COLOR_SHADOW, thickness + 2, cv2.LINE_AA)
    cv2.putText(image, text, (x, y), font, font_scale, color, thickness, cv2.LINE_AA)


def extract_validated_region(
    face_landmarks: Sequence,
    indices: Iterable[int],
    frame_width: int,
    frame_height: int,
    min_w: int = 4,
    min_h: int = 2,
) -> Tuple[List[Tuple[int, int]], Tuple[int, int, int, int]] | Tuple[None, None]:
    """
    Valida se TODOS os landmarks da região estão presentes, dentro dos limites
    visíveis da imagem e formam uma caixa delimitadora válida.
    Retorna (pontos, (x_min, y_min, x_max, y_max)) ou (None, None).
    """
    total = len(face_landmarks)
    points: List[Tuple[int, int]] = []
    max_x = frame_width - 1
    max_y = frame_height - 1

    xs: List[int] = []
    ys: List[int] = []

    for idx in indices:
        if not (0 <= idx < total):
            return None, None
        lm = face_landmarks[idx]
        # Exige que o ponto esteja efetivamente dentro do quadro visível
        if lm.x < 0.0 or lm.x > 1.0 or lm.y < 0.0 or lm.y > 1.0:
            return None, None
        px = max(0, min(max_x, int(lm.x * frame_width)))
        py = max(0, min(max_y, int(lm.y * frame_height)))
        points.append((px, py))
        xs.append(px)
        ys.append(py)

    if not points:
        return None, None

    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    if (x_max - x_min) < min_w or (y_max - y_min) < min_h:
        return None, None

    return points, (x_min, y_min, x_max, y_max)


def compute_eye_aspect_ratio(
    face_landmarks: Sequence,
    outer_idx: int,
    inner_idx: int,
    top1_idx: int,
    bot1_idx: int,
    top2_idx: int,
    bot2_idx: int,
    frame_width: int,
    frame_height: int,
) -> float | None:
    """Calcula a razão de abertura do olho (EAR) em pixels para reforçar fechamento 1:1."""
    total = len(face_landmarks)
    for idx in (outer_idx, inner_idx, top1_idx, bot1_idx, top2_idx, bot2_idx):
        if not (0 <= idx < total):
            return None

    def _pt(i: int) -> Tuple[float, float]:
        lm = face_landmarks[i]
        return (lm.x * frame_width, lm.y * frame_height)

    def _dist(a: Tuple[float, float], b: Tuple[float, float]) -> float:
        return float(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5)

    horiz = _dist(_pt(outer_idx), _pt(inner_idx))
    if horiz < 1e-3:
        return None
    vert = (_dist(_pt(top1_idx), _pt(bot1_idx)) + _dist(_pt(top2_idx), _pt(bot2_idx))) * 0.5
    return vert / horiz


def compute_eye_gaze_from_pupil(
    face_landmarks: Sequence,
    outer_idx: int,
    inner_idx: int,
    pupil_idx: int,
    frame_width: int,
    frame_height: int,
    mirrored: bool,
) -> Tuple[float, float] | None:
    """
    Calcula a direção independente do olhar (gaze_x, gaze_y) em [-1.0, +1.0]
    diretamente pela posição física da pupila dentro dos cantos do olho.
    """
    total = len(face_landmarks)
    if not (0 <= outer_idx < total and 0 <= inner_idx < total and 0 <= pupil_idx < total):
        return None

    p_out = face_landmarks[outer_idx]
    p_in = face_landmarks[inner_idx]
    p_pup = face_landmarks[pupil_idx]

    x1, y1 = p_out.x * frame_width, p_out.y * frame_height
    x2, y2 = p_in.x * frame_width, p_in.y * frame_height
    px, py = p_pup.x * frame_width, p_pup.y * frame_height

    eye_w = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
    if eye_w < 4.0:
        return None

    cx = (x1 + x2) * 0.5
    cy = (y1 + y2) * 0.5

    # Normaliza deslocamento horizontal/vertical da pupila relativo à largura do olho
    raw_x = (px - cx) / (eye_w * 0.24)
    raw_y = -(py - cy) / (eye_w * 0.14)

    # No frame não espelhado, olhar para a direita real move a pupila para a esquerda da imagem
    if not mirrored:
        raw_x = -raw_x

    gaze_x = max(-1.0, min(1.0, float(raw_x)))
    gaze_y = max(-1.0, min(1.0, float(raw_y)))
    return (gaze_x, gaze_y)


def compute_mouth_aspect_ratio(
    face_landmarks: Sequence,
    frame_width: int,
    frame_height: int,
) -> float | None:
    """Calcula a razão de abertura interna dos lábios (MAR) usando landmarks 13, 14, 78 e 308."""
    return compute_eye_aspect_ratio(
        face_landmarks,
        outer_idx=78,
        inner_idx=308,
        top1_idx=13,
        bot1_idx=14,
        top2_idx=82,
        bot2_idx=87,
        frame_width=frame_width,
        frame_height=frame_height,
    )


def validate_eyes_and_mouth(
    face_landmarks: Sequence,
    frame_width: int,
    frame_height: int,
) -> Tuple[bool, List[Tuple[int, int]], List[Tuple[int, int]], List[Tuple[int, int]]]:
    """
    Confirma que olho direito, olho esquerdo (separados entre si) e boca
    foram todos rastreados com validade. Caso contrário, retorna não identificado.
    Usa min_h=0 para os olhos para que olhos bem fechados continuem rastreados!
    """
    right_eye_pts, r_box = extract_validated_region(
        face_landmarks, RIGHT_EYE_POINTS, frame_width, frame_height, min_w=4, min_h=0
    )
    left_eye_pts, l_box = extract_validated_region(
        face_landmarks, LEFT_EYE_POINTS, frame_width, frame_height, min_w=4, min_h=0
    )
    mouth_pts, m_box = extract_validated_region(
        face_landmarks, MOUTH_POINTS, frame_width, frame_height, min_w=6, min_h=2
    )

    if right_eye_pts is None or left_eye_pts is None or mouth_pts is None:
        return False, [], [], []

    assert r_box is not None and l_box is not None and m_box is not None
    rx1, ry1, rx2, ry2 = r_box
    lx1, ly1, lx2, ly2 = l_box
    mx1, my1, mx2, my2 = m_box

    # Verifica se os dois olhos estão claramente separados (sem sobreposição horizontal)
    eyes_non_overlapping = (rx2 < lx1) or (lx2 < rx1)
    r_cx, r_cy = (rx1 + rx2) * 0.5, (ry1 + ry2) * 0.5
    l_cx, l_cy = (lx1 + lx2) * 0.5, (ly1 + ly2) * 0.5
    avg_eye_w = ((rx2 - rx1) + (lx2 - lx1)) * 0.5
    eye_center_dist = abs(l_cx - r_cx)
    eyes_separated = eyes_non_overlapping and (eye_center_dist > avg_eye_w * 0.8)

    # Verifica coerência anatômica básica: boca posicionada abaixo da linha dos olhos
    eyes_cy = (r_cy + l_cy) * 0.5
    mouth_cy = (my1 + my2) * 0.5
    mouth_below_eyes = mouth_cy > eyes_cy

    if not (eyes_separated and mouth_below_eyes):
        return False, [], [], []

    return True, right_eye_pts, left_eye_pts, mouth_pts


def landmarks_to_pixels(
    face_landmarks: Sequence,
    indices: Iterable[int],
    frame_width: int,
    frame_height: int,
) -> List[Tuple[int, int]]:
    """Converte landmarks normalizados em coordenadas reais da imagem."""
    points: List[Tuple[int, int]] = []
    max_x = frame_width - 1
    max_y = frame_height - 1
    total = len(face_landmarks)

    for idx in indices:
        if 0 <= idx < total:
            lm = face_landmarks[idx]
            pixel_x = max(0, min(max_x, int(lm.x * frame_width)))
            pixel_y = max(0, min(max_y, int(lm.y * frame_height)))
            points.append((pixel_x, pixel_y))
    return points


def draw_contour(
    frame: np.ndarray,
    points: Sequence[Tuple[int, int]],
    color: Tuple[int, int, int],
    thickness: int = 1,
) -> None:
    if len(points) >= 2:
        pts = np.array(points, dtype=np.int32).reshape((-1, 1, 2))
        cv2.polylines(frame, [pts], isClosed=True, color=color, thickness=thickness, lineType=cv2.LINE_AA)


def draw_points(
    frame: np.ndarray,
    points: Sequence[Tuple[int, int]],
    color: Tuple[int, int, int],
    radius: int = 3,
) -> None:
    for px, py in points:
        cv2.circle(frame, (px, py), radius, color, -1, lineType=cv2.LINE_AA)


def _apply_opencv_window_icon(window_name: str) -> None:
    """Aplica o ícone minimalista assets/icon.ico na janela do OpenCV no Windows."""
    if sys.platform != "win32":
        return
    icon_path = resolve_asset_path("assets/icon.ico")
    if icon_path is None:
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, window_name)
        if not hwnd:
            return
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        hicon_small = user32.LoadImageW(0, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        hicon_big = user32.LoadImageW(0, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
    except Exception:  # noqa: BLE001
        pass


def _draw_rounded_rect(
    image: np.ndarray,
    pt1: Tuple[int, int],
    pt2: Tuple[int, int],
    color: Tuple[int, int, int],
    radius: int = 10,
    alpha: float = 0.55,
) -> None:
    """Desenha um card/pílula minimalista translúcido com cantos suavemente arredondados."""
    x1, y1 = pt1
    x2, y2 = pt2
    r = max(1, min(radius, (x2 - x1) // 2, (y2 - y1) // 2))

    overlay = image.copy()
    cv2.rectangle(overlay, (x1 + r, y1), (x2 - r, y2), color, -1)
    cv2.rectangle(overlay, (x1, y1 + r), (x2, y2 - r), color, -1)
    cv2.circle(overlay, (x1 + r, y1 + r), r, color, -1, cv2.LINE_AA)
    cv2.circle(overlay, (x2 - r, y1 + r), r, color, -1, cv2.LINE_AA)
    cv2.circle(overlay, (x1 + r, y2 - r), r, color, -1, cv2.LINE_AA)
    cv2.circle(overlay, (x2 - r, y2 - r), r, color, -1, cv2.LINE_AA)
    cv2.addWeighted(overlay, alpha, image, 1.0 - alpha, 0, image)


def draw_hud(
    frame: np.ndarray,
    face_detected: bool,
    fps: float,
    left_eye_count: int,
    right_eye_count: int,
    mouth_count: int,
    mirror: bool,
    show_landmarks: bool,
    show_contours: bool,
    osc_enabled: bool,
    osc_target: str,
    avatar_name: str,
    anim_time: float = 0.0,
    toast_message: str | None = None,
    toast_alpha: float = 1.0,
    flash_alpha: float = 0.0,
) -> None:
    """Desenha um HUD minimalista com pílulas translúcidas e animações sutis."""
    h, w = frame.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX

    # Flash suave ao tirar captura de tela (tecla S)
    if flash_alpha > 0.01:
        white_layer = np.full_like(frame, 255)
        cv2.addWeighted(white_layer, min(0.45, flash_alpha), frame, 1.0 - min(0.45, flash_alpha), 0, frame)

    # Pílula superior esquerda (status pulsante + FPS + OSC/Avatar)
    status_color = (129, 185, 16) if face_detected else (0, 200, 255)  # Esmeralda / Âmbar (BGR)
    status_label = "Ativo" if face_detected else "Procurando rosto..."
    short_avatar = avatar_name if len(avatar_name) <= 22 else (avatar_name[:19] + "...")
    line1 = f"FACE TRACKER  v{APP_VERSION}   |   {int(round(fps))} FPS"
    line2 = f"{status_label}   ·   OSC {'ON' if osc_enabled else 'OFF'} ({short_avatar})"

    (w1, _), _ = cv2.getTextSize(line1, font, 0.50, 1)
    (w2, _), _ = cv2.getTextSize(line2, font, 0.44, 1)
    pill_w = max(w1, w2) + 48
    pill_h = 58
    _draw_rounded_rect(frame, (16, 16), (16 + pill_w, 16 + pill_h), (15, 17, 22), radius=12, alpha=0.62)

    # Animação de pulso suave no indicador de status
    pulse = (math.sin(anim_time * 4.5) + 1.0) * 0.5
    ring_r = int(round(6 + pulse * 4))
    cv2.circle(frame, (34, 45), ring_r, status_color, 1, cv2.LINE_AA)
    cv2.circle(frame, (34, 45), 4, status_color, -1, cv2.LINE_AA)

    cv2.putText(frame, line1, (50, 39), font, 0.50, (243, 244, 246), 1, cv2.LINE_AA)
    cv2.putText(frame, line2, (50, 60), font, 0.44, (175, 182, 195), 1, cv2.LINE_AA)

    # Contagem discreta no canto superior direito apenas quando rastreando
    if face_detected:
        pts_text = f"Olhos {left_eye_count}+{right_eye_count} · Boca {mouth_count}"
        (pw, _), _ = cv2.getTextSize(pts_text, font, 0.44, 1)
        _draw_rounded_rect(frame, (w - pw - 40, 16), (w - 16, 48), (15, 17, 22), radius=10, alpha=0.55)
        cv2.putText(frame, pts_text, (w - pw - 28, 37), font, 0.44, (200, 208, 218), 1, cv2.LINE_AA)

    # Aviso central discreto quando não houver rosto visível
    if not face_detected:
        msg = "Procurando rosto..."
        (mw, _), _ = cv2.getTextSize(msg, font, 0.65, 1)
        cx = (w - mw) // 2
        cy = h // 2
        _draw_rounded_rect(frame, (cx - 20, cy - 26), (cx + mw + 20, cy + 12), (15, 17, 22), radius=12, alpha=0.62)
        cv2.putText(frame, msg, (cx, cy), font, 0.65, (243, 244, 246), 1, cv2.LINE_AA)

    # Mensagem temporária com fade-out suave
    if toast_message and toast_alpha > 0.05:
        (tw, _), _ = cv2.getTextSize(toast_message, font, 0.50, 1)
        tx = (w - tw) // 2
        ty = h - 68
        _draw_rounded_rect(
            frame,
            (tx - 16, ty - 22),
            (tx + tw + 16, ty + 10),
            (15, 17, 22),
            radius=10,
            alpha=0.72 * toast_alpha,
        )
        cv2.putText(frame, toast_message, (tx, ty), font, 0.50, (129, 230, 160), 1, cv2.LINE_AA)

    # Pílula flutuante minimalista no rodapé
    footer_text = "Q/ESC Menu  ·  M Espelho  ·  L Pontos  ·  C Linhas  ·  O OSC  ·  S Foto"
    (fw, _), _ = cv2.getTextSize(footer_text, font, 0.45, 1)
    fx = max(16, (w - fw) // 2)
    fy = h - 22
    _draw_rounded_rect(frame, (fx - 18, fy - 20), (fx + fw + 18, fy + 10), (15, 17, 22), radius=10, alpha=0.58)
    cv2.putText(frame, footer_text, (fx, fy), font, 0.45, (205, 210, 220), 1, cv2.LINE_AA)


def save_capture(frame: np.ndarray) -> Path:
    ensure_directories()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    output_path = CAPTURES_DIR / f"capture_{timestamp}.png"
    cv2.imwrite(str(output_path), frame)
    return output_path


def _show_error_popup_if_gui(message: str, headless: bool) -> None:
    print(f"[ERRO] {message}", file=sys.stderr)
    if not headless and sys.platform == "win32" and getattr(sys, "frozen", False):
        ctypes.windll.user32.MessageBoxW(0, message, f"Erro - FaceTracker v{APP_VERSION}", 0x10 | 0x40000)


def run_app(
    camera_index: int | None = None,
    validate_seconds: float | None = None,
    headless: bool = False,
    prefer_gpu: bool = False,
    osc_enabled: bool = True,
    osc_ip: str = "127.0.0.1",
    osc_port: int = 9000,
    check_updates: bool = True,
    initial_mirror: bool = True,
    external_stop_event: threading.Event | None = None,
    shared_landmarker: mp_vision.FaceLandmarker | None = None,
    shared_delegate_name: str | None = None,
    shared_osc_sender: VRChatOSCSender | None = None,
) -> int:
    global _LAST_TIMESTAMP_MS
    ensure_directories()

    update_stop_event = external_stop_event or threading.Event()
    pending_update_script: List[Path] = []

    def _on_update_restart(ps1_path: Path) -> None:
        pending_update_script.append(ps1_path)
        update_stop_event.set()

    if check_updates and validate_seconds is None and external_stop_event is None:
        start_update_check_async(BASE_DIR, _on_update_restart)

    owns_landmarker = shared_landmarker is None
    if shared_landmarker is not None:
        landmarker = shared_landmarker
        delegate_name = shared_delegate_name or "CPU (XNNPACK)"
    else:
        try:
            model_path = ensure_model()
        except RuntimeError as exc:
            _show_error_popup_if_gui(str(exc), headless)
            return 1

        try:
            landmarker, delegate_name = create_face_landmarker(model_path, prefer_gpu=prefer_gpu)
        except RuntimeError as exc:
            _show_error_popup_if_gui(str(exc), headless)
            return 1

    cap: cv2.VideoCapture | None = None
    try:
        cap, active_camera_idx = open_webcam(camera_index)
    except RuntimeError as exc:
        if owns_landmarker:
            landmarker.close()
        _show_error_popup_if_gui(str(exc), headless)
        return 1

    osc_sender = shared_osc_sender or VRChatOSCSender(ip=osc_ip, port=osc_port)
    osc_target = f"{osc_ip}:{osc_port}"

    actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    actual_fps = cap.get(cv2.CAP_PROP_FPS)
    print(
        f"[OK] FaceTracker iniciado | Delegate: {delegate_name} | "
        f"Câmera #{active_camera_idx}: {actual_w}x{actual_h} @ {actual_fps:.1f} FPS (reportado) | "
        f"VRChat OSC: {'ON' if osc_enabled else 'OFF'} ({osc_target})"
    )

    if not headless:
        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(WINDOW_NAME, INITIAL_WIDTH, INITIAL_HEIGHT)
        _apply_opencv_window_icon(WINDOW_NAME)

    mirror = initial_mirror
    show_landmarks = True
    show_contours = True

    fps_smoothed = 0.0
    prev_time = time.perf_counter()
    start_time = prev_time
    frame_count = 0
    detected_frames = 0
    consecutive_read_failures = 0

    was_detected = False
    last_detect_sound_time = 0.0
    toast_message: str | None = None
    toast_until = 0.0
    flash_until = 0.0

    try:
        while not update_stop_event.is_set():
            ret, frame = cap.read()
            if not ret or frame is None:
                consecutive_read_failures += 1
                if consecutive_read_failures >= 30:
                    print(
                        "[ERRO] Conexão com a webcam perdida inesperadamente.",
                        file=sys.stderr,
                    )
                    return 1
                continue
            consecutive_read_failures = 0

            if mirror:
                frame = cv2.flip(frame, 1)

            frame_h, frame_w = frame.shape[:2]

            # Reduz resolução apenas para inferência se necessário; desenha na resolução original
            if frame_w > PROCESS_MAX_WIDTH:
                scale = PROCESS_MAX_WIDTH / float(frame_w)
                infer_w = PROCESS_MAX_WIDTH
                infer_h = max(1, int(frame_h * scale))
                infer_frame = cv2.resize(frame, (infer_w, infer_h), interpolation=cv2.INTER_LINEAR)
            else:
                infer_frame = frame

            rgb_frame = cv2.cvtColor(infer_frame, cv2.COLOR_BGR2RGB)
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)

            now = time.perf_counter()
            timestamp_ms = int((now - _PROCESS_START_TIME) * 1000)
            if timestamp_ms <= _LAST_TIMESTAMP_MS:
                timestamp_ms = _LAST_TIMESTAMP_MS + 1
            _LAST_TIMESTAMP_MS = timestamp_ms

            result = landmarker.detect_for_video(mp_image, timestamp_ms)

            face_detected = False
            left_eye_count = 0
            right_eye_count = 0
            mouth_count = 0

            if result.face_landmarks:
                face_lms = result.face_landmarks[0]
                is_valid, right_eye_pts, left_eye_pts, mouth_pts = validate_eyes_and_mouth(
                    face_lms, frame_w, frame_h
                )

                if is_valid:
                    face_detected = True
                    detected_frames += 1
                    right_eye_count = len(right_eye_pts)
                    left_eye_count = len(left_eye_pts)
                    mouth_count = len(mouth_pts)

                    mouth_mar = compute_mouth_aspect_ratio(face_lms, frame_w, frame_h)
                    tongue_state = detect_tongue(
                        frame, face_lms, frame_w, frame_h, mouth_mar=mouth_mar, mirrored=mirror
                    )

                    if osc_enabled and result.face_blendshapes:
                        right_ear = compute_eye_aspect_ratio(
                            face_lms, 33, 133, 159, 145, 158, 153, frame_w, frame_h
                        )
                        left_ear = compute_eye_aspect_ratio(
                            face_lms, 362, 263, 386, 374, 385, 380, frame_w, frame_h
                        )
                        right_pupil_gaze = compute_eye_gaze_from_pupil(
                            face_lms, 33, 133, RIGHT_PUPIL_INDEX, frame_w, frame_h, mirrored=mirror
                        )
                        left_pupil_gaze = compute_eye_gaze_from_pupil(
                            face_lms, 362, 263, LEFT_PUPIL_INDEX, frame_w, frame_h, mirrored=mirror
                        )
                        osc_sender.send_blendshapes(
                            result.face_blendshapes[0],
                            mirrored=mirror,
                            left_ear=left_ear,
                            right_ear=right_ear,
                            mouth_mar=mouth_mar,
                            left_gaze=left_pupil_gaze,
                            right_gaze=right_pupil_gaze,
                            tongue=tongue_state,
                        )

                    if show_contours:
                        draw_contour(
                            frame,
                            landmarks_to_pixels(face_lms, RIGHT_EYE_CONTOUR, frame_w, frame_h),
                            COLOR_EYE_CONTOUR,
                            thickness=1,
                        )
                        draw_contour(
                            frame,
                            landmarks_to_pixels(face_lms, LEFT_EYE_CONTOUR, frame_w, frame_h),
                            COLOR_EYE_CONTOUR,
                            thickness=1,
                        )
                        draw_contour(
                            frame,
                            landmarks_to_pixels(face_lms, MOUTH_OUTER_CONTOUR, frame_w, frame_h),
                            COLOR_MOUTH_CONTOUR,
                            thickness=1,
                        )
                        draw_contour(
                            frame,
                            landmarks_to_pixels(face_lms, MOUTH_INNER_CONTOUR, frame_w, frame_h),
                            COLOR_MOUTH_CONTOUR,
                            thickness=1,
                        )

                    if show_landmarks:
                        point_radius = max(2, min(4, frame_w // 320))
                        draw_points(frame, right_eye_pts, COLOR_EYE_POINT, radius=point_radius)
                        draw_points(frame, left_eye_pts, COLOR_EYE_POINT, radius=point_radius)
                        draw_points(frame, mouth_pts, COLOR_MOUTH_POINT, radius=point_radius)

                        # Desenha pontos das pupilas (468 e 473) e anel da íris de forma independente
                        for pupil_idx, iris_ring in (
                            (RIGHT_PUPIL_INDEX, RIGHT_IRIS_RING),
                            (LEFT_PUPIL_INDEX, LEFT_IRIS_RING),
                        ):
                            pupil_pt = landmarks_to_pixels(face_lms, (pupil_idx,), frame_w, frame_h)
                            iris_pts = landmarks_to_pixels(face_lms, iris_ring, frame_w, frame_h)
                            if iris_pts:
                                draw_points(frame, iris_pts, COLOR_IRIS_RING, radius=max(1, point_radius - 1))
                            if pupil_pt:
                                px, py = pupil_pt[0]
                                cv2.circle(frame, (px, py), point_radius + 2, COLOR_IRIS_RING, 1, cv2.LINE_AA)
                                cv2.circle(frame, (px, py), point_radius, COLOR_PUPIL_POINT, -1, cv2.LINE_AA)

                        # Desenha indicador da língua quando detectada para fora
                        if tongue_state.out >= 0.20 and tongue_state.tip_px is not None:
                            tx, ty = tongue_state.tip_px
                            cv2.circle(frame, (tx, ty), point_radius + 4, COLOR_TONGUE_POINT, 1, cv2.LINE_AA)
                            cv2.circle(frame, (tx, ty), point_radius + 1, COLOR_TONGUE_POINT, -1, cv2.LINE_AA)

            # Cálculo de FPS real em tempo real
            frame_end = time.perf_counter()
            dt = frame_end - prev_time
            prev_time = frame_end
            if dt > 0:
                instant_fps = 1.0 / dt
                fps_smoothed = instant_fps if fps_smoothed == 0.0 else (0.85 * fps_smoothed + 0.15 * instant_fps)

            frame_count += 1

            if face_detected and not was_detected and (frame_end - last_detect_sound_time) >= 4.0:
                if not headless:
                    play_sound("detected")
                last_detect_sound_time = frame_end
            was_detected = face_detected

            active_toast = toast_message if frame_end < toast_until else None
            toast_rem = max(0.0, toast_until - frame_end)
            toast_alpha = min(1.0, toast_rem / 0.45) if active_toast else 0.0
            flash_alpha = max(0.0, (flash_until - frame_end) / 0.14) if frame_end < flash_until else 0.0

            draw_hud(
                frame=frame,
                face_detected=face_detected,
                fps=fps_smoothed,
                left_eye_count=left_eye_count,
                right_eye_count=right_eye_count,
                mouth_count=mouth_count,
                mirror=mirror,
                show_landmarks=show_landmarks,
                show_contours=show_contours,
                osc_enabled=osc_enabled,
                osc_target=osc_target,
                avatar_name=osc_sender.active_avatar_name,
                anim_time=frame_end - start_time,
                toast_message=active_toast,
                toast_alpha=toast_alpha,
                flash_alpha=flash_alpha,
            )

            if not headless:
                cv2.imshow(WINDOW_NAME, frame)
                key = cv2.waitKey(1) & 0xFF

                if key in (27, ord("q"), ord("Q")):
                    play_sound("back")
                    break
                elif key in (ord("m"), ord("M")):
                    mirror = not mirror
                    play_sound("click")
                    toast_message = f"Espelho: {'ON' if mirror else 'OFF'}"
                    toast_until = time.perf_counter() + 1.4
                elif key in (ord("l"), ord("L")):
                    show_landmarks = not show_landmarks
                    play_sound("click")
                    toast_message = f"Pontos: {'ON' if show_landmarks else 'OFF'}"
                    toast_until = time.perf_counter() + 1.4
                elif key in (ord("c"), ord("C")):
                    show_contours = not show_contours
                    play_sound("click")
                    toast_message = f"Contornos: {'ON' if show_contours else 'OFF'}"
                    toast_until = time.perf_counter() + 1.4
                elif key in (ord("o"), ord("O")):
                    osc_enabled = not osc_enabled
                    play_sound("click")
                    toast_message = f"VRChat OSC: {'ON' if osc_enabled else 'OFF'}"
                    toast_until = time.perf_counter() + 1.8
                elif key in (ord("s"), ord("S")):
                    saved_path = save_capture(frame)
                    play_sound("shutter")
                    flash_until = time.perf_counter() + 0.14
                    toast_message = f"Captura salva: {saved_path.name}"
                    toast_until = time.perf_counter() + 2.2
                    print(f"[INFO] Captura salva em: {saved_path}")

                # Encerra se o usuário fechou a janela no botão X
                if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
                    play_sound("back")
                    break

            if validate_seconds is not None and (frame_end - start_time) >= validate_seconds:
                elapsed = frame_end - start_time
                avg_fps = frame_count / elapsed if elapsed > 0 else 0.0
                print(
                    f"[VALIDAÇÃO] Frames: {frame_count} | Tempo: {elapsed:.2f}s | "
                    f"FPS médio: {avg_fps:.1f} | FPS final: {fps_smoothed:.1f} | "
                    f"Rosto detectado em {detected_frames}/{frame_count} frames | "
                    f"Pacotes OSC enviados: {osc_sender.packets_sent}"
                )
                break

    except KeyboardInterrupt:
        print("\n[INFO] Encerrado pelo usuário (Ctrl+C).")
    except Exception as exc:  # noqa: BLE001
        print(f"[ERRO] Erro inesperado durante a execução: {exc}", file=sys.stderr)
        return 1
    finally:
        if cap is not None:
            cap.release()
        if owns_landmarker:
            landmarker.close()
        if shared_osc_sender is None:
            osc_sender.close()
        if not headless:
            cv2.destroyAllWindows()

    if pending_update_script:
        print("[UPDATER] Abrindo interface de atualização...")
        launch_gui_updater(pending_update_script[0])
        return 42

    if external_stop_event is not None and external_stop_event.is_set():
        return 42

    print("[INFO] Recursos liberados com sucesso. Até logo!")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FaceTracker - Rastreamento facial em tempo real.")
    parser.add_argument(
        "--camera",
        type=int,
        default=None,
        help="Índice da webcam (padrão: detecção automática da webcam RGB do Windows).",
    )
    parser.add_argument(
        "--validate-seconds",
        type=float,
        default=None,
        help="Executa por N segundos para validação automatizada e encerra.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Executa sem abrir janela gráfica (útil para validação em ambiente sem display).",
    )
    parser.add_argument(
        "--gpu",
        action="store_true",
        help="Tenta utilizar aceleração por GPU (WebGPU) com fallback automático para CPU.",
    )
    parser.add_argument(
        "--osc-ip",
        type=str,
        default="127.0.0.1",
        help="Endereço IP de destino do VRChat OSC (padrão: 127.0.0.1).",
    )
    parser.add_argument(
        "--osc-port",
        type=int,
        default=9000,
        help="Porta UDP de destino do VRChat OSC (padrão: 9000).",
    )
    parser.add_argument(
        "--no-osc",
        action="store_true",
        help="Inicia com o envio VRChat OSC desativado (pode ser ligado com a tecla O).",
    )
    parser.add_argument(
        "--no-update-check",
        action="store_true",
        help="Desativa a verificação automática de atualizações no GitHub ao iniciar.",
    )
    parser.add_argument(
        "--no-menu",
        action="store_true",
        help="Pula o menu inicial de seleção de câmera e inicia o rastreamento direto.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    # Modo direto (CLI/validação/headless ou quando --camera / --no-menu foi informado)
    if args.no_menu or args.headless or args.validate_seconds is not None or args.camera is not None:
        return run_app(
            camera_index=args.camera,
            validate_seconds=args.validate_seconds,
            headless=args.headless,
            prefer_gpu=args.gpu,
            osc_enabled=not args.no_osc,
            osc_ip=args.osc_ip,
            osc_port=args.osc_port,
            check_updates=not args.no_update_check,
        )

    # Fluxo padrão com menu minimalista de seleção de câmera + verificação de update já no menu
    app_stop_event = threading.Event()
    pending_updater_script: List[Path] = []

    def _on_global_update_restart(ps1_path: Path) -> None:
        pending_updater_script.append(ps1_path)
        app_stop_event.set()

    if not args.no_update_check:
        start_update_check_async(BASE_DIR, _on_global_update_restart)

    last_mirror = True
    last_osc = not args.no_osc
    last_sounds = True
    last_camera: int | None = None

    # Pré-carrega o FaceLandmarker e OSC uma única vez para trocas de janela instantâneas
    shared_landmarker: mp_vision.FaceLandmarker | None = None
    shared_delegate_name: str | None = None
    shared_osc_sender = VRChatOSCSender(ip=args.osc_ip, port=args.osc_port)

    try:
        model_path = ensure_model()
        shared_landmarker, shared_delegate_name = create_face_landmarker(model_path, prefer_gpu=args.gpu)
    except RuntimeError:
        shared_landmarker = None

    try:
        while not app_stop_event.is_set():
            cfg = show_launcher(
                initial_mirror=last_mirror,
                initial_osc=last_osc,
                initial_sounds=last_sounds,
                initial_camera=last_camera,
                stop_event=app_stop_event,
            )
            if cfg is None or app_stop_event.is_set():
                break

            last_mirror = cfg.mirror
            last_osc = cfg.osc_enabled
            last_sounds = cfg.sounds_enabled
            last_camera = cfg.camera_index
            set_sounds_enabled(cfg.sounds_enabled)

            exit_code = run_app(
                camera_index=cfg.camera_index,
                validate_seconds=None,
                headless=False,
                prefer_gpu=args.gpu,
                osc_enabled=cfg.osc_enabled,
                osc_ip=args.osc_ip,
                osc_port=args.osc_port,
                check_updates=False,
                initial_mirror=cfg.mirror,
                external_stop_event=app_stop_event,
                shared_landmarker=shared_landmarker,
                shared_delegate_name=shared_delegate_name,
                shared_osc_sender=shared_osc_sender,
            )
            if exit_code == 42 or app_stop_event.is_set():
                break
            if exit_code != 0:
                # Permite ao usuário escolher outra câmera no menu se a selecionada falhar
                continue
    finally:
        if shared_landmarker is not None:
            shared_landmarker.close()
        shared_osc_sender.close()

    if pending_updater_script:
        launch_gui_updater(pending_updater_script[0])

    return 0


if __name__ == "__main__":
    sys.exit(main())
