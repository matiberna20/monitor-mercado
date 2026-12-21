@echo off
REM Arranca Jarvis (OpenJarvis) con el bot de Telegram para usarlo desde el celular.
REM Responde con un modelo local (Ollama): no usa la API de Claude.
REM Antes, una sola vez: monitor openjarvis-config --celular --guardar (ver README, seccion 4q).
REM Doble clic para iniciarlo, o programalo en el Programador de tareas de Windows.
cd /d "%~dp0"
where jarvis >nul 2>nul
if errorlevel 1 (
    echo No encontre el comando "jarvis". Instala OpenJarvis (ver README, seccion 4p^) y volve a abrir esta ventana.
    pause
    exit /b 1
)
REM Ollama suele quedar corriendo solo despues de instalarlo; si no, lo arrancamos.
where ollama >nul 2>nul && (ollama list >nul 2>nul || start "" /min ollama serve)
jarvis serve
pause
