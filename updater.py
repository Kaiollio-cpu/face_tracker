"""
Sistema de verificação e atualização automática do FaceTracker via GitHub Releases.
- Consulta a API pública do GitHub em segundo plano (sem travar o menu ou a câmera).
- Se existir versão mais nova, pergunta ao usuário via janela nativa do Windows.
- Ao clicar em Sim:
  1. Gera um atualizador gráfico independente (WinForms escuro minimalista) em %TEMP%.
  2. Encerra o FaceTracker imediatamente (liberando câmera e arquivos).
  3. O atualizador baixa o .zip de forma assíncrona (WebClient.DownloadFileAsync) com
     barra de progresso fluida, MB baixados / total e velocidade (MB/s).
  4. Extrai e usa robocopy /MIR para REMOVER arquivos antigos/obsoletos e substituir
     pelos novos (preservando captures/), reiniciando automaticamente o novo FaceTracker.exe.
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


def _find_icon_path(app_dir: Path) -> str:
    candidates = [
        app_dir / "_internal" / "assets" / "icon.ico",
        app_dir / "assets" / "icon.ico",
        Path(__file__).resolve().parent / "assets" / "icon.ico",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return ""


def create_gui_updater_script(
    release: ReleaseInfo,
    app_dir: Path,
    target_pid: Optional[int] = None,
    relaunch_after: bool = True,
) -> Path:
    """
    Gera um atualizador gráfico standalone (WinForms escuro minimalista) em %TEMP%.
    - Usa WebClient.DownloadFileAsync para barra de progresso real sem travar a janela.
    - Usa robocopy /MIR /XD captures .venv .git para remover arquivos antigos e instalar os novos.
    """
    if not release.download_url:
        raise RuntimeError("A release do GitHub não contém um arquivo .zip portátil.")

    staging_root = Path(tempfile.mkdtemp(prefix=f"{APP_NAME}_updater_{release.version}_"))
    exe_name = Path(sys.executable).name if getattr(sys, "frozen", False) else f"{APP_NAME}.exe"
    relaunch_exe = app_dir / exe_name
    pid = os.getpid() if target_pid is None else int(target_pid)
    icon_str = _find_icon_path(app_dir)

    ps1_path = staging_root / "updater_gui.ps1"
    ps1_content = f"""$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem

try {{
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12 -bor [System.Net.SecurityProtocolType]::Tls13
}} catch {{
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
}}

$AppName = {_ps_quote(APP_NAME)}
$OldVersion = {_ps_quote("v" + APP_VERSION)}
$NewVersion = {_ps_quote(release.tag_name)}
$Repo = {_ps_quote(GITHUB_REPO)}
$DownloadUrl = {_ps_quote(release.download_url)}
$AssetName = {_ps_quote(release.asset_name or PORTABLE_ASSET_NAME)}
$ExpectedSize = {int(release.asset_size)}
$AppDir = {_ps_quote(str(app_dir))}
$RelaunchExe = {_ps_quote(str(relaunch_exe))}
$RelaunchAfter = ${str(bool(relaunch_after)).lower()}
$StagingRoot = {_ps_quote(str(staging_root))}
$IconPath = {_ps_quote(icon_str)}
$TargetPid = {pid}
$ZipPath = Join-Path $StagingRoot $AssetName
$ExtractDir = Join-Path $StagingRoot 'extracted'
$LogPath = Join-Path $StagingRoot 'updater.log'

function Write-Log([string]$msg) {{
    try {{
        Add-Content -Path $LogPath -Value ("[" + (Get-Date -Format 'HH:mm:ss') + "] " + $msg)
    }} catch {{}}
}}

[System.Windows.Forms.Application]::EnableVisualStyles()

