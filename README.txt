ComfyUI Studio — Портативный каталог, Галерея, LLM-генератор и загрузчик Civitai
================================================================================

КАК РАБОТАЕТ САЙТ
-----------------
1. Локальный сервер (server.py) написан на чистом Python 3 (без pip install).
   Он поднимает веб-интерфейс на http://127.0.0.1:8765.
2. При каждом открытии или нажатии «Обновить» сервер сам сканирует твою папку
   ComfyUI:
   - models/loras/ -> вкладка «LoRA» (читает превью .png/.jpg, .civitai.info, .txt)
   - models/checkpoints/ и models/diffusion_models/ -> вкладка «Модели»
   - output/ -> вкладка «Галерея» (читает Positive, Negative и Seed прямо из PNG)
3. Вкладка «Скачать с Civitai» ходит в API civitai.com и civitai.red,
   показывает все версии модели, скачивает .safetensors в models/loras или
   models/checkpoints и сохраняет рядом обложку + .civitai.info с тегами.
4. Вкладка «Генератор LLM» отправляет запросы из браузера в локальную Ollama
   (http://127.0.0.1:11434). Для Gemma 4 автоматически отключается thinking.


КАК УСТАНОВИТЬ НА ДРУГОЙ ПК (ПОШАГОВЫЙ ГАЙД)
---------------------------------------------
Шаг 1. Установи базовые программы
- Python 3.8+ (на Linux обычно уже есть; на Windows скачай с python.org,
  при установке поставь галочку "Add Python to PATH").
- ComfyUI (папка с твоими моделями и output).

Шаг 2. Распакуй ComfyUI_Studio_Portable.zip
- Распакуй архив в любую папку (например, D:\ComfyUI_Studio или ~/Проекты/ComfyUI_Studio).
- Запусти:
  * Windows: двойной клик по start.bat
  * Linux / macOS: ./start.sh (или python3 server.py)
- Откроется http://127.0.0.1:8765.
- Перейди во вкладку «Настройки», впиши путь к папке ComfyUI и (если нужно
  качать модели с авторизацией) свой Civitai API Key (брать в настройках
  аккаунта на civitai.com -> API Keys). Нажми «Сохранить и пересканировать».

Шаг 3. Подключи локальную нейросеть для промптов (Ollama)
- Установи Ollama:
  * Windows / macOS: скачай установщик с https://ollama.com/download
  * Linux: curl -fsSL https://ollama.com/install.sh | sh
- Скачай умную модель без жёсткой цензуры (7.6 ГБ, тянет на 8 ГБ VRAM + RAM):
  ollama pull huihui_ai/gemma-4-abliterated:12b
  (или лёгкую быструю на 4.7 ГБ: ollama pull huihui_ai/qwen2.5-abliterate:7b)
- Убедись, что Ollama запущена (на Linux при открытии локального HTML через file://
  нужен OLLAMA_ORIGINS="*", а при запуске через server.py на 127.0.0.1:8765
  можно просто запускать `ollama serve`).

Шаг 4. Свои шаблоны промптов
- Клади любые .txt файлы с системными инструкциями в папку prompts/ рядом с
  server.py — они автоматически появятся в виде кнопок во вкладке «Генератор LLM».
