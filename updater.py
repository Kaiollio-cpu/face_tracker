"""
Sistema de verificação e atualização automática do FaceTracker via GitHub Releases.
- Consulta a API pública do GitHub em segundo plano (sem travar a câmera).
- Se existir uma versão mais nova, pergunta ao usuário via janela nativa do Windows.
- Em modo portátil (.exe), baixa o novo FaceTracker-Windows.zip, extrai e aplica a
  atualização preservando a pasta captures/, reiniciando o aplicativo automaticamente.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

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


def check_latest_release(timeout: float = 5.0) -> Optional[ReleaseInfo]:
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
        # Sem internet, sem releases publicadas ainda (404) ou erro temporário: ignora silenciosamente
        return None

    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name or not is_newer_version(tag_name, APP_VERSION):
        return None

    html_url = str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest")
    notes = str(data.get("body") or "").strip()

    download_url: Optional[str] = None
    asset_name: Optional[str] = None
    assets = data.get("assets") or []

    # Prioriza o asset portátil exato (FaceTracker-Windows.zip); fallback para qualquer .zip
    for asset in assets:
        name = str(asset.get("name") or "")
        url = asset.get("browser_download_url")
        if name.lower() == PORTABLE_ASSET_NAME.lower() and url:
            download_url = str(url)
            asset_name = name
            break

    if not download_url:
        for asset in assets:
            name = str(asset.get("name") or "")
            url = asset.get("browser_download_url")
            if name.lower().endswith(".zip") and url:
                download_url = str(url)
                asset_name = name
                break

    return ReleaseInfo(
        version=tag_name.lstrip("vV"),
        tag_name=tag_name,
        html_url=html_url,
        download_url=download_url,
        asset_name=asset_name,
        notes=notes,
    )


def _ask_yes_no_windows(title: str, message: str) -> bool:
    """Exibe caixa de diálogo nativa Sim/Não do Windows (sem dependências extras)."""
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


def _find_extracted_app_root(extract_dir: Path) -> Path:
    """Se o ZIP contiver uma única pasta raiz (ex.: FaceTracker/), entra nela."""
    entries = [p for p in extract_dir.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return extract_dir


def download_and_prepare_portable_update(release: ReleaseInfo, app_dir: Path) -> Path:
    """
    Baixa o ZIP portátil da release, extrai em %TEMP% e gera o script apply_update.bat
    que substituirá os arquivos assim que o FaceTracker.exe encerrar.
    """
    if not release.download_url:
        raise RuntimeError("A release do GitHub não contém um arquivo .zip portátil.")

    staging_root = Path(tempfile.mkdtemp(prefix=f"{APP_NAME}_update_{release.version}_"))
    zip_path = staging_root / (release.asset_name or PORTABLE_ASSET_NAME)
    extract_dir = staging_root / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)

    req = urllib.request.Request(release.download_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as out:
        shutil.copyfileobj(resp, out)

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    source_root = _find_extracted_app_root(extract_dir)
    exe_name = Path(sys.executable).name if getattr(sys, "frozen", False) else f"{APP_NAME}.exe"
    relaunch_exe = app_dir / exe_name
    pid = os.getpid()

    bat_path = staging_root / "apply_update.bat"
    bat_content = f"""@echo off
setlocal
chcp 65001 >nul
echo Atualizando {APP_NAME} para a versao {release.tag_name}...

:waitloop
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto waitloop
)

timeout /t 1 /nobreak >nul
robocopy "{source_root}" "{app_dir}" /E /IS /IT /R:5 /W:1 /XD "captures" ".venv" ".git" >nul
if exist "{relaunch_exe}" (
    start "" "{relaunch_exe}"
)

rmdir /s /q "{staging_root}" 2>nul
endlocal
exit /b 0
"""
    bat_path.write_text(bat_content, encoding="utf-8")
    return bat_path


def launch_updater_script(bat_path: Path) -> None:
    """Inicia o script de atualização desacoplado do processo atual."""
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        creationflags=creation_flags,
        close_fds=True,
    )


def start_update_check_async(
    app_dir: Path,
    on_restart_requested: Callable[[Path], None],
) -> threading.Thread:
    """
    Executa a verificação de atualização em background.
    Se o usuário confirmar a atualização portátil, baixa os arquivos e chama
    on_restart_requested(bat_path) para o app liberar a câmera e encerrar.
    """

    def _worker() -> None:
        release = check_latest_release()
        if release is None:
            return

        short_notes = release.notes[:350] + ("..." if len(release.notes) > 350 else "")
        notes_block = f"\n\nNovidades:\n{short_notes}" if short_notes else ""
        is_frozen = bool(getattr(sys, "frozen", False))

        if is_frozen and release.download_url:
            prompt = (
                f"Uma nova versão do {APP_NAME} está disponível no GitHub!\n\n"
                f"Versão atual: v{APP_VERSION}\n"
                f"Nova versão: {release.tag_name}"
                f"{notes_block}\n\n"
                "Deseja baixar e atualizar automaticamente agora?"
            )
            if not _ask_yes_no_windows(f"Atualização disponível - {APP_NAME}", prompt):
                return

            try:
                print(f"[UPDATER] Baixando atualização {release.tag_name}...")
                bat_path = download_and_prepare_portable_update(release, app_dir)
                print(f"[UPDATER] Atualização pronta. Reiniciando para aplicar {release.tag_name}...")
                on_restart_requested(bat_path)
            except Exception as exc:  # noqa: BLE001
                _show_error_windows(
                    f"Erro na atualização - {APP_NAME}",
                    f"Não foi possível baixar a atualização {release.tag_name}.\n\nDetalhes: {exc}",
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