$bg = [System.Drawing.Color]::FromArgb(13, 15, 20)
$cardBg = [System.Drawing.Color]::FromArgb(21, 25, 34)
$textColor = [System.Drawing.Color]::FromArgb(243, 244, 246)
$mutedColor = [System.Drawing.Color]::FromArgb(142, 152, 168)
$accentColor = [System.Drawing.Color]::FromArgb(16, 185, 129)
$errorColor = [System.Drawing.Color]::FromArgb(244, 63, 94)

$form = New-Object System.Windows.Forms.Form
$form.Text = "$AppName - Atualizando para $NewVersion"
$form.Size = New-Object System.Drawing.Size(510, 305)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $true
$form.BackColor = $bg
$form.ForeColor = $textColor
$form.TopMost = $true

if ($IconPath -and (Test-Path $IconPath)) {{
    try {{ $form.Icon = New-Object System.Drawing.Icon($IconPath) }} catch {{}}
}}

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
$verLbl.Location = New-Object System.Drawing.Point(336, 23)
$verLbl.Size = New-Object System.Drawing.Size(134, 22)
$verLbl.TextAlign = 'MiddleRight'
$form.Controls.Add($verLbl)

$card = New-Object System.Windows.Forms.Panel
$card.Location = New-Object System.Drawing.Point(24, 58)
$card.Size = New-Object System.Drawing.Size(446, 158)
$card.BackColor = $cardBg
$card.BorderStyle = 'FixedSingle'
$form.Controls.Add($card)

$stepLbl = New-Object System.Windows.Forms.Label
$stepLbl.Text = "Etapa 1/4: Encerrando $AppName..."
$stepLbl.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 9.5)
$stepLbl.ForeColor = $textColor
$stepLbl.Location = New-Object System.Drawing.Point(16, 14)
$stepLbl.Size = New-Object System.Drawing.Size(412, 22)
$card.Controls.Add($stepLbl)

$progressBar = New-Object System.Windows.Forms.ProgressBar
$progressBar.Location = New-Object System.Drawing.Point(16, 44)
$progressBar.Size = New-Object System.Drawing.Size(412, 20)
$progressBar.Minimum = 0
$progressBar.Maximum = 100
$progressBar.Value = 0
$progressBar.Style = 'Continuous'
$card.Controls.Add($progressBar)

$statsLbl = New-Object System.Windows.Forms.Label
$statsLbl.Text = "Preparando download de $AssetName..."
$statsLbl.Font = New-Object System.Drawing.Font('Segoe UI', 9)
$statsLbl.ForeColor = $mutedColor
$statsLbl.Location = New-Object System.Drawing.Point(16, 72)
$statsLbl.Size = New-Object System.Drawing.Size(412, 20)
$card.Controls.Add($statsLbl)

$infoLbl = New-Object System.Windows.Forms.Label
$infoLbl.Text = "Origem: github.com/$Repo`nDestino: $AppDir`nArquivos antigos serao removidos e substituidos (captures/ preservada)."
$infoLbl.Font = New-Object System.Drawing.Font('Segoe UI', 8)
$infoLbl.ForeColor = $mutedColor
$infoLbl.Location = New-Object System.Drawing.Point(16, 98)
$infoLbl.Size = New-Object System.Drawing.Size(412, 48)
$card.Controls.Add($infoLbl)

$closeBtn = New-Object System.Windows.Forms.Button
$closeBtn.Text = 'Fechar'
$closeBtn.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 9)
$closeBtn.Size = New-Object System.Drawing.Size(110, 32)
$closeBtn.Location = New-Object System.Drawing.Point(360, 224)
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
$footerLbl.Location = New-Object System.Drawing.Point(24, 230)
$footerLbl.Size = New-Object System.Drawing.Size(330, 20)
$form.Controls.Add($footerLbl)

function Pump-UI {{
    [System.Windows.Forms.Application]::DoEvents()
}}

function Set-UiState([string]$step, [string]$stats, [int]$pct) {{
    $stepLbl.Text = $step
    $statsLbl.Text = $stats
    if ($pct -ge 0 -and $pct -le 100) {{
        $progressBar.Value = $pct
    }}
    Pump-UI
}}

