# RC75 — Ollama starts without black windows

Operator report: after a restart of the computer about a dozen black windows open and close within ten seconds.

When the local model was needed and Ollama was not running, the application started `ollama serve` with the Windows flags CREATE_NO_WINDOW and DETACHED_PROCESS together. Windows ignores the first one then and the server gets no console, so every helper that Ollama starts to look for a graphics card opened a window of its own. The separate server also held port 11434, and Ollama's tray program, which starts with Windows, restarted its own server every second for as long as the computer was on.

RC75 starts Ollama's own tray program with `--hide --fast-startup`, the way Ollama's command line does. Without that program it starts `ollama serve` with one hidden console. Ollama gets 30 seconds to answer instead of 15: it answers only after its search for a graphics card, and one start on the operator laptop took 15.3 seconds.

If the application starts Ollama before Windows does, the later copy that starts with Windows shows Ollama's ordinary window once. Switching off Ollama under Settings, Apps, Startup prevents it.

Publishing, media, model choice and network behaviour are unchanged. The same fix is in Telegram Autopilot 2.4.34.
