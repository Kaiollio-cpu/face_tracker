## FaceTracker v1.0.7 — Envio Instantâneo (Zero-Lag) e Adaptação Universal de Avatares

### Novidades desta atualização

- **Envio instantâneo para o VRChat (zero atraso):**
  - Removido o atraso de suavização (`smoothing = 0.0`) e implementado envio atômico via **OSC Bundle (`OscBundleBuilder`)** — todos os parâmetros do rosto chegam juntos no mesmo pacote UDP no exato frame capturado.
  - Reduzido o buffer interno da webcam (`CAP_PROP_BUFFERSIZE = 1`) para eliminar frames atrasados na captura.
- **Adaptação universal automática para TODOS os avatares do VRChat:**
  - Escuta em tempo real o evento **`/avatar/change`** do VRChat (porta UDP `9001`, com fallback automático por arquivo) — ao trocar de avatar no jogo, o aplicativo identifica e adapta os parâmetros no mesmo instante, mesmo para avatares já usados antes.
  - Suporte completo e automático para:
    - **VRCFT v2 / Unified Expressions** (Float e Binário `1/2/4/8/Negative`).
    - **VRCFT v1 / SRanipal legado** (`LeftEyeLid`, `RightEyeLid`, `JawOpen`, `MouthApeShape`, etc.).
    - **Avatares comuns / customizados** (`Blink`, `WinkLeft/Right`, `MouthOpen`, `Smile`, `Frown`, `VRCFaceBlendV/H`) respeitando o tipo (`Float`/`Bool`) de cada avatar.
    - **Eye Tracking OSC nativo do VRChat** (`/tracking/eye/LeftRightPitchYaw` e `EyesClosedAmount`) para qualquer avatar humanoide.
