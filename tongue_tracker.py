"""
Detector de língua em tempo real baseado na região interna da boca (landmarks MediaPipe)
+ segmentação cromática HSV/YCrCb com baixa latência (CPU OpenCV/NumPy).
Estima TongueOut, TongueX, TongueY, TongueRoll e a posição visual da ponta da língua.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

import cv2
import numpy as np

# Polígono interno da boca (abertura entre os lábios)
INNER_LIP_INDICES: Tuple[int, ...] = (78, 80, 82, 13, 312, 310, 308, 318, 14, 88)


@dataclass
class TongueState:
    out: float = 0.0
    x: float = 0.0
    y: float = 0.0
    roll: float = 0.0
    tip_px: Optional[Tuple[int, int]] = None


def _clamp(val: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(val)))


def detect_tongue(
    frame_bgr: np.ndarray,
    face_landmarks: Sequence,
    frame_width: int,
    frame_height: int,
    mouth_mar: Optional[float],
    mirrored: bool = True,
) -> TongueState:
    """
    Analisa a cavidade interna da boca (e extensão abaixo do lábio inferior) para
    detectar língua para fora, direção (X, Y) e enrolamento (Roll).
    """
    # Língua para fora exige boca minimamente aberta
    if mouth_mar is None or mouth_mar < 0.13:
        return TongueState()

    total = len(face_landmarks)
    if total < 468:
        return TongueState()

    pts = []
    for idx in INNER_LIP_INDICES:
        lm = face_landmarks[idx]
        px = max(0, min(frame_width - 1, int(lm.x * frame_width)))
        py = max(0, min(frame_height - 1, int(lm.y * frame_height)))
        pts.append((px, py))

    poly = np.array(pts, dtype=np.int32)
    x_min, y_min, w, h = cv2.boundingRect(poly)
    if w < 14 or h < 6:
        return TongueState()

    # Expande levemente para baixo (até o queixo/borda inferior do lábio) para captar língua bem estendida
    pad_x = max(2, int(w * 0.08))
    pad_down = max(4, int(h * 0.65))
    rx1 = max(0, x_min - pad_x)
    ry1 = max(0, y_min)
    rx2 = min(frame_width, x_min + w + pad_x)
    ry2 = min(frame_height, y_min + h + pad_down)

    roi = frame_bgr[ry1:ry2, rx1:rx2]
    if roi.size == 0:
        return TongueState()

    roi_h, roi_w = roi.shape[:2]

    # Máscara da cavidade interna da boca (erodida 1px para não confundir com borda dos lábios)
    local_poly = poly - np.array([[rx1, ry1]], dtype=np.int32)
    inner_mask = np.zeros((roi_h, roi_w), dtype=np.uint8)
    cv2.fillPoly(inner_mask, [local_poly], 255)
    inner_area = int(cv2.countNonZero(inner_mask))
    if inner_area < 24:
        return TongueState()

    # Segmentação cromática da língua (rosa/avermelhado vivo; exclui cavidade escura e dentes brancos)
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    ycrcb = cv2.cvtColor(roi, cv2.COLOR_BGR2YCrCb)

    # Faixas de matiz vermelho/rosa (H em [0..16] ou [162..179]), saturação moderada/alta, brilho acima da cavidade escura
    mask_h1 = cv2.inRange(hsv, np.array([0, 52, 72], dtype=np.uint8), np.array([16, 255, 255], dtype=np.uint8))
    mask_h2 = cv2.inRange(hsv, np.array([162, 52, 72], dtype=np.uint8), np.array([179, 255, 255], dtype=np.uint8))
    hsv_tongue = cv2.bitwise_or(mask_h1, mask_h2)

    # Reforço em YCrCb: Cr alto indica tom rosado/avermelhado de língua (dentes têm Cr ~128)
    cr_channel = ycrcb[:, :, 1]
    cr_mask = cv2.inRange(cr_channel, 142, 230)

    color_mask = cv2.bitwise_and(hsv_tongue, cr_mask)
    tongue_in_mouth = cv2.bitwise_and(color_mask, inner_mask)

    tongue_pixels = int(cv2.countNonZero(tongue_in_mouth))
    ratio = tongue_pixels / float(inner_area)

    # Limiar para evitar falsos positivos quando apenas falando/bocejando
    if ratio < 0.24:
        return TongueState()

    # Encontra o maior contorno contínuo (massa principal da língua)
    contours, _ = cv2.findContours(tongue_in_mouth, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return TongueState()

    largest = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(largest)
    if area < max(16.0, inner_area * 0.16):
        return TongueState()

    moments = cv2.moments(largest)
    if moments["m00"] <= 1e-5:
        return TongueState()

    cx_local = moments["m10"] / moments["m00"]
    cy_local = moments["m01"] / moments["m00"]

    mouth_cx = (x_min - rx1) + (w * 0.5)
    mouth_cy = (y_min - ry1) + (h * 0.5)

    # TongueOut: combina fração preenchida + abertura da boca
    raw_out = (ratio - 0.22) / 0.48
    tongue_out = _clamp(raw_out * min(1.0, mouth_mar / 0.22), 0.0, 1.0)
    if tongue_out < 0.08:
        return TongueState()

    # TongueX / TongueY relativos ao centro da boca (-1.0 a +1.0)
    raw_x = (cx_local - mouth_cx) / max(1.0, w * 0.30)
    raw_y = -(cy_local - mouth_cy) / max(1.0, h * 0.35)
    if not mirrored:
        raw_x = -raw_x

    tongue_x = _clamp(raw_x, -1.0, 1.0)
    tongue_y = _clamp(raw_y, -1.0, 1.0)

    # TongueRoll: língua enrolada fica visivelmente mais estreita que alta
    _, _, tw, th = cv2.boundingRect(largest)
    aspect = tw / max(1.0, float(th))
    tongue_roll = _clamp((0.85 - aspect) / 0.45, 0.0, 1.0) if tongue_out > 0.30 else 0.0

    tip_px = (int(rx1 + cx_local), int(ry1 + cy_local))
    return TongueState(
        out=tongue_out,
        x=tongue_x,
        y=tongue_y,
        roll=tongue_roll,
        tip_px=tip_px,
    )
