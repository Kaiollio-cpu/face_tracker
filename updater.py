"""
Sistema de verificação e atualização automática do FaceTracker via GitHub Releases.
- Consulta a API pública do GitHub em segundo plano (sem travar o menu ou a câmera).
- Se existir versão mais nova, pergunta ao usuário via janela nativa do Windows.
- Ao clicar em Sim:
  1. Gera um atualizador gráfico independente (WinForms escuro minimalista) em %TEMP%.
  2. Encerra o FaceTracker imediatamente (liberando câmera e arquivos).
  3. O atualizador gráfico exibe barra de progresso, MB baixados / total, velocidade (MB/s),
     etapa atual (encerrando, baixando, extraindo, substituindo arquivos preservando captures/)
     e reinicia automaticamente o novo FaceTracker.exe ao concluir.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

from sounds import play_sound
from version import APP_NAME, APP_VERSION, GITHUB_REPO, PORTABLE_ASSET_NAME

GITHUB_LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"{APP_NAME}-Updater/{APP_VERSION}"


@dataclass
class ReleaseInfo:
    version: str
    tag_name: str
    html_url: str
    download_url: Optional[str]
    asset_name: Optional[str]
    asset_size: int
    notes: str


def parse_version(version_str: str) -> Tuple[int, ...]:
    """Converte 'v1.2.3' ou '1.2.3' em tupla comparável (1, 2, 3)."""
    cleaned = version_str.strip().lstrip("vV")
    nums = [int(part) for part in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_version: str, local_version: str = APP_VERSION) -> bool:
    r = parse_version(remote_version)
    l = parse_version(local_version)
    max_len = max(len(r), len(l))
    r_padded = r + (0,) * (max_len - len(r))
    l_padded = l + (0,) * (max_len - len(l))
    return r_padded > l_padded


def check_latest_release(timeout: float = 6.0) -> Optional[ReleaseInfo]:
    """Consulta a última release no GitHub. Retorna ReleaseInfo se houver versão mais nova."""
    req = urllib.request.Request(
        GITHUB_LATEST_RELEASE_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None

    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name or not is_newer_version(tag_name, APP_VERSION):
        return None

    html_url = str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest")
    notes = str(data.get("body") or "").strip()

    download_url: Optional[str] = None
    asset_name: Optional[str] = None
    asset_size = 0
    assets = data.get("assets") or []

    # Prioriza o asset portátil exato (FaceTracker-Windows.zip); fallback para qualquer .zip
    for asset in assets:
        name = str(asset.get("name") or "")
        url = asset.get("browser_download_url")
        if name.lower() == PORTABLE_ASSET_NAME.lower() and url:
            download_url = str(url)
            asset_name = name
            asset_size = int(asset.get("size") or 0)
            break

    if not download_url:
        for asset in assets:
            name = str(asset.get("name") or "")
            url = asset.get("browser_download_url")
            if name.lower().endswith(".zip") and url:
                download_url = str(url)
                asset_name = name
                asset_size = int(asset.get("size") or 0)
                break

    return ReleaseInfo(
        version=tag_name.lstrip("vV"),
        tag_name=tag_name,
        html_url=html_url,
        download_url=download_url,
        asset_name=asset_name,
        asset_size=asset_size,
        notes=notes,
    )


def _ask_yes_no_windows(title: str, message: str) -> bool:
    """Exibe caixa de diálogo nativa Sim/Não do Windows."""
    if sys.platform != "win32":
        return False
    MB_YESNO = 0x04
    MB_ICONINFORMATION = 0x40
    MB_TOPMOST = 0x40000
    IDYES = 6
    result = ctypes.windll.user32.MessageBoxW(
        0, message, title, MB_YESNO | MB_ICONINFORMATION | MB_TOPMOST
    )
    return result == IDYES


def _show_error_windows(title: str, message: str) -> None:
    if sys.platform != "win32":
        return
    MB_OK = 0x00
    MB_ICONERROR = 0x10
    MB_TOPMOST = 0x40000
    ctypes.windll.user32.MessageBoxW(0, message, title, MB_OK | MB_ICONERROR | MB_TOPMOST)


def _ps_quote(value: str) -> str:
    """Escapa uma string com segurança para literal simples do PowerShell."""
    return "'" + value.replace("'", "''") + "'"


def create_gui_updater_script(release: ReleaseInfo, app_dir: Path) -> Path:
    """
    Gera um atualizador gráfico standalone (WinForms escuro minimalista) em %TEMP%.
    Ele espera o processo atual encerrar, baixa o .zip mostrando progresso/velocidade/etapas,
    extrai, substitui os arquivos antigos pelos novos (preservando captures/) e reinicia o app.
    """
    if not release.download_url:
        raise RuntimeError("A release do GitHub não contém um arquivo .zip portátil.")

    staging_root = Path(tempfile.mkdtemp(prefix=f"{APP_NAME}_updater_{release.version}_"))
    exe_name = Path(sys.executable).name if getattr(sys, "frozen", False) else f"{APP_NAME}.exe"
    relaunch_exe = app_dir / exe_name
    pid = os.getpid()

    ps1_path = staging_root / "updater_gui.ps1"
    ps1_content = f"""$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12 -bor [System.Net.SecurityProtocolType]::Tls13

