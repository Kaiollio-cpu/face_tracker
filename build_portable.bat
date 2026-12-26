@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

cd /d "%~dp0"
echo ====================================================
echo   FACE TRACKER - Build Portatil (Windows .exe/.zip)
echo ====================================================

set "VENV_PY=.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [0/3] Criando ambiente virtual .venv e instalando dependencias...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Falha ao criar .venv. Verifique se o Python esta instalado.
        pause
        exit /b 1
    )
    "%VENV_PY%" -m pip install --upgrade pip --quiet
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar dependencias do requirements.txt.
        pause
        exit /b 1
    )
)

if not exist "models\face_landmarker.task" (
    echo [ERRO] Modelo models\face_landmarker.task nao encontrado. Execute start.bat primeiro.
    pause
    exit /b 1
)

echo [1/3] Instalando/verificando PyInstaller...
"%VENV_PY%" -m pip install pyinstaller --quiet
if errorlevel 1 (
    echo [ERRO] Falha ao instalar PyInstaller.
    pause
    exit /b 1
)

echo [2/3] Gerando aplicativo portatil em dist\FaceTracker\...
if exist "build" rmdir /s /q "build"
if exist "dist\FaceTracker" rmdir /s /q "dist\FaceTracker"
if exist "dist\FaceTracker-Windows.zip" del /f /q "dist\FaceTracker-Windows.zip"

"%VENV_PY%" -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onedir ^
    --windowed ^
    --name FaceTracker ^
    --icon "assets\icon.ico" ^
    --add-data "models\face_landmarker.task;models" ^
    --add-data "assets;assets" ^
    --collect-all mediapipe ^
    main.py

if errorlevel 1 (
    echo [ERRO] Falha ao gerar o executavel com PyInstaller.
    pause
    exit /b 1
)

if not exist "dist\FaceTracker\captures" mkdir "dist\FaceTracker\captures"
copy /y "README.md" "dist\FaceTracker\README.md" >nul

echo [3/3] Compactando pacote portatil em dist\FaceTracker-Windows.zip...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path 'dist\FaceTracker' -DestinationPath 'dist\FaceTracker-Windows.zip' -Force"
if errorlevel 1 (
    echo [ERRO] Falha ao gerar dist\FaceTracker-Windows.zip.
    pause
    exit /b 1
)

echo.
echo [OK] Build portatil concluido com sucesso!
echo      Pasta portatil: %cd%\dist\FaceTracker\FaceTracker.exe
echo      ZIP para GitHub Release: %cd%\dist\FaceTracker-Windows.zip
echo.
endlocal
exit /b 0
