## FaceTracker v1.0.6 — Rastreamento de Pupilas e Olhar Independente por Olho

### Novidades desta atualização

- **Pontos de pupila e íris visíveis na câmera:**
  - Adicionados os landmarks oficiais de **pupila (`468`, `473`)** e **íris (`469–472`, `474–477`)** do MediaPipe desenhados em ciano dentro de cada olho.
- **Rastreamento independente da posição de cada pupila para o VRChat:**
  - Cálculo geométrico direto do olhar (`compute_eye_gaze_from_pupil`) para o olho esquerdo e o olho direito **separadamente**, combinado com os blendshapes do MediaPipe (70% pupila física + 30% blendshapes).
  - Envio independente por olho para o VRChat via **VRCFT v2** (`EyeLeftX`, `EyeLeftY`, `EyeRightX`, `EyeRightY`, `EyeLidLeft`, `EyeLidRight` com `FT/EyeSync = False`) e via **Eye Tracking OSC nativo** (`/tracking/eye/LeftRightPitchYaw`).
- **Compensação automática de espelhamento:** olhar para esquerda, direita, cima ou baixo acompanha fielmente a direção no avatar tanto com espelhamento ligado quanto desligado.