$AppName = {_ps_quote(APP_NAME)}
$OldVersion = {_ps_quote("v" + APP_VERSION)}
$NewVersion = {_ps_quote(release.tag_name)}
$Repo = {_ps_quote(GITHUB_REPO)}
$DownloadUrl = {_ps_quote(release.download_url)}
$AssetName = {_ps_quote(release.asset_name or PORTABLE_ASSET_NAME)}
$ExpectedSize = {int(release.asset_size)}
$AppDir = {_ps_quote(str(app_dir))}
$RelaunchExe = {_ps_quote(str(relaunch_exe))}
$StagingRoot = {_ps_quote(str(staging_root))}
$TargetPid = {int(pid)}
$ZipPath = Join-Path $StagingRoot $AssetName
$ExtractDir = Join-Path $StagingRoot 'extracted'

[System.Windows.Forms.Application]::EnableVisualStyles()

$bg = [System.Drawing.Color]::FromArgb(15, 17, 21)
$cardBg = [System.Drawing.Color]::FromArgb(22, 25, 32)
$borderColor = [System.Drawing.Color]::FromArgb(36, 41, 53)
$textColor = [System.Drawing.Color]::FromArgb(243, 244, 246)
$mutedColor = [System.Drawing.Color]::FromArgb(156, 163, 175)
$accentColor = [System.Drawing.Color]::FromArgb(16, 185, 129)
$errorColor = [System.Drawing.Color]::FromArgb(239, 68, 68)

$form = New-Object System.Windows.Forms.Form
$form.Text = "$AppName - Atualizando para $NewVersion"
$form.Size = New-Object System.Drawing.Size(500, 295)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $true
$form.BackColor = $bg
$form.ForeColor = $textColor
$form.TopMost = $true

$titleLbl = New-Object System.Windows.Forms.Label
$titleLbl.Text = "ATUALIZADOR $AppName"
$titleLbl.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 12)
$titleLbl.ForeColor = $textColor
$titleLbl.Location = New-Object System.Drawing.Point(24, 20)
$titleLbl.AutoSize = $true
$form.Controls.Add($titleLbl)

$verLbl = New-Object System.Windows.Forms.Label
$verLbl.Text = "$OldVersion  ->  $NewVersion"
$verLbl.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 9.5)
$verLbl.ForeColor = $accentColor
$verLbl.Location = New-Object System.Drawing.Point(340, 23)
$verLbl.Size = New-Object System.Drawing.Size(130, 22)
$verLbl.TextAlign = 'MiddleRight'
$form.Controls.Add($verLbl)