function Show-UpdateError([string]$errMsg) {{
    Write-Log "ERRO: $errMsg"
    $stepLbl.Text = 'Falha durante a atualizacao'
    $stepLbl.ForeColor = $errorColor
    $statsLbl.Text = $errMsg
    $footerLbl.Text = 'Log salvo em: ' + $LogPath
    $closeBtn.Visible = $true
    Pump-UI
}}

$script:wc = $null
$script:sw = $null
$script:lastTick = [long]0

function Apply-ExtractedUpdate {{
    try {{
        if (-not (Test-Path $ZipPath) -or (Get-Item $ZipPath).Length -lt 1024) {{
            throw "Arquivo baixado invalido ou incompleto."
        }}

        # 3) Extracao
        Set-UiState "Etapa 3/4: Extraindo arquivos da versao $NewVersion..." "Descompactando $AssetName..." 84
        Write-Log "Extraindo $ZipPath..."
        if (Test-Path $ExtractDir) {{ Remove-Item $ExtractDir -Recurse -Force }}
        [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $ExtractDir)
        Pump-UI

        $entries = @(Get-ChildItem -Path $ExtractDir)
        if ($entries.Count -eq 1 -and $entries[0].PSIsContainer) {{
            $sourceRoot = $entries[0].FullName
        }} else {{
            $sourceRoot = $ExtractDir
        }}

        # 4) Remove arquivos antigos/obsoletos e substitui pelos novos (/MIR preservando captures/)
        Set-UiState "Etapa 4/4: Removendo arquivos antigos e instalando novos..." "Atualizando $AppDir..." 92
        Write-Log "Substituindo arquivos com robocopy /MIR de $sourceRoot para $AppDir"
        if (-not (Test-Path $AppDir)) {{ New-Item -ItemType Directory -Force -Path $AppDir | Out-Null }}

        $roboArgs = @($sourceRoot, $AppDir, '/MIR', '/R:5', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/XD', 'captures', '.venv', '.git')
        $robo = Start-Process -FilePath 'robocopy.exe' -ArgumentList $roboArgs -NoNewWindow -PassThru -Wait
        if ($robo.ExitCode -ge 8) {{
            throw "Robocopy falhou com codigo $($robo.ExitCode)."
        }}

        Set-UiState "Atualizacao concluida ($NewVersion)!" "Arquivos antigos removidos e nova versao instalada." 100
        $footerLbl.Text = 'Tudo pronto! Reiniciando ' + $AppName + '...'
        $footerLbl.ForeColor = $accentColor
        Write-Log "Atualizacao concluida com sucesso!"
        Pump-UI
        Start-Sleep -Milliseconds 900

        if ($RelaunchAfter -and (Test-Path $RelaunchExe)) {{
            Start-Process -FilePath $RelaunchExe -WorkingDirectory $AppDir
        }}

        Start-Process -FilePath 'cmd.exe' -ArgumentList "/c timeout /t 2 /nobreak >nul & rmdir /s /q `"$StagingRoot`"" -WindowStyle Hidden
        $form.Close()
    }} catch {{
        Show-UpdateError $_.Exception.Message
    }}
}}

$script:hasStarted = $false
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 100
$timer.Add_Tick({{
    if ($script:hasStarted) {{ return }}
    $script:hasStarted = $true
    $timer.Stop()

    try {{
        Write-Log "Iniciando atualizacao $OldVersion -> $NewVersion | URL=$DownloadUrl"

        # 1) Aguarda o processo antigo encerrar (e garante fechamento apos 5s)
        Set-UiState "Etapa 1/4: Encerrando $AppName..." "Aguardando liberacao dos arquivos antigos..." 2
        if ($TargetPid -gt 0) {{
            $waited = 0
            while ($waited -lt 16) {{
                $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
                if (-not $proc) {{ break }}
                Start-Sleep -Milliseconds 300
                $waited++
                Pump-UI
            }}
            $stillAlive = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
            if ($stillAlive) {{
                try {{ Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue }} catch {{}}
                Start-Sleep -Milliseconds 500
            }}
        }}

        # 2) Download assincrono com barra de progresso real
        Set-UiState "Etapa 2/4: Baixando $AssetName..." "Conectando ao GitHub Releases..." 5
        $script:sw = [System.Diagnostics.Stopwatch]::StartNew()
        $script:lastTick = [long]0
        $script:wc = New-Object System.Net.WebClient
        $script:wc.Headers.Add('User-Agent', "{USER_AGENT}")

        $script:wc.add_DownloadProgressChanged({{
            param($sender, $e)
            if (($script:sw.ElapsedMilliseconds - $script:lastTick) -lt 80 -and $e.ProgressPercentage -lt 100) {{ return }}
            $script:lastTick = $script:sw.ElapsedMilliseconds
            $dlBytes = [long]$e.BytesReceived
            $totBytes = [long]$e.TotalBytesToReceive
            if ($totBytes -le 0 -and $ExpectedSize -gt 0) {{ $totBytes = $ExpectedSize }}

            $dlMB = [math]::Round($dlBytes / 1MB, 1)
            $elapsed = [math]::Max(0.1, $script:sw.Elapsed.TotalSeconds)
            $speedMB = [math]::Round(($dlBytes / 1MB) / $elapsed, 2)

            if ($totBytes -gt 0) {{
                $totMB = [math]::Round($totBytes / 1MB, 1)
                $realPct = [int][math]::Min(100, ($dlBytes * 100.0) / $totBytes)
                $barPct = [int][math]::Min(80, 5 + ($realPct * 0.75))
                $stepLbl.Text = "Etapa 2/4: Baixando $AssetName ($realPct%)..."
                $statsLbl.Text = "$dlMB MB / $totMB MB  -  $speedMB MB/s"
                $progressBar.Value = $barPct
            }} else {{
                $stepLbl.Text = "Etapa 2/4: Baixando $AssetName..."
                $statsLbl.Text = "$dlMB MB baixados  -  $speedMB MB/s"
                $progressBar.Value = 45
            }}
        }})

        $script:wc.add_DownloadFileCompleted({{
            param($sender, $e)
            try {{
                if ($e.Cancelled) {{
                    Show-UpdateError 'Download cancelado.'
                    return
                }}
                if ($null -ne $e.Error) {{
                    Show-UpdateError $e.Error.Message
                    return
                }}
                $script:wc.Dispose()
                Apply-ExtractedUpdate
            }} catch {{
                Show-UpdateError $_.Exception.Message
            }}
        }})

        $uri = New-Object System.Uri($DownloadUrl)
        $script:wc.DownloadFileAsync($uri, $ZipPath)
    }} catch {{
        Show-UpdateError $_.Exception.Message
    }}
}})

$form.Add_Shown({{ $timer.Start() }})
[void]$form.ShowDialog()
"""
    ps1_path.write_text(ps1_content, encoding="utf-8-sig")
    return ps1_path


def launch_gui_updater(ps1_path: Path) -> None:
    """
    Inicia a janela do atualizador de forma segura tanto em Python quanto em
    executável PyInstaller --windowed (onde stdin/stdout/stderr são None).
    """
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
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
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )


def start_update_check_async(
    app_dir: Path,
    on_restart_requested: Callable[[Path], None],
) -> threading.Thread:
    """
    Executa a verificação de atualização em background.
    Se o usuário confirmar a atualização portátil, prepara o atualizador gráfico
    em %TEMP% e chama on_restart_requested(ps1_path) para fechar o FaceTracker
    imediatamente e iniciar o download com barra de progresso.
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
                "com barra de progresso para baixar e substituir os arquivos antigos."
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
