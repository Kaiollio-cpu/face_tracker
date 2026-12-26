## FaceTracker v1.0.4 — Correção do Download de Atualização e Substituição Limpa

### O que foi corrigido e melhorado

- **Correção do bug que impedia o download da nova versão no executável portátil (`FaceTracker.exe`):**
  - Corrigido o lançamento do processo do atualizador no modo sem console (`--windowed`), evitando falha silenciosa de handle no Windows ao iniciar o atualizador.
- **Nova barra de progresso de download assíncrona (`WebClient.DownloadFileAsync`):**
  - A janela do atualizador agora baixa o `FaceTracker-Windows.zip` em segundo plano sem travar a interface, exibindo barra de progresso fluida (`0%` a `100%`), MB baixados / total e velocidade em MB/s em tempo real.
- **Remoção automática de arquivos antigos pelos novos (`robocopy /MIR`):**
  - Ao extrair a nova versão, todos os arquivos antigos/obsoletos da versão anterior são removidos e substituídos de forma limpa pelos novos arquivos da atualização, preservando integralmente sua pasta `captures/`.
- **Encerramento garantido antes da troca:**
  - Garante que o `FaceTracker.exe` antigo encerre completamente antes de substituir os arquivos e reabre automaticamente a nova versão ao concluir.