$card = New-Object System.Windows.Forms.Panel
$card.Location = New-Object System.Drawing.Point(24, 58)
$card.Size = New-Object System.Drawing.Size(436, 152)
$card.BackColor = $cardBg
$card.BorderStyle = 'FixedSingle'
$form.Controls.Add($card)

$stepLbl = New-Object System.Windows.Forms.Label
$stepLbl.Text = "Etapa 1/4: Encerrando $AppName..."
$stepLbl.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 9.5)
$stepLbl.ForeColor = $textColor
$stepLbl.Location = New-Object System.Drawing.Point(16, 14)
$stepLbl.Size = New-Object System.Drawing.Size(404, 22)
$card.Controls.Add($stepLbl)

$progressBar = New-Object System.Windows.Forms.ProgressBar
$progressBar.Location = New-Object System.Drawing.Point(16, 44)
$progressBar.Size = New-Object System.Drawing.Size(404, 18)
$progressBar.Minimum = 0
$progressBar.Maximum = 100
$progressBar.Value = 0
$progressBar.Style = 'Continuous'
$card.Controls.Add($progressBar)

$statsLbl = New-Object System.Windows.Forms.Label
$statsLbl.Text = "Preparando download de $AssetName..."
$statsLbl.Font = New-Object System.Drawing.Font('Segoe UI', 9)
$statsLbl.ForeColor = $mutedColor
$statsLbl.Location = New-Object System.Drawing.Point(16, 70)
$statsLbl.Size = New-Object System.Drawing.Size(404, 20)
$card.Controls.Add($statsLbl)

$infoLbl = New-Object System.Windows.Forms.Label
$infoLbl.Text = "Origem: github.com/$Repo`nDestino: $AppDir`nSuas capturas em captures/ serao preservadas."
$infoLbl.Font = New-Object System.Drawing.Font('Segoe UI', 8)
$infoLbl.ForeColor = $mutedColor
$infoLbl.Location = New-Object System.Drawing.Point(16, 96)
$infoLbl.Size = New-Object System.Drawing.Size(404, 48)
$card.Controls.Add($infoLbl)

$closeBtn = New-Object System.Windows.Forms.Button
$closeBtn.Text = 'Fechar'
$closeBtn.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 9)
$closeBtn.Size = New-Object System.Drawing.Size(110, 32)
$closeBtn.Location = New-Object System.Drawing.Point(350, 218)
$closeBtn.BackColor = $cardBg
$closeBtn.ForeColor = $textColor
$closeBtn.FlatStyle = 'Flat'
$closeBtn.Visible = $false
$closeBtn.Add_Click({{ $form.Close() }})
$form.Controls.Add($closeBtn)

$footerLbl = New-Object System.Windows.Forms.Label
$footerLbl.Text = 'Nao feche esta janela durante a atualizacao.'
$footerLbl.Font = New-Object System.Drawing.Font('Segoe UI', 8.5)
$footerLbl.ForeColor = $mutedColor
$footerLbl.Location = New-Object System.Drawing.Point(24, 224)
$footerLbl.Size = New-Object System.Drawing.Size(320, 20)
$form.Controls.Add($footerLbl)

function Pump-UI {{
    [System.Windows.Forms.Application]::DoEvents()
}}

function Set-UiState([string]$step, [string]$stats, [int]$pct) {{
    $stepLbl.Text = $step
    $statsLbl.Text = $stats
    if ($pct -ge 0 -and $pct -le 100) {{
        $progressBar.Style = 'Continuous'
        $progressBar.Value = $pct
    }}
    Pump-UI
}}

