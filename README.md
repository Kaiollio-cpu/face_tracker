# FaceTracker

Aplicativo de rastreamento facial em tempo real para Windows usando **Python**, **OpenCV** e **MediaPipe Face Landmarker**, marcando automaticamente os pontos dos olhos e da boca localmente.

## Recursos

- Rastreamento facial em tempo real pela webcam padrão (índice `0`).
- **Olhos** marcados em **verde** (16 pontos no olho direito + 16 pontos no olho esquerdo).
- **Boca** marcada em **vermelho** (31 pontos únicos combinando contorno externo e interno).
- Contornos opcionais conectando os landmarks.
- Modo espelhado horizontalmente ativado por padrão.
- HUD em tempo real com status de detecção, FPS real (`time.perf_counter`) e contagem de pontos.
- **Integração nativa com VRChat via OSC** (`127.0.0.1:9000`) no padrão **VRCFaceTracking v2 / Unified Expressions** (`/avatar/parameters/FT/v2/...`).
- 100% local: nenhum vídeo ou dado facial é enviado para servidores externos.

## Como executar

### Opção 1 — Automática (recomendada)

Execute o script de inicialização:

```bat
start.bat
```

Ele cria o ambiente virtual `.venv`, instala as dependências, baixa o modelo oficial `face_landmarker.task` (se necessário) e inicia o aplicativo.

### Opção 2 — Manual

```powershell
cd FaceTracker
.venv\Scripts\python.exe main.py
```

## Atalhos de teclado

| Tecla | Ação |
| --- | --- |
| `Q` ou `ESC` | Encerrar o aplicativo |
| `M` | Ativar / desativar espelhamento |
| `L` | Mostrar / esconder pontos (landmarks) |
| `C` | Ativar / desativar linhas de contorno |
| `O` | Ativar / desativar envio OSC para o VRChat |
| `S` | Salvar captura de tela em `captures/` |

## Como usar no VRChat

1. Use um avatar compatível com **Face Tracking (VRCFaceTracking v2 / Unified Expressions)**.
2. No VRChat, abra o menu radial (`R` no Desktop) e ative: **Options → OSC → Enabled**.
3. Execute o `FaceTracker` (`start.bat` ou `FaceTracker.exe`). O envio OSC já inicia ligado para `127.0.0.1:9000` (use a tecla `O` para ligar/desligar a qualquer momento).

## Versão portátil e atualização automática via GitHub

- Repositório vinculado: `https://github.com/Kaiollio-cpu/face_tracker`
- **Gerar pacote portátil localmente:** execute `build_portable.bat`. Ele gera:
  - `dist\FaceTracker\FaceTracker.exe` (pasta portátil pronta para uso em qualquer Windows)
  - `dist\FaceTracker-Windows.zip` (arquivo para anexar nas GitHub Releases)
- **Publicar atualização automática para todos os usuários:**
  1. Atualize `APP_VERSION` em `version.py` (ex.: `"1.0.1"`).
  2. Faça commit e envie uma tag correspondente:
     ```bash
     git tag v1.0.1
     git push origin main --tags
     ```
  3. O workflow `.github/workflows/release.yml` compila automaticamente o `FaceTracker-Windows.zip` e cria a Release no GitHub.
  4. Na próxima vez que alguém abrir o `FaceTracker.exe` portátil, o aplicativo detectará a nova versão e perguntará se deseja atualizar automaticamente (preservando a pasta `captures/`).
