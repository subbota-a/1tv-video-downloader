@echo off
rem Запускает загрузчик из виртуального окружения. Пример: download.bat "https://www.1tv.ru/shows/..."
setlocal
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Окружение не создано. Сначала запустите setup.bat
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0download.py" %*
