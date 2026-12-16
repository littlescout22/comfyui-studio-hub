# ComfyUI Studio Hub

![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(stdlib)-3fb950)
![Ollama](https://img.shields.io/badge/LLM-Ollama%20%2B%20Gemma%204%20Vision-e09f3e)

Локальный портативный веб-интерфейс для **ComfyUI** на чистом Python 3 (без внешних зависимостей и `pip install`): каталог LoRA и моделей с цветовой маркировкой, галерея с чтением метаданных из PNG, **разбор чужих картинок через метаданные или LLM Vision**, загрузчик моделей с **Civitai / Civitai Red** и локальный **LLM-генератор промптов** через **Ollama**.

---

## Скриншоты

### Каталог LoRA и моделей
> Цветовые бейджи по базовым моделям (**Anima**, **Krea 2**, **Illustrious**, **Pony**, **SD 1.5**), мгновенный поиск по `/`, копирование тегов и отправка в LLM в 1 клик.

![Каталог LoRA](assets/catalog.png)

### Загрузка моделей и LoRA с Civitai / Civitai Red
> Поддержка `civitai.com` и `civitai.red`, выбор любой версии (`Krea 2`, `Illustrious`, `Pony`, `Anima`), выбор категории и имени файла, автоматическое сохранение обложки и `.civitai.info`.

![Скачивание с Civitai](assets/civitai.png)

### Локальная студия промптов (Ollama LLM)
> Перевод идей с русского в готовые промпты, подстановка триггер-тегов выбранных LoRA и собственные `.txt`-шаблоны в виде кнопок.

![Генератор LLM](assets/llm_studio.png)

---

## Возможности

- **Каталог LoRA и моделей**
  - Автоматически сканирует `ComfyUI/models/loras`, `checkpoints` и `diffusion_models`.
  - Подхватывает превью (`.png`, `.jpg`, `.webp`), триггер-теги и описания из `.civitai.info` / `.json` / `.txt`.
- **Галерея результатов и разбор чужих картинок (`ComfyUI/output`)**
  - Отдельные вкладки **Свежие**, **★ Избранное** и **Архив**, фильтры по дате и папке.
  - Читает **Positive Prompt**, **Negative Prompt**, **Модель**, **LoRA**, **Шаги / CFG / Сэмплер**, **Размер** и **Seed** прямо из PNG (ComfyUI `prompt` + A1111 `parameters`).
  - Кнопка **«Разобрать чужую картинку»**: сначала ищет встроенные метаданные, а если их нет — можно нажать **«Распознать через LLM»** (через **Gemma 4 Vision** в Ollama).
  - Перенос в `Избранное` и удаление файлов прямо из браузера.
- **Скачивание с Civitai и Civitai Red**
  - Выбор версии модели, категории (`Персонаж`, `Сцена`, `Стиль`, `Свет`, `Ускоритель`) и имени файла.
- **Локальный генератор промптов (LLM + Ollama)**
  - Режимы для **Anima**, **Illustrious / Danbooru** и **Krea 2 Turbo**, плюс свои шаблоны из `.txt` (папка `prompts/` или загрузка в браузере).

---

## Быстрая установка

### 1. Требования
- **Python 3.8+** (на Windows при установке отметьте *Add Python to PATH*).
- Установленный **ComfyUI**.
- *(Опционально для генератора и распознавания картинок)* **Ollama**.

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

### 3. Подключение локальной LLM (Ollama + Vision)
1. Установите [Ollama](https://ollama.com/download) (Linux: `curl -fsSL https://ollama.com/install.sh | sh`).
2. Скачайте мультимодальную модель (работает и с текстом, и с распознаванием картинок):
   ```bash
   ollama pull huihui_ai/gemma-4-abliterated:12b
   ```
   *(Для более слабых ПК без Vision: `ollama pull huihui_ai/qwen2.5-abliterate:7b`)*
3. Запустите `ollama serve` и пользуйтесь вкладками **«Генератор LLM»** и **«Галерея»**.

---

## Разработчики

- **littlescout22** — автор идеи, архитектура рабочих процессов и тестирование.
- **Antigravity (AI Co-Developer, Google DeepMind)** — разработка веб-интерфейса, локального сервера, интеграции с Civitai/Civitai Red, парсера PNG-метаданных и модуля Ollama LLM + Vision.