$script:hasStarted = $false
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 120
$timer.Add_Tick({{
    if ($script:hasStarted) {{ return }}
    $script:hasStarted = $true
    $timer.Stop()

    try {{
        # 1) Aguarda o FaceTracker fechar completamente
        Set-UiState "Etapa 1/4: Encerrando $AppName..." "Aguardando liberacao dos arquivos..." 2
        $waited = 0
        while ($waited -lt 20) {{
            $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
            if (-not $proc) {{ break }}
            Start-Sleep -Milliseconds 300
            $waited++
            Pump-UI
        }}
        Start-Sleep -Milliseconds 400

        # 2) Download com barra de progresso real (MB baixados, total e MB/s)
        Set-UiState "Etapa 2/4: Baixando $AssetName..." "Conectando ao GitHub Releases..." 5
        $req = [System.Net.HttpWebRequest]::Create($DownloadUrl)
        $req.UserAgent = "{USER_AGENT}"
        $req.AllowAutoRedirect = $true
        $req.Timeout = 30000
        $req.ReadWriteTimeout = 60000

        $resp = $req.GetResponse()
        $totalBytes = $resp.ContentLength
        if ($totalBytes -le 0 -and $ExpectedSize -gt 0) {{
            $totalBytes = $ExpectedSize
        }}

        $inStream = $resp.GetResponseStream()
        $outStream = [System.IO.File]::Create($ZipPath)
        $buffer = New-Object byte[] 65536
        $downloaded = [long]0
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $lastUiTick = [long]0

        try {{
            while (($read = $inStream.Read($buffer, 0, $buffer.Length)) -gt 0) {{
                $outStream.Write($buffer, 0, $read)
                $downloaded += $read

                if (($sw.ElapsedMilliseconds - $lastUiTick) -ge 100) {{
                    $lastUiTick = $sw.ElapsedMilliseconds
                    $dlMB = [math]::Round($downloaded / 1MB, 1)
                    $elapsedSec = [math]::Max(0.1, $sw.Elapsed.TotalSeconds)
                    $speedMB = [math]::Round(($downloaded / 1MB) / $elapsedSec, 2)

                    if ($totalBytes -gt 0) {{
                        $totMB = [math]::Round($totalBytes / 1MB, 1)
                        $pct = [int][math]::Min(80, 5 + (($downloaded * 75.0) / $totalBytes))
                        $realPct = [int][math]::Min(100, ($downloaded * 100.0) / $totalBytes)
                        Set-UiState "Etapa 2/4: Baixando $AssetName..." "$dlMB MB / $totMB MB ($realPct%)  -  $speedMB MB/s" $pct
                    }} else {{
                        Set-UiState "Etapa 2/4: Baixando $AssetName..." "$dlMB MB baixados  -  $speedMB MB/s" 45
                    }}
                }}
            }}
        }} finally {{
            $outStream.Close()
            $inStream.Close()
            $resp.Close()
        }}

        # 3) Extracao do pacote
        Set-UiState "Etapa 3/4: Extraindo arquivos da versao $NewVersion..." "Descompactando $AssetName..." 84
        if (Test-Path $ExtractDir) {{ Remove-Item $ExtractDir -Recurse -Force }}
        [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $ExtractDir)
        Pump-UI

        $entries = Get-ChildItem -Path $ExtractDir
        if ($entries.Count -eq 1 -and $entries[0].PSIsContainer) {{
            $sourceRoot = $entries[0].FullName
        }} else {{
            $sourceRoot = $ExtractDir
        }}

        # 4) Substituicao dos arquivos antigos pelos novos (preservando captures/)
        Set-UiState "Etapa 4/4: Substituindo arquivos antigos..." "Copiando novos arquivos para $AppDir..." 92
        $roboArgs = @($sourceRoot, $AppDir, '/E', '/IS', '/IT', '/R:5', '/W:1', '/XD', 'captures', '.venv', '.git')
        $robo = Start-Process -FilePath 'robocopy.exe' -ArgumentList $roboArgs -NoNewWindow -PassThru -Wait
        if ($robo.ExitCode -ge 8) {{
            throw "Robocopy falhou com codigo $($robo.ExitCode)."
        }}

        Set-UiState "Atualizacao concluida ($NewVersion)!" "Reiniciando $AppName..." 100
        $footerLbl.Text = 'Tudo pronto! Abrindo a nova versao...'
        $footerLbl.ForeColor = $accentColor
        Pump-UI
        Start-Sleep -Milliseconds 900

        if (Test-Path $RelaunchExe) {{
            Start-Process -FilePath $RelaunchExe -WorkingDirectory $AppDir
        }}

        # Limpeza do diretorio temporario em segundo plano apos fechar esta janela
        Start-Process -FilePath 'cmd.exe' -ArgumentList "/c timeout /t 2 /nobreak >nul & rmdir /s /q `"$StagingRoot`"" -WindowStyle Hidden
        $form.Close()
    }} catch {{
        $stepLbl.Text = 'Falha durante a atualizacao'
        $stepLbl.ForeColor = $errorColor
        $statsLbl.Text = $_.Exception.Message
        $footerLbl.Text = 'Voce pode tentar novamente ou baixar direto no GitHub.'
        $closeBtn.Visible = $true
        Pump-UI
    }}
}})

$form.Add_Shown({{ $timer.Start() }})
[void]$form.ShowDialog()
"""
    ps1_path.write_text(ps1_content, encoding="utf-8-sig")
    return ps1_path


def launch_gui_updater(ps1_path: Path) -> None:
    """Inicia a janela do atualizador desacoplada do processo atual."""
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = subprocess.DETACHED_PROCESS | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-STA",
            "-File",
            str(ps1_path),
        ],
        creationflags=creation_flags,
        close_fds=True,
    )


def start_update_check_async(
    app_dir: Path,
    on_restart_requested: Callable[[Path], None],
) -> threading.Thread:
    """
    Executa a verificação de atualização em background.
    Se o usuário confirmar a atualização portátil, prepara imediatamente o script GUI
    em %TEMP% e chama on_restart_requested(ps1_path) para fechar o FaceTracker na hora
    e abrir a janela de download/substituição.
    """

    def _worker() -> None:
        release = check_latest_release()
        if release is None:
            return

        play_sound("update")

        short_notes = release.notes[:320] + ("..." if len(release.notes) > 320 else "")
        notes_block = f"\n\nNovidades:\n{short_notes}" if short_notes else ""
        size_mb = f" ({release.asset_size / (1024 * 1024):.1f} MB)" if release.asset_size > 0 else ""
        is_frozen = bool(getattr(sys, "frozen", False))

        if is_frozen and release.download_url:
            prompt = (
                f"Uma nova versão do {APP_NAME} está disponível no GitHub!\n\n"
                f"Versão atual: v{APP_VERSION}\n"
                f"Nova versão: {release.tag_name}{size_mb}"
                f"{notes_block}\n\n"
                "Ao clicar em Sim, o FaceTracker será fechado e o atualizador abrirá\n"
                "para baixar e substituir os arquivos automaticamente."
            )
            if not _ask_yes_no_windows(f"Atualização disponível - {APP_NAME}", prompt):
                return

            try:
                ps1_path = create_gui_updater_script(release, app_dir)
                on_restart_requested(ps1_path)
            except Exception as exc:  # noqa: BLE001
                _show_error_windows(
                    f"Erro na atualização - {APP_NAME}",
                    f"Não foi possível iniciar o atualizador {release.tag_name}.\n\nDetalhes: {exc}",
                )
        else:
            prompt = (
                f"Uma nova versão do {APP_NAME} ({release.tag_name}) está disponível no GitHub!\n"
                f"Versão atual: v{APP_VERSION}"
                f"{notes_block}\n\n"
                "Deseja abrir a página de download no GitHub?"
            )
            if _ask_yes_no_windows(f"Atualização disponível - {APP_NAME}", prompt):
                webbrowser.open(release.html_url)

    thread = threading.Thread(target=_worker, name="GitHubUpdater", daemon=True)
    thread.start()
    return thread
