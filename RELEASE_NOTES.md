## FaceTracker v1.0.3 — Trocas Instantâneas, Logo Minimalista, Animações e Sons

### Novidades desta atualização

- **Troca de janelas muito mais rápida e eficiente:**
  - Cache automático da lista de câmeras com detecção assíncrona em segundo plano (voltar para o menu agora é instantâneo).
  - Reutilização em memória do detector **MediaPipe Face Landmarker** e do cliente **VRChat OSC** entre sessões — alternar entre o menu e a câmera não recarrega o modelo do disco.
- **Nova logo e ícone minimalista do aplicativo (`assets/icon.ico`):**
  - Ícone personalizado representando rastreamento facial (cantoneiras minimalistas + olhos esmeralda + arco dos lábios) aplicado no executável `FaceTracker.exe`, no menu inicial e na janela da câmera.
- **Design renovado e animações visuais:**
  - Menu inicial redesenhado com logo animada pulsante, **fade-in suave** ao abrir e **toggle switches animados** para Espelhar vídeo, VRChat OSC e Sons da interface.
  - HUD da câmera com anel pulsante no indicador de status, **fade-out suave** nos avisos de atalho e **efeito flash** ao salvar capturas (`S`).
- **Efeitos sonoros leves e opcionais (`sounds.py`):**
  - Sons sintetizados em memória (sem travar a câmera) ao iniciar o rastreamento, alternar opções, detectar o rosto, tirar captura de tela, voltar ao menu e receber aviso de atualização — com opção para ligar/desligar direto no menu.
- **Atualizador gráfico automático:**
  - Fecha o FaceTracker imediatamente ao aceitar a atualização e exibe barra de progresso, MB baixados, velocidade (MB/s) e etapas até reiniciar na nova versão preservando `captures/`.
