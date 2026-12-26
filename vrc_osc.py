"""
Ponte OSC (Open Sound Control) instantânea e universal para TODOS os avatares do VRChat.
- Envio instantâneo (smoothing=0.0 + OSC Bundle atômico por frame) sem atraso.
- Detecção em tempo real de troca de avatar via /avatar/change (porta 9001) + fallback por pasta OSC.
- Adaptação universal automática para qualquer avatar equipado:
  1. VRCFT v2 / Unified Expressions (Float e Binário 1/2/4/8/Negative)
  2. VRCFT v1 (SRanipal legado)
  3. Parâmetros ARKit diretos e parâmetros customizados (Blink, Wink, MouthOpen, Smile, VRCFaceBlend)
  4. Eye Tracking OSC nativo do VRChat (/tracking/eye/LeftRightPitchYaw e EyesClosedAmount)
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_bundle_builder import IMMEDIATELY, OscBundleBuilder
from pythonosc.osc_message_builder import OscMessageBuilder
from pythonosc.osc_server import ThreadingOSCUDPServer
from pythonosc.udp_client import SimpleUDPClient


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _remap(value: float, in_min: float, in_max: float) -> float:
    if in_max <= in_min:
        return 0.0
    return _clamp((value - in_min) / (in_max - in_min), 0.0, 1.0)


class AvatarOSCProfile:
    """Parâmetros OSC detectados automaticamente para qualquer avatar equipado no VRChat."""

    def __init__(self, avatar_name: str = "Padrão VRChat", avatar_id: str = "") -> None:
        self.avatar_name = avatar_name
        self.avatar_id = avatar_id
        self.input_params: Dict[str, str] = {}  # address -> type ("Float", "Bool", "Int")
        self.custom_bindings: List[Tuple[str, str, str]] = []  # (address, type, canonical_key)
        self.has_ft_v2: bool = False
        self.has_ft_v1: bool = False

    @classmethod
    def from_json_file(cls, json_path: Path) -> "AvatarOSCProfile":
        data = json.loads(json_path.read_text(encoding="utf-8-sig"))
        profile = cls(
            avatar_name=str(data.get("name") or json_path.stem),
            avatar_id=str(data.get("id") or json_path.stem),
        )

        # Padrões universais para parâmetros customizados fora de /FT/v2/
        custom_patterns: List[Tuple[str, str]] = [
            (r"^(blink|eye_?close[d]?|eyes_?close[d]?|close_?eyes?)$", "EyesClosedAvg"),
            (r"^(blink_?left|left_?blink|wink_?left|left_?wink|eye_?close_?left|left_?eye_?close[d]?|eye_?blink_?left)$", "EyeClosedLeft"),
            (r"^(blink_?right|right_?blink|wink_?right|right_?wink|eye_?close_?right|right_?eye_?close[d]?|eye_?blink_?right)$", "EyeClosedRight"),
            (r"^(mouth_?open|jaw_?open|open_?mouth)$", "JawOpen"),
            (r"^(smile|mouth_?smile)$", "SmileAvg"),
            (r"^(smile_?left|mouth_?smile_?left)$", "MouthSmileLeft"),
            (r"^(smile_?right|mouth_?smile_?right)$", "MouthSmileRight"),
            (r"^(frown|mouth_?frown)$", "FrownAvg"),
            (r"^(vrcfaceblendv)$", "FaceBlendV"),
            (r"^(vrcfaceblendh)$", "FaceBlendH"),
        ]

        ignore_tokens = (
            "driver", "multiplier", "double", "active", "toggle",
            "lock", "disable", "enable", "override", "poke", "touch",
            "collider", "slider", "swap", "piercing", "lash",
        )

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
                continue

            if addr in (
                "/avatar/parameters/LeftEyeLid",
                "/avatar/parameters/RightEyeLid",
                "/avatar/parameters/LeftEyeLidExpandedSqueeze",
                "/avatar/parameters/RightEyeLidExpandedSqueeze",
                "/avatar/parameters/EyesClosedAmount",
                "/avatar/parameters/MouthApeShape",
            ):
                profile.has_ft_v1 = True
                continue

            lower_addr = addr.lower()
            if any(bad in lower_addr for bad in ignore_tokens):
                continue

            tail = lower_addr.rsplit("/", 1)[-1]
            if ptype in ("Bool", "Float"):
                for pattern, canonical_key in custom_patterns:
                    if re.fullmatch(pattern, tail):
                        profile.custom_bindings.append((addr, ptype, canonical_key))
                        break

        return profile


class VRChatOSCSender:
    """
    Transmissor OSC instantâneo (zero-lag) e adaptativo universal para o VRChat.
    Envia um único OSC Bundle atômico por frame e detecta troca de avatar em tempo real.
    """

    def __init__(
        self,
        ip: str = "127.0.0.1",
        port: int = 9000,
        listen_port: int = 9001,
        smoothing: float = 0.0,
        eye_smoothing: float = 0.0,
        change_threshold: float = 0.003,
        enable_avatar_listener: bool = True,
    ) -> None:
        self.ip = ip
        self.port = port
        self.smoothing = _clamp(smoothing, 0.0, 0.85)
        self.eye_smoothing = _clamp(eye_smoothing, 0.0, 0.70)
        self.change_threshold = max(0.0, change_threshold)
        self.client = SimpleUDPClient(ip, port)

        self._lock = threading.Lock()
        self._smoothed: Dict[str, float] = {}
        self._last_sent: Dict[str, float] = {}
        self._last_bool_sent: Dict[str, bool] = {}
        self.packets_sent = 0

        self._osc_root = Path(os.environ.get("USERPROFILE", "")) / "AppData" / "LocalLow" / "VRChat" / "VRChat" / "OSC"
        self._last_avatar_scan = 0.0
        self._last_avatar_file: Optional[Path] = None
        self._last_avatar_mtime: float = 0.0
        self.profile = AvatarOSCProfile()
        self._osc_server: Optional[ThreadingOSCUDPServer] = None

        self.refresh_avatar_profile(force=True)
        if enable_avatar_listener:
            self._start_avatar_change_listener(ip, listen_port)

    @property
    def active_avatar_name(self) -> str:
        with self._lock:
            return self.profile.avatar_name

    def close(self) -> None:
        if self._osc_server is not None:
            try:
                self._osc_server.shutdown()
                self._osc_server.server_close()
            except Exception:  # noqa: BLE001
                pass
            self._osc_server = None

    def _start_avatar_change_listener(self, ip: str, listen_port: int) -> None:
        """Escuta /avatar/change do VRChat na porta 9001 para adaptar no milissegundo da troca."""
        dispatcher = Dispatcher()
        dispatcher.map("/avatar/change", self._on_avatar_change_osc)
        try:
            server = ThreadingOSCUDPServer((ip, listen_port), dispatcher)
            self._osc_server = server
            threading.Thread(target=server.serve_forever, name="VRCAvatarListener", daemon=True).start()
        except OSError:
            # Porta 9001 ocupada por outro app (ex.: VRCFT): usa fallback automático por arquivo
            self._osc_server = None

    def _on_avatar_change_osc(self, _address: str, *args: object) -> None:
        if not args:
            return
        avatar_id = str(args[0]).strip()
        if not avatar_id:
            return
        self.load_avatar_by_id(avatar_id)

    def load_avatar_by_id(self, avatar_id: str) -> bool:
        """Carrega imediatamente o perfil OSC de um avatar específico pelo seu ID (avtr_...)."""
        if not self._osc_root.exists():
            return False
        try:
            for json_file in self._osc_root.glob(f"*/Avatars/{avatar_id}.json"):
                self._apply_profile_file(json_file)
                return True
        except OSError:
            pass
        return False

    def _apply_profile_file(self, json_file: Path) -> None:
        try:
            new_profile = AvatarOSCProfile.from_json_file(json_file)
            mtime = json_file.stat().st_mtime
            with self._lock:
                self.profile = new_profile
                self._last_avatar_file = json_file
                self._last_avatar_mtime = mtime
                self._last_sent.clear()
                self._last_bool_sent.clear()
            print(
                f"[OSC] Avatar adaptado: '{new_profile.avatar_name}' | "
                f"FT v2: {'SIM' if new_profile.has_ft_v2 else 'NÃO'} | "
                f"FT v1: {'SIM' if new_profile.has_ft_v1 else 'NÃO'} | "
                f"Custom: {len(new_profile.custom_bindings)}"
            )
        except Exception:  # noqa: BLE001
            pass

    def refresh_avatar_profile(self, force: bool = False) -> None:
        """Fallback rápido de detecção por arquivo caso a porta 9001 esteja ocupada."""
        now = time.perf_counter()
        if not force and (now - self._last_avatar_scan) < 1.2:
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
            self._apply_profile_file(newest_file)

    @staticmethod
    def _calibrate_eye_closure(raw_blink: float, ear: Optional[float] = None) -> float:
        blink_cal = _remap(raw_blink, 0.17, 0.56)
        blink_cal = _clamp(blink_cal ** 0.85, 0.0, 1.0)
        if ear is not None:
            ear_closed = _remap(0.24 - ear, 0.0, 0.10)
            combined = max(blink_cal, ear_closed)
        else:
            combined = blink_cal
        if combined < 0.06:
            return 0.0
        if combined > 0.88:
            return 1.0
        return combined

    @staticmethod
    def _calibrate_jaw_open(raw_jaw: float, mar: Optional[float] = None) -> float:
        jaw_cal = _remap(raw_jaw, 0.03, 0.65)
        if mar is not None:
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
        tongue: Optional[object] = None,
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

        l_closed = self._calibrate_eye_closure(l_blink_raw, l_ear_real)
        r_closed = self._calibrate_eye_closure(r_blink_raw, r_ear_real)
        l_eyelid = 0.0 if l_closed >= 0.95 else _clamp(0.75 * (1.0 - l_closed) + 0.25 * _clamp(l_wide))
        r_eyelid = 0.0 if r_closed >= 0.95 else _clamp(0.75 * (1.0 - r_closed) + 0.25 * _clamp(r_wide))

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
        smile_frown_avg = _clamp((smile_frown_left + smile_frown_right) * 0.5, -1.0, 1.0)
        brow_expr_left = _clamp(((brow_inner_up + l_brow_out_up) * 0.5) - l_brow_down, -1.0, 1.0)
        brow_expr_right = _clamp(((brow_inner_up + r_brow_out_up) * 0.5) - r_brow_down, -1.0, 1.0)

        # Língua (TongueOut, TongueX, TongueY, TongueRoll + direções individuais)
        t_out = _clamp(float(getattr(tongue, "out", 0.0))) if tongue is not None else 0.0
        t_x = _clamp(float(getattr(tongue, "x", 0.0)), -1.0, 1.0) if tongue is not None else 0.0
        t_y = _clamp(float(getattr(tongue, "y", 0.0)), -1.0, 1.0) if tongue is not None else 0.0
        t_roll = _clamp(float(getattr(tongue, "roll", 0.0))) if tongue is not None else 0.0

        eyelid_avg = _clamp((l_eyelid + r_eyelid) * 0.5)
        eye_open_avg = _clamp(1.0 - ((l_closed + r_closed) * 0.5))

        return {
            "EyeClosedLeft": l_closed,
            "EyeClosedRight": r_closed,
            "EyeLidLeft": l_eyelid,
            "EyeLidRight": r_eyelid,
            "EyeLid": eyelid_avg,
            "EyeOpen": eye_open_avg,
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
            "BrowDownLeft": _clamp(l_brow_down),
            "BrowDownRight": _clamp(r_brow_down),
            "BrowInnerUp": brow_inner_up,
            "BrowOuterUpLeft": _clamp(l_brow_out_up),
            "BrowOuterUpRight": _clamp(r_brow_out_up),
            "BrowExpressionLeft": brow_expr_left,
            "BrowExpressionRight": brow_expr_right,
            "JawOpen": jaw_open,
            "JawForward": _clamp(g("jawForward")),
            "JawX": _clamp(jaw_right - jaw_left, -1.0, 1.0),
            "MouthClosed": mouth_closed,
            "MouthX": _clamp(mouth_right - mouth_left, -1.0, 1.0),
            "SmileFrownLeft": smile_frown_left,
            "SmileFrownRight": smile_frown_right,
            "SmileSadLeft": smile_frown_left,
            "SmileSadRight": smile_frown_right,
            "SmileSad": smile_frown_avg,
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
            # Língua (VRCFT v2 / Unified Expressions - Float e Binário 1/2/4/8/Negative)
            "TongueOut": t_out,
            "TongueX": t_x,
            "TongueY": t_y,
            "TongueRoll": t_roll,
            "TongueUp": _clamp(t_y, 0.0, 1.0),
            "TongueDown": _clamp(-t_y, 0.0, 1.0),
            "TongueRight": _clamp(t_x, 0.0, 1.0),
            "TongueLeft": _clamp(-t_x, 0.0, 1.0),
        }

    @staticmethod
    def _build_msg(address: str, *values: object):
        builder = OscMessageBuilder(address=address)
        for v in values:
            builder.add_arg(v)
        return builder.build()

    def _queue_float(self, bundle: OscBundleBuilder, address: str, value: float, force: bool = False) -> int:
        last = self._last_sent.get(address)
        if force or last is None or abs(value - last) >= self.change_threshold:
            bundle.add_content(self._build_msg(address, float(value)))
            self._last_sent[address] = value
            return 1
        return 0

    def _queue_bool(self, bundle: OscBundleBuilder, address: str, value: bool) -> int:
        last = self._last_bool_sent.get(address)
        if last is None or last != value:
            bundle.add_content(self._build_msg(address, bool(value)))
            self._last_bool_sent[address] = value
            return 1
        return 0

    def _queue_ft_v2_binary(self, bundle: OscBundleBuilder, profile: AvatarOSCProfile, base_addr: str, value: float) -> int:
        sent = 0
        params = profile.input_params
        has_neg = f"{base_addr}Negative" in params
        bits = [b for b in (1, 2, 4, 8) if f"{base_addr}{b}" in params]
        if not bits:
            return 0

        if has_neg:
            sent += self._queue_bool(bundle, f"{base_addr}Negative", value < 0.0)
            mag = _clamp(abs(value), 0.0, 1.0)
        else:
            mag = _clamp(value, 0.0, 1.0)

        max_int = sum(bits)
        quant = int(round(mag * max_int))
        for b in bits:
            sent += self._queue_bool(bundle, f"{base_addr}{b}", bool(quant & b))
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
        tongue: Optional[object] = None,
    ) -> int:
        """
        Envia todas as expressões faciais em um único OSC Bundle atômico (instantâneo, zero lag),
        adaptado automaticamente para o avatar equipado no VRChat.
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
            tongue=tongue,
        )

        with self._lock:
            profile = self.profile

        bundle = OscBundleBuilder(IMMEDIATELY)
        sent_now = 0

        for name, raw_val in params.items():
            s = self.eye_smoothing if name.startswith("Eye") else self.smoothing
            if s <= 0.0:
                val = raw_val
            else:
                prev = self._smoothed.get(name)
                val = raw_val if prev is None else (prev * s + raw_val * (1.0 - s))
            self._smoothed[name] = val

            # 1) Adaptação automática VRCFT v2 (Float e/ou Binário)
            if profile.has_ft_v2 or not profile.input_params:
                addr = f"/avatar/parameters/FT/v2/{name}"
                if not profile.input_params or addr in profile.input_params:
                    sent_now += self._queue_float(bundle, addr, val)
                if profile.input_params:
                    sent_now += self._queue_ft_v2_binary(bundle, profile, addr, val)

        # Garante olhos 100% independentes em avatares FT
        for addr, ptype in profile.input_params.items():
            if ptype != "Bool":
                continue
            if addr.endswith("EyeTrackingActive"):
                sent_now += self._queue_bool(bundle, addr, True)
            elif addr.endswith("/EyeSync"):
                sent_now += self._queue_bool(bundle, addr, False)

        # 2) Eye Tracking OSC NATIVO do VRChat (funciona em QUALQUER avatar humanoide)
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

        bundle.add_content(
            self._build_msg(
                "/tracking/eye/LeftRightPitchYaw",
                float(left_pitch),
                float(left_yaw),
                float(right_pitch),
                float(right_yaw),
            )
        )
        native_closed = 0.0 if (profile.has_ft_v2 or profile.has_ft_v1) else eyes_closed_avg
        bundle.add_content(self._build_msg("/tracking/eye/EyesClosedAmount", float(native_closed)))
        sent_now += 2

        # 3) Adaptação automática VRCFT v1 (legado SRanipal)
        if profile.has_ft_v1:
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
                "/avatar/parameters/JawX": self._smoothed.get("JawX", 0.0),
                "/avatar/parameters/MouthApeShape": self._smoothed.get("MouthClosed", 0.0),
                "/avatar/parameters/MouthSmileLeft": self._smoothed.get("MouthSmileLeft", 0.0),
                "/avatar/parameters/MouthSmileRight": self._smoothed.get("MouthSmileRight", 0.0),
                "/avatar/parameters/MouthSadLeft": self._smoothed.get("MouthFrownLeft", 0.0),
                "/avatar/parameters/MouthSadRight": self._smoothed.get("MouthFrownRight", 0.0),
                "/avatar/parameters/LipPucker": self._smoothed.get("LipPucker", 0.0),
                "/avatar/parameters/LipFunnel": self._smoothed.get("LipFunnel", 0.0),
                "/avatar/parameters/CheekPuffLeft": self._smoothed.get("CheekPuffLeft", 0.0),
                "/avatar/parameters/CheekPuffRight": self._smoothed.get("CheekPuffRight", 0.0),
            }
            for addr, val in v1_map.items():
                if addr in profile.input_params:
                    sent_now += self._queue_float(bundle, addr, val)

        # 4) Adaptação universal para parâmetros customizados (avatares comuns / ARKit / VRCFaceBlend)
        if profile.custom_bindings:
            smile_avg = _clamp((self._smoothed.get("MouthSmileLeft", 0.0) + self._smoothed.get("MouthSmileRight", 0.0)) * 0.5)
            frown_avg = _clamp((self._smoothed.get("MouthFrownLeft", 0.0) + self._smoothed.get("MouthFrownRight", 0.0)) * 0.5)
            canonical_values = {
                "EyesClosedAvg": eyes_closed_avg,
                "EyeClosedLeft": l_closed,
                "EyeClosedRight": r_closed,
                "JawOpen": self._smoothed.get("JawOpen", 0.0),
                "SmileAvg": smile_avg,
                "MouthSmileLeft": self._smoothed.get("MouthSmileLeft", 0.0),
                "MouthSmileRight": self._smoothed.get("MouthSmileRight", 0.0),
                "FrownAvg": frown_avg,
                "FaceBlendV": _clamp(smile_avg - frown_avg, -1.0, 1.0),
                "FaceBlendH": self._smoothed.get("MouthX", 0.0),
            }
            for addr, ptype, key in profile.custom_bindings:
                val = canonical_values.get(key, 0.0)
                if ptype == "Bool":
                    sent_now += self._queue_bool(bundle, addr, val >= 0.60)
                elif ptype == "Float":
                    sent_now += self._queue_float(bundle, addr, val)

        if sent_now > 0:
            self.client.send(bundle.build())
            self.packets_sent += sent_now
        return sent_now
