@echo off
rem kvit voice trainer: train a command recogniser on the names in your Home Assistant.
rem Everything it needs is in this folder: Python, the libraries, the voices and Whistle's
rem engine and model. It keeps pairings in "state" and manual training in "work",
rem and downloads nothing. https://github.com/kvit-s/kvit-voice-trainer has the details.
rem
rem     kvit-voice-trainer.cmd --from-snapshot home-assistant.json --room kitchen
setlocal
set "HERE=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONHOME="
set "PYTHONPATH="
set "CACTUS_LIB_PATH="
set "CACTUS_WHISTLE_WEIGHTS="
set "NEEDLE_TELEMETRY=0"
set "CACTUS_TELEMETRY=0"
set "DO_NOT_TRACK=1"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "HF_HUB_OFFLINE=1"
set "XDG_CACHE_HOME=%HERE%cache"
set "HF_HOME=%HERE%cache\huggingface"
if "%~1"=="" (
    start "" "%HERE%python\pythonw.exe" "%HERE%app\tools\trainer_app.py" auto
    exit /b
)
"%HERE%python\python.exe" "%HERE%app\tools\trainer_app.py" auto %*
exit /b %ERRORLEVEL%
