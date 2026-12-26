@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

cd /d "%~dp0"
echo ============================================
echo   FACE TRACKER - Inicializacao Automatica
echo ============================================

set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "MODEL_DIR=models"
set "MODEL_FILE=%MODEL_DIR%\face_landmarker.task"
set "MODEL_URL=https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"

if not exist "%MODEL_DIR%" mkdir "%MODEL_DIR%"
if not exist "captures" mkdir "captures"

if not exist "%VENV_PY%" (
    echo [1/4] Criando ambiente virtual em %VENV_DIR%...
    py -3.11 --version >nul 2>&1
    if !errorlevel! equ 0 (
        echo Usando Python 3.11 para maxima compatibilidade com MediaPipe...
        py -3.11 -m venv "%VENV_DIR%"
    ) else (
        py -3.12 --version >nul 2>&1
        if !errorlevel! equ 0 (
            echo Usando Python 3.12...
            py -3.12 -m venv "%VENV_DIR%"
        ) else (
            python --version >nul 2>&1
            if !errorlevel! neq 0 (
                echo [ERRO] Python nao encontrado no PATH. Instale Python 3.10 ou superior.
                pause
                exit /b 1
            )
            python -m venv "%VENV_DIR%"
        )
    )
    if !errorlevel! neq 0 (
        echo [ERRO] Falha ao criar o ambiente virtual.
        pause
        exit /b 1
    )
) else (
    echo [1/4] Ambiente virtual encontrado.
)

echo [2/4] Ativando ambiente virtual e verificando dependencias...
call "%VENV_DIR%\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERRO] Falha ao ativar o ambiente virtual.
    pause
    exit /b 1
)

python -m pip install --upgrade pip --quiet
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERRO] Falha ao instalar dependencias do requirements.txt.
    pause
    exit /b 1
)

if not exist "%MODEL_FILE%" (
    echo [3/4] Baixando modelo oficial face_landmarker.task...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -Uri '%MODEL_URL%' -OutFile '%MODEL_FILE%' -UseBasicParsing"
    if errorlevel 1 (
        echo [ERRO] Falha ao baixar o modelo facial oficial. Verifique sua conexao com a internet.
        pause
        exit /b 1
    )
) else (
    echo [3/4] Modelo facial encontrado em %MODEL_FILE%.
)

echo [4/4] Iniciando FaceTracker...
python main.py
set "APP_EXIT=%errorlevel%"

if not "%APP_EXIT%"=="0" (
    echo.
    echo [ERRO] O aplicativo encerrou com codigo de erro %APP_EXIT%.
    pause
    exit /b %APP_EXIT%
)

endlocal
exit /b 0
