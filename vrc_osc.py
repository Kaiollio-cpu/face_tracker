"""
Ponte OSC (Open Sound Control) adaptativa para VRChat.
- Calibração precisa 0.0 -> 1.0 para fechamento dos olhos (Blendshapes + EAR).
- Envio nativo de Eye Tracking do VRChat (/tracking/eye/EyesClosedAmount e LeftRightPitchYaw),
  compatível com praticamente qualquer avatar humanoide do VRChat.
- Detecção automática do avatar equipado via pasta OSC do VRChat para adaptar
  parâmetros VRCFT v2 (Unified Expressions), VRCFT v1 e parâmetros de Blink customizados.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from pythonosc.udp_client import SimpleUDPClient


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _remap(value: float, in_min: float, in_max: float) -> float:
    if in_max <= in_min:
        return 0.0
    return _clamp((value - in_min) / (in_max - in_min), 0.0, 1.0)


class AvatarOSCProfile:
    """Parâmetros OSC detectados automaticamente para o avatar equipado no VRChat."""

    def __init__(self, avatar_name: str = "Padrão VRChat") -> None:
        self.avatar_name = avatar_name
        self.input_params: Dict[str, str] = {}  # address -> type ("Float", "Bool", "Int")
        self.custom_blink_params: List[Tuple[str, str]] = []
        self.has_ft_v2: bool = False
        self.has_ft_v1: bool = False

    @classmethod
    def from_json_file(cls, json_path: Path) -> "AvatarOSCProfile":
        data = json.loads(json_path.read_text(encoding="utf-8-sig"))
        profile = cls(avatar_name=str(data.get("name") or json_path.stem))

        for param in data.get("parameters", []):
            inp = param.get("input")
            if not isinstance(inp, dict):
                continue
            addr = inp.get("address")
            ptype = inp.get("type", "Float")
            if not addr:
                continue
            profile.input_params[addr] = ptype

            if "/FT/v2/" in addr:
                profile.has_ft_v2 = True
            if addr in (
                "/avatar/parameters/LeftEyeLid",
                "/avatar/parameters/RightEyeLid",
                "/avatar/parameters/LeftEyeLidExpandedSqueeze",
                "/avatar/parameters/RightEyeLidExpandedSqueeze",
                "/avatar/parameters/EyesClosedAmount",
            ):
                profile.has_ft_v1 = True

            # Detecta parâmetros simples de piscar/fechar olhos em avatares comuns
            # (ignora drivers internos, multiplicadores, overrides e toggles de configuração)
            lower_addr = addr.lower()
            name_tail = lower_addr.rsplit("/", 1)[-1]
            is_driver_or_cfg = any(
                bad in lower_addr
                for bad in ("driver", "multiplier", "double", "active", "toggle", "lock", "disable", "enable", "override")
            )
            if not is_driver_or_cfg and re.fullmatch(
                r"(blink|eye_?close[d]?|eyes_?close[d]?|close_?eyes?)", name_tail
            ):
                if ptype in ("Bool", "Float"):
                    profile.custom_blink_params.append((addr, ptype))

        return profile


class VRChatOSCSender:
    """Converte blendshapes + geometria dos olhos e envia via OSC adaptado ao avatar do VRChat."""

    def __init__(
        self,
        ip: str = "127.0.0.1",
        port: int = 9000,
        smoothing: float = 0.30,
        eye_smoothing: float = 0.12,
        change_threshold: float = 0.008,
    ) -> None:
        self.ip = ip
        self.port = port
        self.smoothing = _clamp(smoothing, 0.0, 0.90)
        self.eye_smoothing = _clamp(eye_smoothing, 0.0, 0.70)
        self.change_threshold = max(0.0, change_threshold)
        self.client = SimpleUDPClient(ip, port)

        self._smoothed: Dict[str, float] = {}
        self._last_sent: Dict[str, float] = {}
        self._last_bool_sent: Dict[str, bool] = {}
        self.packets_sent = 0

        # Auto-detecção do avatar equipado no VRChat (lendo a pasta OSC do Windows)
        self._osc_root = Path(os.environ.get("USERPROFILE", "")) / "AppData" / "LocalLow" / "VRChat" / "VRChat" / "OSC"
        self._last_avatar_scan = 0.0
        self._last_avatar_file: Optional[Path] = None
        self._last_avatar_mtime: float = 0.0
        self.profile = AvatarOSCProfile()
        self.refresh_avatar_profile(force=True)

    @property
    def active_avatar_name(self) -> str:
        return self.profile.avatar_name

    def refresh_avatar_profile(self, force: bool = False) -> None:
        """Verifica periodicamente o avatar mais recente na pasta OSC do VRChat."""
        now = time.perf_counter()
        if not force and (now - self._last_avatar_scan) < 2.5:
            return
        self._last_avatar_scan = now

        if not self._osc_root.exists():
            return

        newest_file: Optional[Path] = None
        newest_mtime = 0.0
        try:
            for json_file in self._osc_root.glob("*/Avatars/*.json"):
                mtime = json_file.stat().st_mtime
                if mtime > newest_mtime:
                    newest_mtime = mtime
                    newest_file = json_file
        except OSError:
            return

        if newest_file is None:
            return

        if newest_file != self._last_avatar_file or newest_mtime != self._last_avatar_mtime:
            try:
                self.profile = AvatarOSCProfile.from_json_file(newest_file)
                self._last_avatar_file = newest_file
                self._last_avatar_mtime = newest_mtime
                self._last_sent.clear()
                self._last_bool_sent.clear()
                print(
                    f"[OSC] Avatar detectado: '{self.profile.avatar_name}' | "
                    f"FT v2: {'SIM' if self.profile.has_ft_v2 else 'NÃO'} | "
                    f"FT v1: {'SIM' if self.profile.has_ft_v1 else 'NÃO'} | "
                    f"Blink custom: {len(self.profile.custom_blink_params)}"
                )
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _calibrate_eye_closure(raw_blink: float, ear: Optional[float] = None) -> float:
        """
        Calibra fechamento do olho para garantir 0.0 (olho aberto) e 1.0 (olho fechado):
        - MediaPipe eyeBlink costuma variar de ~0.16 (aberto) até ~0.58 (fechado).
        - EAR (Eye Aspect Ratio) reforça o fechamento completo quando a pálpebra fecha.
        """
        blink_cal = _remap(raw_blink, 0.17, 0.56)
        # Curva suave que deixa piscadas mais firmes sem ruído quando aberto
        blink_cal = _clamp(blink_cal ** 0.85, 0.0, 1.0)

        if ear is not None:
            # EAR típico: aberto ~0.26+, fechado <= 0.14
            ear_closed = _remap(0.24 - ear, 0.0, 0.10)
            combined = max(blink_cal, ear_closed)
        else:
            combined = blink_cal

        # Snap limpo nas extremidades para ficar idêntico (0.0 aberto, 1.0 fechado)
        if combined < 0.06:
            return 0.0
        if combined > 0.88:
            return 1.0
        return combined

    @staticmethod
    def _calibrate_jaw_open(raw_jaw: float, mar: Optional[float] = None) -> float:
        """Calibra abertura da boca/mandíbula combinando MediaPipe jawOpen + MAR geométrico."""
        jaw_cal = _remap(raw_jaw, 0.03, 0.65)
        if mar is not None:
            # MAR interno: boca fechada <= 0.04, bem aberta >= 0.45
            mar_cal = _remap(mar, 0.05, 0.48)
            combined = max(jaw_cal, mar_cal)
        else:
            combined = jaw_cal
        return 0.0 if combined < 0.03 else _clamp(combined, 0.0, 1.0)

    def _get(self, scores: Dict[str, float], name: str) -> float:
        return float(scores.get(name, 0.0))

    def _map_blendshapes(
        self,
        scores: Dict[str, float],
        mirrored: bool,
        left_ear: Optional[float] = None,
        right_ear: Optional[float] = None,
        mouth_mar: Optional[float] = None,
        left_gaze: Optional[Tuple[float, float]] = None,
        right_gaze: Optional[Tuple[float, float]] = None,
    ) -> Dict[str, float]:
        g = lambda k: self._get(scores, k)

        if mirrored:
            l_blink_raw, r_blink_raw = g("eyeBlinkRight"), g("eyeBlinkLeft")
            l_wide, r_wide = g("eyeWideRight"), g("eyeWideLeft")
            l_squint, r_squint = g("eyeSquintRight"), g("eyeSquintLeft")

            l_look_in, l_look_out = g("eyeLookInRight"), g("eyeLookOutRight")
            r_look_in, r_look_out = g("eyeLookInLeft"), g("eyeLookOutLeft")
            l_look_up, l_look_down = g("eyeLookUpRight"), g("eyeLookDownRight")
            r_look_up, r_look_down = g("eyeLookUpLeft"), g("eyeLookDownLeft")

            l_brow_down, r_brow_down = g("browDownRight"), g("browDownLeft")
            l_brow_out_up, r_brow_out_up = g("browOuterUpRight"), g("browOuterUpLeft")

            jaw_left, jaw_right = g("jawRight"), g("jawLeft")
            mouth_left, mouth_right = g("mouthRight"), g("mouthLeft")
            l_smile, r_smile = g("mouthSmileRight"), g("mouthSmileLeft")
            l_frown, r_frown = g("mouthFrownRight"), g("mouthFrownLeft")
            l_stretch, r_stretch = g("mouthStretchRight"), g("mouthStretchLeft")
            l_dimple, r_dimple = g("mouthDimpleRight"), g("mouthDimpleLeft")
            l_press, r_press = g("mouthPressRight"), g("mouthPressLeft")
            l_lower_down, r_lower_down = g("mouthLowerDownRight"), g("mouthLowerDownLeft")
            l_upper_up, r_upper_up = g("mouthUpperUpRight"), g("mouthUpperUpLeft")
            l_cheek_squint, r_cheek_squint = g("cheekSquintRight"), g("cheekSquintLeft")
            l_nose_sneer, r_nose_sneer = g("noseSneerRight"), g("noseSneerLeft")
            # No frame espelhado, o olho esquerdo real do usuário está nos índices RIGHT_EYE
            l_ear_real, r_ear_real = right_ear, left_ear
            l_gaze_real, r_gaze_real = right_gaze, left_gaze
        else:
            l_blink_raw, r_blink_raw = g("eyeBlinkLeft"), g("eyeBlinkRight")
            l_wide, r_wide = g("eyeWideLeft"), g("eyeWideRight")
            l_squint, r_squint = g("eyeSquintLeft"), g("eyeSquintRight")

            l_look_in, l_look_out = g("eyeLookInLeft"), g("eyeLookOutLeft")
            r_look_in, r_look_out = g("eyeLookInRight"), g("eyeLookOutRight")
            l_look_up, l_look_down = g("eyeLookUpLeft"), g("eyeLookDownLeft")
            r_look_up, r_look_down = g("eyeLookUpRight"), g("eyeLookDownRight")

            l_brow_down, r_brow_down = g("browDownLeft"), g("browDownRight")
            l_brow_out_up, r_brow_out_up = g("browOuterUpLeft"), g("browOuterUpRight")

            jaw_left, jaw_right = g("jawLeft"), g("jawRight")
            mouth_left, mouth_right = g("mouthLeft"), g("mouthRight")
            l_smile, r_smile = g("mouthSmileLeft"), g("mouthSmileRight")
            l_frown, r_frown = g("mouthFrownLeft"), g("mouthFrownRight")
            l_stretch, r_stretch = g("mouthStretchLeft"), g("mouthStretchRight")
            l_dimple, r_dimple = g("mouthDimpleLeft"), g("mouthDimpleRight")
            l_press, r_press = g("mouthPressLeft"), g("mouthPressRight")
            l_lower_down, r_lower_down = g("mouthLowerDownLeft"), g("mouthLowerDownRight")
            l_upper_up, r_upper_up = g("mouthUpperUpLeft"), g("mouthUpperUpRight")
            l_cheek_squint, r_cheek_squint = g("cheekSquintLeft"), g("cheekSquintRight")
            l_nose_sneer, r_nose_sneer = g("noseSneerLeft"), g("noseSneerRight")
            l_ear_real, r_ear_real = left_ear, right_ear
            l_gaze_real, r_gaze_real = left_gaze, right_gaze

        # Fechamento calibrado 1:1 (0.0 aberto -> 1.0 fechado)
        l_closed = self._calibrate_eye_closure(l_blink_raw, l_ear_real)
        r_closed = self._calibrate_eye_closure(r_blink_raw, r_ear_real)
        # Padrão Unified Expressions / Jerry's Templates:
        # EyeLid = 0.0 (fechado), ~0.75 (aberto neutro), 1.0 (bem arregalado)
        l_eyelid = 0.0 if l_closed >= 0.95 else _clamp(0.75 * (1.0 - l_closed) + 0.25 * _clamp(l_wide))
        r_eyelid = 0.0 if r_closed >= 0.95 else _clamp(0.75 * (1.0 - r_closed) + 0.25 * _clamp(r_wide))

        # Direção independente do olhar (-1.0 a +1.0) combinando pupila real (70%) + blendshapes (30%)
        bs_left_x = _clamp(l_look_in - l_look_out, -1.0, 1.0)
        bs_right_x = _clamp(r_look_out - r_look_in, -1.0, 1.0)
        bs_left_y = _clamp(l_look_up - l_look_down, -1.0, 1.0)
        bs_right_y = _clamp(r_look_up - r_look_down, -1.0, 1.0)

        if l_gaze_real is not None:
            eye_left_x = _clamp(0.70 * l_gaze_real[0] + 0.30 * bs_left_x, -1.0, 1.0)
            eye_left_y = _clamp(0.70 * l_gaze_real[1] + 0.30 * bs_left_y, -1.0, 1.0)
        else:
            eye_left_x, eye_left_y = bs_left_x, bs_left_y

        if r_gaze_real is not None:
            eye_right_x = _clamp(0.70 * r_gaze_real[0] + 0.30 * bs_right_x, -1.0, 1.0)
            eye_right_y = _clamp(0.70 * r_gaze_real[1] + 0.30 * bs_right_y, -1.0, 1.0)
        else:
            eye_right_x, eye_right_y = bs_right_x, bs_right_y

        cheek_puff = _clamp(g("cheekPuff"))
        brow_inner_up = _clamp(g("browInnerUp"))
        jaw_open = self._calibrate_jaw_open(g("jawOpen"), mouth_mar)
        mouth_closed = _clamp(g("mouthClose"))
        lip_pucker = _clamp(g("mouthPucker"))
        lip_funnel = _clamp(g("mouthFunnel"))
        lip_suck_upper = _clamp(g("mouthRollUpper"))
        lip_suck_lower = _clamp(g("mouthRollLower"))
        mouth_raiser_upper = _clamp(g("mouthShrugUpper"))
        mouth_raiser_lower = _clamp(g("mouthShrugLower"))
        mouth_lower_down_avg = _clamp((l_lower_down + r_lower_down) * 0.5)
        mouth_press_avg = _clamp((l_press + r_press) * 0.5)
        nose_sneer_avg = _clamp((l_nose_sneer + r_nose_sneer) * 0.5)
        smile_frown_left = _clamp(_remap(l_smile, 0.05, 0.70) - _remap(l_frown, 0.05, 0.65), -1.0, 1.0)
        smile_frown_right = _clamp(_remap(r_smile, 0.05, 0.70) - _remap(r_frown, 0.05, 0.65), -1.0, 1.0)
        brow_expr_left = _clamp(((brow_inner_up + l_brow_out_up) * 0.5) - l_brow_down, -1.0, 1.0)
        brow_expr_right = _clamp(((brow_inner_up + r_brow_out_up) * 0.5) - r_brow_down, -1.0, 1.0)

        return {
            # Olhos independentes (VRCFT v2 / Unified Expressions)
            "EyeClosedLeft": l_closed,
            "EyeClosedRight": r_closed,
            "EyeLidLeft": l_eyelid,
            "EyeLidRight": r_eyelid,
            "EyeWideLeft": _clamp(l_wide),
            "EyeWideRight": _clamp(r_wide),
            "EyeSquintLeft": _clamp(l_squint),
            "EyeSquintRight": _clamp(r_squint),
            "EyeLeftX": eye_left_x,
            "EyeLeftY": eye_left_y,
            "EyeRightX": eye_right_x,
            "EyeRightY": eye_right_y,
            "EyeX": _clamp((eye_left_x + eye_right_x) * 0.5, -1.0, 1.0),
            "EyeY": _clamp((eye_left_y + eye_right_y) * 0.5, -1.0, 1.0),
            # Sobrancelhas (individuais e combinados UE)
            "BrowDownLeft": _clamp(l_brow_down),
            "BrowDownRight": _clamp(r_brow_down),
            "BrowInnerUp": brow_inner_up,
            "BrowOuterUpLeft": _clamp(l_brow_out_up),
            "BrowOuterUpRight": _clamp(r_brow_out_up),
            "BrowExpressionLeft": brow_expr_left,
            "BrowExpressionRight": brow_expr_right,
            # Boca, lábios e mandíbula (individuais e combinados UE / Jerry's Templates)
            "JawOpen": jaw_open,
            "JawForward": _clamp(g("jawForward")),
            "JawX": _clamp(jaw_right - jaw_left, -1.0, 1.0),
            "MouthClosed": mouth_closed,
            "MouthX": _clamp(mouth_right - mouth_left, -1.0, 1.0),
            "SmileFrownLeft": smile_frown_left,
            "SmileFrownRight": smile_frown_right,
            "MouthSmileLeft": _clamp(l_smile),
            "MouthSmileRight": _clamp(r_smile),
            "MouthFrownLeft": _clamp(l_frown),
            "MouthFrownRight": _clamp(r_frown),
            "MouthStretchLeft": _clamp(l_stretch),
            "MouthStretchRight": _clamp(r_stretch),
            "MouthTightenerLeft": _clamp(max(l_dimple, l_press)),
            "MouthTightenerRight": _clamp(max(r_dimple, r_press)),
            "MouthDimpleLeft": _clamp(l_dimple),
            "MouthDimpleRight": _clamp(r_dimple),
            "MouthPress": mouth_press_avg,
            "MouthPressLeft": _clamp(l_press),
            "MouthPressRight": _clamp(r_press),
            "MouthRaiserUpper": mouth_raiser_upper,
            "MouthRaiserLower": mouth_raiser_lower,
            "MouthLowerDown": mouth_lower_down_avg,
            "MouthLowerDownLeft": _clamp(l_lower_down),
            "MouthLowerDownRight": _clamp(r_lower_down),
            "MouthUpperUpLeft": _clamp(l_upper_up),
            "MouthUpperUpRight": _clamp(r_upper_up),
            "LipPucker": lip_pucker,
            "LipFunnel": lip_funnel,
            "LipSuckUpper": lip_suck_upper,
            "LipSuckLower": lip_suck_lower,
            "CheekPuffLeft": cheek_puff,
            "CheekPuffRight": cheek_puff,
            "CheekPuffSuckLeft": cheek_puff,
            "CheekPuffSuckRight": cheek_puff,
            "CheekSquintLeft": _clamp(l_cheek_squint),
            "CheekSquintRight": _clamp(r_cheek_squint),
            "NoseSneer": nose_sneer_avg,
            "NoseSneerLeft": _clamp(l_nose_sneer),
            "NoseSneerRight": _clamp(r_nose_sneer),
        }

    def _send_float_if_changed(self, address: str, value: float, force: bool = False) -> int:
        last = self._last_sent.get(address)
        if force or last is None or abs(value - last) >= self.change_threshold:
            self.client.send_message(address, float(value))
            self._last_sent[address] = value
            return 1
        return 0

    def _send_bool_if_changed(self, address: str, value: bool) -> int:
        last = self._last_bool_sent.get(address)
        if last is None or last != value:
            self.client.send_message(address, bool(value))
            self._last_bool_sent[address] = value
            return 1
        return 0

    def _send_ft_v2_binary_if_present(self, base_addr: str, value: float) -> int:
        """Se o avatar usar parâmetros binários VRCFT v2 (1/2/4/8/Negative), envia automaticamente."""
        sent = 0
        params = self.profile.input_params
        has_neg = f"{base_addr}Negative" in params
        bits = [b for b in (1, 2, 4, 8) if f"{base_addr}{b}" in params]
        if not bits:
            return 0

        if has_neg:
            sent += self._send_bool_if_changed(f"{base_addr}Negative", value < 0.0)
            mag = _clamp(abs(value), 0.0, 1.0)
        else:
            mag = _clamp(value, 0.0, 1.0)

        max_int = sum(bits)
        quant = int(round(mag * max_int))
        for b in bits:
            sent += self._send_bool_if_changed(f"{base_addr}{b}", bool(quant & b))
        return sent

    def send_blendshapes(
        self,
        face_blendshapes: Sequence,
        mirrored: bool = True,
        left_ear: Optional[float] = None,
        right_ear: Optional[float] = None,
        mouth_mar: Optional[float] = None,
        left_gaze: Optional[Tuple[float, float]] = None,
        right_gaze: Optional[Tuple[float, float]] = None,
    ) -> int:
        """
        Aplica calibração + suavização e envia:
        1. Parâmetros VRCFT v2 (olhos e pupilas 100% independentes + boca/lábios completos).
        2. Eye Tracking nativo do VRChat (/tracking/eye/LeftRightPitchYaw independente por olho).
        3. Parâmetros VRCFT v1 e Blink customizados detectados automaticamente no avatar equipado.
        """
        self.refresh_avatar_profile()

        scores = {cat.category_name: float(cat.score) for cat in face_blendshapes}
        params = self._map_blendshapes(
            scores,
            mirrored=mirrored,
            left_ear=left_ear,
            right_ear=right_ear,
            mouth_mar=mouth_mar,
            left_gaze=left_gaze,
            right_gaze=right_gaze,
        )

        sent_now = 0
        for name, raw_val in params.items():
            # Olhos e mandíbula usam suavização mais rápida para resposta física imediata
            if name.startswith("Eye"):
                s = self.eye_smoothing
            elif name in ("JawOpen", "MouthClosed", "LipPucker", "LipFunnel"):
                s = 0.18
            else:
                s = self.smoothing
            alpha = 1.0 - s
            prev = self._smoothed.get(name)
            val = raw_val if prev is None else (prev * s + raw_val * alpha)
            self._smoothed[name] = val

            # Envia VRCFT v2 (Float e/ou Binário) adaptado ao avatar equipado
            if self.profile.has_ft_v2 or not self.profile.input_params:
                addr = f"/avatar/parameters/FT/v2/{name}"
                if not self.profile.input_params or addr in self.profile.input_params:
                    sent_now += self._send_float_if_changed(addr, val)
                if self.profile.input_params:
                    sent_now += self._send_ft_v2_binary_if_present(addr, val)

        # Garante olhos 100% independentes em avatares FT:
        # ativa EyeTrackingActive e desativa EyeSync (se existir no avatar)
        for addr, ptype in self.profile.input_params.items():
            if ptype != "Bool":
                continue
            if addr.endswith("EyeTrackingActive"):
                sent_now += self._send_bool_if_changed(addr, True)
            elif addr.endswith("/EyeSync"):
                sent_now += self._send_bool_if_changed(addr, False)

        # Padrão NATIVO de Eye Tracking do VRChat:
        # - Em avatares COM Face Tracking (FT v2/v1), enviamos EyesClosedAmount=0.0 para que o
        #   fechamento nativo (que fecha os dois olhos juntos) NÃO interfira na piscada individual!
        # - Em avatares SEM Face Tracking, enviamos EyesClosedAmount normalmente.
        l_closed = self._smoothed.get("EyeClosedLeft", 0.0)
        r_closed = self._smoothed.get("EyeClosedRight", 0.0)
        eyes_closed_avg = _clamp((l_closed + r_closed) * 0.5)
        if l_closed >= 0.85 and r_closed >= 0.85:
            eyes_closed_avg = 1.0
        elif l_closed <= 0.08 and r_closed <= 0.08:
            eyes_closed_avg = 0.0

        left_pitch = -self._smoothed.get("EyeLeftY", 0.0) * 30.0
        left_yaw = self._smoothed.get("EyeLeftX", 0.0) * 35.0
        right_pitch = -self._smoothed.get("EyeRightY", 0.0) * 30.0
        right_yaw = self._smoothed.get("EyeRightX", 0.0) * 35.0

        self.client.send_message(
            "/tracking/eye/LeftRightPitchYaw",
            [float(left_pitch), float(left_yaw), float(right_pitch), float(right_yaw)],
        )
        native_closed = 0.0 if (self.profile.has_ft_v2 or self.profile.has_ft_v1) else eyes_closed_avg
        self.client.send_message("/tracking/eye/EyesClosedAmount", float(native_closed))
        sent_now += 2

        # 2) Adaptação automática para avatares VRCFT v1 (legado)
        if self.profile.has_ft_v1:
            v1_map = {
                "/avatar/parameters/LeftEyeLid": _clamp(1.0 - l_closed),
                "/avatar/parameters/RightEyeLid": _clamp(1.0 - r_closed),
                "/avatar/parameters/LeftEyeLidExpandedSqueeze": _clamp(0.75 * (1.0 - l_closed)),
                "/avatar/parameters/RightEyeLidExpandedSqueeze": _clamp(0.75 * (1.0 - r_closed)),
                "/avatar/parameters/EyesClosedAmount": eyes_closed_avg,
                "/avatar/parameters/LeftEyeX": self._smoothed.get("EyeLeftX", 0.0),
                "/avatar/parameters/RightEyeX": self._smoothed.get("EyeRightX", 0.0),
                "/avatar/parameters/EyesY": self._smoothed.get("EyeY", 0.0),
                "/avatar/parameters/JawOpen": self._smoothed.get("JawOpen", 0.0),
            }
            for addr, val in v1_map.items():
                if addr in self.profile.input_params:
                    sent_now += self._send_float_if_changed(addr, val)

        # 3) Adaptação automática para parâmetros de Blink customizados do avatar equipado (ex.: Puppy Mayu)
        for addr, ptype in self.profile.custom_blink_params:
            if ptype == "Bool":
                sent_now += self._send_bool_if_changed(addr, eyes_closed_avg >= 0.65)
            elif ptype == "Float":
                sent_now += self._send_float_if_changed(addr, eyes_closed_avg)

        self.packets_sent += sent_now
        return sent_now
