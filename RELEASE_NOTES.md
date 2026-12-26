## FaceTracker v1.0.5 — Correção de Inicialização do Menu

### O que foi corrigido

- **Corrigido erro `TclError: expected integer but got "8.5"` ao abrir o aplicativo:**
  - Todos os tamanhos de fonte do menu inicial (`launcher.py`) foram convertidos para inteiros compatíveis com o Tkinter do Windows/Python 3.11+.
- Inclui todas as melhorias anteriores:
  - Menu minimalista com logo animada, switches modernos, ícone próprio e sons leves.
  - Trocas instantâneas entre o menu e a câmera (cache de câmera e reutilização do MediaPipe).
  - Atualizador gráfico com barra de progresso real (`WebClient.DownloadFileAsync`) e remoção automática de arquivos antigos (`robocopy /MIR`) preservando `captures/`.
