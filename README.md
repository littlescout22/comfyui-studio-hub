# ComfyUI Studio Hub

Локальный портативный веб-интерфейс для **ComfyUI** на чистом Python 3 (без внешних зависимостей и `pip install`): каталог LoRA и моделей, галерея с чтением промптов из PNG, загрузчик моделей с **Civitai / Civitai Red** и локальный **LLM-генератор промптов** через **Ollama**.

---

## Возможности

- **Каталог LoRA и моделей**
  - Автоматически сканирует `ComfyUI/models/loras`, `checkpoints` и `diffusion_models`.
  - Подхватывает превью (`.png`, `.jpg`, `.webp`), триггер-теги и описания из `.civitai.info` / `.json` / `.txt`.
  - Цветовая маркировка по базовым моделям (**Anima**, **Krea 2**, **Illustrious**, **Pony**, **SD 1.5**), поиск по `/` и фильтрация.
- **Галерея результатов (`ComfyUI/output`)**
  - Отдельные вкладки **Свежие**, **★ Избранное** и **Архив**, фильтры по дате и папке.
  - Читает **Positive Prompt**, **Negative Prompt** и **Seed** прямо из PNG-метаданных (поддержка ComfyUI `prompt` и A1111 `parameters`).
  - Перенос в `Избранное` и удаление файлов прямо из браузера.
- **Скачивание с Civitai и Civitai Red**
  - Поддержка ссылок `civitai.com/models/...` и `civitai.red/models/...`.
  - Выбор любой версии модели (например, `Krea 2`, `Illustrious`, `Pony`, `Anima`).
  - Выбор категории (`Персонаж`, `Сцена`, `Стиль`, `Свет`, `Ускоритель`) и имени файла — сохраняет `.safetensors`, обложку и `.civitai.info` сразу в нужную папку ComfyUI.
- **Локальный генератор промптов (LLM + Ollama)**
  - Перевод идей с русского в готовые промпты для **Anima**, **Illustrious / Danbooru** и **Krea 2 Turbo**.
  - Поддержка пользовательских шаблонов из `.txt` файлов (папка `prompts/` или загрузка в браузере).
  - Автоматическое отключение режима `think` для `Gemma 4`.

---

## Быстрая установка

### 1. Требования
- **Python 3.8+** (на Windows при установке отметьте *Add Python to PATH*).
- Установленный **ComfyUI**.
- *(Опционально для генератора промптов)* **Ollama**.

### 2. Запуск ComfyUI Studio
1. Склонируйте репозиторий или скачайте архив:
   ```bash
   git clone https://github.com/littlescout22/comfyui-studio-hub.git
   cd comfyui-studio-hub
   ```
2. Запустите сервер:
   - **Windows:** двойной клик по `start.bat`
   - **Linux / macOS:** `./start.sh` (или `python3 server.py`)
3. Откройте `http://127.0.0.1:8765`, перейдите во вкладку **«Настройки»**, укажите путь к папке `ComfyUI` (и при необходимости ваш Civitai API Key) и нажмите **«Сохранить и пересканировать»**.

### 3. Подключение локальной LLM (Ollama)
1. Установите [Ollama](https://ollama.com/download) (Linux: `curl -fsSL https://ollama.com/install.sh | sh`).
2. Скачайте модель для генерации промптов:
   ```bash
   ollama pull huihui_ai/gemma-4-abliterated:12b
   ```
   *(Для более слабых ПК: `ollama pull huihui_ai/qwen2.5-abliterate:7b`)*
3. Запустите `ollama serve` и пользуйтесь вкладкой **«Генератор LLM»**.

---

## Разработчики

- **littlescout22** — автор идеи, архитектура рабочих процессов и тестирование.
- **Antigravity (AI Co-Developer, Google DeepMind)** — разработка веб-интерфейса, локального сервера, интеграции с Civitai/Civitai Red, парсера PNG-метаданных и модуля Ollama LLM.
