@echo off
chcp 65001 >nul
rem Запускает окно программы без консоли. Ярлык можно сделать на этот файл
rem или сразу на ".venv\Scripts\pythonw.exe" с параметром "golosdownload.pyw".
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    echo Окружение не создано. Сначала запустите setup.bat
    echo ^(от имени администратора, если программа лежит в Program Files^).
    pause
    exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0golosdownload.pyw"
