## FaceTracker v1.0.8 — Rastreamento de Língua, Olhos/Pupilas Independentes e Parâmetros Completos VRCFT v2

### Novidades desta atualização

- **Detecção de língua em tempo real (`tongue_tracker.py`):**
  - Novo rastreador de língua analisando a cavidade interna da boca (landmarks internos dos lábios + segmentação cromática HSV/YCrCb), com indicador visual em **magenta** na ponta da língua quando detectada para fora.
  - Calcula em tempo real **`TongueOut`**, **`TongueX`** (esquerda/direita), **`TongueY`** (cima/baixo) e **`TongueRoll`** (enrolamento).
- **Envio completo de língua e expressões extras para o VRChat (`vrc_osc.py`):**
  - Adicionados os parâmetros VRCFT v2 (Float e Binário `1/2/4/8/Negative`): `TongueOut`, `TongueX`, `TongueY`, `TongueRoll`, `TongueUp`, `TongueDown`, `TongueLeft`, `TongueRight`, além de `SmileSadLeft`, `SmileSadRight`, `SmileSad`, `EyeLid` e `EyeOpen`.
- **Mantém envio instantâneo (OSC Bundle atômico, zero lag), pupilas independentes e adaptação automática em tempo real via `/avatar/change` para todos os avatares.**
