from __future__ import annotations

import inspect
import math
import os
import re
import sys
import threading
import time
import traceback
import wave
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Property, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from dotaudio.audio_preprocess import PreprocessConfig, preprocess_audio
from dotaudio.capture import (
    AudioCapture,
    StreamCapture,
    default_live_source,
    list_input_devices,
    list_loopback_devices,
    list_output_devices,
    live_source_label,
    next_live_source,
    open_live_capture,
    play_output_tone,
    play_pcm,
    playback_device_for_loopback,
    source_for_mode,
    system_audio_supported,
)
from dotaudio.desktop import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, MOD_WIN, Hotkey
from dotaudio.diag import (
    TRACE_LIMIT,
    FileLog,
    busy_job_reason,
    check_ctranslate2,
    check_ffmpeg,
    check_hardware,
    check_media_file,
    check_pyav,
    check_python,
    check_whisper_disk,
    empty_transcript_reason,
    explain_transcribe_error,
    export_diagnostic_report,
    humanize_status,
    probe_media_duration,
    running_transcribe_check,
    summarize_doctor,
    transcribe_wait_note,
    transcript_start_note,
    whisper_runtime_check,
)
from dotaudio.engine import DownloadCancelled, Engine, RecognitionConfig
from dotaudio.karaoke import export_ass, render_video
from dotaudio.karaoke_align import align_words, compute_peaks, decode_file
from dotaudio.karaoke_edit import apply_word, clamp_row, set_word_text, sync_words_to_text
from dotaudio.longform import (
    PEAKS_DECODE_MAX_SECONDS,
    TickGate,
    is_long_form,
    want_word_timestamps,
)
from dotaudio.model_registry import ModelRegistry, ModelValidationError
from dotaudio.monitor_clips import PcmRing, WavStream, extract_match_clip
from dotaudio.pipeline import (
    LIVE_SPEECH_THRESHOLD,
    SAMPLE_RATE,
    LiveSession,
    open_voice_activity,
    preload_voice_activity,
)
from dotaudio.speaker_labels import (
    default_speaker_label,
    is_default_speaker_label,
    speaker_label_for_kind,
)
from dotaudio.storage import Store
from dotaudio.transcript_pro import (
    EXPORT_FORMAT_KEYS,
    apply_dictionary,
    diff_transcripts,
    export_format_list,
    export_option_choices,
    export_rows,
    export_with_preset,
    find_replace,
    mark_reviewed,
    merge_segments,
    normalise_export_options,
    preset_list,
    quality_stats,
    render_export,
    serialize_compare_report,
    set_phrase_window,
    split_segment,
)
from dotaudio.transcripts import (
    apply_keyword_cooldown,
    continues_sentence,
    export_transcript,
    join_fragments,
    match_keywords,
    regroup_for_subtitles,
    sentence_open,
    split_caption_window,
    text_after_prefix,
)
from dotaudio.translate import (
    Translator,
    apply_post_translate,
    apply_translation,
    language_task_for,
    needs_post_translate,
    next_speech_mode,
    normalize_speech_mode,
    post_pair,
    speech_mode_from_language_task,
    speech_mode_hint,
    speech_mode_label,
)
from dotaudio.vosk_engine import VoskEngine
from dotaudio.watch_folder import WatchFolder

# Караоке-UI временно скрыт (2026-09-09). Код karaoke*.py / MediaPage.qml /
# MediaTimeline.qml не удалять. Включение:
#   1) KARAOKE_PAGE_ENABLED = True
#   2) раскомментировать media в MainMvp.qml (pageKeys, nav, Loader, title)
# Запись: docs/HANDOFF.md «Караоке UI скрыт».
KARAOKE_PAGE_ENABLED = False

MODEL_BY_PROFILE = {"fast": "base", "balanced": "small", "quality": "large-v3"}
# Модели, которые сами успевают за речью на живом окне: каскад им не нужен.
LIVE_FAST_MODELS = ("tiny", "base", "small")
# Чем считать черновики Live, когда финал идёт тяжёлой моделью.
LIVE_DRAFT_FALLBACK = "small"

# Справочные характеристики моделей Whisper из публичной документации
# faster-whisper. Это параметры архитектуры и требования к памяти, а не
# замеры скорости на конкретной машине: скорость без реального прогона
# не заявляется.
MODEL_CATALOG = {
    "tiny":     {"params": "39 млн",  "download_mb": 75,   "ram_gb": 1,  "load": 1},
    "base":     {"params": "74 млн",  "download_mb": 142,  "ram_gb": 1,  "load": 2},
    "small":    {"params": "244 млн", "download_mb": 483,  "ram_gb": 2,  "load": 3},
    "medium":   {"params": "769 млн", "download_mb": 1530, "ram_gb": 5,  "load": 4},
    "large-v3": {"params": "1,55 млрд", "download_mb": 3100, "ram_gb": 10, "load": 5},
    "turbo":    {"params": "809 млн", "download_mb": 1620, "ram_gb": 6,  "load": 4},
}

for _model_name, _vram_gb in {
    "tiny": 1.0,
    "base": 1.5,
    "small": 2.5,
    "medium": 5.0,
    "large-v3": 10.0,
    "turbo": 7.5,
}.items():
    MODEL_CATALOG[_model_name]["vram_gb"] = _vram_gb

DEFAULTS = {
    "model": "small", "device": "auto", "device_index": None,
    "language": "ru", "task": "transcribe",
    # Режимы речи для Live / диктовки / транскрибации. language+task
    # остаются полями RecognitionConfig и синхронизируются с speech_mode.
    # en_ru / ru_en - Whisper на языке речи + локальный OPUS-MT (translate.py).
    # multilingual - Whisper определяет язык. Своя MT-модель: translation_model_id.
    "speech_mode": "ru", "translation_model_id": "",
    "backend": "local", "server_url": "http://127.0.0.1:8765", "source": "microphone",
    # Ограниченная подсказка Whisper: это контекст/термины, а не инструкция
    # переписать результат. Вводится явно и никогда не отправляется remote.
    "model_prompt": "",
    # Windows: system loopback. Linux/macOS: microphone until a monitor/BlackHole exists.
    "live_source": default_live_source(),
    "input_device": "", "auto_paste": True, "keywords": "Whisper, искусственный интеллект",
    "channels": "", "profile": "balanced", "output_device": "", "loopback_device": "",
    "island_opacity": 0.94, "island_click_through": False, "island_snap": True,
    "island_x": -1, "island_y": 32,
    "app_x": -1, "app_y": -1, "app_w": 1220, "app_h": 790,
    "caption_overlay": False, "caption_size": "md", "caption_contrast": "normal",
    "caption_position": "bottom", "caption_x": -1, "caption_y": -1,
    "caption_screen": -1, "caption_autohide": False, "caption_locked": True,
    "reduce_motion": False,
    "live_sensitivity": "speech",
    # Live финалы greedy: beam>1 почти не улучшает русскую фразу на
    # коротком окне, а на CPU/GPU добавляет задержку. Диктовка и медиа
    # этот флаг не читают (у них свой profile.beam).
    "live_greedy_finals": True,
    "live_preview_window_seconds": 1.8,
    "live_preview_interval_seconds": 0.22,
    # Opt-in because aggressive filtering can harm a clean microphone or
    # music. The same settings are used for file and Live recognition.
    "noise_reduction": False,
    "noise_reduction_strength": 0.75,
    "noise_highpass_hz": 0.0,
    # Модель черновиков Live. "auto" - лёгкая модель на черновик, когда
    # финал считает тяжёлая: замер на этой машине показал, что medium сам
    # отстаёт от речи на 125-328 мс, а с черновиком small отставание
    # падает до 0-7 мс при том же тексте в истории. "off" - одна модель.
    "live_draft_model": "auto",
    # Живой движок распознавания. Whisper по умолчанию: на замерах этого
    # проекта он даёт WER 8% против 52% у vosk на той же записи, а vosk -
    # необязательный пакет, которого на чистой установке может не быть.
    # "vosk" остаётся явным выбором для очень слабого CPU (docs/STT_METHODS.md).
    "live_engine": "whisper",
    # Размер vosk-модели для Live. "small" - vosk-model-small-ru-0.22 (~44 МБ),
    # "big" - vosk-model-ru-0.42 (~1,8 ГБ, точнее, но тяжелее).
    "vosk_size": "small",
    # Оконная «зал» Live при запуске записи Live: превращать остров в окно
    # автоматически (live_auto_window) и как показывать внутри текст.
    "live_auto_window": True,
    # Таймкод рядом с каждой сказанной фразой в Live-потоке.
    "live_show_times": True,
    "live_locked": False,
    "live_size": "standard",
    "dictate_hotkey": "Ctrl+Alt+Space", "island_hotkey": "Ctrl+Alt+O",
    "paste_last_hotkey": "Shift+Alt+Z", "dictate_hold": False,
    "quit_hotkey": "Ctrl+Alt+X",
    "cancel_hotkey": "Escape",
    "watch_folder": "",
    "watch_folder_enabled": False,
    "history_semantic": True,
    # Движок определения голосов на странице «Транскрибация». "nemo" -
    # нативный рантайм NVIDIA NeMo с моделью Sortformer: он размечает
    # дорожку по времени и потому умеет резать фразу по смене голоса.
    # "ecapa" - прежний путь через SpeechBrain: одна метка на фразу.
    # "off" не грузит ничего. Ни один из движков не входит в базовую
    # установку, и интерфейс показывает, как поставить выбранный.
    "diarize_engine": "nemo",
    # Локальный ассистент. Пустая модель означает «ещё не выбрана»: тогда
    # страница предлагает ту, что подходит этому устройству.
    "assistant_model": "",
    # "auto" отдаёт предпочтение уже запущенному Ollama, если нужная модель
    # есть у него: она уже в памяти, второй копии в нашем процессе не нужно.
    "assistant_runtime": "auto",
    # Kept in local settings so terminology and snippets never leave the PC.
    "dictionary": [], "snippets": [],
    # Баннер про GPU: скрывается по кнопке или после успешной настройки.
    "gpu_hint_dismissed": False,
    # Мастер первого запуска: опрос железа, брифинг и фоновая подготовка.
    "setup_completed": False,
    "export_format": "txt",
    "export_timestamps": False,
    "export_speakers": True,
    "export_confidence": False,
    "export_review_flags": False,
    "export_header": False,
    "export_phrase_numbers": False,
    "export_flagged_only": False,
    # Вид таймкода в сохранённом файле. Миллисекунды в читаемом тексте мешают,
    # поэтому по умолчанию целые секунды; субтитрам точность задаёт формат.
    "export_time_precision": "seconds",
    "export_time_mode": "range",
    "export_time_hours": "auto",
    "export_range_separator": "dash",
    "export_field_separator": "space",
    "export_speaker_style": "bracket",
    "export_speaker_once": False,
    "export_merge_turns": False,
    "export_blank_between": False,
    "export_skip_empty": True,
    "export_duration": False,
    "export_csv_delimiter": "comma",
    "export_csv_bom": True,
    "export_subtitle_chars": 42,
    "export_subtitle_seconds": 6.0,
    # Обновление из git-клона (fetch + reset --hard origin/main).
    "update_check_enabled": True,
    "update_auto_prompt": True,
}

# Настройка приложения -> ключ опции экспорта. Обе стороны читают только эту
# таблицу, чтобы новый параметр не пришлось дописывать в трёх местах.
EXPORT_SETTING_KEYS = {
    "export_format": "format",
    "export_timestamps": "include_timestamps",
    "export_speakers": "include_speakers",
    "export_confidence": "include_confidence",
    "export_review_flags": "include_review_flags",
    "export_header": "include_header",
    "export_phrase_numbers": "include_phrase_numbers",
    "export_flagged_only": "only_flagged",
    "export_time_precision": "time_precision",
    "export_time_mode": "time_mode",
    "export_time_hours": "time_hours",
    "export_range_separator": "range_separator",
    "export_field_separator": "field_separator",
    "export_speaker_style": "speaker_style",
    "export_speaker_once": "speaker_once",
    "export_merge_turns": "merge_turns",
    "export_blank_between": "blank_between",
    "export_skip_empty": "skip_empty",
    "export_duration": "include_duration",
    "export_csv_delimiter": "csv_delimiter",
    "export_csv_bom": "csv_bom",
    "export_subtitle_chars": "subtitle_max_chars",
    "export_subtitle_seconds": "subtitle_max_duration",
}

# Подписи движков голосов для интерфейса и журнала.
DIARIZE_ENGINES = {
    "off": "Не определять",
    "nemo": "NVIDIA NeMo",
    "ecapa": "Быстрый (ECAPA)",
}

LIVE_SETTINGS = {
    "caption_overlay", "caption_size", "caption_contrast",
    "caption_position", "caption_x", "caption_y", "caption_screen",
    "caption_autohide", "caption_locked", "reduce_motion",
    "island_opacity", "island_snap",
    # Выбор модели ассистента к записи не относится: его можно менять и во
    # время записи, загрузка модели всё равно отдельное действие.
    "assistant_model", "assistant_runtime",
}

# vosk-модели, доступные для живого распознавания, по ключу выбора размера.
# Значения - имена, которые понимает vosk (Model(model_name=...)), размер
# на диске и короткая подпись для интерфейса. Подробнее в docs/STT_METHODS.md.
VOSK_MODEL_BY_SIZE = {
    "small": {
        "name": "vosk-model-small-ru-0.22",
        "download_mb": 44,
        "label": "Малая (vosk)",
        "detail": "Лёгкая русская модель ~44 МБ, для слабого CPU",
    },
    "big": {
        "name": "vosk-model-ru-0.42",
        "download_mb": 1860,
        "label": "Большая (vosk)",
        "detail": "Точная русская модель ~1,8 ГБ, подойдёт не каждому CPU",
    },
}

LIVE_ENGINE_LABELS = {"whisper": "Whisper", "vosk": "Vosk"}
HOTKEY_OPTIONS = {
    "Ctrl+Alt+Space": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x20),
    "Ctrl+Shift+Space": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, 0x20),
    "Ctrl+Win+Space": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_WIN, 0x20),
    "Ctrl+Alt+D": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x44),
    "Ctrl+Alt+O": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x4F),
    "Ctrl+Shift+O": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, 0x4F),
    "Ctrl+Win+O": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_WIN, 0x4F),
    "Shift+Alt+Z": Hotkey(MOD_NOREPEAT | MOD_SHIFT | MOD_ALT, 0x5A),
    "Ctrl+Alt+V": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x56),
    "Ctrl+Shift+V": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, 0x56),
    "Escape": Hotkey(MOD_NOREPEAT, 0x1B),
    "Ctrl+Escape": Hotkey(MOD_NOREPEAT | MOD_CONTROL, 0x1B),
    "Shift+Escape": Hotkey(MOD_NOREPEAT | MOD_SHIFT, 0x1B),
}

# Каталог действий для страницы настроек: id → ключ в settings и пресеты.
HOTKEY_ACTIONS = (
    {
        "id": "dictate",
        "setting": "dictate_hotkey",
        "title": "Диктовка",
        "hint": "Старт и остановка записи. Повтор той же клавиши завершает take.",
        "presets": ["Ctrl+Alt+Space", "Ctrl+Shift+Space", "Ctrl+Win+Space", "Ctrl+Alt+D"],
    },
    {
        "id": "island",
        "setting": "island_hotkey",
        "title": "Остров",
        "hint": "Показать компактный остров поверх других окон.",
        "presets": ["Ctrl+Alt+O", "Ctrl+Shift+O", "Ctrl+Win+O"],
    },
    {
        "id": "paste_last",
        "setting": "paste_last_hotkey",
        "title": "Вставить последний текст",
        "hint": "Повторно вставить последнюю удачную диктовку в активное поле.",
        "presets": ["Shift+Alt+Z", "Ctrl+Alt+V", "Ctrl+Shift+V"],
    },
    {
        "id": "cancel",
        "setting": "cancel_hotkey",
        "title": "Отмена",
        "hint": "Отменить текущую диктовку или Live без вставки и без смены буфера.",
        "presets": ["Escape", "Ctrl+Escape", "Shift+Escape"],
    },
    {
        "id": "quit",
        "setting": "quit_hotkey",
        "title": "Выход",
        "hint": "Закрыть программу целиком, даже если модель занята.",
        "presets": ["Ctrl+Alt+X", "Ctrl+Alt+C", "Ctrl+Alt+Q", "Ctrl+Shift+X"],
    },
)

# Discord-style mic check: listen a few seconds, then play the sample back.
MIC_CHECK_SECONDS = 2.5

# Переназначаемые комбинации аварийного выхода. Не пересекаются с действиями
# из HOTKEY_OPTIONS, чтобы merge в Desktop не ругался на дубликаты.
QUIT_HOTKEY_OPTIONS = {
    "Ctrl+Alt+X": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x58),
    "Ctrl+Alt+C": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x43),
    "Ctrl+Shift+X": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, 0x58),
    "Ctrl+Win+X": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_WIN, 0x58),
    "Ctrl+Alt+Q": Hotkey(MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, 0x51),
}

STATUS_LABELS = {
    "preparing_vad": "Подготавливаем фильтр речи…",
    "checking_model_files": "Проверяем файлы модели в кэше…",
    "loading_model": "Загружаем выбранную модель…",
    "allocating_model": "Загружаем модель в память видеокарты… Процент недоступен",
    "reading_audio": "Читаем звук файла. Первая фраза появится после этого шага.",
    "transcribing_cpu": "Распознаём на процессоре…",
    "transcribing_cuda": "Распознаём на видеокарте…",
    "gpu_unavailable_falling_back_cpu": "Видеокарта недоступна, продолжаем на процессоре…",
    "uploading": "Отправляем аудио на сервер…",
    "completed": "Расшифровка готова",
    "cancelled": "Обработка отменена",
    "model_ready": "Модель подготовлена",
    "remote_model_managed_by_server": "Модель подготовит удалённый сервер",
    "live_backlog": "Догоняем живой звук…",
    "live_audio_gap": "Пропущена часть аудио из-за перегрузки захвата. Субтитры продолжаются.",
    "live_no_text": "Звук есть, но речь не распознана. Проверьте источник и язык.",
    "live_slow": "Модель считает дольше, чем длится речь. Выберите профиль «Быстро».",
    "live_unrecognized": "Звук есть, но речи не распознаём. Музыка или шум?",
    "dictation_refine_1": "Уточняем · проход 1/2…",
    "dictation_refine_2": "Уточняем · проход 2/2…",
    "live_process": "Обрабатываем запись…",
}

# Диктовка держит весь take в памяти для постобработки после Stop.
# После refine буфер сбрасывается; на диск WAV не пишется.
DICTATION_PCM_SECONDS = 300.0
DICTATION_REFINE_MIN_SECONDS = 0.35
# Live пишет WAV на диск: сессия может быть длиннее кольца диктовки.
# После полного прохода файл удаляется, в истории остаётся только текст.
LIVE_PROCESS_MIN_SECONDS = 0.35


MODEL_IDLE_RELEASE_MS = 10 * 60 * 1000

# Бухгалтерия одного окна декода. Live отдаёт такую пару статусов примерно
# дважды в секунду; фазу субтитров они двигают, но не должны перечитывать
# статусную строку, журнал и все привязки общего ``changed``.
LIVE_INTERNAL_STATUSES = {"transcribing_cpu", "transcribing_cuda", "completed", "uploading"}

# Звук без единой распознанной фразы дольше этого - почти наверняка музыка
# или шум, и об этом нужно сказать словами, а не молчаливой заморозкой
# последней фразы.
LIVE_UNRECOGNIZED_SOUND_SECONDS = 8.0
# Сколько тишины означает «говорить перестали»: экран освобождается, старая
# фраза не висит до конца сессии. Паузы внутри речи короче.
LIVE_CLEAR_SILENCE_SECONDS = 3.0


def sensitivity_label(value: str) -> str:
    """Подпись кнопки чувствительности Live в один месте."""

    return {"speech": "Речь", "everything": "Всё"}.get(str(value or ""), "Речь")


def parse_hotkey(value: str) -> Hotkey | None:
    """Разбор свободной комбинации вроде ``Ctrl+Shift+A`` или ``Escape``."""

    if not value or not isinstance(value, str):
        return None
    mods = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT,
            "win": MOD_WIN, "cmd": MOD_WIN}
    special = {"space": 0x20, "escape": 0x1B, "esc": 0x1B}
    mod = 0
    key_code: int | None = None
    for raw in value.replace("+", " ").replace("_", " ").split():
        token = raw.strip()
        if not token:
            continue
        low = token.casefold()
        if low in mods:
            mod |= mods[low]
            continue
        if key_code is not None:
            return None
        if low in special:
            key_code = special[low]
            continue
        if len(token) != 1 or not token.isalnum():
            return None
        key_code = ord(token.upper())
    if key_code is None:
        return None
    if mod == 0 and key_code != 0x1B:
        return None
    return Hotkey(MOD_NOREPEAT | mod, key_code)


def resolve_hotkey(value: str) -> Hotkey | None:
    """Пресет из каталога или свободный разбор строки."""

    name = str(value or "").strip()
    if not name:
        return None
    return (
        HOTKEY_OPTIONS.get(name)
        or QUIT_HOTKEY_OPTIONS.get(name)
        or parse_hotkey(name)
    )


def hotkey_id(value: str) -> str:
    """Нормализованный вид комбинации для хранения и отображения."""

    name = str(value or "").strip()
    if not name:
        return ""
    if name.casefold() in {"escape", "esc"}:
        return "Escape"
    parts = [p.casefold() for p in name.replace(" ", "+").split("+") if p.strip()]
    parts.sort(key=lambda p: {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}.get(p, 4))
    caps = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win", "escape": "Escape", "esc": "Escape", "space": "Space"}
    out = [caps.get(p, p) for p in parts]
    if out and len(out[-1]) == 1 and out[-1].isalnum():
        out[-1] = out[-1].upper()
    elif out and out[-1].casefold() not in caps and len(out[-1]) > 1:
        out[-1] = out[-1][:1].upper() + out[-1][1:]
    return "+".join(out)


def live_draft_model_for(model: str, setting: str) -> str:
    """Модель черновиков Live; пустая строка - считать той же, что финал.

    Черновик читают глазами по ходу речи, поэтому его цена важнее его
    точности: финал всё равно перепишет строку своим текстом. Тяжёлой
    модели на черновик не хватает времени, лёгкой хватает с запасом.
    """

    choice = str(setting or "auto").strip()
    name = str(model or "").strip()
    if choice == "off":
        return ""
    if choice in MODEL_CATALOG:
        return "" if choice == name else choice
    return "" if name in LIVE_FAST_MODELS else LIVE_DRAFT_FALLBACK


def live_engine_label(method: str, model: str = "", vosk_size: str = "") -> str:
    """Человекочитаемая подпись активного движка/модели для Live.

    Используется в статусной строке Live и на острове, чтобы было видно,
    какая именно модель сейчас слушает. ``vosk_size``: малая большая.
    """
    way = str(method or "whisper")
    if way == "vosk":
        size = "малая" if str(vosk_size or "small") == "small" else "большая"
        return f"Vosk · {size} RU"
    return f"Whisper · {str(model or 'по умолчанию')}"


def hardware_summary(*, refresh: bool = False) -> dict:
    """Фактическая сводка устройства для страницы моделей и настроек."""

    from dotaudio.cuda_runtime import compute_advice
    from dotaudio.hardware import probe

    profile = probe(refresh=refresh)
    summary = profile.as_dict()
    summary.update(compute_advice(profile))
    return summary


def model_fit(
    model: str,
    hardware: dict,
    *,
    device_index: int | None = None,
) -> dict:
    """Подходит ли модель этому устройству, по факту памяти и CPU.

    Оценка памяти - факт (сравнение с реальным ОЗУ). Оценка скорости -
    рекомендация по числу потоков, не измерение.
    """

    spec = MODEL_CATALOG.get(model)
    if spec is None:
        return {"state": "unknown", "note": ""}
    # When the probe has live free-memory telemetry, prefer it over the old
    # total-RAM heuristic.  Keep the legacy path for partial/test snapshots
    # that intentionally contain only the stable fields.
    if any(
        key in hardware
        for key in (
            "ram_available_gb",
            "ramAvailableGb",
            "cudaVramFreeGb",
            "gpuVramFreeGb",
            "gpus",
        )
    ):
        from dotaudio.adapt import assess_whisper_model_fit

        device = "cuda" if int(hardware.get("cuda_devices") or 0) > 0 else "cpu"
        fit = assess_whisper_model_fit(
            model,
            hardware,
            device=device,
            device_index=device_index,
        )
        if fit.get("state") == "insufficient":
            return {
                "state": "tight",
                "note": str(fit.get("reason") or "Недостаточно доступной памяти."),
                "memory": fit,
            }
    ram = hardware.get("ram_gb")
    threads = int(hardware.get("threads") or 0)
    cuda = int(hardware.get("cuda_devices") or 0)
    if ram is not None and float(ram) < float(spec["ram_gb"]):
        return {
            "state": "tight",
            "note": f"Хочет около {spec['ram_gb']} ГБ памяти, у вас {ram:g} ГБ",
        }
    if spec["load"] >= 4 and cuda == 0:
        if threads and threads < 8:
            return {"state": "slow", "note": "На этом CPU Live будет отставать"}
        return {"state": "slow", "note": "Потянет, но Live на CPU заметно медленнее"}
    # Surface-класс: 4 потока целиком под small уже тесны для Live.
    if threads and threads <= 4 and cuda == 0 and spec["load"] >= 3:
        return {"state": "slow", "note": "Мало потоков CPU: берите «Быстро» (base)"}
    return {"state": "ok", "note": "Подходит этому устройству"}


def recommended_model(hardware: dict) -> str:
    """Модель по умолчанию под это устройство (см. ``adapt.plan_whisper``)."""

    from dotaudio.adapt import recommended_whisper

    return recommended_whisper(hardware)


def hardware_validation(
    model: str,
    hardware: dict,
    *,
    device: str = "auto",
    compute_type: str = "auto",
) -> dict:
    """Return the no-inference readiness plan used by the doctor and UI."""

    from dotaudio.hardware import validate_hardware

    return validate_hardware(
        str(model),
        hardware,
        device=str(device or "auto"),
        compute_type=str(compute_type or "auto"),
    ).as_dict()


def scale_gpu_setup_progress(
    info: dict | None = None,
    *,
    start: float = 0.0,
    span: float = 100.0,
    require_total: bool = False,
) -> float:
    """Scale a backend percentage without fabricating progress.

    ``-1`` is the UI contract for an indeterminate phase.  A value of zero
    from a backend with no known total is not evidence that a measurable
    operation has started, so model-loading callbacks stay indeterminate.
    """

    raw = dict(info or {})
    if raw.get("indeterminate") is True:
        return -1.0
    try:
        percent = float(raw.get("percent"))
    except (TypeError, ValueError):
        return -1.0
    if not math.isfinite(percent) or not 0.0 <= percent <= 100.0:
        return -1.0
    if require_total and raw.get("determinate") is not True:
        total = raw.get("total")
        if total in (None, "", 0, 0.0):
            total = raw.get("total_mb")
        if total in (None, "", 0, 0.0):
            total = raw.get("total_bytes")
        try:
            if float(total) <= 0:
                return -1.0
        except (TypeError, ValueError):
            return -1.0
    bounded_span = max(0.0, float(span))
    bounded_start = max(0.0, min(100.0, float(start)))
    return round(bounded_start + bounded_span * percent / 100.0, 2)


class Controller(QObject):
    # ``changed`` - общее уведомление «пересчитать интерфейс». Оно дорогое:
    # по нему перечитываются настройки, журнал, списки устройств и карточки
    # моделей. Часто меняющиеся строки вынесены в отдельные сигналы, чтобы
    # секундный таймер и каждая распознанная фраза не двигали весь UI.
    # ``changed`` по-прежнему подразумевает и их: связи ставятся в __init__.
    changed = Signal()
    statusChanged = Signal()
    elapsedChanged = Signal()
    logsChanged = Signal()
    captionChanged = Signal()
    segmentsChanged = Signal()
    levelChanged = Signal()
    liveStateChanged = Signal()
    islandRequested = Signal()
    # Остров диктовки - отдельное Tool-окно, без recreate главного HWND.
    dictationIslandRequested = Signal()
    dictationIslandDismiss = Signal()
    segmentArrived = Signal(str, object)
    partialArrived = Signal(str, object)
    # sid, сегменты черновика/финала, подпись статуса прохода
    dictationRefineProgress = Signal(str, object, str)
    jobFinished = Signal(str, str, bool)
    statusArrived = Signal(str)
    levelArrived = Signal(float)
    captureStarted = Signal(str, float)
    devicesArrived = Signal(object)
    logArrived = Signal(str, str)
    modelProgressArrived = Signal(str, str)
    modelDownloadProgress = Signal(str, "QVariantMap")
    modelFinished = Signal(str, str, str)
    outputsArrived = Signal(object)
    loopbacksArrived = Signal(object)
    deviceTestLevelArrived = Signal(float)
    deviceTestFinished = Signal(str, str)
    renderFinished = Signal(str)
    realignReady = Signal(object)
    mediaPeaksReady = Signal(object)
    mediaPeaksChanged = Signal()
    shutdownReady = Signal()
    transcribeChanged = Signal()
    transcribeStatus = Signal(str)
    # Тик прогресса ASR/диаризации: только GUI-поток обновляет _trans_state.
    transcribeTick = Signal(object)
    doctorChanged = Signal()
    doctorTick = Signal(object)
    doctorFinished = Signal(object)
    # Успешная транскрибация записана в историю: GUI обновляет списки.
    transcriptPersisted = Signal(str)
    historyChanged = Signal()
    historyFetched = Signal(int, object)
    hitsChanged = Signal()
    monitorChanged = Signal()
    # Открыть ассистента с уже сохранённой записью транскрибации.
    openAssistantWithRecord = Signal(str)
    diarizeProbed = Signal("QVariantMap")
    gpuSetupProgress = Signal("QVariantMap")
    gpuSetupFinished = Signal("QVariantMap")
    updateProgress = Signal("QVariantMap")
    updateFinished = Signal("QVariantMap")
    hardwareArrived = Signal(object)
    translationModelsChanged = Signal()
    # Подготовка модели обновляется чаще обычных настроек. Отдельные сигналы
    # не заставляют QML заново читать историю, устройства и весь каталог.
    modelChanged = Signal()
    modelDownloadChanged = Signal()
    modelPrepareStatusArrived = Signal(str, str)
    modelLibraryArrived = Signal(object)

    def __init__(self, data_dir: Path, desktop):
        super().__init__()
        self._data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self._file_log = FileLog(data_dir / "dotaudio.log")
        self._file_log.write("info", "Запуск DotAudio")
        self.store = Store(data_dir / "history.db")
        self.desktop = desktop
        self.engine = Engine()
        # Черновики Live считает отдельный движок: один движок держит в
        # памяти одну модель, и на общем окна черновика и финала вытесняли
        # бы модель друг у друга несколько раз в секунду.
        self._draft_engine: Engine | None = None
        # vosk-движок для живых субтитров создаётся лениво при первом запуске
        # Live с выбранным размером и кешируется между сессиями.
        self._vosk_engine: VoskEngine | None = None
        self._vosk_size: str = ""
        self._settings = {**DEFAULTS, **self.store.get_settings()}
        self._translation_registry_error = ""
        self._translation_reports: dict[str, dict] = {}
        try:
            self._translation_registry = ModelRegistry(
                self._data_dir / "models" / "translation"
            )
        except ModelValidationError as exc:
            # A broken user registry must not prevent ASR from starting.  It
            # is surfaced through the model catalog and can be repaired by
            # re-importing a valid model.
            self._translation_registry_error = str(exc)
            self._translation_registry = ModelRegistry(
                self._data_dir / "models" / "translation", load=False
            )
        self._translator = Translator(
            data_dir=data_dir,
            registry=self._translation_registry,
        )
        self._translate_notice_shown = False
        self._translate_preparing = False
        self._translate_cancel = threading.Event()
        self._translate_state = dict(self._translator.status())
        self._sync_speech_mode_settings(persist=False)
        self._sync_translation_model(persist=False)
        threading.Thread(
            target=self._refresh_translation_reports,
            name="dotaudio-translation-probe",
            daemon=True,
        ).start()
        saved_bindings = {
            "dictate": resolve_hotkey(str(self._settings["dictate_hotkey"])),
            "island": resolve_hotkey(str(self._settings["island_hotkey"])),
            "paste_last": resolve_hotkey(str(self._settings["paste_last_hotkey"])),
        }
        cancel_combo = resolve_hotkey(str(self._settings.get("cancel_hotkey") or "Escape"))
        if cancel_combo is not None:
            saved_bindings["cancel"] = cancel_combo
        if (
            all(saved_bindings.get(key) for key in ("dictate", "island", "paste_last"))
            and len({(item.modifiers, item.key) for item in saved_bindings.values()})
            == len(saved_bindings)
        ):
            self.desktop.set_hotkeys(saved_bindings)
        # Сохранённая комбинация выхода побеждает значение по умолчанию, которым
        # Desktop собрался на старте. Отложить на один тик: контроллер ещё не
        # успел повесить нужные QTimer-сигналы.
        if self.desktop.available and str(self._settings.get("quit_hotkey")) != "Ctrl+Alt+X":
            QTimer.singleShot(0, self._apply_quit_hotkey)
        self._page, self._state = "live", "idle"
        self._capture_mode = ""
        self._history_token = 0
        self._monitor_note = ""
        self._status = "Готов к работе"
        self._notice = ""
        self._level = 0.0
        self._last_signal_at = 0.0
        self._last_caption_at = 0.0
        self._input_state = "Ожидает запуска"
        self._segments, self._history, self._hits, self._devices = [], [], [], []
        self._partial_caption = ""
        # Полный черновик от пайплайна; на экран кладётся окно после split.
        self._partial_source = ""
        self._preview_stable = ""
        self._partial_end = 0.0
        self._final_end = 0.0
        self._confirmed_caption = ""
        # Последняя фраза Live ещё не закончила предложение: она читается в
        # живой строке вместе с черновиком, а не отдельной строкой истории.
        self._open_phrase = False
        # Последнее законченное предложение - для острова и зала, где нет
        # колонки истории: оно остаётся на экране до следующей речи или паузы.
        self._settled_caption = ""
        self._caption_revision = 0
        self._live_phase = "idle"
        self._live_latency_ms = 0.0
        self._live_diagnostic = ""
        self._capture_started_at = None
        self._session_id, self._media_url, self._query = "", "", ""
        self._pending_seek_ms = -1
        self._session_title = ""
        self._session_mode = ""
        self._jobs = {}
        # progress: -1 = неизвестно (анимация indeterminate), 0..1 = доля
        # готового прохода. engine.transcribe не отдаёт проценты по сегментам,
        # поэтому во время работы держим -1 и не выдумываем цифры.
        self._trans_state = {
            "phase": "idle", "stage": "", "file": "", "path": "",
            "error": "", "status": "", "speakers": [], "diarization": False,
            "engine": "", "engineNote": "", "duration": 0.0,
            "segments": [], "sessionId": "", "progress": 0.0,
            "origin": "", "trace": [], "statusCode": "", "component": "",
            "requestedDevice": "", "actualDevice": "", "elapsed": 0.0,
        }
        self._doctor = {
            "phase": "idle",
            "message": "",
            "checks": [],
            "canFix": False,
            "fixLabel": "",
            "fixes": [],
            "ok": False,
        }
        self._doctor_fix_pending = False
        self._trans_cancel = threading.Event()
        self._trans_started_at = 0.0
        # sessionId с воркера до доставки QueuedConnection от transcribeTick.
        self._trans_result_session_id = ""
        self._trans_edit_undo: list[list[dict]] = []
        self._trans_edit_redo: list[list[dict]] = []
        self._trans_compare: dict = {
            "phase": "idle",
            "progress": 0.0,
            "message": "",
            "report": {},
        }
        # Опрос рантайма NeMo - запуск процесса, поэтому он делается один раз
        # в фоне и кешируется. Пустой словарь значит «ещё не проверяли».
        self._diarize_probe: dict = {}
        self._diarize_probing = False
        self._started = 0
        self._elapsed = "00:00"
        self._closing = False
        self._recording_mode = ""
        self._logs: list[dict[str, str]] = []
        self._last_status = ""
        self._model_state = {
            "phase": "idle",
            "model": self._settings["model"],
            "message": "Модель ещё не подготовлена",
            "stage": "idle",
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": 0.0,
        }
        self._model_preparing = False
        self._model_download = {}
        self._outputs: list[dict[str, str | int]] = []
        self._loopbacks: list[dict[str, str]] = []
        self._device_test = {"phase": "idle", "message": "", "level": 0.0}
        self._window = None
        self._testing_device = False
        self._cover_url = ""
        self._rendering = False
        self._aligning = False
        self._last_transcript = ""
        self._hold_active = False
        self._keyword_cool: dict[str, float] = {}
        self._prepare_cancel = threading.Event()
        self._model_prepare_done = threading.Event()
        self._prepared_model = ""
        self._model_prepare_error = ""
        self._model_prepare_model = ""
        self._model_pending_model = ""
        self._model_prepare_serial = 0
        self._model_prepare_started_at = 0.0
        self._model_library_scan_serial = 0
        # Фоновый прогрев (и повтор после смены модели) включается только из
        # app.main: unit-тесты не должны скачивать Whisper при setSetting.
        self._warmup_enabled = False
        self._model_library = [
            {
                "model": name,
                "ready": False,
                "bytes": 0,
                "path": "",
                "message": "Проверяем локальный кэш…",
            }
            for name in MODEL_CATALOG
        ]
        # Сводка железа приехает фоном: импорт ctranslate2 для проверки CUDA
        # стоит сотни миллисекунд и не должен задерживать первый кадр окна.
        self._hardware = {
            "threads": os.cpu_count() or 0,
            "ram_gb": None,
            "cuda_devices": 0,
            "compute_label": "",
            "computeAdvice": "",
            "computeHint": "",
            "computeAction": "",
            "nvidiaPresent": False,
            "cudaReady": False,
            "manualSteps": [],
            "installCommand": "",
            "helpUrl": "",
        }
        self._recommended_model = recommended_model(self._hardware)
        self._gpu_setup = {
            "phase": "idle",
            "percent": 0.0,
            "message": "",
            "busy": False,
            "error": "",
            "restartRequired": False,
        }
        self._gpu_setup_cancel = threading.Event()
        self._update = {
            "phase": "idle",
            "percent": 0.0,
            "message": "",
            "busy": False,
            "available": False,
            "supported": False,
            "dirty": False,
            "needsConfirmDirty": False,
            "restartRequired": False,
            "current": "",
            "remoteTip": "",
            "behind": 0,
            "appVersion": "",
            "repoRoot": "",
            "error": "",
        }
        self._update_cancel = threading.Event()
        self._update_check_started = False
        threading.Thread(target=self._probe_hardware, daemon=True, name="hardware-probe").start()
        # Each entry is a batch of (segment_id, before, after) snapshots.
        self._edit_undo: list[list[tuple[int, dict, dict]]] = []
        self._edit_redo: list[list[tuple[int, dict, dict]]] = []
        self._media_peaks: list[float] = []
        self._media_peaks_duration = 0.0
        self._media_peaks_token = 0
        # Общий сигнал остаётся надмножеством точечных: код, который уже
        # сообщал об изменении через changed, продолжает работать как прежде.
        self.changed.connect(self.statusChanged)
        self.changed.connect(self.elapsedChanged)
        self.changed.connect(self.logsChanged)
        self.changed.connect(self.captionChanged)
        self.changed.connect(self.liveStateChanged)
        self.segmentArrived.connect(self._on_segment)
        self.partialArrived.connect(self._on_partial)
        self.dictationRefineProgress.connect(self._on_dictation_refine_progress)
        self.jobFinished.connect(self._on_finished)
        self.transcriptPersisted.connect(self._on_transcript_persisted)
        self.transcribeTick.connect(self._on_transcribe_tick)
        self.transcribeStatus.connect(self._on_transcribe_status)
        self.doctorTick.connect(self._on_doctor_tick)
        self.doctorFinished.connect(self._on_doctor_finished)
        self.statusArrived.connect(self._set_status)
        self.levelArrived.connect(self._set_level)
        self.captureStarted.connect(self._on_capture_started)
        self.devicesArrived.connect(self._set_devices)
        self.logArrived.connect(self._on_log)
        self.modelProgressArrived.connect(self._on_model_progress)
        self.modelDownloadProgress.connect(self._on_model_download_progress)
        self.modelFinished.connect(self._on_model_finished)
        self.modelPrepareStatusArrived.connect(self._on_model_prepare_status)
        self.modelLibraryArrived.connect(self._on_model_library_arrived)
        self.outputsArrived.connect(self._set_outputs)
        self.loopbacksArrived.connect(self._set_loopbacks)
        self.deviceTestLevelArrived.connect(self._on_device_test_level)
        self.deviceTestFinished.connect(self._on_device_test_finished)
        self.renderFinished.connect(self._on_render_finished)
        self.realignReady.connect(self._on_realign_ready)
        self.mediaPeaksReady.connect(self._on_media_peaks_ready)
        self.diarizeProbed.connect(self._on_diarize_probed)
        self.gpuSetupProgress.connect(self._on_gpu_setup_progress)
        self.gpuSetupFinished.connect(self._on_gpu_setup_finished)
        self.updateProgress.connect(self._on_update_progress)
        self.updateFinished.connect(self._on_update_finished)
        self.hardwareArrived.connect(self._on_hardware_arrived)
        desktop.dictate.connect(self.hotkeyRecord)
        desktop.island.connect(self.islandRequested)
        desktop.paste_last.connect(self.pasteLastTranscript)
        desktop.cancel_requested.connect(self.cancel)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self._cancel_release = QTimer(self)
        self._cancel_release.setSingleShot(True)
        self._cancel_release.timeout.connect(self._release_cancelled_jobs)
        self._idle_model_release = QTimer(self)
        self._idle_model_release.setSingleShot(True)
        self._idle_model_release.timeout.connect(self._release_idle_model)
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(50)
        self._hold_timer.timeout.connect(self._poll_hold)
        self._data_dir = Path(data_dir)
        self._watch_queue: list[str] = []
        self._pcm_rings: dict[str, PcmRing] = {}
        self._live_wavs: dict[str, WavStream] = {}
        self._dictation_wavs: dict[str, WavStream] = {}
        self._watch = WatchFolder(None, self._on_watch_file, poll_seconds=2.0)
        self.historyFetched.connect(self._apply_history)
        self.refreshHistory("")
        self._hits = self.store.list_keyword_events(limit=200)
        self.refreshDevices()
        self.refreshOutputs()
        self.refreshLoopbacks()
        self._sync_watch_folder()
        self._record_log("system", "DotAudio запущен. Выберите модель или начните работу.")
        self._refresh_model_library_async()
        recoverable = self.store.list_recoverable_sessions()
        if recoverable:
            self._record_log(
                "warning",
                f"Найдено прерванных сессий: {len(recoverable)}. Откройте историю для правки.",
            )

    @Property(str, notify=changed)
    def page(self): return self._page

    @Property(str, notify=changed)
    def state(self): return self._state

    @Property(str, notify=statusChanged)
    def status(self): return self._status

    @Property(str, notify=changed)
    def notice(self): return self._notice

    @Property(str, notify=elapsedChanged)
    def elapsed(self): return self._elapsed

    @Property(float, notify=levelChanged)
    def level(self): return self._level

    @Property(str, notify=changed)
    def inputState(self):
        if self._state != "recording":
            return "Ожидает запуска"
        if self._level >= LIVE_SPEECH_THRESHOLD:
            return "Сигнал есть"
        if time.monotonic() - self._last_signal_at < 1.5:
            return "Тишина"
        return "Нет входного сигнала"

    @Property(bool, notify=changed)
    def busy(self): return bool(self._jobs)

    @Property(bool, notify=changed)
    def recording(self): return self._state == "recording"

    @Property("QVariantMap", notify=changed)
    def settings(self): return self._settings

    @Property("QVariantList", notify=segmentsChanged)
    def segments(self): return self._segments

    @Property("QVariantList", notify=historyChanged)
    def history(self): return self._history

    @Property(str, notify=historyChanged)
    def historyQuery(self): return self._query

    @Property("QVariantList", notify=hitsChanged)
    def hits(self): return self._hits

    @Property(str, notify=monitorChanged)
    def monitorNote(self): return self._monitor_note

    @Property(str, notify=changed)
    def captureMode(self): return self._capture_mode

    @Property("QVariantList", notify=changed)
    def devices(self): return self._devices

    @Property("QVariantList", notify=changed)
    def outputs(self): return self._outputs

    @Property("QVariantList", notify=changed)
    def loopbacks(self): return self._loopbacks

    @Property("QVariantMap", notify=changed)
    def deviceTest(self): return self._device_test

    @Property("QVariantList", notify=logsChanged)
    def logs(self): return self._logs

    @Property("QVariantMap", notify=modelChanged)
    def modelState(self): return self._model_state

    @Property("QVariantList", notify=modelChanged)
    def modelLibrary(self): return self._model_library

    @Property(bool, notify=modelChanged)
    def modelPreparing(self): return self._model_preparing

    @Property("QVariantMap", notify=modelDownloadChanged)
    def modelDownload(self): return self._model_download

    @Property("QVariantMap", notify=changed)
    def hardware(self): return self._hardware

    @Property(str, notify=changed)
    def recommendedModel(self): return self._recommended_model

    @Property("QVariantMap", constant=True)
    def modelCatalog(self): return MODEL_CATALOG

    @Slot(str, result="QVariantMap")
    def modelFit(self, model):
        """Пригодность модели этому устройству; читается вместе с hardware."""

        return model_fit(
            str(model),
            self._hardware,
            device_index=self._settings.get("device_index"),
        )

    def _probe_hardware(self) -> None:
        """Фоновая проба железа: обновляет сводку и рекомендацию."""

        try:
            summary = hardware_summary(refresh=True)
        except Exception:
            summary = {
                "threads": os.cpu_count() or 0,
                "ram_gb": None,
                "cuda_devices": 0,
                "compute_label": "Процессор (CPU)",
                "computeAdvice": "cpu_only",
                "computeHint": "Не удалось опросить устройство.",
                "computeAction": "",
                "nvidiaPresent": False,
                "cudaReady": False,
                "manualSteps": [],
                "installCommand": "",
                "helpUrl": "",
            }
        try:
            self.hardwareArrived.emit(summary)
        except RuntimeError:
            return

    def _on_hardware_arrived(self, summary) -> None:
        self._hardware = dict(summary or {})
        self._recommended_model = recommended_model(self._hardware)
        self.changed.emit()

    @Property("QVariantMap", notify=changed)
    def gpuSetup(self):
        return self._gpu_setup

    @Property(bool, notify=changed)
    def showGpuHint(self):
        """Баннер первого запуска / рекомендации GPU."""

        if bool(self._settings.get("gpu_hint_dismissed")):
            return False
        if self._gpu_setup.get("busy"):
            return True
        advice = str(self._hardware.get("computeAdvice") or "")
        return advice in {"ready", "needs_runtime"}

    @Property(str, notify=changed)
    def gpuHintTitle(self):
        advice = str(self._hardware.get("computeAdvice") or "")
        name = str(self._hardware.get("gpuLabel") or self._hardware.get("gpuName") or "NVIDIA")
        if advice == "needs_runtime":
            return f"Найдена {name}"
        if advice == "ready":
            return f"Видеокарта готова · {name}"
        return "Ускорение на видеокарте"

    @Property(str, notify=changed)
    def gpuHintBody(self):
        if self._gpu_setup.get("busy"):
            return str(self._gpu_setup.get("message") or "Настраиваем GPU…")
        hint = str(self._hardware.get("computeHint") or "")
        if hint:
            return hint
        return "Whisper может работать быстрее на CUDA."

    @Slot()
    def dismissGpuHint(self):
        self._settings["gpu_hint_dismissed"] = True
        self.store.save_settings(self._settings)
        self.changed.emit()

    @Slot(str)
    def selectComputeDevice(self, device):
        """Выбор Авто / CPU / GPU. GPU запускает полную настройку."""

        value = str(device or "")
        if value not in ("auto", "cpu", "cuda"):
            return
        if value == "cuda":
            self.setupGpu()
            return
        self.setSetting("device", value)

    @Slot(int)
    def selectGpuDevice(self, index: int) -> None:
        """Pin Whisper to one CUDA ordinal exposed by the hardware probe."""

        try:
            selected = int(index)
        except (TypeError, ValueError):
            return
        if selected < 0:
            self.selectComputeDevice("auto")
            return
        if self._jobs or self._model_preparing or self._gpu_setup.get("busy"):
            self._notice = "Дождитесь окончания текущей операции перед сменой GPU."
            self.changed.emit()
            return
        self.setSetting("device_index", selected)
        # An ordinal is meaningful only for CUDA.  setupGpu() is a no-op
        # installation check when the runtime is already available and will
        # still perform the normal model preflight before allocation.
        self.setSetting("device", "cuda")

    @Slot()
    def setupGpu(self):
        """Скачать CUDA runtime при необходимости, включить GPU и прогреть модель."""

        if self._jobs or self._model_preparing or self._gpu_setup.get("busy"):
            self._notice = "Дождитесь окончания текущей операции, затем настройте GPU."
            self.changed.emit()
            return
        self._gpu_setup_cancel = threading.Event()
        self._gpu_setup = {
            "phase": "check",
            "percent": 0.0,
            "message": "Проверяем видеокарту…",
            "busy": True,
            "error": "",
            "restartRequired": False,
        }
        self._record_log("info", "Настройка GPU для Whisper начата.")
        self.changed.emit()

        def run():
            from dotaudio.cuda_runtime import setup_whisper_cuda
            from dotaudio.hardware import reset_cache

            try:
                def progress(info):
                    # Runtime install - первая половина; подготовка модели - вторая.
                    phase = str(info.get("phase") or "")
                    if phase in {"check", "runtime", "register"}:
                        scaled = scale_gpu_setup_progress(info, span=55.0)
                    else:
                        scaled = scale_gpu_setup_progress(info, start=55.0, span=45.0)
                    payload = {
                        "phase": phase or "runtime",
                        "percent": scaled,
                        "message": str(info.get("message") or ""),
                        "busy": True,
                        "error": "",
                        "restartRequired": False,
                    }
                    self.gpuSetupProgress.emit(payload)

                result = setup_whisper_cuda(progress, self._gpu_setup_cancel)
                reset_cache()
                summary = hardware_summary(refresh=True)
                self.hardwareArrived.emit(summary)
                if not result.get("ok"):
                    self.gpuSetupFinished.emit(
                        {
                            "ok": False,
                            "message": str(result.get("message") or "GPU недоступна"),
                            "restartRequired": bool(result.get("restart_required")),
                            "prepareModel": False,
                        }
                    )
                    return
                self.gpuSetupFinished.emit(
                    {
                        "ok": True,
                        "message": str(result.get("message") or "CUDA готова"),
                        "restartRequired": False,
                        "prepareModel": True,
                        "device": "cuda",
                    }
                )
            except Exception as exc:
                self.gpuSetupFinished.emit(
                    {
                        "ok": False,
                        "message": str(exc),
                        "restartRequired": False,
                        "prepareModel": False,
                    }
                )

        threading.Thread(target=run, name="dotaudio-gpu-setup", daemon=True).start()

    def _on_gpu_setup_progress(self, info) -> None:
        payload = dict(info or {})
        if "busy" not in payload:
            payload["busy"] = True
        self._gpu_setup = payload
        self.changed.emit()

    def _on_gpu_setup_finished(self, result) -> None:
        payload = dict(result or {})
        ok = bool(payload.get("ok"))
        message = str(payload.get("message") or "")
        restart = bool(payload.get("restartRequired"))
        self._gpu_setup = {
            "phase": "ready" if ok else "error",
            "percent": 100.0 if ok else float(self._gpu_setup.get("percent") or 0.0),
            "message": message,
            "busy": False,
            "error": "" if ok else message,
            "restartRequired": restart,
        }
        if ok:
            runtime = str(payload.get("device") or "")
            if runtime == "cpu":
                self._settings["device"] = "cpu"
                self._settings["gpu_hint_dismissed"] = True
                self.store.save_settings(self._settings)
                self._record_log(
                    "warning",
                    "Откат: Whisper на этой карте не поднялся, включён процессор.",
                )
                self._notice = "Видеокарта не подошла для Whisper. Включён процессор."
                self.changed.emit()
                return
            self._settings["device"] = "cuda"
            self._settings["gpu_hint_dismissed"] = True
            # На GPU с запасом VRAM предлагаем более точную модель, но не
            # переключаем large без спроса.
            recommended = recommended_model(self._hardware)
            current = str(self._settings.get("model") or "small")
            rank = ("tiny", "base", "small", "medium", "turbo", "large-v3")
            if current in rank and recommended in rank and rank.index(current) < rank.index(recommended):
                if recommended == "medium" and current in ("tiny", "base", "small"):
                    self._settings["model"] = recommended
                    self._settings["profile"] = "balanced"
                    self._model_state = {
                        "phase": "idle",
                        "model": recommended,
                        "message": f"Для GPU выбрана модель {recommended}",
                    }
                    self._record_log("info", f"Для GPU выбрана модель {recommended}.")
            self.store.save_settings(self._settings)
            self._record_log("success", message or "GPU готова.")
            self._notice = ""
            self.changed.emit()
            if payload.get("prepareModel"):
                # Прогрев модели на CUDA с тем же прогресс-баром загрузки файлов.
                self._continue_gpu_model_prepare()
            return
        self._notice = message
        self._record_log("error", message)
        self.changed.emit()

    def _continue_gpu_model_prepare(self) -> None:
        """После CUDA — скачать/прогреть выбранную Whisper-модель на видеокарте."""

        if self._jobs or self._model_preparing:
            return
        self._idle_model_release.stop()
        config = self._config(live_stream=True)
        # Явно CUDA: настройка только что подтвердила runtime.
        config = replace(config, device="cuda")
        model = config.model
        self._prepare_cancel = threading.Event()
        self._model_prepare_done.clear()
        self._prepared_model = ""
        self._model_prepare_error = ""
        self._model_prepare_model = model
        self._model_pending_model = ""
        self._model_prepare_started_at = time.monotonic()
        self._model_prepare_serial += 1
        self._model_download = {}
        self._model_preparing = True
        self._gpu_setup = {
            "phase": "model_loading",
            "percent": -1.0,
            "message": f"Загружаем модель {model} в видеопамять…",
            "busy": True,
            "error": "",
            "restartRequired": False,
        }
        self._model_state = {
            "phase": "checking",
            "stage": "checking_model_files",
            "model": model,
            "message": "Проверяем кэш и готовим модель на GPU…",
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": 0.0,
        }
        self._record_log("info", f"Подготовка модели {model} на CUDA.")
        self.modelDownloadChanged.emit()
        self.modelChanged.emit()

        def prepare():
            try:
                self.modelProgressArrived.emit(model, "Загружаем или проверяем файлы модели…")

                def progress(info):
                    scaled = scale_gpu_setup_progress(
                        info,
                        start=55.0,
                        span=45.0,
                        require_total=True,
                    )
                    self.modelDownloadProgress.emit(model, info)
                    self.gpuSetupProgress.emit(
                        {
                            "phase": "model",
                            "percent": scaled,
                            "message": str((info or {}).get("message") or f"Модель {model}…"),
                            "busy": True,
                            "error": "",
                            "restartRequired": False,
                        }
                    )

                def status(value):
                    self.statusArrived.emit(value)
                    if value in {"checking_model_files", "loading_model", "allocating_model"}:
                        self.gpuSetupProgress.emit(
                            {
                                "phase": (
                                    "model_loading"
                                    if value != "checking_model_files"
                                    else "model_check"
                                ),
                                "percent": -1.0,
                                "message": (
                                    "Проверяем файлы модели…"
                                    if value == "checking_model_files"
                                    else f"Загружаем модель {model} в видеопамять…"
                                ),
                                "busy": True,
                                "error": "",
                                "restartRequired": False,
                            }
                        )
                    elif value == "model_ready":
                        self.gpuSetupProgress.emit(
                            {
                                "phase": "model",
                                "percent": 100.0,
                                "message": f"Модель {model} отвечает на GPU.",
                                "busy": True,
                                "error": "",
                                "restartRequired": False,
                            }
                        )

                device = self.engine.prepare(
                    config,
                    status,
                    progress,
                    cancel=self._prepare_cancel,
                )
                if self._prepare_cancel.is_set():
                    self.modelFinished.emit(model, "", "Подготовка отменена")
                    self.gpuSetupFinished.emit(
                        {
                            "ok": False,
                            "message": "Подготовка модели отменена",
                            "restartRequired": False,
                            "prepareModel": False,
                        }
                    )
                    return
            except Exception as exc:
                fallback_device = ""
                try:
                    if Engine._should_fallback_cpu("cuda", exc):
                        self.statusArrived.emit("gpu_unavailable_falling_back_cpu")
                        fallback_device = self.engine.prepare(
                            replace(config, device="cpu"),
                            status,
                            progress,
                            cancel=self._prepare_cancel,
                        )
                except Exception:  # noqa: BLE001
                    fallback_device = ""
                if fallback_device:
                    self.modelFinished.emit(model, fallback_device, "")
                    self.gpuSetupFinished.emit(
                        {
                            "ok": True,
                            "message": f"Модель {model} готова на {fallback_device}",
                            "restartRequired": False,
                            "prepareModel": False,
                            "device": fallback_device,
                        }
                    )
                    return
                self.modelFinished.emit(model, "", str(exc))
                self.gpuSetupFinished.emit(
                    {
                        "ok": False,
                        "message": str(exc),
                        "restartRequired": False,
                        "prepareModel": False,
                    }
                )
            else:
                self.modelFinished.emit(model, device, "")
                self.gpuSetupFinished.emit(
                    {
                        "ok": True,
                        "message": f"Модель {model} готова на {device}",
                        "restartRequired": False,
                        "prepareModel": False,
                        "device": str(device or ""),
                    }
                )

        threading.Thread(target=prepare, name="dotaudio-gpu-model", daemon=True).start()

    @Slot()
    def cancelGpuSetup(self):
        if not self._gpu_setup.get("busy"):
            return
        self._gpu_setup_cancel.set()
        self._prepare_cancel.set()
        self._gpu_setup = {
            **self._gpu_setup,
            "message": "Отменяем настройку GPU…",
        }
        self.changed.emit()

    @Property("QVariantMap", notify=changed)
    def updateStatus(self):
        return self._update

    @Property(bool, notify=changed)
    def updateAvailable(self):
        return bool(self._update.get("available"))

    def _update_payload_from_status(self, status, *, busy: bool = False, phase: str = "idle") -> dict:
        data = status.as_map() if hasattr(status, "as_map") else dict(status or {})
        return {
            "phase": phase,
            "percent": float(self._update.get("percent") or 0.0),
            "message": str(data.get("message") or ""),
            "busy": busy,
            "available": bool(data.get("available")),
            "supported": bool(data.get("supported")),
            "dirty": bool(data.get("dirty")),
            "needsConfirmDirty": bool(data.get("needs_confirm_dirty") or data.get("needsConfirmDirty")),
            "restartRequired": bool(data.get("restart_required") or data.get("restartRequired")),
            "current": str(data.get("current") or ""),
            "remoteTip": str(data.get("remote_tip") or data.get("remoteTip") or ""),
            "behind": int(data.get("behind") or 0),
            "appVersion": str(data.get("app_version") or data.get("appVersion") or ""),
            "repoRoot": str(data.get("repo_root") or data.get("repoRoot") or ""),
            "error": "",
        }

    def _on_update_progress(self, info) -> None:
        payload = dict(info or {})
        if "busy" not in payload:
            payload["busy"] = True
        self._update = {**self._update, **payload}
        self.changed.emit()

    def _on_update_finished(self, result) -> None:
        payload = dict(result or {})
        ok = bool(payload.get("ok"))
        message = str(payload.get("message") or "")
        self._update = self._update_payload_from_status(
            payload,
            busy=False,
            phase="ready" if ok else "error",
        )
        self._update["percent"] = float(payload.get("percent") or 100.0)
        if payload.get("restart_required") or payload.get("restartRequired"):
            self._update["restartRequired"] = True
        if not ok and payload.get("needs_confirm_dirty"):
            self._update["needsConfirmDirty"] = True
            self._update["dirty"] = True
            self._update["phase"] = "confirm"
        prompt = bool(self._settings.get("update_auto_prompt", True))
        interesting = bool(
            payload.get("available")
            or payload.get("needs_confirm_dirty")
            or payload.get("restart_required")
            or payload.get("restartRequired")
            or not ok
        )
        if message and prompt and interesting:
            self._notice = message
        if ok and payload.get("restart_required"):
            self._record_log("success", message or "Обновление применено.")
        elif ok and payload.get("available"):
            self._record_log("info", message)
        elif not ok and message:
            self._record_log("error" if self._update.get("phase") == "error" else "info", message)
        self.changed.emit()

    @Slot()
    def checkForUpdate(self):
        """Фоновая проверка origin/main. Без записи на диск и без I/O в property."""

        if self._update.get("busy"):
            return
        self._update_cancel = threading.Event()
        self._update = {
            **self._update,
            "phase": "check",
            "percent": 10.0,
            "message": "Проверяем обновления…",
            "busy": True,
            "error": "",
            "needsConfirmDirty": False,
        }
        self.changed.emit()

        def run():
            from dotaudio.updater import check_update

            try:
                self.updateProgress.emit(
                    {
                        "phase": "check",
                        "percent": 40.0,
                        "message": "Связь с remote…",
                        "busy": True,
                    }
                )
                status = check_update(cancel=self._update_cancel)
                data = status.as_map()
                self.updateFinished.emit(
                    {
                        "ok": True,
                        "percent": 100.0,
                        "available": data["available"],
                        "supported": data["supported"],
                        "dirty": data["dirty"],
                        "current": data["current"],
                        "remote_tip": data["remote_tip"],
                        "behind": data["behind"],
                        "app_version": data["app_version"],
                        "repo_root": data["repo_root"],
                        "message": data["message"],
                        "restart_required": False,
                    }
                )
            except Exception as exc:
                self.updateFinished.emit(
                    {
                        "ok": False,
                        "available": False,
                        "supported": False,
                        "message": str(exc),
                        "error": str(exc),
                    }
                )

        threading.Thread(target=run, name="dotaudio-update-check", daemon=True).start()

    @Slot()
    def applyUpdate(self):
        """Сброс к origin/main и pip install -e . Локальные правки потребуют confirmApplyUpdate."""

        self._start_apply_update(allow_dirty=False)

    @Slot()
    def confirmApplyUpdate(self):
        """То же, что applyUpdate, но сбрасывает грязное дерево (reset --hard)."""

        self._start_apply_update(allow_dirty=True)

    def _start_apply_update(self, *, allow_dirty: bool) -> None:
        if self._jobs or self._model_preparing or self._gpu_setup.get("busy"):
            self._notice = "Дождитесь окончания текущей операции, затем обновите приложение."
            self.changed.emit()
            return
        if self._update.get("busy"):
            return
        self._update_cancel = threading.Event()
        self._update = {
            **self._update,
            "phase": "apply",
            "percent": 5.0,
            "message": "Обновляем из git…",
            "busy": True,
            "error": "",
            "needsConfirmDirty": False,
        }
        self.changed.emit()

        def run():
            from dotaudio.updater import apply_update

            try:
                self.updateProgress.emit(
                    {
                        "phase": "fetch",
                        "percent": 25.0,
                        "message": "Забираем origin/main…",
                        "busy": True,
                    }
                )
                result = apply_update(
                    allow_dirty=allow_dirty,
                    cancel=self._update_cancel,
                )
                if result.get("needs_confirm_dirty"):
                    self.updateFinished.emit(result)
                    return
                self.updateProgress.emit(
                    {
                        "phase": "reinstall",
                        "percent": 70.0,
                        "message": "Пересобираем пакет…",
                        "busy": True,
                    }
                )
                # apply_update already reinstalls; second progress is UI only.
                payload = dict(result)
                payload["percent"] = 100.0
                self.updateFinished.emit(payload)
            except Exception as exc:
                self.updateFinished.emit(
                    {
                        "ok": False,
                        "message": str(exc),
                        "error": str(exc),
                        "restart_required": False,
                    }
                )

        threading.Thread(target=run, name="dotaudio-update-apply", daemon=True).start()

    @Slot()
    def cancelUpdate(self):
        if not self._update.get("busy"):
            return
        self._update_cancel.set()
        self._update = {
            **self._update,
            "message": "Отменяем обновление…",
        }
        self.changed.emit()

    @Slot()
    def restartAfterUpdate(self):
        """Запустить новый процесс и закрыть текущий (после успешного git-update)."""

        from dotaudio.updater import launch_restart

        if not launch_restart():
            self._notice = "Не удалось перезапустить. Закройте приложение и откройте снова."
            self.changed.emit()
            return
        self.shutdownReady.emit()

    def scheduleStartupUpdateCheck(self, delay_ms: int = 12000) -> None:
        """Одноразовая проверка после старта UI, без блокировки первого кадра."""

        if self._update_check_started:
            return
        if not bool(self._settings.get("update_check_enabled", True)):
            return
        self._update_check_started = True

        def kick():
            if self._jobs or self._model_preparing:
                QTimer.singleShot(15000, kick)
                return
            self.checkForUpdate()

        QTimer.singleShot(max(0, int(delay_ms)), kick)

    def _sync_process_priority(self) -> None:
        from dotaudio.process_priority import set_process_priority

        busy = bool(
            self._jobs
            or self._model_preparing
            or self._gpu_setup.get("busy")
            or self._update.get("busy")
            or self._state == "recording"
        )
        set_process_priority("normal" if busy else "below_normal")

    @Slot()
    def copyCudaInstallCommand(self):
        command = str(self._hardware.get("installCommand") or "")
        if not command:
            from dotaudio.cuda_runtime import install_command

            command = install_command()
        QApplication.clipboard().setText(command)
        self._notice = "Команда установки CUDA скопирована."
        self.changed.emit()

    @Slot()
    def openCudaHelp(self):
        url = str(self._hardware.get("helpUrl") or "https://developer.nvidia.com/cuda-downloads")
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl(url))

    @Property(str, notify=changed)
    def mediaUrl(self): return self._media_url

    @Property(int, notify=changed)
    def pendingSeekMs(self): return self._pending_seek_ms

    @Property(str, notify=changed)
    def coverUrl(self): return self._cover_url

    @Property(bool, notify=changed)
    def rendering(self): return self._rendering

    @Property("QVariantList", notify=changed)
    def dictionary(self): return list(self._settings.get("dictionary", []))

    @Property("QVariantList", notify=changed)
    def snippets(self): return list(self._settings.get("snippets", []))

    @Property(bool, notify=changed)
    def canUndoEdit(self): return bool(self._edit_undo)

    @Property(bool, notify=changed)
    def canRedoEdit(self): return bool(self._edit_redo)

    @Property("QVariantList", notify=mediaPeaksChanged)
    def mediaPeaks(self):
        """Precomputed peak envelope for the media timeline (worker-filled)."""
        return list(self._media_peaks)

    @Property(float, notify=mediaPeaksChanged)
    def mediaPeaksDuration(self):
        return float(self._media_peaks_duration)

    @Property(str, notify=changed)
    def liveSourceLabel(self):
        return live_source_label(str(self._settings.get("live_source") or "system"))

    @Slot()
    def cycleLiveSource(self):
        if self._jobs:
            return
        self.setSetting("live_source", next_live_source(str(self._settings.get("live_source") or "system")))

    @Property(str, notify=changed)
    def liveSensitivityLabel(self):
        return sensitivity_label(self._settings.get("live_sensitivity"))

    @Slot()
    def toggleLiveSensitivity(self):
        if self._jobs:
            return
        current = str(self._settings.get("live_sensitivity") or "speech")
        self.setSetting("live_sensitivity", "speech" if current == "everything" else "everything")

    @Property(str, notify=changed)
    def speechModeLabel(self):
        return speech_mode_label(self._settings.get("speech_mode"))

    @Property(str, notify=changed)
    def speechModeHint(self):
        return speech_mode_hint(self._settings.get("speech_mode"))

    @Property("QVariantMap", notify=changed)
    def translateModelState(self):
        return dict(self._translate_state)

    @Property(bool, notify=changed)
    def translateModelReady(self):
        descriptor = getattr(self, "_translation_descriptor", lambda: None)()
        if descriptor is not None:
            return bool(
                (getattr(self, "_translation_reports", {}).get(descriptor.id) or {}).get(
                    "valid"
                )
            )
        return bool(self._translate_state.get("ready"))

    def _mt_pair(self) -> str:
        pair = post_pair(self._settings.get("speech_mode"))
        if not pair:
            return "en-ru"
        return f"{pair[0]}-{pair[1]}"

    def _mt_label(self) -> str:
        return "RU→EN" if self._mt_pair() == "ru-en" else "EN→RU"

    @Property("QVariantList", notify=translationModelsChanged)
    def translationModels(self):
        """Registered local CTranslate2 translation models for the UI."""

        registry = getattr(self, "_translation_registry", None)
        if registry is None:
            return []
        rows = []
        for descriptor in registry.list():
            report = self._translation_reports.get(descriptor.id) or {
                "valid": False,
                "errors": ["Проверка модели ещё выполняется."],
            }
            rows.append(
                {
                    **descriptor.to_dict(),
                    "pair": descriptor.pair.code,
                    "ready": bool(report.get("valid")),
                    "validation": list(report.get("errors") or []),
                }
            )
        return rows

    def _refresh_translation_reports(self) -> None:
        registry = getattr(self, "_translation_registry", None)
        if registry is None:
            return
        reports: dict[str, dict] = {}
        for descriptor in registry.list():
            try:
                reports[descriptor.id] = descriptor.validate().as_dict()
            except Exception as exc:  # noqa: BLE001
                reports[descriptor.id] = {
                    "valid": False,
                    "errors": [str(exc) or exc.__class__.__name__],
                }
        self._translation_reports = reports
        self.translationModelsChanged.emit()

    @Property("QVariantMap", notify=translationModelsChanged)
    def translationModelCatalogState(self):
        registry = getattr(self, "_translation_registry", None)
        return {
            "selected": str(self._settings.get("translation_model_id") or ""),
            "count": len(registry.list()) if registry is not None else 0,
            "error": str(getattr(self, "_translation_registry_error", "") or ""),
        }

    @Slot(str, str, str, str)
    def registerTranslationModel(
        self,
        path: str,
        model_id: str,
        source_language: str,
        target_language: str,
    ) -> None:
        """Validate and persist a user-owned CTranslate2 translation model."""

        registry = getattr(self, "_translation_registry", None)
        if registry is None:
            self._notice = "Каталог пользовательских моделей недоступен."
            self.changed.emit()
            return
        try:
            descriptor = registry.register_local(
                Path(str(path)).expanduser(),
                model_id=str(model_id),
                source_language=str(source_language),
                target_language=str(target_language),
                label=str(model_id),
            )
        except (ModelValidationError, OSError, ValueError) as exc:
            self._notice = f"Модель не добавлена: {exc}"
            self._record_log("warning", self._notice)
            self.changed.emit()
            return
        self._translation_registry_error = ""
        self._settings["translation_model_id"] = descriptor.id
        self._sync_translation_model(persist=False)
        self.store.save_settings(self._settings)
        self._translator.clear()
        self._translate_state = {
            "ready": False,
            "phase": "checking",
            "message": "Проверяем пользовательскую модель перевода…",
        }
        self._notice = f"Добавлена модель перевода: {descriptor.label} ({descriptor.pair.code})."
        self._record_log("success", self._notice)
        self.translationModelsChanged.emit()
        threading.Thread(
            target=self._refresh_translation_reports,
            name="dotaudio-translation-probe",
            daemon=True,
        ).start()
        self.changed.emit()

    @Slot()
    def importTranslationModel(self) -> None:
        """Open a small guided import flow for a local CTranslate2 folder."""

        path = QFileDialog.getExistingDirectory(
            None,
            "Выберите папку CTranslate2-модели перевода",
            str(self._data_dir / "models" / "translation"),
        )
        if not path:
            return
        folder = Path(path)
        default_id = re.sub(r"[^a-z0-9._-]+", "-", folder.name.casefold()).strip("-") or "custom-translation"
        model_id, accepted = QInputDialog.getText(
            None,
            "Идентификатор модели",
            "Латинский id:",
            text=default_id,
        )
        if not accepted:
            return
        source, accepted = QInputDialog.getText(
            None, "Язык исходной речи", "Код языка (например en или zh):", text="en"
        )
        if not accepted:
            return
        target, accepted = QInputDialog.getText(
            None, "Язык результата", "Код языка (например ru):", text="ru"
        )
        if not accepted:
            return
        self.registerTranslationModel(path, model_id, source, target)


    @Slot()
    def prepareTranslateModel(self):
        """Скачать локальный переводчик выбранного направления, если его ещё нет."""

        pair = self._mt_pair()
        label = self._mt_label()
        if self._translate_preparing:
            return
        if self._translator.ready(pair):
            self._translate_state = dict(self._translator.status(pair))
            self.changed.emit()
            return
        self._translate_preparing = True
        self._translate_cancel.clear()
        self._translate_state = {
            "ready": False,
            "phase": "download",
            "message": f"Скачиваем локальную модель перевода {label}…",
            "ratio": 0.0,
            "pair": pair,
        }
        self.changed.emit()

        def progress(payload: dict) -> None:
            message = str(payload.get("message") or self._translate_state.get("message") or "")
            self._translate_state = {
                "ready": False,
                "phase": str(payload.get("phase") or "download"),
                "message": message,
                "ratio": float(payload.get("ratio") or 0.0),
            }
            self.changed.emit()

        def work() -> None:
            error = ""
            try:
                self._translator.ensure(
                    on_progress=progress, cancel=self._translate_cancel, pair=pair
                )
            except Exception as exc:  # noqa: BLE001
                error = str(exc) or exc.__class__.__name__
            self._translate_preparing = False
            if error:
                self._translate_state = {
                    "ready": False,
                    "phase": "error",
                    "message": error,
                    "ratio": 0.0,
                    "pair": pair,
                }
                self.logArrived.emit("error", f"Переводчик: {error}")
            else:
                self._translate_state = dict(self._translator.status(pair))
                self._record_log("success", f"Локальный переводчик {label} готов.")
            self.changed.emit()

        threading.Thread(target=work, name="dotaudio-mt-prepare", daemon=True).start()

    @Slot()
    def cancelTranslateModel(self):
        self._translate_cancel.set()

    @Slot()
    def cycleSpeechMode(self):
        if self._jobs:
            return
        self.setSetting(
            "speech_mode",
            next_speech_mode(self._settings.get("speech_mode")),
        )

    def _sync_speech_mode_settings(self, *, persist: bool = True) -> None:
        """Keep speech_mode, language and task aligned after load or edit."""

        if str(self._settings.get("translation_model_id") or "").strip():
            descriptor = self._translation_descriptor()
            if descriptor is not None:
                self._settings["language"] = descriptor.source_language
                self._settings["task"] = "transcribe"
                if persist:
                    self.store.save_settings(self._settings)
                return
        raw = self.store.get_settings() if hasattr(self, "store") else {}
        saved_mode = raw.get("speech_mode") if isinstance(raw, dict) else None
        if saved_mode not in ("ru", "en", "multilingual", "en_ru", "ru_en"):
            mode = speech_mode_from_language_task(
                self._settings.get("language"), self._settings.get("task")
            )
        else:
            mode = normalize_speech_mode(self._settings.get("speech_mode"))
        if mode == "multilingual":
            language = str(self._settings.get("language") or "auto")
            task = "transcribe"
        else:
            language, task = language_task_for(mode)
        self._settings["speech_mode"] = mode
        self._settings["language"] = language
        self._settings["task"] = task
        if persist:
            self.store.save_settings(self._settings)

    def _translation_descriptor(self):
        registry = getattr(self, "_translation_registry", None)
        model_id = str(self._settings.get("translation_model_id") or "").strip()
        if registry is None or not model_id:
            return None
        return registry.get(model_id)

    def _sync_translation_model(self, *, persist: bool = True) -> None:
        """Apply the selected custom pair without making it a hidden default."""

        descriptor = self._translation_descriptor()
        if descriptor is None and str(self._settings.get("translation_model_id") or "").strip():
            self._settings["translation_model_id"] = ""
            self._translation_registry_error = (
                "Выбранная пользовательская модель перевода больше не зарегистрирована."
            )
        translator = getattr(self, "_translator", None)
        if translator is not None:
            translator.set_model(descriptor)
        if descriptor is not None:
            self._settings["language"] = descriptor.source_language
            self._settings["task"] = "transcribe"
        if persist and hasattr(self, "store"):
            self.store.save_settings(self._settings)

    def _translate_segment(self, segment: dict) -> dict:
        """Post-ASR translation on the worker when a custom model or speech_mode needs it."""

        descriptor = self._translation_descriptor()
        if descriptor is not None:
            if not self._translator.ready():
                if not self._translate_notice_shown:
                    self._translate_notice_shown = True
                    self.logArrived.emit(
                        "warning",
                        "Пользовательская модель перевода не прошла проверку; показан исходный текст.",
                    )
                return segment
            updated = apply_translation(
                segment,
                descriptor.source_language,
                descriptor.target_language,
                translator=self._translator,
            )
            error = self._translator.last_error
            if error and not self._translate_notice_shown:
                self._translate_notice_shown = True
                self.logArrived.emit(
                    "warning",
                    f"Пользовательский перевод не удался, показан исходный текст: {error}",
                )
            return updated

        mode = self._settings.get("speech_mode")
        if not needs_post_translate(mode):
            return segment
        pair = self._mt_pair()
        label = self._mt_label()
        shown = "английский" if pair == "en-ru" else "русский"
        if not self._translator.ready(pair):
            if not self._translate_notice_shown:
                self._translate_notice_shown = True
                self.logArrived.emit(
                    "warning",
                    f"Режим {label} без локальной модели: показан {shown} текст. "
                    "Скачайте переводчик в настройках.",
                )
            return segment
        updated = apply_post_translate(segment, mode, translator=self._translator)
        error = self._translator.last_error
        if error and not self._translate_notice_shown:
            self._translate_notice_shown = True
            self.logArrived.emit(
                "warning",
                f"Перевод {label} не удался, показан {shown} текст: {error}",
            )
        return updated

    @Property(str, notify=changed)
    def sessionTitle(self): return self._session_title

    @Property(str, notify=changed)
    def sessionMode(self): return self._session_mode

    @Property(str, notify=segmentsChanged)
    def text(self): return " ".join(s["text"].strip() for s in self._segments)

    @Property(bool, notify=segmentsChanged)
    def hasText(self):
        return any(str(item.get("text") or "").strip() for item in self._segments)

    @Property(str, notify=segmentsChanged)
    def tailText(self):
        for item in reversed(self._segments):
            text = str(item.get("text") or "").strip()
            if text:
                return text if len(text) <= 240 else text[-240:]
        return ""

    @Property(str, notify=captionChanged)
    def caption(self):
        if self.liveActive:
            return self.displayCaption
        return self._segments[-1]["text"] if self._segments else ""

    @Property(bool, notify=liveStateChanged)
    def liveActive(self):
        return any(job.get("mode") in ("live", "live_process") for job in self._jobs.values())

    @Property(str, notify=liveStateChanged)
    def livePhase(self): return self._live_phase

    @Property(float, notify=liveStateChanged)
    def liveLatencyMs(self): return self._live_latency_ms

    @Property(str, notify=liveStateChanged)
    def liveStatusText(self):
        if self._live_phase == "starting":
            return "Готовим модель…"
        if self._live_phase == "stopping":
            return "Завершаем последние фразы…"
        if self._live_phase == "process":
            return STATUS_LABELS["live_process"]
        if self._live_diagnostic:
            return STATUS_LABELS[self._live_diagnostic]
        if self._live_phase == "decoding":
            return "Распознаём речь…"
        if self._level >= LIVE_SPEECH_THRESHOLD:
            return "Звук поступает · собираем фразу"
        return "Слушаем · ожидаем речь"

    @Property(str, notify=captionChanged)
    def partialCaption(self): return self._partial_caption

    @Property(str, notify=captionChanged)
    def confirmedCaption(self): return self._confirmed_caption

    @Property(str, notify=captionChanged)
    def displayCaption(self):
        return " ".join(part for part in (self._confirmed_caption, self._partial_caption) if part).strip()

    @Property(bool, notify=segmentsChanged)
    def liveOpenPhrase(self):
        """Последний сегмент - незаконченное предложение, показанное в живой строке."""

        return bool(self._open_phrase and self._segments)

    @Property(str, notify=captionChanged)
    def settledCaption(self):
        """Последнее законченное предложение Live, пока не началась новая речь."""

        return self._settled_caption

    @Property(int, notify=captionChanged)
    def captionRevision(self): return self._caption_revision

    @Property(bool, constant=True)
    def hotkeysAvailable(self): return self.desktop.available

    @Property(str, constant=True)
    def platformName(self):
        """win32 | darwin | linux | other - for QML platform-specific hints."""

        import sys

        if sys.platform == "win32":
            return "win32"
        if sys.platform == "darwin":
            return "darwin"
        if sys.platform.startswith("linux"):
            return "linux"
        return sys.platform

    @Property(bool, constant=True)
    def systemAudioSupported(self):
        """Live «звук системы» доступен (WASAPI / monitor / BlackHole)."""

        return system_audio_supported()

    @Property(str, notify=changed)
    def lastTranscript(self): return self._last_transcript

    @Slot(str)
    def selectPage(self, page):
        if page == "media" and not KARAOKE_PAGE_ENABLED:
            self._notice = "Караоке временно скрыто."
            self.changed.emit()
            return
        if page in (
            "dictation", "live", "media", "monitor", "models",
            "history", "settings", "transcript", "assistant",
        ):
            self._page = page
            self._record_log("info", f"Открыт раздел: {page}")
            self.changed.emit()

    def setting(self, name, default=None):
        """Одно значение настроек для соседних контроллеров.

        Настройки лежат одним словарём: писать их в обход контроллера нельзя,
        иначе следующее сохранение затрёт чужую правку.
        """

        return self._settings.get(name, DEFAULTS.get(name, default))

    @Slot(str, "QVariant")
    def setSetting(self, name, value):
        if name not in DEFAULTS:
            return
        if self._jobs and name not in LIVE_SETTINGS:
            return
        choices = {
            "model": ("tiny", "base", "small", "medium", "large-v3", "turbo"),
            "device": ("auto", "cpu", "cuda"),
            "language": (
                "auto", "ru", "en", "de", "es", "fr", "zh", "ja", "ko",
                "it", "pt", "pl", "uk", "tr", "ar", "hi", "nl", "cs",
                "sv", "da", "fi", "no", "el", "he", "id", "vi", "th",
            ),
            "task": ("transcribe", "translate"), "backend": ("local", "remote"),
            "speech_mode": ("ru", "en", "multilingual", "en_ru", "ru_en"),
            "source": ("microphone", "system"), "live_source": ("microphone", "system", "mixed"),
            "live_sensitivity": ("speech", "everything"),
            "live_draft_model": ("auto", "off", "tiny", "base", "small"),
            "live_engine": ("vosk", "whisper"),
            "vosk_size": ("small", "big"),
            "diarize_engine": tuple(DIARIZE_ENGINES),
            "profile": ("fast", "balanced", "quality"),
            "caption_size": ("sm", "md", "lg"),
            "caption_contrast": ("normal", "high"),
            "caption_position": ("top", "bottom", "floating"),
            "live_size": ("small", "standard", "wide", "tall"),
            "assistant_runtime": ("auto", "llama_cpp", "llama_inplace", "ollama"),
        }
        if name in choices and value not in choices[name]:
            return
        if name == "translation_model_id":
            raw_model_id = str(value or "").strip()
            registry = getattr(self, "_translation_registry", None)
            if raw_model_id and (registry is None or registry.get(raw_model_id) is None):
                return
            value = raw_model_id
        if name == "device_index":
            if value is None or str(value).strip() in {"", "-1", "None"}:
                value = None
            else:
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    return
                if value < 0:
                    return
        if name == "backend" and value == "remote":
            # Внешний ASR только по явному opt-in: иначе аудио не покидает машину.
            import os

            if os.environ.get("DOTAUDIO_ALLOW_REMOTE_ASR", "").strip() != "1":
                return
        if name == "server_url":
            from dotaudio.netguard import require_local_http_url

            try:
                require_local_http_url(
                    str(value),
                    what="server_url",
                    allow_env="DOTAUDIO_ALLOW_REMOTE_ASR",
                )
            except ValueError:
                return
        if name == "model_prompt":
            value = " ".join(str(value or "").split())[:700]
        if name in (
            "caption_overlay", "auto_paste", "dictate_hold", "island_click_through",
            "island_snap", "caption_autohide", "caption_locked", "reduce_motion",
            "live_auto_window", "live_show_times", "live_locked",
            "live_greedy_finals", "gpu_hint_dismissed", "setup_completed",
            "watch_folder_enabled", "history_semantic",
            "update_check_enabled", "update_auto_prompt",
            "noise_reduction",
        ):
            value = bool(value)
        if name in (
            "live_preview_window_seconds",
            "live_preview_interval_seconds",
            "noise_reduction_strength",
            "noise_highpass_hz",
        ):
            try:
                value = float(value)
            except (TypeError, ValueError):
                return
            limits = {
                "live_preview_window_seconds": (0.4, 8.0),
                "live_preview_interval_seconds": (0.05, 4.0),
                "noise_reduction_strength": (0.0, 1.0),
                "noise_highpass_hz": (0.0, 7200.0),
            }
            lower, upper = limits[name]
            if not lower <= value <= upper:
                return
        if name in (
            "caption_x", "caption_y", "caption_screen",
            "app_x", "app_y", "app_w", "app_h",
        ):
            try:
                value = int(value)
            except (TypeError, ValueError):
                return
        if name == "app_w" and value < 720:
            return
        if name == "app_h" and value < 480:
            return
        previous_model = str(self._settings.get("model") or "")
        previous_value = self._settings.get(name)
        source_changed = (
            name in {"live_source", "input_device", "loopback_device", "output_device"}
            and self._settings.get(name) != value
        )
        self._settings[name] = value
        if name == "device" and value != "cuda":
            # Auto/CPU means «do not pin to a previous adapter».  Leaving the
            # index behind made the next explicit CUDA selection unexpectedly
            # reuse an old multi-GPU choice.
            self._settings["device_index"] = None
        if name == "speech_mode":
            had_custom = bool(str(self._settings.get("translation_model_id") or "").strip())
            self._settings["translation_model_id"] = ""
            if had_custom:
                drop_model = getattr(self._translator, "set_model", None)
                if callable(drop_model):
                    drop_model(None)
            language, task = language_task_for(value)
            self._settings["language"] = language
            self._settings["task"] = task
            self._translate_notice_shown = False
            self._translator.clear()
            pair = self._mt_pair()
            self._translate_state = dict(self._translator.status(pair))
            if needs_post_translate(value) and not self._translator.ready(pair):
                QTimer.singleShot(0, self.prepareTranslateModel)
        elif name == "translation_model_id":
            self._sync_translation_model(persist=False)
            self._translate_notice_shown = False
            self._translator.clear()
            descriptor = self._translation_descriptor()
            if descriptor is not None:
                report = getattr(self, "_translation_reports", {}).get(descriptor.id) or {}
                self._translate_state = {
                    "ready": bool(report.get("valid")),
                    "phase": "ready" if report.get("valid") else "checking",
                    "message": (
                        "Пользовательская модель перевода готова."
                        if report.get("valid")
                        else "Проверяем пользовательскую модель перевода…"
                    ),
                }
        elif name in ("language", "task"):
            if self._translation_descriptor() is None:
                # Старый UI и тесты ещё пишут language/task напрямую.
                # en_ru из пары language+task не восстанавливается - остаётся en.
                self._settings["speech_mode"] = speech_mode_from_language_task(
                    self._settings.get("language"), self._settings.get("task")
                )
                self._translate_notice_shown = False
        if name == "live_source":
            self._settings["source"] = value if value in ("microphone", "system") else "system"
        elif name == "source":
            self._settings["live_source"] = value
        if name == "profile":
            # Не затирать medium (и другие модели того же профиля): мастер
            # выставляет profile=balanced + model=medium, а UI «Баланс» раньше
            # всегда писал small.
            from dotaudio.adapt import PROFILE_FOR_MODEL

            current = str(self._settings.get("model") or "")
            if PROFILE_FOR_MODEL.get(current) != value:
                self._settings["model"] = MODEL_BY_PROFILE[value]
        selected_model = str(self._settings.get("model") or "")
        model_changed = selected_model != previous_model
        preparation_target_changed = model_changed or (
            name in {"device", "backend", "live_engine", "vosk_size"}
            and previous_value != value
        )
        if source_changed:
            # Проверка относится ровно к тому устройству, которое было открыто.
            # После смены входа старый «готово» нельзя оставлять рядом с кнопкой
            # запуска - пользователь мог выбрать совершенно другой источник.
            self._device_test = {"phase": "idle", "message": "", "level": 0.0}
        self.store.save_settings(self._settings)
        if name == "quit_hotkey":
            self.setActionHotkey("quit", str(value))
            return
        if name in ("watch_folder", "watch_folder_enabled"):
            self._sync_watch_folder()
        if name == "history_semantic":
            self.refreshHistory(self._query)
        if preparation_target_changed and self._model_preparing:
            active_model = str(
                getattr(self, "_model_prepare_model", "")
                or self._model_state.get("model")
                or ""
            )
            # Keep only the latest choice. The current native load is
            # cancelled cooperatively; its completion starts this target.
            if active_model != selected_model or self._model_pending_model or not model_changed:
                self._model_pending_model = selected_model
                self._prepare_cancel.set()
                self._model_download = {}
                self._model_state = {
                    "phase": "queued",
                    "stage": "queued",
                    "model": selected_model,
                    "message": (
                        f"Обновляем подготовку {selected_model}… "
                        "завершаем текущую подготовку"
                    ),
                    "determinate": False,
                    "percent": -1.0,
                    "elapsed_s": 0.0,
                }
                self._record_log(
                    "info",
                    (
                        f"Запрошено переключение модели: {selected_model}."
                        if model_changed
                        else f"Запрошено обновление подготовки: {name}."
                    ),
                )
                self.modelDownloadChanged.emit()
                self.modelChanged.emit()
        elif model_changed:
            self._model_pending_model = ""
            self._model_state = {
                "phase": "idle",
                "stage": "idle",
                "model": selected_model,
                "message": "Модель выбрана и ждёт подготовки",
                "determinate": False,
                "percent": -1.0,
                "elapsed_s": 0.0,
            }
            self._record_log("info", f"Выбрана модель: {selected_model}")
            self.modelChanged.emit()
        elif name in (
            "device", "backend", "source", "live_source", "language", "task",
            "speech_mode", "live_sensitivity", "device_index",
        ):
            self._record_log("info", f"Настройка {name}: {value}")
        # Смена Live-движка или модели - сразу греем в фоне, чтобы кнопка
        # Live не ждала загрузку в момент нажатия. Только в живом приложении.
        if name in (
            "model", "device", "backend", "profile", "live_engine", "vosk_size",
            "language", "task", "speech_mode",
        ):
            self._prepared_model = ""
            if self._warmup_enabled:
                QTimer.singleShot(0, self.prepareSelectedModel)
        # Настройки ассистента читает только его контроллер: общий changed
        # иначе пересчитывает весь мост (устройства, остров, настройки).
        if name not in ("assistant_model", "assistant_runtime"):
            self.changed.emit()

    @Slot()
    def enableModelWarmup(self):
        """Разрешить фоновую подготовку моделей после старта UI."""

        self._warmup_enabled = True

    def _apply_quit_hotkey(self) -> None:
        """Re-register the exit combo after it changes in Settings."""

        quit_name = str(self._settings.get("quit_hotkey") or "Ctrl+Alt+X")
        combo = resolve_hotkey(quit_name)
        base = {
            "dictate": resolve_hotkey(str(self._settings.get("dictate_hotkey"))),
            "island": resolve_hotkey(str(self._settings.get("island_hotkey"))),
            "paste_last": resolve_hotkey(str(self._settings.get("paste_last_hotkey"))),
        }
        cancel = resolve_hotkey(str(self._settings.get("cancel_hotkey") or "Escape"))
        if cancel is not None:
            base["cancel"] = cancel
        if combo is None or None in base.values() or not self.desktop.available:
            if combo is None:
                self._notice = f"Не понимаю комбинацию «{quit_name}». Формат: Ctrl+Alt+A."
                self.changed.emit()
            return
        if not self.desktop.set_hotkeys({**base, "quit": combo}):
            self._notice = "Комбинация выхода занята. Оставлена прежняя."
            self.changed.emit()
            return
        # Нормализуем строку, чтобы интерфейс и перезапуск видели один вид.
        if quit_name != hotkey_id(quit_name):
            self._settings["quit_hotkey"] = hotkey_id(quit_name)
            self.store.save_settings(self._settings)

    @Slot(str)
    def setQuitHotkey(self, text) -> None:
        """Установить свободную комбинацию выхода с клиента (строкой)."""

        raw = str(text or "").strip()
        if not raw:
            self._notice = "Введите комбинацию, например Ctrl+Alt+G."
            self.changed.emit()
            return
        self.setActionHotkey("quit", raw)

    @Slot()
    def resetCaptionPosition(self):
        """Return a dragged caption window to the safe bottom placement."""
        self._settings.update({"caption_position": "bottom", "caption_x": -1, "caption_y": -1})
        self.store.save_settings(self._settings)
        self._record_log("info", "Положение субтитров возвращено вниз экрана.")
        self.changed.emit()

    def _config(self, media_mode=False, live_stream=False):
        values = {key: self._settings[key] for key in
                  ("model", "device", "language", "task", "backend", "server_url", "profile")}
        # Older settings files and focused unit-test fixtures may not contain
        # the optional GPU ordinal yet.
        values["device_index"] = self._settings.get("device_index")
        descriptor = getattr(self, "_translation_descriptor", lambda: None)()
        if descriptor is not None:
            values["language"] = descriptor.source_language
            values["task"] = "transcribe"
        elif normalize_speech_mode(self._settings.get("speech_mode")) == "multilingual":
            values["language"] = str(self._settings.get("language") or "auto")
            values["task"] = "transcribe"
        else:
            language, task = language_task_for(self._settings.get("speech_mode"))
            values["language"] = language
            values["task"] = task
        if live_stream:
            values["live_sensitivity"] = str(self._settings["live_sensitivity"])
            # Live: greedy всегда. Beam профиля оставляем файлам и диктовке;
            # на коротком live-окне beam>1 почти не поднимает русский, а
            # добавляет задержку. Выключатель в настройках больше не тормозит
            # Live старым False из базы.
            values["live_greedy_finals"] = True
            values["live_draft_model"] = live_draft_model_for(
                str(values["model"]), self._settings.get("live_draft_model")
            )
        if str(values.get("backend") or "local") == "remote":
            values["initial_prompt"] = ""
        else:
            prompt_parts = [
                " ".join(str(self._settings.get("model_prompt") or "").split())
            ]
            prompt_parts.extend(
                str(entry.get("term", "")).strip()
                for entry in self._settings.get("dictionary", [])
                if isinstance(entry, dict) and str(entry.get("term", "")).strip()
            )
            values["initial_prompt"] = "; ".join(
                item for item in prompt_parts if item
            )[:700]
        values["noise_reduction"] = bool(self._settings.get("noise_reduction"))
        values["noise_reduction_strength"] = float(
            self._settings.get("noise_reduction_strength") or 0.75
        )
        values["noise_highpass_hz"] = float(
            self._settings.get("noise_highpass_hz") or 0.0
        )
        return RecognitionConfig(
            **values, media_mode=bool(media_mode), live_stream=bool(live_stream)
        )

    def _vosk_engine_for(self, size: str) -> VoskEngine:
        """Возвращает общий vosk-движок, пересоздавая при смене размера.

        Один объект на процесс обеспечивает кеширование модели vosk между
        Live-сессиями (подобно кешу одной модели у faster-whisper).
        """
        size = size if size in ("small", "big") else "small"
        if self._vosk_engine is None or self._vosk_size != size:
            self._vosk_engine = VoskEngine(model_size=size)
            self._vosk_size = size
        return self._vosk_engine

    @Property(str, notify=changed)
    def liveModelText(self):
        """Какая модель/движок сейчас стоит для Live - видно в статусе/острове."""
        way = str(self._settings.get("live_engine") or "whisper")
        if way == "vosk":
            return live_engine_label("vosk", "", str(self._settings.get("vosk_size") or "small"))
        return live_engine_label("whisper", str(self._settings.get("model") or ""))

    def _apply_hotkey_bindings(
        self,
        dictate: str,
        island: str,
        paste_last: str,
        cancel: str | None = None,
        quit_name: str | None = None,
    ) -> bool:
        cancel_raw = str(
            cancel if cancel is not None else self._settings.get("cancel_hotkey") or "Escape"
        )
        quit_raw = str(
            quit_name if quit_name is not None else self._settings.get("quit_hotkey") or "Ctrl+Alt+X"
        )
        bindings = {
            "dictate": resolve_hotkey(str(dictate)),
            "island": resolve_hotkey(str(island)),
            "paste_last": resolve_hotkey(str(paste_last)),
            "cancel": resolve_hotkey(cancel_raw),
            "quit": resolve_hotkey(quit_raw),
        }
        if None in bindings.values():
            self._notice = (
                "Не понимаю комбинацию. Пример: Ctrl+Alt+Space, Escape, Ctrl+Alt+X."
            )
            self.changed.emit()
            return False
        if len({(item.modifiers, item.key) for item in bindings.values()}) != len(bindings):
            self._notice = "Комбинации действий не должны совпадать."
            self.changed.emit()
            return False
        if not self.desktop.set_hotkeys(bindings):
            self._notice = "Комбинация занята другой программой. Прежние hotkey сохранены."
            self.changed.emit()
            return False

        def _store(name: str) -> str:
            raw = str(name or "").strip()
            if raw in HOTKEY_OPTIONS or raw in QUIT_HOTKEY_OPTIONS:
                return raw
            return hotkey_id(raw) if parse_hotkey(raw) else raw

        self._settings["dictate_hotkey"] = _store(dictate)
        self._settings["island_hotkey"] = _store(island)
        self._settings["paste_last_hotkey"] = _store(paste_last)
        self._settings["cancel_hotkey"] = _store(cancel_raw)
        self._settings["quit_hotkey"] = _store(quit_raw)
        self.store.save_settings(self._settings)
        self._notice = "Горячие клавиши обновлены."
        self._record_log("success", "Горячие клавиши переназначены.")
        self.changed.emit()
        return True

    @Property("QVariantList", notify=changed)
    def hotkeyActions(self):
        """Список действий с текущими комбинациями для страницы настроек."""

        rows = []
        for item in HOTKEY_ACTIONS:
            setting = str(item["setting"])
            current = str(self._settings.get(setting) or "")
            rows.append({
                "id": item["id"],
                "setting": setting,
                "title": item["title"],
                "hint": item["hint"],
                "presets": list(item["presets"]),
                "current": current,
            })
        return rows

    @Slot(str, str)
    def setActionHotkey(self, action, combo):
        """Назначить комбинацию одному действию: dictate/island/paste_last/cancel/quit."""

        if self._jobs:
            return
        action_id = str(action or "").strip()
        raw = str(combo or "").strip()
        meta = next((item for item in HOTKEY_ACTIONS if item["id"] == action_id), None)
        if meta is None:
            self._notice = "Неизвестное действие горячей клавиши."
            self.changed.emit()
            return
        if not raw:
            self._notice = "Введите комбинацию, например Ctrl+Alt+Space."
            self.changed.emit()
            return
        if resolve_hotkey(raw) is None:
            self._notice = f"Не понимаю «{raw}». Пример: Ctrl+Alt+Space или Escape."
            self.changed.emit()
            return
        dictate = str(self._settings.get("dictate_hotkey") or "Ctrl+Alt+Space")
        island = str(self._settings.get("island_hotkey") or "Ctrl+Alt+O")
        paste_last = str(self._settings.get("paste_last_hotkey") or "Shift+Alt+Z")
        cancel = str(self._settings.get("cancel_hotkey") or "Escape")
        quit_name = str(self._settings.get("quit_hotkey") or "Ctrl+Alt+X")
        if action_id == "dictate":
            dictate = raw
        elif action_id == "island":
            island = raw
        elif action_id == "paste_last":
            paste_last = raw
        elif action_id == "cancel":
            cancel = raw
        elif action_id == "quit":
            quit_name = raw
        self._apply_hotkey_bindings(dictate, island, paste_last, cancel, quit_name)

    @Slot(str, str)
    def setHotkeys(self, dictate, island):
        if self._jobs:
            return
        paste_last = str(self._settings.get("paste_last_hotkey") or "Shift+Alt+Z")
        self._apply_hotkey_bindings(str(dictate), str(island), paste_last)

    @Slot(str)
    def setPasteHotkey(self, paste_last):
        if self._jobs:
            return
        self._apply_hotkey_bindings(
            str(self._settings.get("dictate_hotkey") or "Ctrl+Alt+Space"),
            str(self._settings.get("island_hotkey") or "Ctrl+Alt+O"),
            str(paste_last),
        )

    def _save_local_rules(self, key, entries):
        self._settings[key] = entries
        self.store.save_settings(self._settings)
        self.changed.emit()

    @Slot(str, str)
    def addDictionaryEntry(self, term, misheard=""):
        term, misheard = str(term).strip(), str(misheard).strip()
        if not term or len(term) > 80 or len(misheard) > 80:
            self._notice = "Термин и вариант ошибки должны быть короче 80 символов."
            self.changed.emit()
            return
        entries = [item for item in self.dictionary if isinstance(item, dict)]
        if any(str(item.get("term", "")).casefold() == term.casefold() for item in entries):
            self._notice = "Такой термин уже есть в словаре."
            self.changed.emit()
            return
        if len(entries) >= 200:
            self._notice = "Словарь ограничен 200 терминами."
            self.changed.emit()
            return
        entries.append({"term": term, "misheard": misheard})
        self._save_local_rules("dictionary", entries)
        self._notice = "Термин сохранён локально и будет подсказкой для Whisper."
        self._record_log("success", f"Добавлен термин: {term}")

    @Slot(int)
    def removeDictionaryEntry(self, index):
        entries = self.dictionary
        if 0 <= index < len(entries):
            removed = entries.pop(index)
            self._save_local_rules("dictionary", entries)
            self._record_log("info", f"Удалён термин: {removed.get('term', '')}")

    @Slot(str, str)
    def addSnippet(self, trigger, expansion):
        trigger, expansion = str(trigger).strip(), str(expansion).strip()
        if not trigger or not expansion or len(trigger) > 60 or len(expansion) > 4000:
            self._notice = "Для snippet нужны фраза до 60 и текст до 4000 символов."
            self.changed.emit()
            return
        entries = [item for item in self.snippets if isinstance(item, dict)]
        if any(str(item.get("trigger", "")).casefold() == trigger.casefold() for item in entries):
            self._notice = "Такой голосовой trigger уже существует."
            self.changed.emit()
            return
        entries.append({"trigger": trigger, "expansion": expansion})
        self._save_local_rules("snippets", entries)
        self._notice = "Snippet сохранён. Он применяется только к финальному тексту диктовки."
        self._record_log("success", f"Добавлен snippet: {trigger}")

    @Slot(int)
    def removeSnippet(self, index):
        entries = self.snippets
        if 0 <= index < len(entries):
            removed = entries.pop(index)
            self._save_local_rules("snippets", entries)
            self._record_log("info", f"Удалён snippet: {removed.get('trigger', '')}")

    def _apply_dictation_rules(self, text):
        """Apply explicit local substitutions only after raw text is saved."""
        result = text
        for entry in self.dictionary:
            if not isinstance(entry, dict):
                continue
            term, misheard = str(entry.get("term", "")).strip(), str(entry.get("misheard", "")).strip()
            if term and misheard:
                result = re.sub(rf"(?<!\w){re.escape(misheard)}(?!\w)", term, result, flags=re.IGNORECASE)
        for entry in self.snippets:
            if not isinstance(entry, dict):
                continue
            trigger, expansion = str(entry.get("trigger", "")).strip(), str(entry.get("expansion", "")).strip()
            if trigger and expansion:
                result = re.sub(rf"(?<!\w){re.escape(trigger)}(?!\w)", expansion, result, flags=re.IGNORECASE)
        return result

    def _set_status(self, value):
        # Preparation runs without a transcription job, so the old handler
        # only changed the global status and the model card stayed on a vague
        # 55% label.  Keep a separate, honest stage for the model workflow.
        model_updated = False
        if getattr(self, "_model_preparing", False) and value in {
            "preparing_vad",
            "checking_model_files",
            "loading_model",
            "allocating_model",
            "gpu_unavailable_falling_back_cpu",
        }:
            active_model = str(
                getattr(self, "_model_prepare_model", "")
                or self._model_state.get("model")
                or self._settings.get("model")
            )
            pending = str(getattr(self, "_model_pending_model", "") or "")
            cancelled = bool(
                getattr(self, "_prepare_cancel", None) is not None
                and self._prepare_cancel.is_set()
            )
            if not cancelled and (not pending or pending == active_model):
                phase, message = self._model_stage_payload(str(value))
                self._model_state = {
                    **self._model_state,
                    "phase": phase,
                    "stage": value,
                    "model": active_model,
                    "message": message,
                    "determinate": False,
                    "percent": -1.0,
                    "elapsed_s": round(
                        max(
                            0.0,
                            time.monotonic()
                            - float(getattr(self, "_model_prepare_started_at", 0.0) or 0.0),
                        ),
                        1,
                    ),
                }
                self._status = STATUS_LABELS.get(str(value), message)
                model_updated = True
                self.modelChanged.emit()
        if self._jobs:
            label = STATUS_LABELS.get(value, value)
            if self.liveActive:
                if value == "loading_model" and self._live_phase in {"idle", "starting"}:
                    self._live_phase = "starting"
                elif value == "model_ready" and self._live_phase == "starting":
                    self._live_phase = "listening"
                elif value.startswith("transcribing_"):
                    self._live_phase = "decoding"
                elif value == "live_backlog":
                    self._live_phase = "backlog"
                    self._live_diagnostic = value
                elif value == "live_audio_gap":
                    self._live_phase = "backlog"
                    self._live_diagnostic = value
                elif value == "live_no_text":
                    self._live_phase = "no_text"
                    self._live_diagnostic = value
                elif value == "live_slow":
                    # Not a phase: captions keep coming, only later. The user
                    # needs to know why, and that a faster profile exists.
                    self._live_diagnostic = value
                elif value == "completed" and self.recording:
                    if not self._live_diagnostic:
                        self._live_phase = "listening"
                self.liveStateChanged.emit()
                if value in LIVE_INTERNAL_STATUSES:
                    return
                self._status = label
                if value != self._last_status:
                    self._last_status = value
                    self._record_log("info", label)
                self.statusChanged.emit()
                self.logsChanged.emit()
                return
            if any(job.get("mode") == "monitor" for job in self._jobs.values()) and value in {
                "live_backlog", "live_audio_gap", "live_slow",
            }:
                self._monitor_note = label
                self.monitorChanged.emit()
            self._status = label
            if value != self._last_status:
                self._last_status = value
                self._record_log("info", label)
        if model_updated:
            self.statusChanged.emit()
            return
        self.changed.emit()

    def _record_log(self, tone, message):
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "tone": str(tone),
            "message": str(message),
        }
        self._logs.insert(0, entry)
        self._logs = self._logs[:120]
        log = getattr(self, "_file_log", None)
        if log is not None:
            try:
                log.write(str(tone), str(message))
            except OSError:
                pass
        self.logsChanged.emit()

    def _append_trans_trace(self, tone, message):
        entry = {"time": datetime.now().strftime("%H:%M:%S"), "tone": str(tone), "message": str(message)}
        trace = list(self._trans_state.get("trace") or [])
        trace.append(entry)
        self._trans_state["trace"] = trace[-TRACE_LIMIT:]

    @Slot(str)
    def _on_transcribe_status(self, raw: str) -> None:
        label = humanize_status(raw, STATUS_LABELS)
        if not label:
            return
        cf = label.casefold()
        is_error = (
            cf.startswith(("ошибка", "сейчас идёт", "сначала откройте", "выберите поддерживаемый"))
            or "ошибка" in cf
        )
        tone = "error" if is_error else "info"
        self._trans_state["status"] = label
        self._trans_state["statusCode"] = str(raw)
        if self._trans_state.get("phase") == "working":
            self._trans_state["elapsed"] = max(
                0.0,
                time.monotonic()
                - float(getattr(self, "_trans_started_at", 0.0) or 0.0),
            )
        component_by_status = {
            "checking_model_files": "model",
            "loading_model": "model",
            "allocating_model": "model",
            "reading_audio": "audio",
            "transcribing_cpu": "asr",
            "transcribing_cuda": "asr",
            "uploading": "asr",
            "gpu_unavailable_falling_back_cpu": "asr",
        }
        if str(raw) in component_by_status:
            self._trans_state["component"] = component_by_status[str(raw)]
        if str(raw) == "transcribing_cpu":
            self._trans_state["actualDevice"] = "cpu"
        elif str(raw) == "transcribing_cuda":
            self._trans_state["actualDevice"] = "cuda"
        if is_error:
            self._trans_state["error"] = label
        self._append_trans_trace(tone, label)
        self._record_log(tone, label)
        self.transcribeChanged.emit()

    @Slot(object)
    def _on_doctor_tick(self, payload) -> None:
        if isinstance(payload, dict):
            self._doctor.update(payload)
            self.doctorChanged.emit()

    @Slot(object)
    def _on_doctor_finished(self, payload) -> None:
        if isinstance(payload, dict):
            self._doctor.update(payload)
            self.doctorChanged.emit()
            msg = str(payload.get("message") or "")
            ok = bool(payload.get("ok"))
            if msg:
                self._record_log("info" if ok else "error", msg)

    def _on_log(self, tone, message):
        self._record_log(tone, message)
        self.changed.emit()

    def _model_prepare_event_is_current(self, model: str) -> bool:
        """Reject progress from a preparation that was superseded by a switch."""

        if not getattr(self, "_model_preparing", False):
            return False
        if getattr(self, "_prepare_cancel", None) is not None and self._prepare_cancel.is_set():
            return False
        active = str(getattr(self, "_model_prepare_model", "") or "")
        if active and active != str(model):
            return False
        pending = str(getattr(self, "_model_pending_model", "") or "")
        return not pending or pending == str(model)

    @staticmethod
    def _model_stage_payload(value: str) -> tuple[str, str]:
        messages = {
            "preparing_vad": "Подготавливаем фильтр речи перед запуском…",
            "checking_model_files": "Проверяем файлы модели в локальном кэше…",
            "loading_model": "Готовим модель к загрузке в память…",
            "allocating_model": (
                "Загружаем модель в память видеокарты… "
                "процент недоступен, ждём ответа CUDA"
            ),
            "gpu_unavailable_falling_back_cpu": (
                "Видеокарта не ответила, безопасно переходим на процессор…"
            ),
            "model_ready": "Модель отвечает и готова к работе.",
        }
        phases = {
            "preparing_vad": "preparing",
            "checking_model_files": "checking",
            "loading_model": "loading",
            "allocating_model": "loading",
            "gpu_unavailable_falling_back_cpu": "fallback",
            "model_ready": "ready",
        }
        return phases.get(value, "preparing"), messages.get(value, STATUS_LABELS.get(value, value))

    def _on_model_prepare_status(self, model, value):
        if not self._model_prepare_event_is_current(str(model)):
            return
        phase, message = self._model_stage_payload(str(value))
        self._model_state = {
            **self._model_state,
            "phase": phase,
            "stage": str(value),
            "model": str(model),
            "message": message,
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": round(
                max(0.0, time.monotonic() - self._model_prepare_started_at), 1
            ),
        }
        label = STATUS_LABELS.get(str(value), message)
        self._status = label
        if str(value) != getattr(self, "_last_model_stage", ""):
            self._last_model_stage = str(value)
            self._record_log("info", label)
        self.statusChanged.emit()
        self.modelChanged.emit()

    def _on_model_progress(self, model, message):
        if not self._model_prepare_event_is_current(str(model)):
            return
        self._model_state = {
            **self._model_state,
            "phase": "checking",
            "stage": "checking_model_files",
            "model": str(model),
            "message": str(message),
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": round(
                max(0.0, time.monotonic() - self._model_prepare_started_at), 1
            ),
        }
        self._status = str(message)
        self._record_log("info", str(message))
        self.statusChanged.emit()
        self.modelChanged.emit()

    def _on_model_download_progress(self, model, info):
        # Проценты и скорость считает трекер загрузки в движке по факту
        # полученных байтов; сюда прилетает уже готовый снимок ~3 раза в
        # секунду. Состояние гонки не боится: снимок словарь.
        if self._model_preparing and not self._model_prepare_event_is_current(str(model)):
            return
        payload = dict(info or {})
        self._model_download = {"model": str(model), **payload}
        self.modelDownloadChanged.emit()
        if not self._model_preparing:
            return
        phase = str(payload.get("phase") or "download")
        if phase != "download":
            return
        percent = payload.get("percent")
        determinate = isinstance(percent, (int, float)) and float(percent) >= 0
        self._model_state = {
            **self._model_state,
            "phase": "downloading",
            "stage": "download",
            "model": str(model),
            "message": (
                f"Скачиваем файлы модели: {float(percent):.1f}%"
                if determinate
                else "Скачиваем файлы модели… размер пока неизвестен"
            ),
            "determinate": determinate,
            "percent": float(percent) if determinate else -1.0,
            "received_mb": float(payload.get("received_mb") or 0.0),
            "total_mb": float(payload.get("total_mb") or 0.0),
            "speed_mb_s": float(payload.get("speed_mb_s") or 0.0),
            "elapsed_s": round(
                max(0.0, time.monotonic() - self._model_prepare_started_at), 1
            ),
        }
        self._status = self._model_state["message"]
        self.statusChanged.emit()
        self.modelChanged.emit()

    def _on_model_finished(self, model, device, error):
        model = str(model)
        if (
            getattr(self, "_model_prepare_model", "")
            and model != str(self._model_prepare_model)
        ):
            return
        raw_error = str(error or "")
        pending = str(getattr(self, "_model_pending_model", "") or "")
        cancelled = bool(raw_error) and "отмен" in raw_error.casefold()

        self._model_prepare_done.set()
        self._model_download = {}
        self.modelDownloadChanged.emit()

        # A switch is a small queue, not an error. The old native constructor
        # may take a while to return; only then is it safe to ask Engine for the
        # next model because it deliberately keeps one instance in memory.
        if pending:
            self._model_preparing = False
            self._prepared_model = ""
            self._model_prepare_error = ""
            self._model_prepare_model = ""
            self._model_pending_model = pending
            self._model_prepare_started_at = 0.0
            self._model_state = {
                "phase": "queued",
                "stage": "queued",
                "model": pending,
                "message": f"Переключаемся на {pending}… готовим после освобождения памяти",
                "determinate": False,
                "percent": -1.0,
                "elapsed_s": 0.0,
            }
            self._status = self._model_state["message"]
            self._record_log("info", f"Предыдущая модель освобождена, запускаем {pending}.")
            self.statusChanged.emit()
            self.modelChanged.emit()
            QTimer.singleShot(0, self.prepareSelectedModel)
            return

        self._model_preparing = False
        self._model_prepare_model = ""
        self._model_prepare_started_at = 0.0
        self._prepared_model = "" if raw_error else model
        self._model_prepare_error = raw_error
        if raw_error:
            if cancelled or self._prepare_cancel.is_set():
                self._model_state = {
                    "phase": "cancelled",
                    "stage": "cancelled",
                    "model": model,
                    "message": "Подготовка модели остановлена. Её можно запустить снова.",
                    "error": raw_error,
                    "determinate": False,
                    "percent": -1.0,
                    "elapsed_s": 0.0,
                }
                self._status = self._model_state["message"]
                self._record_log("warning", f"Подготовка модели {model} остановлена.")
            else:
                friendly = explain_transcribe_error(raw_error)
                self._model_state = {
                    "phase": "error",
                    "stage": "error",
                    "model": model,
                    "message": friendly,
                    "error": raw_error,
                    "determinate": False,
                    "percent": -1.0,
                    "elapsed_s": 0.0,
                }
                self._status = friendly
                self._record_log("error", friendly)
        else:
            placement = "на сервере" if device == "remote" else f"на {device}"
            message = f"Модель {model} готова {placement}."
            self._model_state = {
                "phase": "ready",
                "stage": "ready",
                "model": model,
                "message": message,
                "determinate": True,
                "percent": 100.0,
                "elapsed_s": 0.0,
            }
            self._status = message
            self._record_log("success", message)
            self._adopt_runtime_device(device)
            self._arm_idle_model_release()
        self.statusChanged.emit()
        self.modelChanged.emit()
        self._refresh_model_library_async()
        if getattr(self, "_doctor_fix_pending", False):
            self._doctor_fix_pending = False
            QTimer.singleShot(0, self.runTranscriptDoctor)

    def _on_model_library_arrived(self, payload) -> None:
        data = dict(payload or {})
        if int(data.get("serial") or 0) != self._model_library_scan_serial:
            return
        library = data.get("items")
        if not isinstance(library, list):
            return
        self._model_library = list(library)
        self.modelChanged.emit()

    def _refresh_model_library_async(self) -> None:
        """Read cache metadata away from the Qt thread."""

        self._model_library_scan_serial += 1
        serial = self._model_library_scan_serial
        names = tuple(MODEL_CATALOG)

        def scan() -> None:
            try:
                items = [Engine.disk_status(name) for name in names]
            except Exception:
                return
            self.modelLibraryArrived.emit({"serial": serial, "items": items})

        threading.Thread(
            target=scan,
            name="dotaudio-model-cache-scan",
            daemon=True,
        ).start()

    def _adopt_runtime_device(self, device) -> None:
        """Если Whisper ушёл на CPU, не оставлять в настройках сломанный cuda."""

        actual = str(device or "")
        if actual != "cpu":
            return
        current = str(self._settings.get("device") or "auto")
        selected_index = self._settings.get("device_index")
        if current != "cuda" and selected_index is None:
            return
        # A pinned adapter that failed must not be retried on every next Live
        # window.  Explicit CUDA falls back to CPU; Auto keeps Auto but drops
        # the pin so its next probe may choose a different working path.
        if current == "cuda":
            self._settings["device"] = "cpu"
        self._settings["device_index"] = None
        try:
            self.store.save_settings(self._settings)
        except Exception:  # noqa: BLE001
            pass
        self._record_log(
            "warning",
            "Откат: видеокарта не приняла Whisper, включён процессор.",
        )
        self._notice = (
            "Видеокарта не подошла для Whisper. Включён процессор."
            if current == "cuda"
            else "Выбранная видеокарта не подошла для Whisper. Пин снят, оставлен режим Авто."
        )

    def _set_level(self, value):
        self._level = max(0.0, min(1.0, value)) if self.recording else 0.0
        if self._level >= LIVE_SPEECH_THRESHOLD:
            self._last_signal_at = time.monotonic()
        self.levelChanged.emit()
        # Уровень приходит примерно десять раз в секунду. Общий ``changed``
        # пересчитывал бы все привязки интерфейса на каждый блок звука и
        # заставлял статус мигать между двумя формулировками, поэтому он
        # уходит только когда меняется словесное состояние входа.
        state = self.inputState
        if state != self._input_state:
            self._input_state = state
            self.changed.emit()

    def _on_capture_started(self, sid, started_at):
        job = self._jobs.get(sid)
        if job is None or job.get("mode") != "live" or sid != self._session_id:
            return
        self._capture_started_at = started_at
        self._started = started_at
        self._last_signal_at = started_at
        self._last_caption_at = started_at
        self._elapsed = "00:00"
        self.changed.emit()

    def _set_devices(self, value):
        self._devices = value
        self.changed.emit()

    def _set_outputs(self, value):
        self._outputs = value
        self.changed.emit()

    def _set_loopbacks(self, value):
        self._loopbacks = value
        self.changed.emit()

    @Slot()
    def refreshDevices(self):
        def scan():
            try:
                devices = list_input_devices()
            except Exception:
                devices = []
            try:
                self.devicesArrived.emit(devices)
            except RuntimeError:
                # The app can close while a slow device driver is enumerated.
                return
        threading.Thread(target=scan, daemon=True).start()

    @Slot()
    def refreshOutputs(self):
        def scan():
            try:
                outputs = list_output_devices()
            except Exception:
                outputs = []
            try:
                self.outputsArrived.emit(outputs)
            except RuntimeError:
                return
        threading.Thread(target=scan, daemon=True).start()

    @Slot()
    def refreshLoopbacks(self):
        def scan():
            try:
                devices = list_loopback_devices()
            except Exception:
                devices = []
            try:
                self.loopbacksArrived.emit(devices)
            except RuntimeError:
                return
        threading.Thread(target=scan, daemon=True).start()

    def set_window(self, window):
        self._window = window

    @Slot()
    def refreshWindowChrome(self):
        """Re-apply dark native title bar after the HWND is recreated."""
        if self._window is None:
            return
        try:
            from dotaudio.branding import apply_dark_titlebar

            apply_dark_titlebar(int(self._window.winId()))
        except (RuntimeError, TypeError, ValueError):
            return

    @Slot(int, int, int, int, float)
    def setWindowMask(self, x, y, w, h, radius):
        """Hit-test only the island chrome; transparent canvas padding passes clicks."""
        if self._window is None or w <= 0 or h <= 0:
            return
        try:
            from PySide6.QtCore import QRectF
            from PySide6.QtGui import QPainterPath, QRegion

            path = QPainterPath()
            path.addRoundedRect(
                QRectF(float(x), float(y), float(w), float(h)),
                float(radius),
                float(radius),
            )
            region = QRegion(path.toFillPolygon().toPolygon())
            self._window.setMask(region)
        except (RuntimeError, TypeError, ValueError, AttributeError):
            return

    @Slot()
    def clearWindowMask(self):
        if self._window is None:
            return
        try:
            from PySide6.QtGui import QRegion

            self._window.setMask(QRegion())
        except (RuntimeError, AttributeError):
            return

    @Slot(result=bool)
    def primaryButtonDown(self) -> bool:
        return bool(self.desktop.primary_button_down())

    @Slot(result="QVariant")
    def cursorScreenPos(self):
        """Cursor in the same coordinate space as QWindow x/y."""
        from PySide6.QtGui import QCursor

        point = QCursor.pos()
        return {"x": float(point.x()), "y": float(point.y())}

    @Slot(result=bool)
    def beginWindowDrag(self) -> bool:
        """Native drag for the main shell window. Returns after mouse release."""
        if self._window is None:
            return False
        try:
            return bool(self.desktop.begin_window_drag(int(self._window.winId())))
        except (RuntimeError, TypeError, ValueError):
            return False

    @Slot("QVariant", result=bool)
    def beginWindowDragId(self, window_id) -> bool:
        """Native drag for a secondary window (caption overlay)."""
        try:
            return bool(self.desktop.begin_window_drag(int(window_id)))
        except (RuntimeError, TypeError, ValueError):
            return False

    def _apply_click_through(self, enabled):
        if self._window is None:
            return
        try:
            self.desktop.set_click_through(int(self._window.winId()), bool(enabled))
        except RuntimeError:
            return

    @Slot(bool)
    def setIslandClickThrough(self, enabled):
        if self._jobs:
            return
        self._settings["island_click_through"] = bool(enabled)
        self.store.save_settings(self._settings)
        self._apply_click_through(enabled)
        self._record_log("info", "Остров пропускает клики." if enabled else "Остров принимает клики.")
        self.changed.emit()

    @Slot(bool)
    def applyIslandClickThrough(self, enabled):
        self._apply_click_through(enabled)

    @Slot("QVariant", bool)
    def applyClickThrough(self, window_id, enabled):
        try:
            self.desktop.set_click_through(int(window_id), bool(enabled))
        except (RuntimeError, TypeError, ValueError):
            return

    @Slot(float, float)
    def saveIslandPosition(self, x, y):
        if not self._settings["island_snap"]:
            return
        if not all(-10000 < value < 10000 for value in (x, y)):
            return
        self._settings["island_x"] = round(float(x))
        self._settings["island_y"] = round(float(y))
        self.store.save_settings(self._settings)

    def _on_device_test_level(self, level):
        if not self._testing_device:
            return
        if self._device_test.get("phase") == "playing":
            return
        self._device_test = {
            "phase": "listening",
            "message": "Получаем уровень с микрофона. Запись не сохраняется.",
            "level": max(0.0, min(1.0, float(level))),
        }
        self.changed.emit()

    def _on_device_test_finished(self, phase, message):
        # «playing» - промежуточный этап Discord-проверки микрофона:
        # запись уже есть, идёт прослушивание, новый тест ещё нельзя.
        self._testing_device = phase == "playing"
        self._device_test = {"phase": phase, "message": message, "level": 0.0}
        if phase != "playing":
            self._record_log("success" if phase == "ready" else "error", message)
        self.changed.emit()

    @Slot()
    def testMicrophone(self):
        """Discord-style mic check: meter while speaking, then hear yourself."""

        if self._jobs or self._testing_device:
            return
        self._testing_device = True
        self._device_test = {
            "phase": "starting",
            "message": "Говорите в микрофон несколько секунд…",
            "level": 0.0,
        }
        self._record_log("info", "Запущена проверка микрофона с прослушиванием.")
        self.changed.emit()

        settings = dict(self._settings)

        def test():
            errors: list[str] = []
            levels: list[float] = []
            chunks: list = []

            def on_level(level: float) -> None:
                levels.append(float(level))
                self.deviceTestLevelArrived.emit(level)

            def on_audio(audio) -> None:
                chunks.append(audio.copy())

            capture = open_live_capture(
                "microphone",
                settings,
                on_audio=on_audio,
                on_level=on_level,
                on_error=errors.append,
            )
            try:
                capture.start()
                started = capture.running
                deadline = time.monotonic() + MIC_CHECK_SECONDS
                while capture.running and time.monotonic() < deadline:
                    time.sleep(0.05)
            except Exception as exc:
                errors.append(str(exc))
                started = False
            finally:
                capture.stop()

            if errors:
                self.deviceTestFinished.emit("error", errors[-1])
                return
            if not started:
                self.deviceTestFinished.emit("error", "Микрофон остановился до завершения проверки.")
                return
            peak = max(levels, default=0.0)
            if peak < 0.001 or not chunks:
                self.deviceTestFinished.emit(
                    "silent",
                    "Микрофон открыт, но сигнал нулевой. Выберите другое устройство "
                    "или разрешите доступ к микрофону в системных настройках.",
                )
                return

            import numpy as np

            sample = np.concatenate(chunks).astype(np.float32, copy=False)
            raw_out = str(settings.get("output_device") or "")
            out_device = int(raw_out) if raw_out.isdigit() else None
            self.deviceTestLevelArrived.emit(0.0)
            try:
                # Сообщение до play: иначе UI не успеет сменить подпись.
                self.deviceTestFinished.emit(
                    "playing",
                    f"Воспроизводим сказанное (пик {peak:.3f})…",
                )
                play_pcm(sample, device=out_device, samplerate=SAMPLE_RATE)
            except Exception as exc:
                self.deviceTestFinished.emit(
                    "ready",
                    f"Микрофон отвечает (пик {peak:.3f}), но прослушать не удалось: {exc}",
                )
                return
            self.deviceTestFinished.emit(
                "ready",
                f"Микрофон работает. Пик {peak:.3f}. Если голос слышен криво - выберите другое устройство.",
            )

        threading.Thread(target=test, name="dotaudio-mic-check", daemon=True).start()

    @Slot()
    def testLiveSource(self):
        """Check exactly the source selected for live captions."""
        kind, _device = source_for_mode("live", self._settings)
        self._test_capture(kind)

    @Slot()
    def testSystemLoopback(self):
        """Play a quiet tone and verify that the selected output loops back."""
        if self._jobs or self._testing_device:
            return
        if self._settings["live_source"] not in {"system", "mixed"}:
            self._notice = "Для проверки loopback выберите «Звук системы» или «Авто» как источник Live."
            self.changed.emit()
            return
        raw_loopback = str(self._settings["loopback_device"])
        loopback_device = raw_loopback or None
        self._testing_device = True
        self._device_test = {
            "phase": "starting",
            "message": "Подаём тихий тестовый тон и проверяем возврат в Live…",
            "level": 0.0,
        }
        self._record_log("info", "Запущена проверка системного звука (loopback/monitor) выбранного выхода.")
        self.changed.emit()

        def test():
            errors: list[str] = []
            levels: list[float] = []

            def on_level(level: float) -> None:
                levels.append(float(level))
                self.deviceTestLevelArrived.emit(level)

            capture = AudioCapture(kind="system", device=loopback_device, on_level=on_level, on_error=errors.append)
            try:
                capture.start()
                time.sleep(0.2)
                tone_device = playback_device_for_loopback(loopback_device)
                if tone_device is None:
                    raise RuntimeError("не найден выход для выбранного loopback-устройства")
                play_output_tone(tone_device)
                time.sleep(0.5)
            except Exception as exc:
                errors.append(str(exc))
            finally:
                capture.stop()
            peak = max(levels, default=0.0)
            if errors:
                self.deviceTestFinished.emit("error", errors[-1])
            elif peak < 0.001:
                self.deviceTestFinished.emit(
                    "error", "Loopback не получил тестовый тон. Выберите другой выход или проверьте драйвер звука."
                )
            else:
                self.deviceTestFinished.emit(
                    "ready", f"Loopback работает. Пик тестового сигнала: {peak:.3f}."
                )

        threading.Thread(target=test, name="dotaudio-loopback-test", daemon=True).start()

    def _test_capture(self, kind: str):
        if self._jobs or self._testing_device:
            return
        source_name = {
            "microphone": "микрофон",
            "system": "звук системы",
            "mixed": "микрофон и звук системы",
        }.get(kind, "источник")
        self._testing_device = True
        self._device_test = {
            "phase": "starting",
            "message": f"Открываем {source_name} для короткой проверки…",
            "level": 0.0,
        }
        self._record_log("info", f"Запущена проверка источника: {source_name}.")
        self.changed.emit()

        def test():
            errors: list[str] = []
            levels: list[float] = []

            def on_level(level: float) -> None:
                levels.append(float(level))
                self.deviceTestLevelArrived.emit(level)

            capture = open_live_capture(
                kind,
                self._settings,
                on_level=on_level,
                on_error=errors.append,
            )
            try:
                capture.start()
                started = capture.running
                deadline = time.monotonic() + 3.0
                while capture.running and time.monotonic() < deadline:
                    time.sleep(0.05)
            except Exception as exc:
                errors.append(str(exc))
                started = False
            finally:
                capture.stop()
            if errors:
                self.deviceTestFinished.emit("error", errors[-1])
            elif not started:
                self.deviceTestFinished.emit("error", f"Источник «{source_name}» остановился до завершения проверки.")
            elif max(levels, default=0.0) < 0.001:
                hint = {
                    "system": "Выберите в списке именно устройство, через которое сейчас играет звук.",
                    "mixed": "Проверьте микрофон и выход, через который играет звук.",
                }.get(kind, "Проверьте доступ к микрофону в системных настройках и уровень входа.")
                self.deviceTestFinished.emit("silent", f"Источник «{source_name}» открыт, но сигнал нулевой. {hint}")
            else:
                self.deviceTestFinished.emit("ready", f"Источник «{source_name}» отвечает. Тестовая запись не сохранена.")

        threading.Thread(target=test, name="dotaudio-capture-test", daemon=True).start()

    @Slot()
    def testOutputDevice(self):
        if self._jobs or self._testing_device:
            return
        raw_device = str(self._settings["output_device"])
        device = int(raw_device) if raw_device.isdigit() else None
        self._testing_device = True
        self._device_test = {"phase": "starting", "message": "Воспроизводим короткий тестовый тон…", "level": 0.0}
        self._record_log("info", "Запущена проверка устройства вывода.")
        self.changed.emit()

        def test():
            try:
                play_output_tone(device)
            except Exception as exc:
                self.deviceTestFinished.emit("error", f"Не удалось воспроизвести тон: {exc}")
            else:
                self.deviceTestFinished.emit("ready", "Тестовый тон отправлен на выбранное устройство.")

        threading.Thread(target=test, name="dotaudio-output-test", daemon=True).start()

    @Slot()
    def clearNotice(self):
        self._notice = ""
        self.changed.emit()

    def _tick(self):
        self._sync_process_priority()
        if self._model_preparing and self._model_prepare_started_at:
            state = dict(self._model_state)
            state["elapsed_s"] = round(
                max(0.0, time.monotonic() - self._model_prepare_started_at), 1
            )
            self._model_state = state
            self.modelChanged.emit()
        if self._jobs:
            if self.liveActive and self._capture_started_at is None:
                return
            seconds = int(time.monotonic() - self._started)
            self._elapsed = f"{seconds // 60:02}:{seconds % 60:02}"
            self._update_live_sound_status()
            # Раз в секунду меняется только счётчик времени. Общий changed
            # заставлял интерфейс перечитывать настройки, журнал и списки
            # устройств во время записи - каждую секунду, без причины.
            self.elapsedChanged.emit()

    def _update_live_sound_status(self):
        """Say out loud what Live hears instead of freezing the last phrase.

        Music or noise keeps the level high while VAD correctly refuses to
        caption it, so after a while without a single recognised phrase the
        interface says so.  Silence works the other way: after a short pause
        the caption is cleared - an ended utterance must not hang on screen
        until the session ends.
        """

        if not self.liveActive or not self.recording or self._capture_started_at is None:
            return
        now = time.monotonic()
        sound = self._level >= LIVE_SPEECH_THRESHOLD
        if sound:
            if now - max(self._last_caption_at, self._capture_started_at) >= LIVE_UNRECOGNIZED_SOUND_SECONDS:
                if self._live_diagnostic != "live_unrecognized":
                    self._live_diagnostic = "live_unrecognized"
                    self.liveStateChanged.emit()
            return
        if self._live_diagnostic == "live_unrecognized":
            self._live_diagnostic = ""
            self.liveStateChanged.emit()
        if (
            (self.displayCaption or self._settled_caption or self._open_phrase)
            and now - max(self._last_signal_at, self._capture_started_at) >= LIVE_CLEAR_SILENCE_SECONDS
        ):
            # A pause this long ends the sentence, whatever punctuation the
            # decoder left on it: the phrase moves into the history column.
            self._close_open_phrase()
            self._confirmed_caption = ""
            self._partial_caption = ""
            self._partial_source = ""
            self._preview_stable = ""
            self._settled_caption = ""
            self._partial_end = 0.0
            self._caption_revision += 1
            self.captionChanged.emit()
            self.liveStateChanged.emit()

    def _live_draft_engine(self, config: RecognitionConfig) -> Engine | None:
        """Движок черновиков Live и фоновый прогрев его модели."""

        draft = str(getattr(config, "live_draft_model", "") or "").strip()
        if not draft or draft == config.model:
            return None
        if self._draft_engine is None:
            self._draft_engine = Engine()
        engine = self._draft_engine
        if not engine.has_cached_model(
            draft, config.device, config.device_index
        ):
            # Прогрев в фоне: захват уже идёт, а первое окно черновика
            # подождёт загрузку само, не блокируя интерфейс.
            def warm() -> None:
                try:
                    engine.prepare(replace(config, model=draft))
                except Exception as error:
                    # Ускорение необязательное: Live продолжает работать на
                    # выбранной модели, а причина уходит в журнал.
                    self.logArrived.emit(
                        "warning",
                        f"Быстрый черновик {draft} не поднялся: {error}",
                    )

            threading.Thread(
                target=warm, name="dotaudio-live-draft-prepare", daemon=True
            ).start()
        return engine

    def _acquire_asr_vram(self, config: RecognitionConfig | None = None) -> None:
        """Заранее вытеснить LLM, если Whisper пойдёт на CUDA."""

        config = config or self._config(live_stream=True)
        if config.device == "cpu":
            return
        from dotaudio.vram_arbiter import get_arbiter

        get_arbiter().acquire("asr")

    def _arm_idle_model_release(self):
        """Unload the heavy ASR instance after a quiet period, not its files."""

        if not self._jobs and not self._model_preparing:
            self._idle_model_release.start(MODEL_IDLE_RELEASE_MS)

    def _release_idle_model(self):
        if self._jobs or self._model_preparing:
            return
        if self._draft_engine is not None:
            self._draft_engine.release_cached_model()
        if not self.engine.release_cached_model():
            return
        self._prepared_model = ""
        self._model_state = {
            "phase": "idle",
            "model": self._settings["model"],
            "message": "Модель выгружена после 10 минут простоя.",
            "stage": "idle",
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": 0.0,
        }
        self._record_log("info", "Модель выгружена из памяти после простоя.")
        self.modelChanged.emit()

    @Slot()
    def prepareSelectedModel(self):
        if self._jobs or self._model_preparing:
            return
        self._idle_model_release.stop()
        way = str(self._settings.get("live_engine") or "whisper")
        # Silero грузим всегда в фоне: даже при смене движка кнопка Live
        # не должна платить сотни миллисекунд за ONNX.
        preload_needed = str(self._settings.get("live_sensitivity") or "speech") == "speech"

        if way == "vosk":
            size = str(self._settings.get("vosk_size") or "small")
            engine = self._vosk_engine_for(size)
            model = engine.model_name if getattr(engine, "model_name", None) else size
            self._begin_engine_prepare(
                model_label=str(model),
                prepare_fn=lambda on_status, on_progress, cancel: engine.prepare(
                    self._config(live_stream=True), on_status, on_progress,
                    cancel=cancel,
                ),
                preload_vad=preload_needed,
            )
            return

        # Prepare the model for the first live window as well as for the final
        # decode.  This warms the decoder in the worker before the user starts
        # speaking, so the first caption does not pay the cold-start cost.
        config = self._config(live_stream=True)
        model = config.model
        if (
            self._prepared_model == model
            and self.engine.has_cached_model(
                model, config.device, config.device_index
            )
        ):
            if preload_needed:
                threading.Thread(
                    target=preload_voice_activity,
                    name="dotaudio-vad-preload",
                    daemon=True,
                ).start()
            return
        self._acquire_asr_vram(config)
        self._begin_engine_prepare(
            model_label=model,
            prepare_fn=lambda on_status, on_progress, cancel: self.engine.prepare(
                config, on_status, on_progress, cancel=cancel,
            ),
            preload_vad=preload_needed,
        )

    def _begin_engine_prepare(self, model_label: str, prepare_fn, preload_vad: bool) -> None:
        """Общий фон подготовки Whisper/Vosk + опциональный VAD."""

        if self._model_preparing:
            return
        cancel_event = threading.Event()
        self._prepare_cancel = cancel_event
        self._model_prepare_done.clear()
        self._prepared_model = ""
        self._model_prepare_error = ""
        self._model_prepare_model = str(model_label)
        self._model_pending_model = ""
        self._model_prepare_serial += 1
        serial = self._model_prepare_serial
        self._model_prepare_started_at = time.monotonic()
        self._last_model_stage = ""
        self._model_preparing = True
        self._model_state = {
            "phase": "checking",
            "stage": "checking_model_files",
            "model": model_label,
            "message": "Проверяем кэш и готовим модель…",
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": 0.0,
        }
        self._model_download = {}
        self._record_log("info", f"Подготовка модели {model_label} начата.")
        self.modelDownloadChanged.emit()
        self.modelChanged.emit()

        def is_current() -> bool:
            return (
                self._model_prepare_serial == serial
                and self._prepare_cancel is cancel_event
            )

        def finish(device: str, error: str = "") -> None:
            if is_current():
                self.modelFinished.emit(model_label, device, error)

        def prepare():
            try:
                if preload_vad:
                    if is_current():
                        self.modelPrepareStatusArrived.emit(model_label, "preparing_vad")
                    preload_voice_activity()
                if is_current():
                    self.modelProgressArrived.emit(
                        model_label, "Проверяем кэш и загружаем файлы модели…"
                    )
                if cancel_event.is_set():
                    finish("", "Подготовка отменена")
                    return

                def progress(info):
                    if is_current():
                        self.modelDownloadProgress.emit(model_label, info)

                device = prepare_fn(
                    lambda status: (
                        self.modelPrepareStatusArrived.emit(model_label, status)
                        if is_current()
                        else None
                    ),
                    progress,
                    cancel_event,
                )
                if cancel_event.is_set():
                    finish("", "Подготовка отменена")
                    return
            except DownloadCancelled:
                finish("", "Подготовка отменена")
            except Exception as exc:
                finish("", str(exc))
            else:
                finish(device, "")

        threading.Thread(target=prepare, name="dotaudio-model-prepare", daemon=True).start()

    def _ensure_live_model_loading(self, config: RecognitionConfig, vosk: bool, engine) -> None:
        """Не блокируя захват: догрузить модель, если старт обогнал прогрев."""

        if vosk:
            if self._model_preparing:
                return
            if self._prepared_model:
                return
            self._begin_engine_prepare(
                model_label=getattr(engine, "model_name", "vosk") or "vosk",
                prepare_fn=lambda on_status, on_progress, cancel: engine.prepare(
                    config, on_status, on_progress, cancel=cancel
                ),
                preload_vad=False,
            )
            return
        if self._prepared_model == config.model:
            return
        if self._model_preparing:
            return
        if self.engine.has_cached_model(
            config.model, config.device, config.device_index
        ):
            self._prepared_model = config.model
            return
        self._begin_engine_prepare(
            model_label=config.model,
            prepare_fn=lambda on_status, on_progress, cancel: self.engine.prepare(
                config, on_status, on_progress, cancel=cancel
            ),
            preload_vad=False,
        )

    @Slot()
    def cancelModelPrepare(self):
        if not self._model_preparing:
            return
        self._prepare_cancel.set()
        self._model_pending_model = ""
        self._model_download = {}
        self._model_state = {
            "phase": "cancelling",
            "stage": "cancelling",
            "model": self._settings["model"],
            "message": "Отменяем подготовку модели…",
            "determinate": False,
            "percent": -1.0,
            "elapsed_s": round(
                max(0.0, time.monotonic() - self._model_prepare_started_at), 1
            ),
        }
        self._record_log("warning", "Подготовка модели отменена.")
        self.modelDownloadChanged.emit()
        self.modelChanged.emit()

    @Slot()
    def hotkeyRecord(self):
        # Зависший refine/stop: повтор hotkey обязан снять busy.
        if self._state == "processing" and self._jobs:
            self.forceStop()
            return
        if self._hold_active and self._state == "recording":
            # Hold: стоп по отпусканию. Если комбинация уже отпущена, а флаг
            # завис - не глотаем повтор, а останавливаем запись.
            if self.desktop.available and self.desktop.combo_held("dictate"):
                return
            self._stop_hold()
        if not self._jobs:
            self.desktop.remember_target()
            # Не переключаем страницу: хоткей поднимает только остров.
            # Режим всё равно диктовка, даже если открыт Live или история.
            self.dictationIslandRequested.emit()
        hold = bool(self._settings.get("dictate_hold")) and self.desktop.available
        if hold and self._state != "recording":
            self._hold_active = True
            self._toggle(True, "dictation")
            self._hold_timer.start()
            return
        self._toggle(True, "dictation")

    def _poll_hold(self):
        if not self._hold_active:
            self._hold_timer.stop()
            return
        if self._state != "recording":
            self._hold_active = False
            self._hold_timer.stop()
            return
        if self.desktop.combo_held("dictate"):
            return
        self._hold_active = False
        self._hold_timer.stop()
        if self._state == "recording":
            self._toggle(True)

    def _stop_hold(self):
        self._hold_active = False
        self._hold_timer.stop()

    @Slot()
    def toggleRecording(self):
        if self._state == "processing" and self._jobs:
            self.forceStop()
            return
        self._toggle(False)

    def _toggle(self, hotkey, force_mode: str = ""):
        if self._state == "recording":
            self._stop_hold()
            self._state = "processing"
            if any(job.get("mode") == "dictation" for job in self._jobs.values()):
                self._status = "Уточняем запись…"
            else:
                self._status = "Завершаем последние фразы…"
            if any(job.get("mode") == "live" for job in self._jobs.values()):
                self._live_phase = "stopping"
                self.liveStateChanged.emit()
            for job in tuple(self._jobs.values()):
                if job.get("live"):
                    threading.Thread(target=job["live"].stop, daemon=True).start()
            self.changed.emit()
            return
        if self._jobs:
            reason = busy_job_reason(self._jobs) or "Уже идёт распознавание."
            self._notice = reason
            self._record_log("warning", reason)
            self.changed.emit()
            return
        self._idle_model_release.stop()
        if not hotkey:
            self.desktop.target = 0
        self._notice = ""
        self._segments = []
        self.segmentsChanged.emit()
        self._partial_caption = ""
        self._partial_source = ""
        self._preview_stable = ""
        self._partial_end = 0.0
        self._final_end = 0.0
        self._confirmed_caption = ""
        self._open_phrase = False
        self._settled_caption = ""
        self._caption_revision += 1
        self._edit_undo = []
        self._edit_redo = []
        self._media_url = ""
        self._clear_media_peaks()
        self._hits = []
        self.hitsChanged.emit()
        self._started = time.monotonic()
        self._last_signal_at = self._started
        self._last_caption_at = self._started
        self._elapsed = "00:00"
        if force_mode in ("dictation", "live", "monitor"):
            mode = force_mode
        else:
            mode = self._page if self._page in ("dictation", "live", "monitor") else "dictation"
        self._capture_mode = mode
        self._recording_mode = mode
        self._session_mode = mode
        self._session_title = {
            "dictation": "Диктовка",
            "live": "Живые субтитры",
            "monitor": "Мониторинг эфира",
        }[mode]
        if mode == "live":
            live_engine = str(self._settings.get("live_engine") or "whisper")
            if live_engine != "vosk":
                self._acquire_asr_vram()
            # Единое Live-окно: отдельное «окно зала» (CaptionOverlay) не
            # дублирует текст поверх, а открывается только кнопкой-оверлеем
            # в самом окне, когда оно нужно отдельным экраном/подчисткой.
            self._live_phase = "starting"
            self._live_latency_ms = 0.0
            self._live_diagnostic = ""
            self._capture_started_at = None
        self._state = "recording"
        live_engine = str(self._settings.get("live_engine") or "whisper")
        if mode == "live":
            model_name = str(self._settings.get("model") or "")
            if live_engine != "vosk" and self._prepared_model == model_name and not self._model_preparing:
                self._status = "Слушаю…"
            elif self._model_preparing:
                self._status = "Открываем захват, модель ещё готовится…"
            else:
                self._status = "Готовим модель для Live…"
        else:
            self._status = "Слушаю · модель загрузится при первой фразе"
        self._last_status = ""
        self._record_log("info", f"Запущен режим: {mode}.")
        if needs_post_translate(self._settings.get("speech_mode")):
            if not self._translator.ready(self._mt_pair()):
                self.prepareTranslateModel()
                self._notice = f"Готовим локальный переводчик {self._mt_label()}…"
        if mode == "live" and str(self._settings.get("diarize_engine") or "off") != "off":
            self._record_log(
                "info",
                "Голоса отметим после остановки, по всей записи.",
            )
        kind, _device = source_for_mode(mode, self._settings)
        sources = [({
            "microphone": "Микрофон",
            "system": "Звук компьютера",
            "mixed": "Микрофон и звук компьютера",
        }.get(kind, "Микрофон"), "")]
        if mode == "monitor":
            sources = []
            for line in str(self._settings["channels"]).splitlines():
                if line.strip():
                    name, separator, url = line.partition("|")
                    sources.append((name.strip() if separator else "Эфир", url.strip() if separator else name.strip()))
            if not sources or len(sources) > 4:
                self._state = "idle"
                self._notice = "Добавьте от 1 до 4 прямых HTTP(S)-ссылок на эфир."
                self.changed.emit()
                return
        for name, url in sources:
            config = self._config(live_stream=(mode == "live"))
            use_vosk = mode == "live" and live_engine == "vosk"
            speech_mode = normalize_speech_mode(self._settings.get("speech_mode"))
            if use_vosk and speech_mode != "ru":
                # vosk в проекте - только русские модели; перевод и English
                # идут через Whisper, иначе пользователь получит мусор.
                use_vosk = False
                self._record_log(
                    "warning",
                    "Vosk умеет только русский: для выбранного языка/перевода включён Whisper.",
                )
            vosk_size = str(self._settings.get("vosk_size") or "small")
            engine_now = (
                self._vosk_engine_for(vosk_size) if use_vosk else self.engine
            )
            # В истории сессии пишем не выбранную whisper-модель из profile, а
            # реально используемый движок/модель: так понятно, чем распознавали.
            if use_vosk:
                try:
                    model_tag = engine_now.model_name or self._settings["model"]
                except Exception:
                    model_tag = self._settings["model"]
            else:
                model_tag = self._settings["model"]
            sid = self.store.create_session(name, mode, url or kind, model_tag)
            if mode == "live":
                self._open_live_wav(sid)
            elif mode == "dictation":
                self._open_dictation_wav(sid)
            self._session_id = sid
            if sid == self._session_id:
                self._session_title = name
            self._translate_notice_shown = False

            def _emit_segment(segment, sid=sid):
                self.segmentArrived.emit(sid, self._translate_segment(segment))

            def _emit_partial(segment, sid=sid):
                self.partialArrived.emit(sid, self._translate_segment(segment))

            live = LiveSession(
                engine_now, config,
                _emit_segment,
                self.statusArrived.emit,
                lambda error, cancelled, sid=sid: self.jobFinished.emit(sid, error, cancelled),
                on_partial=_emit_partial if mode in ("live", "dictation") else None,
                catch_up=(mode in ("live", "monitor")),
                preview_window_seconds=(
                    float(self._settings.get("live_preview_window_seconds") or 1.8)
                    if mode == "live"
                    else None
                ),
                preview_interval_seconds=(
                    float(self._settings.get("live_preview_interval_seconds") or 0.22)
                    if mode == "live"
                    else None
                ),
                draft_engine=(
                    self._live_draft_engine(config)
                    if mode == "live" and not use_vosk
                    else None
                ),
            )
            self._jobs[sid] = {"live": live, "mode": mode, "name": name, "hotkey": hotkey, "engine": engine_now, "vosk": use_vosk}
            try:
                def audio_error(error, sid=sid, live=live):
                    if str(error).startswith("Поток переподключается"):
                        self.logArrived.emit("warning", str(error))
                        return
                    live.failed = error
                    threading.Thread(target=live.stop, kwargs={"cancel": True}, daemon=True).start()
                capture_clock = {"started": False}

                def on_audio(audio, sid=sid, live=live, clock=capture_clock, mode=mode):
                    if mode == "live" and not clock["started"] and len(audio):
                        clock["started"] = True
                        self.captureStarted.emit(sid, time.monotonic() - len(audio) / SAMPLE_RATE)
                    if mode == "monitor":
                        ring = self._pcm_rings.setdefault(sid, PcmRing(seconds=90.0))
                        ring.write(audio)
                    elif mode == "dictation":
                        ring = self._pcm_rings.setdefault(
                            sid, PcmRing(seconds=DICTATION_PCM_SECONDS)
                        )
                        ring.write(audio)
                        writer = self._dictation_wavs.get(sid)
                        if writer is not None:
                            writer.write(audio)
                    elif mode == "live":
                        writer = self._live_wavs.get(sid)
                        if writer is not None:
                            writer.write(audio)
                    live.feed(audio)

                def on_gap(dropped, sid=sid, live=live):
                    live.note_audio_gap(int(dropped))
                    self.logArrived.emit(
                        "warning", f"Захват Live пропустил {int(dropped)} блок(а) аудио."
                    )

                args = {
                    "on_audio": on_audio,
                    "on_level": self.levelArrived.emit,
                    "on_error": audio_error,
                    "on_gap": on_gap,
                }
                if url:
                    capture = StreamCapture(url, **args)
                else:
                    capture = open_live_capture(kind, self._settings, **args)
                # Device startup and WASAPI initialization must not block the QML thread.
                # Модель и захват больше не сериализуем: раньше кнопка Live ждала
                # весь prepare (и Silero), и казалось, что она «не работает».
                def start(live=live, capture=capture, sid=sid, config=config, mode=mode, engine=engine_now, vosk=use_vosk):
                    try:
                        if mode == "live":
                            if config.live_sensitivity == "speech":
                                live.use_detector(open_voice_activity())
                            if self._prepared_model and (
                                vosk or self._prepared_model == config.model
                            ):
                                self.statusArrived.emit("model_ready")
                            else:
                                self.statusArrived.emit("loading_model")
                                self._ensure_live_model_loading(config, vosk, engine)
                            # Захват открываем сразу. Первый декод сам ждёт
                            # model_lock / inference_lock, если прогрев ещё идёт.
                        if live.cancel.is_set() or live.closed.is_set():
                            live.stop(cancel=True)
                            return
                        live.start(capture)
                    except Exception as exc:
                        self.jobFinished.emit(sid, str(exc), live.cancel.is_set())
                threading.Thread(target=start, daemon=True).start()
            except Exception as exc:
                self.jobFinished.emit(sid, str(exc), False)
        self.captionChanged.emit()
        self.liveStateChanged.emit()
        self.changed.emit()

    @Slot()
    def cancel(self):
        self._stop_hold()
        for job in tuple(self._jobs.values()):
            if job.get("live"):
                job["live"].cancel.set()
                threading.Thread(target=job["live"].stop, kwargs={"cancel": True}, daemon=True).start()
            else:
                job["cancel"].set()
        if self._jobs:
            self._state = "processing"
            self._status = "Останавливаем обработку…"
            if any(job.get("live") is not None for job in self._jobs.values()):
                self._cancel_release.start(1500)
            self.changed.emit()

    @Slot()
    def forceStop(self):
        """Stop now, without waiting for a cooperative native decoder."""

        if not self._jobs:
            return
        self._notice = (
            "Обработка остановлена принудительно. "
            "Нераспознанный хвост записи не сохранён."
        )
        self._record_log("warning", "Запрошена принудительная остановка.")
        self.cancel()
        # ``cancel`` gives normal cancellation up to 1.5 seconds for native
        # CTranslate2 code to return.  The explicit emergency action must not
        # keep the island and controls busy for that grace period.  The worker
        # still owns its native call, but its late jobFinished signal is ignored
        # because the session below is already closed in the controller.
        self._cancel_release.stop()
        self._release_cancelled_jobs()

    def _release_cancelled_jobs(self):
        """Unblock the UI when CTranslate2 has not returned after cancel."""

        leftover = [
            sid for sid, job in self._jobs.items()
            if (job.get("live") is not None and job["live"].cancel.is_set())
            or (job.get("cancel") is not None and job["cancel"].is_set())
        ]
        for sid in leftover:
            self._on_finished(sid, "", True)

    @Slot()
    def abortEmergency(self):
        """Abort every active job now and bring the UI back to idle.

        This is the exit path for Ctrl+C in the console and for the dedicated
        quit hotkey.  It stops capture and cancels native decoder work as fast
        as possible (the same semantics as the island force-stop), frees the
        model cache afterwards, and never waits for a slow decode to return
        before the process may close.  Workers are daemon threads, so a native
        call still running simply dies with the process.
        """

        self._closing = True
        if self._jobs:
            try:
                self.forceStop()
            except Exception:
                pass
        else:
            self._arm_idle_model_release()
        self._idle_model_release.stop()
        # forceStop() already closed the sessions; the model stays resident in
        # memory until the process exits, which on the emergency path happens
        # a moment later.
        self._model_preparing = False
        self._state = "idle"
        self._level = 0

    @Slot()
    def importFile(self):
        if not KARAOKE_PAGE_ENABLED:
            self._notice = "Караоке временно скрыто. Импорт медиа для караоке недоступен."
            self.changed.emit()
            return
        if self._jobs:
            return
        path, _ = QFileDialog.getOpenFileName(None, "Открыть аудио или видео", "",
                                             "Медиа (*.mp3 *.wav *.m4a *.flac *.ogg *.opus *.mp4 *.mkv *.webm *.mov)")
        if path:
            self.transcribePath(path)

    @Slot()
    def chooseCover(self):
        if self._jobs or self._rendering:
            return
        path, _ = QFileDialog.getOpenFileName(
            None, "Выбрать обложку", "", "Images (*.png *.jpg *.jpeg *.webp)"
        )
        if path:
            self._cover_url = QUrl.fromLocalFile(path).toString()
            self._record_log("info", f"Выбрана обложка: {Path(path).name}")
            self.changed.emit()

    @Slot(str)
    def transcribePath(self, path):
        if not KARAOKE_PAGE_ENABLED:
            self._notice = "Караоке временно скрыто."
            self.changed.emit()
            return
        if self._jobs:
            return
        if path.startswith("file:"):
            path = QUrl(path).toLocalFile()
        media = Path(path)
        if not media.is_file() or media.suffix.lower() not in {
            ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".mp4", ".mkv", ".webm", ".mov"
        }:
            self._notice = "Выберите поддерживаемый аудио- или видеофайл."
            self.changed.emit()
            return
        self._idle_model_release.stop()
        sid = self.store.create_session(media.name, "media", str(media), self._settings["model"])
        self._session_id = sid
        self._segments = []
        self.segmentsChanged.emit()
        self._edit_undo = []
        self._edit_redo = []
        self._session_mode = "media"
        self._session_title = media.name
        self._media_url = QUrl.fromLocalFile(str(media.resolve())).toString()
        self._cover_url = ""
        self._schedule_media_peaks(str(media.resolve()))
        self._page, self._state = "media", "processing"
        self._status = "Открываем файл и загружаем модель…"
        self._notice = ""
        self._started = time.monotonic()
        cancel = threading.Event()
        self._jobs[sid] = {"cancel": cancel, "mode": "media", "name": media.name}
        config = self._config(media_mode=True)
        def process():
            error = ""
            try:
                self.engine.transcribe(
                    str(media),
                    config,
                    cancel,
                    lambda segment: self.segmentArrived.emit(
                        sid, self._translate_segment(segment)
                    ),
                    self.statusArrived.emit,
                )
            except Exception as exc:
                error = str(exc)
            self.jobFinished.emit(sid, error, cancel.is_set())
        threading.Thread(target=process, daemon=True).start()
        self.changed.emit()

    def _on_segment(self, sid, segment):
        if sid not in self._jobs:
            return
        job = self._jobs[sid]
        live_here = job["mode"] == "live" and sid == self._session_id
        if not (live_here and self._extends_open_phrase(sid, segment)):
            identifiers = self.store.append_segments(sid, [segment])
            if sid == self._session_id:
                self._segments = [*self._segments, {**segment, "id": identifiers[0]}]
                if live_here:
                    self._open_phrase = sentence_open(
                        str(segment.get("text", "")), bool(segment.get("cut"))
                    )
                self.segmentsChanged.emit()
        if live_here:
            if not self._open_phrase and self._segments:
                self._settled_caption = str(self._segments[-1].get("text", "")).strip()
            segment_end = float(segment.get("end", 0.0))
            self._last_caption_at = time.monotonic()
            self._final_end = max(self._final_end, float(segment.get("audio_end", segment_end)))
            self._live_diagnostic = ""
            # The recogniser can finish an older phrase while the pipeline has
            # already shown a preview of the next one.  Persist every final,
            # but never make the visible caption jump backwards in time: a
            # preview of newer sound stays after the sentence it continues.
            if self._partial_end <= self._final_end:
                self._partial_caption = ""
                self._partial_source = ""
                self._preview_stable = ""
                self._partial_end = 0.0
            self._refresh_live_caption()
            self._live_latency_ms = max(
                0.0,
                (time.monotonic() - self._started - segment_end) * 1000,
            )
            self._live_phase = (
                "speech" if self._partial_source
                else "listening" if self.recording
                else "stopping"
            )
            self.liveStateChanged.emit()
        if job["mode"] == "monitor":
            keywords = [w.strip() for w in str(self._settings["keywords"]).split(",") if w.strip()]
            matches = apply_keyword_cooldown(
                match_keywords(segment["text"], keywords),
                self._keyword_cool,
                time.monotonic(),
                scope=str(job.get("name") or ""),
            )
            if matches:
                clip_path = ""
                ring = self._pcm_rings.get(sid)
                if ring is not None:
                    clip = extract_match_clip(
                        ring,
                        match_start=float(segment.get("start", 0.0)),
                        match_end=float(segment.get("end", 0.0)),
                        stream_end=float(ring.written_seconds),
                        out_dir=self._data_dir / "clips",
                        stem=f"{sid[:8]}_{int(float(segment.get('start', 0.0)))}",
                    )
                    clip_path = str(clip) if clip is not None else ""
                    if not clip_path and ring.truncated:
                        self._record_log(
                            "warning",
                            f"Эфир {job['name']}: клип не сохранён, звук уже вышел из буфера.",
                        )
                for keyword in matches:
                    self.store.save_keyword_event(
                        sid,
                        start=float(segment.get("start", 0.0)),
                        end=float(segment.get("end", 0.0)),
                        keyword=keyword,
                        text=str(segment.get("text", "")),
                        source=str(job["name"]),
                        clip_path=clip_path,
                    )
                hit = {
                    **segment,
                    "source": job["name"],
                    "matches": ", ".join(matches),
                    "session_id": sid,
                    "clip_path": clip_path,
                    "clip_missing": not bool(clip_path),
                }
                self._hits.insert(0, hit)
                self._hits = self._hits[:200]
                self.hitsChanged.emit()
                self._record_log("warning", f"Совпадение в эфире {job['name']}: {', '.join(matches)}")
        elif sid == self._session_id:
            self._record_log("success", f"Добавлен сегмент {len(self._segments)}: {segment['text'][:80]}")
        if job["mode"] == "dictation" and sid == self._session_id:
            # Финал вытесняет черновик preview той же фразы.
            self._partial_caption = ""
            self._partial_source = ""
            self._preview_stable = ""
        self._status = "Слушаю" if self.recording else "Распознаём…"
        # Готовая фраза меняет строку состояния, журнал и подпись - но не
        # настройки, устройства и карточки моделей. При длинной речи общий
        # changed на каждой фразе перетряхивал весь интерфейс.
        self.statusChanged.emit()
        self.logsChanged.emit()
        self.captionChanged.emit()

    def _extends_open_phrase(self, sid, segment) -> bool:
        """Grow the unfinished sentence with this final instead of adding a row.

        Live cuts speech every few seconds so the caption stays quick; the
        pieces of one sentence come back as separate finals ("…в реальном",
        "времени.").  Read as rows they are scraps.  Joined in place they are
        the sentence, in history as well as on screen.
        """

        if not self._open_phrase or not self._segments:
            return False
        previous = self._segments[-1]
        text = str(segment.get("text", "")).strip()
        gap = float(segment.get("start", 0.0)) - float(previous.get("audio_end", previous.get("end", 0.0)))
        if not continues_sentence(
            str(previous.get("text", "")), bool(previous.get("cut")), text, gap
        ):
            return False
        joined = join_fragments(str(previous.get("text", "")), bool(previous.get("cut")), text)
        end = max(float(previous.get("end", 0.0)), float(segment.get("end", 0.0)))
        new_source = str(segment.get("source_text") or "").strip()
        source_joined = ""
        if new_source or previous.get("source_text"):
            prev_source = str(previous.get("source_text") or previous.get("text") or "")
            source_joined = join_fragments(
                prev_source, bool(previous.get("cut")), new_source or text
            )
        merged = {
            **previous,
            "end": end,
            "audio_end": max(
                float(previous.get("audio_end", 0.0)),
                float(segment.get("audio_end", segment.get("end", 0.0))),
            ),
            "text": joined,
            "cut": bool(segment.get("cut")),
        }
        if source_joined:
            merged["source_text"] = source_joined
            self.store.extend_segment(sid, int(previous["id"]), end, joined, source_joined)
        else:
            self.store.extend_segment(sid, int(previous["id"]), end, joined)
        self._segments = [*self._segments[:-1], merged]
        self._open_phrase = sentence_open(joined, bool(segment.get("cut")))
        self.segmentsChanged.emit()
        return True

    def _refresh_live_caption(self):
        """Живая строка - только текущая фраза, короткая и одна.

        Прежде сюда же подставлялось открытое предложение из истории, и
        живая строка росла на несколько реплик, переписываясь целиком
        несколько раз в секунду. Сказанное читается в колонке готовых фраз,
        поэтому здесь остаётся согласованный префикс текущей фразы как
        подтверждённая часть и остаток гипотезы как черновик.
        """

        draft = getattr(self, "_partial_source", "") or ""
        stable = getattr(self, "_preview_stable", "") or ""
        if stable and draft:
            confirmed, pending = stable, text_after_prefix(draft, stable)
        else:
            confirmed, pending = "", draft
        confirmed, pending = split_caption_window(confirmed, pending)
        self._confirmed_caption = confirmed
        self._partial_caption = pending
        self._caption_revision += 1
        self.captionChanged.emit()

    def _close_open_phrase(self):
        """Let the unfinished sentence stand as it is: the speaker stopped."""

        if not self._open_phrase:
            return
        self._open_phrase = False
        if self._segments:
            self._settled_caption = str(self._segments[-1].get("text", "")).strip()
        self.segmentsChanged.emit()

    def _on_partial(self, sid, segment):
        """Accept a disposable preview without persisting it.

        Live keeps a LocalAgreement draft ahead of the last final. Dictation
        reuses the same pipeline so the island shows what is being said before
        the full-take refine runs after Stop.
        """

        job = self._jobs.get(sid)
        if job is None or sid != self._session_id:
            return
        text = str(segment.get("text", "")).strip()
        if not text:
            return
        if job.get("mode") == "dictation":
            self._partial_source = text
            self._preview_stable = str(segment.get("stable_text", "")).strip()
            self._partial_caption = text
            self._caption_revision += 1
            self.captionChanged.emit()
            return
        if job.get("mode") != "live":
            return
        self._last_caption_at = time.monotonic()
        end = float(segment.get("end", 0.0))
        if end < self._partial_end or end <= self._final_end:
            return
        self._partial_source = text
        self._preview_stable = str(segment.get("stable_text", "")).strip()
        self._partial_end = end
        self._live_diagnostic = ""
        self._live_phase = "speech"
        self._live_latency_ms = max(0.0, (time.monotonic() - self._started - end) * 1000)
        self._refresh_live_caption()
        self.liveStateChanged.emit()

    def _on_dictation_refine_progress(self, sid, segments, status):
        """Show an intermediate refine pass on the island and in history draft."""

        if sid != self._session_id:
            return
        rows = list(segments or [])
        identifiers = self.store.replace_segments(sid, rows)
        self._segments = [
            {**dict(segment), "id": identifiers[index]}
            for index, segment in enumerate(rows)
        ]
        self._partial_caption = ""
        self._partial_source = ""
        self._preview_stable = ""
        self._status = STATUS_LABELS.get(status, status)
        self._caption_revision += 1
        self.segmentsChanged.emit()
        self.captionChanged.emit()
        self.statusChanged.emit()
        self.changed.emit()

    def _start_dictation_refine(self, sid, audio, *, hotkey: bool, audio_path: str = "") -> None:
        """Re-decode the whole take in two passes, then paste and drop PCM.

        A take longer than the in-memory ring is read from ``audio_path``.
        """

        cancel = threading.Event()
        self._jobs[sid] = {
            "cancel": cancel,
            "mode": "dictation_refine",
            "hotkey": bool(hotkey),
            "name": "Диктовка",
            "audio_path": str(audio_path or ""),
        }
        self._state = "processing"
        self._status = STATUS_LABELS["dictation_refine_1"]
        self._partial_caption = ""
        self._partial_source = ""
        self.changed.emit()

        def process(sid=sid, samples=audio, cancel=cancel, wav=str(audio_path or "")):
            error = ""
            source = wav if wav else samples
            try:
                passes = (
                    ("dictation_refine_1", replace(self._config(), profile="fast")),
                    ("dictation_refine_2", self._config()),
                )
                for status, config in passes:
                    if cancel.is_set():
                        break
                    self.statusArrived.emit(status)
                    collected: list[dict] = []

                    def on_segment(segment, bucket=collected):
                        bucket.append(self._translate_segment(dict(segment)))

                    self.engine.transcribe(
                        source, config, cancel, on_segment, self.statusArrived.emit
                    )
                    if cancel.is_set():
                        break
                    self.dictationRefineProgress.emit(sid, collected, status)
            except Exception as exc:
                error = str(exc)
            self.jobFinished.emit(sid, error, cancel.is_set())

        threading.Thread(target=process, daemon=True).start()

    def _deliver_dictation_text(self, sid, *, hotkey: bool) -> bool:
        """Copy refined text to clipboard and optionally paste into the target.

        Returns True when the take was empty (silent cancel: no clipboard noise).
        """

        session = self.store.get_session(sid)
        raw_text = " ".join(
            str(item.get("text", "")).strip()
            for item in (session or {}).get("segments", [])
            if str(item.get("text", "")).strip()
        )
        text = self._apply_dictation_rules(raw_text)
        if not text:
            self._notice = ""
            self._record_log("info", "Пустая диктовка: в буфер ничего не записано.")
            return True
        QApplication.clipboard().setText(text)
        self._last_transcript = text
        changed = text != raw_text
        self._notice = "Текст скопирован в буфер обмена." + (
            " Применены ваши локальные правила." if changed else ""
        )
        if self._settings.get("auto_paste", True) and hotkey:
            QTimer.singleShot(250, self._paste)
        # Окно диктовки закрываем после вставки (или сразу, если вставки нет).
        QTimer.singleShot(400 if (self._settings.get("auto_paste", True) and hotkey) else 80,
                          self.dictationIslandDismiss.emit)
        return False

    def _dictation_wav_path(self, sid: str) -> Path:
        return Path(self._data_dir) / "dictation" / f"{sid}.wav"

    def _open_dictation_wav(self, sid: str) -> Path | None:
        """Keep the full dictation take on disk once it outgrows the ring."""

        path = self._dictation_wav_path(sid)
        try:
            self._dictation_wavs[sid] = WavStream(path)
        except Exception as exc:  # noqa: BLE001
            self._record_log("warning", f"Не удалось открыть запись диктовки: {exc}")
            return None
        self.store.set_session_audio_path(sid, str(path))
        return path

    def _close_dictation_wav(self, sid: str) -> Path | None:
        writer = self._dictation_wavs.pop(sid, None)
        if writer is None:
            return None
        try:
            return writer.close()
        except Exception as exc:  # noqa: BLE001
            self._record_log("warning", f"Не удалось закрыть запись диктовки: {exc}")
            return Path(writer.path)

    def _drop_dictation_file(self, path: Path | None, sid: str) -> None:
        if path is not None and Path(path).is_file():
            try:
                Path(path).unlink()
            except OSError:
                self._record_log(
                    "warning", f"Не удалось удалить временный звук диктовки: {Path(path).name}"
                )
        self.store.set_session_audio_path(sid, "")

    def _live_wav_path(self, sid: str) -> Path:
        return Path(self._data_dir) / "live" / f"{sid}.wav"

    def _open_live_wav(self, sid: str) -> Path | None:
        """Start streaming the Live take to disk for the quality pass."""

        path = self._live_wav_path(sid)
        try:
            self._live_wavs[sid] = WavStream(path)
        except Exception as exc:  # noqa: BLE001
            self._record_log("warning", f"Не удалось открыть запись Live: {exc}")
            return None
        self.store.set_session_audio_path(sid, str(path))
        return path

    def _close_live_wav(self, sid: str) -> Path | None:
        writer = self._live_wavs.pop(sid, None)
        if writer is None:
            return None
        try:
            return writer.close()
        except Exception as exc:  # noqa: BLE001
            self._record_log("warning", f"Не удалось закрыть запись Live: {exc}")
            return Path(writer.path)

    def _live_wav_ready(self, path: Path) -> bool:
        if not path.is_file():
            return False
        return self._probe_wav_duration(str(path)) >= LIVE_PROCESS_MIN_SECONDS

    def _discard_live_audio(self, sid: str) -> None:
        """Drop the temporary Live WAV after processing or cancel.

        The user asked to keep the transcript and delete the audio. This is
        app-owned temp audio, not a user-imported file.
        """

        paths: list[Path] = []
        writer = self._live_wavs.pop(sid, None)
        if writer is not None:
            try:
                paths.append(writer.close())
            except Exception:  # noqa: BLE001
                raw = getattr(writer, "path", None)
                if raw:
                    paths.append(Path(raw))
        session = self.store.get_session(sid)
        stored = str((session or {}).get("audio_path") or "")
        if stored:
            paths.append(Path(stored))
        seen: set[str] = set()
        for path in paths:
            key = str(path)
            if not key or key in seen:
                continue
            seen.add(key)
            if path.is_file():
                try:
                    path.unlink()
                except OSError:
                    self._record_log(
                        "warning", f"Не удалось удалить временный звук Live: {path.name}"
                    )
        self.store.set_session_audio_path(sid, "")

    def _start_live_process(self, sid: str, path: Path) -> None:
        """Re-decode the whole Live take with word timestamps, then drop WAV."""

        self._trans_cancel.clear()
        self._jobs[sid] = {
            "cancel": self._trans_cancel,
            "mode": "live_process",
            "name": "Live",
            "audio_path": str(path),
        }
        self._state = "processing"
        self._status = STATUS_LABELS["live_process"]
        self._live_phase = "process"
        self._partial_caption = ""
        self._partial_source = ""
        self._preview_stable = ""
        session = self.store.get_session(sid) or {"id": sid, "mode": "live", "title": "Живые субтитры", "segments": []}
        self._open_transcript_session(session, working=True, audio_path=str(path))
        self.liveStateChanged.emit()
        self.statusChanged.emit()
        self.changed.emit()

        def process(sid=sid, wav=str(path)):
            error = ""
            try:
                rows, engine, note = self._recognize_file(wav)
                if self._trans_cancel.is_set():
                    pass
                elif rows:
                    payload = self._transcript_store_payload(rows)
                    identifiers = self.store.replace_segments(sid, payload)
                    for row, seg_id in zip(rows, identifiers, strict=False):
                        row["id"] = int(seg_id)
                    legend = self._speaker_legend(rows)
                    duration = max(
                        self._probe_wav_duration(wav),
                        max((float(row.get("end", 0.0)) for row in rows), default=0.0),
                    )
                    self.transcribeTick.emit({
                        "segments": rows,
                        "speakers": legend,
                        "diarization": bool(legend),
                        "engine": engine,
                        "engineNote": note or "",
                        "duration": duration,
                        "sessionId": sid,
                        "progress": 1.0,
                        "stage": "",
                        "origin": "live",
                    })
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
            self.jobFinished.emit(sid, error, self._trans_cancel.is_set())

        threading.Thread(target=process, name="dotaudio-live-process", daemon=True).start()

    def _on_finished(self, sid, error, cancelled):
        job = self._jobs.pop(sid, None)
        if job is None:
            return
        mode = job.get("mode")
        if mode == "dictation" and not cancelled and not error:
            ring = self._pcm_rings.pop(sid, None)
            wav_path = self._close_dictation_wav(sid)
            audio = ring.dump() if ring is not None else None
            truncated = bool(ring is not None and ring.truncated)
            min_samples = int(DICTATION_REFINE_MIN_SECONDS * SAMPLE_RATE)
            file_ready = wav_path is not None and Path(wav_path).is_file()
            if truncated and file_ready:
                self._record_log(
                    "info",
                    "Диктовка длиннее 5 минут: уточняем по файлу, начало не отбрасываем.",
                )
                self._start_dictation_refine(
                    sid, audio, hotkey=bool(job.get("hotkey")), audio_path=str(wav_path)
                )
                return
            if truncated and not file_ready:
                self._record_log(
                    "warning",
                    "Начало диктовки не попало в память: файл записи не открылся.",
                )
            if audio is not None and audio.size >= min_samples:
                self._drop_dictation_file(wav_path, sid)
                self._start_dictation_refine(sid, audio, hotkey=bool(job.get("hotkey")))
                return
            self._drop_dictation_file(wav_path, sid)
            empty_dictation = self._deliver_dictation_text(
                sid, hotkey=bool(job.get("hotkey"))
            )
            if empty_dictation:
                QTimer.singleShot(80, self.dictationIslandDismiss.emit)
            self.store.finish_session(sid, "completed")
            if not empty_dictation:
                self._maybe_autotitle_session(sid)
            self._finish_job_ui(
                job, error="", cancelled=False, empty_dictation=empty_dictation
            )
            return

        keep_live_audio = False
        if mode == "live" and not cancelled and not error:
            if str(self._settings.get("diarize_engine") or "off") != "off":
                self._record_log(
                    "info",
                    "Остановка Live. Размечаем голоса по сохранённой записи.",
                )
            wav_path = self._close_live_wav(sid)
            if wav_path is not None and self._live_wav_ready(wav_path):
                self._start_live_process(sid, wav_path)
                return
            self._discard_live_audio(sid)
        elif mode == "live":
            wav_path = self._close_live_wav(sid)
            keep_live_audio = (
                bool(cancelled)
                and not error
                and str(self._settings.get("diarize_engine") or "off") != "off"
                and wav_path is not None
                and self._live_wav_ready(wav_path)
            )
            if keep_live_audio:
                self._record_log(
                    "info",
                    "Звук Live сохранён. Голоса размечаются после остановки: откройте запись в истории.",
                )
            else:
                self._discard_live_audio(sid)
        elif mode == "live_process":
            self._discard_live_audio(sid)
        elif mode == "dictation_refine":
            saved = str(job.get("audio_path") or "")
            if saved and not error and not cancelled:
                self._drop_dictation_file(Path(saved), sid)
            elif saved:
                self._record_log(
                    "warning",
                    "Файл диктовки оставлен: уточнение не закончилось.",
                )

        self._pcm_rings.pop(sid, None)
        dictation_wavs = getattr(self, "_dictation_wavs", None)
        if isinstance(dictation_wavs, dict):
            dictation_wavs.pop(sid, None)
        finish_status = "error" if error else "cancelled" if cancelled else "completed"
        if keep_live_audio:
            finish_status = "interrupted"
        if mode == "live_process" and cancelled:
            session = self.store.get_session(sid)
            if session and any(
                str(item.get("text") or "").strip()
                for item in session.get("segments") or []
            ):
                finish_status = "completed"
                self._notice = "Обработка отменена. Сохранены фразы Live."
        self.store.finish_session(sid, finish_status)
        if not error and not cancelled and mode in (
            "dictation", "dictation_refine", "live", "live_process", "media", "monitor",
        ):
            self._maybe_autotitle_session(sid)
        if mode == "live_process" and not cancelled and not error:
            self.transcriptPersisted.emit(sid)
        if error:
            self._notice = error
            self._record_log("error", error)
        empty_dictation = False
        if mode in ("dictation", "dictation_refine") and not cancelled and not error:
            empty_dictation = self._deliver_dictation_text(
                sid, hotkey=bool(job.get("hotkey"))
            )
            if empty_dictation:
                QTimer.singleShot(80, self.dictationIslandDismiss.emit)
        elif mode in ("dictation", "dictation_refine") and (cancelled or error):
            QTimer.singleShot(80, self.dictationIslandDismiss.emit)
        self._finish_job_ui(
            job, error=error, cancelled=cancelled, empty_dictation=empty_dictation
        )

    def _finish_job_ui(self, job, *, error: str, cancelled: bool, empty_dictation: bool) -> None:
        if not self._jobs:
            self._state = "idle"
            self._level = 0
            self._input_state = self.inputState
            self.levelChanged.emit()
            if job.get("mode") in ("live", "live_process"):
                self._close_open_phrase()
                self._confirmed_caption = ""
                self._partial_caption = ""
                self._partial_source = ""
                self._preview_stable = ""
                self._partial_end = 0.0
                self._live_phase = "error" if error else "idle"
                self._caption_revision += 1
                self.captionChanged.emit()
                self.liveStateChanged.emit()
                if job.get("mode") == "live_process":
                    session = self.store.get_session(self._session_id)
                    if session:
                        self._open_transcript_session(session)
            if job.get("mode") in ("dictation", "dictation_refine"):
                self._partial_caption = ""
                self._partial_source = ""
                self._preview_stable = ""
                self.captionChanged.emit()
            if empty_dictation:
                self._status = "Ничего не сказано"
            else:
                self._status = (
                    "Остановлено"
                    if cancelled
                    else "Ошибка обработки"
                    if error
                    else "Готово · история сохранена"
                )
            if not error and not empty_dictation:
                self._record_log("success", self._status)
            self._arm_idle_model_release()
        self.refreshHistory(self._query)
        self.changed.emit()
        if self._closing and not self._jobs:
            self.shutdownReady.emit()

    def _paste_notice_text(self, inserted: bool) -> str:
        shortcut = str(self._settings.get("paste_last_hotkey") or "Shift+Alt+Z")
        if inserted:
            return "Текст вставлен и сохранён в буфере."
        block = str(getattr(self.desktop, "last_paste_block", "") or "")
        if block == "elevated":
            return (
                "Целевое окно запущено от имени администратора. Вставка "
                f"заблокирована системой. Текст в буфере: Ctrl+V или {shortcut}."
            )
        if block == "focus":
            return (
                "Фокус ушёл в другое окно. Текст в буфере: вернитесь в поле "
                f"и нажмите Ctrl+V или {shortcut}."
            )
        if block == "no_target":
            return (
                "Нет окна, куда вставлять. Текст в буфере: кликните в поле "
                f"и нажмите Ctrl+V или {shortcut}."
            )
        if block == "sendinput":
            return (
                "Система не приняла вставку. Текст в буфере: Ctrl+V "
                f"или {shortcut}."
            )
        return (
            f"Текст в буфере. Нажмите Ctrl+V в нужном поле или {shortcut}, "
            "чтобы вставить последний текст."
        )

    def _paste(self):
        inserted = self.desktop.paste()
        self._notice = self._paste_notice_text(bool(inserted))
        self.changed.emit()


    def _on_watch_file(self, path: Path) -> None:
        """Новый файл из watch-folder: очередь, чтобы не стартовать поверх busy."""

        target = str(Path(path))
        if target in self._watch_queue:
            return
        self._watch_queue.append(target)
        QTimer.singleShot(0, self._drain_watch_queue)

    def _drain_watch_queue(self) -> None:
        if self._jobs or self._state != "idle" or not self._watch_queue:
            if self._watch_queue and not self._jobs:
                QTimer.singleShot(1500, self._drain_watch_queue)
            return
        path = self._watch_queue.pop(0)
        self._record_log("info", f"Автоимпорт из папки: {path}")
        try:
            self.transcribePath(path)
        except Exception as exc:
            self._record_log("error", f"Автоимпорт не удался: {exc}")
        if self._watch_queue:
            QTimer.singleShot(1500, self._drain_watch_queue)

    def _sync_watch_folder(self) -> None:
        enabled = bool(self._settings.get("watch_folder_enabled"))
        folder = str(self._settings.get("watch_folder") or "").strip()
        if enabled and folder:
            self._watch.set_path(folder)
            self._watch.start()
        else:
            self._watch.set_path(None)
            self._watch.stop()

    @Slot()
    def chooseWatchFolder(self) -> None:
        path = QFileDialog.getExistingDirectory(None, "Папка автоимпорта медиа", "")
        if not path:
            return
        self._settings["watch_folder"] = path
        self._settings["watch_folder_enabled"] = True
        self.store.save_settings(self._settings)
        self._sync_watch_folder()
        self._notice = f"Следим за папкой: {path}"
        self.changed.emit()

    @Slot(bool)
    def setWatchFolderEnabled(self, enabled: bool) -> None:
        self._settings["watch_folder_enabled"] = bool(enabled)
        self.store.save_settings(self._settings)
        self._sync_watch_folder()
        self.changed.emit()

    @Slot()
    def pasteLastTranscript(self):
        text = self._last_transcript
        if not text:
            self._notice = "Пока нет расшифровки для вставки."
            self.changed.emit()
            return
        QApplication.clipboard().setText(text)
        self.desktop.remember_target()
        inserted = self.desktop.paste()
        if inserted:
            self._notice = "Последний текст вставлен. Он также в буфере."
        else:
            self._notice = self._paste_notice_text(False)
        self._record_log("success", "Запрошена вставка последнего текста.")
        self.changed.emit()

    @Slot()
    def copyText(self):
        if self.text:
            QApplication.clipboard().setText(self.text)
            self._notice = "Текст скопирован."
            self._record_log("success", "Текст скопирован в буфер обмена.")
            self.changed.emit()

    @Slot(str)
    def copyPhrase(self, text):
        """Скопировать одну сказанную фразу из живого потока."""

        value = " ".join(str(text or "").split())
        if not value:
            return
        QApplication.clipboard().setText(value)
        self._notice = "Фраза скопирована."
        self._record_log("success", "Фраза скопирована в буфер обмена.")
        self.changed.emit()

    @Slot(int, int, int, int)
    def rememberAppGeometry(self, x, y, w, h):
        """Запомнить окно приложения. Без сигнала: иначе геометрия зациклится."""

        try:
            width = int(w)
            height = int(h)
        except (TypeError, ValueError):
            return
        if width < 720 or height < 480:
            return
        self._settings["app_x"] = int(x)
        self._settings["app_y"] = int(y)
        self._settings["app_w"] = width
        self._settings["app_h"] = height
        self.store.save_settings(self._settings)

    @Slot(str)
    def refreshHistory(self, query):
        self._query = str(query or "")
        self._history_token = int(getattr(self, "_history_token", 0)) + 1
        token = self._history_token
        semantic = bool(self._settings.get("history_semantic", True)) and bool(
            self._query.strip()
        )
        query_text = self._query

        def work() -> None:
            try:
                rows = self.store.search_sessions(
                    query_text, limit=80, semantic=semantic, snippet=True
                )
            except Exception as exc:  # noqa: BLE001
                rows = []
                self.logArrived.emit("warning", f"Поиск истории не удался: {exc}")
            self.historyFetched.emit(token, rows)

        threading.Thread(target=work, name="dotaudio-history", daemon=True).start()

    def _apply_history(self, token: int, rows) -> None:
        if int(token) != int(getattr(self, "_history_token", 0)):
            return
        self._history = [dict(row) if isinstance(row, dict) else row for row in (rows or [])]
        self.historyChanged.emit()

    def _on_transcript_persisted(self, _session_id: str) -> None:
        """Обновить список истории после сохранения страницы «Транскрибация»."""

        self.refreshHistory(self._query)

    @Slot(str)
    def openSession(self, sid):
        if self._jobs:
            self._notice = "Завершите запись, чтобы открыть другую сессию."
            self.changed.emit()
            return
        session = self.store.get_session(sid)
        if session:
            self._session_id = sid
            self._segments = session["segments"]
            self.segmentsChanged.emit()
            self._edit_undo = []
            self._edit_redo = []
            self._session_mode = session["mode"]
            self._session_title = session["title"]
            source = session["source"]
            is_media = session["mode"] in ("media", "transcript")
            self._media_url = QUrl.fromLocalFile(source).toString() if is_media and Path(source).is_file() else ""
            if is_media and Path(source).is_file():
                self._schedule_media_peaks(source)
            else:
                self._clear_media_peaks()
            if is_media and source and not self._media_url:
                self._notice = "Исходный медиафайл не найден. Расшифровку всё ещё можно редактировать и экспортировать."
            if session["mode"] == "live":
                leftover = str(session.get("audio_path") or "")
                if (
                    session.get("status") in ("interrupted", "active")
                    and leftover
                    and Path(leftover).is_file()
                    and self._live_wav_ready(Path(leftover))
                ):
                    self._start_live_process(sid, Path(leftover))
                    return
                if session.get("status") == "completed":
                    self._open_transcript_session(session)
                    self._status = session["title"]
                    self.changed.emit()
                    return
            if session["mode"] == "transcript" or (
                session["mode"] == "media" and not KARAOKE_PAGE_ENABLED
            ):
                self._open_transcript_session(session)
                if session["mode"] == "media" and not KARAOKE_PAGE_ENABLED:
                    note = "Караоке временно скрыто — запись открыта в транскрибации."
                    self._notice = f"{self._notice} {note}".strip() if self._notice else note
            else:
                self._page = session["mode"] if session["mode"] in (
                    "dictation", "live", "media", "monitor"
                ) else "history"
            self._status = session["title"]
            self.changed.emit()

    @Slot(str, float)
    def openSessionAt(self, sid: str, seconds: float) -> None:
        """Открыть запись и перейти к нужному моменту в медиа или расшифровке."""

        session = self.store.get_session(str(sid or ""))
        if session is None:
            return
        self.openSession(sid)
        if self._session_id != sid:
            return
        if KARAOKE_PAGE_ENABLED and self._media_url:
            self._page = "media"
        else:
            self._page = "transcript"
        self._pending_seek_ms = max(0, int(float(seconds) * 1000))
        self.changed.emit()

    @Slot(float)
    def seekMediaTo(self, seconds: float) -> None:
        """Перемотать текущее медиа без смены записи."""

        if not self._media_url:
            return
        self._pending_seek_ms = max(0, int(float(seconds) * 1000))
        self.changed.emit()

    @Slot()
    def clearPendingSeek(self) -> None:
        if self._pending_seek_ms < 0:
            return
        self._pending_seek_ms = -1
        self.changed.emit()

    def _open_transcript_session(
        self,
        session: dict,
        *,
        working: bool = False,
        audio_path: str = "",
    ) -> None:
        """Восстановить страницу «Транскрибация» из сохранённой сессии."""

        source = str(audio_path or session.get("audio_path") or session.get("source") or "")
        rows = []
        for segment in session.get("segments") or []:
            text, speaker = self._split_stored_segment(
                str(segment.get("text") or ""),
                segment.get("speaker"),
            )
            rows.append(
                {
                    "id": segment.get("id"),
                    "start": float(segment.get("start", 0.0)),
                    "end": float(segment.get("end", 0.0)),
                    "text": text,
                    "speaker": speaker,
                    "role": None,
                    "words": segment.get("words") or [],
                }
            )
        live_origin = str(session.get("mode") or "") == "live"
        media_path = source if source and Path(source).is_file() else ""
        if working:
            note = "Уточняем расшифровку Live…"
        elif live_origin and not media_path:
            note = "Live · звук удалён после обработки"
        else:
            note = "Открыто из истории"
        self._trans_state.update(
            {
                "phase": "working" if working else "done",
                "stage": "asr" if working else "",
                "path": media_path,
                "file": session.get("title") or Path(source).name,
                "error": "",
                "speakers": [],
                "segments": rows,
                "diarization": any(row.get("speaker") for row in rows),
                "engine": "",
                "engineNote": note,
                "duration": max((float(row.get("end", 0.0)) for row in rows), default=0.0),
                "sessionId": session.get("id") or "",
                "progress": -1.0 if working else 1.0,
                "origin": "live" if live_origin else "",
            }
        )
        # Легенда говорящих из подписей в тексте, без ролей движка.
        legend: dict[str, dict] = {}
        for row in rows:
            label = str(row.get("speaker") or "").strip()
            if not label:
                continue
            entry = legend.setdefault(
                label,
                {"key": len(legend) + 1, "label": label, "count": 0, "seconds": 0.0},
            )
            entry["count"] += 1
            entry["seconds"] += max(
                0.0, float(row.get("end", 0.0)) - float(row.get("start", 0.0))
            )
            row["role"] = entry["key"]
        self._trans_state["speakers"] = [
            {**item, "seconds": round(item["seconds"], 1)}
            for item in sorted(legend.values(), key=lambda item: item["key"])
        ]
        self._page = "transcript"
        self.transcribeChanged.emit()

    @staticmethod
    def _split_stored_segment(text: str, speaker_field) -> tuple[str, str]:
        """Dual-read: колонка speaker, иначе legacy-префикс ``[Имя]`` в тексте."""

        body = str(text or "").strip()
        speaker = str(speaker_field or "").strip() if speaker_field is not None else ""
        if speaker:
            prefix = f"[{speaker}]"
            if body.startswith(prefix):
                body = body[len(prefix):].strip()
            return body, speaker
        if body.startswith("[") and "]" in body:
            label, rest = body[1:].split("]", 1)
            if label.strip():
                return rest.strip(), label.strip()
        return body, ""

    @Slot(str, str)
    def renameSession(self, sid, title):
        """Переименовать сессию в истории и на активной странице."""

        session_id = str(sid or "")
        if not session_id:
            return
        try:
            cleaned = self.store.rename_session(session_id, title)
        except ValueError:
            self._notice = "Заголовок не может быть пустым."
            self.changed.emit()
            return
        if self._session_id == session_id:
            self._session_title = cleaned
            self._status = cleaned
        if self._trans_state.get("sessionId") == session_id:
            self._trans_state["file"] = cleaned
            self.transcribeChanged.emit()
        self.refreshHistory(self._query)
        self.changed.emit()

    @Slot(int, str)
    def editSegment(self, segment_id, text):
        if self._session_id:
            before = next((item for item in self._segments if item["id"] == segment_id), None)
            if before is None or before["text"] == text:
                return
            snapshot = self._row_snapshot(before)
            after = sync_words_to_text(snapshot, text)
            self._apply_row_change(
                segment_id,
                snapshot,
                {**after, "id": segment_id},
                info=f"Изменён текст сегмента {segment_id}.",
            )

    def _row_snapshot(self, segment: dict) -> dict:
        """A reducible copy of everything a user edit may change."""
        return {
            "id": segment["id"],
            "start": float(segment["start"]),
            "end": float(segment["end"]),
            "text": str(segment["text"]),
            "words": [dict(w) for w in (segment.get("words") or [])],
        }

    def _apply_row_change(self, segment_id, before, after, *, info):
        """Persist a whole-row before/after pair and record it for undo."""
        after_id = after.pop("id", after.get("id", segment_id))
        self.store.update_segment_edit(self._session_id, segment_id, after)
        self._segments = self.store.get_session(self._session_id)["segments"]
        self.segmentsChanged.emit()
        self._edit_undo.append([(segment_id, before, {**after, "id": after_id})])
        self._edit_undo = self._edit_undo[-100:]
        self._edit_redo = []
        self._record_log("info", info)
        self.changed.emit()

    def _apply_edit_batch(self, batch, *, use_after: bool) -> None:
        for segment_id, before, after in (batch if use_after else reversed(batch)):
            value = after if use_after else before
            row = dict(value)
            row.pop("id", None)
            self.store.update_segment_edit(self._session_id, segment_id, row)
        self._segments = self.store.get_session(self._session_id)["segments"]
        self.segmentsChanged.emit()

    @Slot()
    def undoEdit(self):
        if not self._session_id or not self._edit_undo:
            return
        batch = self._edit_undo.pop()
        self._apply_edit_batch(batch, use_after=False)
        self._edit_redo.append(batch)
        self._record_log("info", "Отменена правка сегмента.")
        self.changed.emit()

    @Slot()
    def redoEdit(self):
        if not self._session_id or not self._edit_redo:
            return
        batch = self._edit_redo.pop()
        self._apply_edit_batch(batch, use_after=True)
        self._edit_undo.append(batch)
        self._record_log("info", "Повторена правка сегмента.")
        self.changed.emit()

    def _seg_row(self, segment_id):
        return next((item for item in self._segments if item["id"] == segment_id), None)

    @Slot(int, float, float)
    def setPhraseWindow(self, segment_id, start, end):
        """Move a phrase's time window (words keep their own edges)."""
        row = self._seg_row(segment_id)
        if row is None or not self._session_id:
            return
        adjusted = clamp_row(self._row_snapshot(row), start=start, end=end)
        notice = "Граница окна фразы выровнена по соседней." if adjusted.pop("clamped", False) else ""
        if row["start"] == adjusted["start"] and row["end"] == adjusted["end"]:
            return
        self._apply_row_change(
            segment_id,
            self._row_snapshot(row),
            {**adjusted, "id": segment_id},
            info=f"Изменены границы фразы {segment_id}.",
        )
        if notice:
            self._record_log("warning", notice)

    @Slot(int, int, str, float)
    def setWordEdge(self, segment_id, word_index, edge, seconds):
        """Move a word start or end, clamped to the phrase and its neighbours."""
        row = self._seg_row(segment_id)
        if row is None or not self._session_id:
            return
        if not row.get("words"):
            return
        words = row["words"]
        if word_index < 0 or word_index >= len(words) or edge not in ("start", "end"):
            return
        before = self._row_snapshot(row)
        changed = apply_word(before, word_index, edge, float(seconds))
        clamped = changed.pop("clamped", False)
        if not changed.pop("changed", False):
            return
        self._apply_row_change(
            segment_id,
            before,
            changed,
            info=f"Изменён таймкод слова {word_index + 1} в сегменте {segment_id}.",
        )
        if clamped:
            self._record_log("warning", "Таймкод ограничен соседним словом или окном фразы.")

    @Slot(int, int, str)
    def editWordText(self, segment_id, word_index, text):
        """Edit one word and keep the assembled phrase consistent for export."""
        row = self._seg_row(segment_id)
        if row is None or not self._session_id or not row.get("words"):
            return
        if word_index < 0 or word_index >= len(row["words"]):
            return
        before = self._row_snapshot(row)
        try:
            changed = set_word_text(before, word_index, text)
        except (ValueError, IndexError):
            return
        if changed.get("words", [{}])[word_index].get("text") == before["words"][word_index]["text"]:
            return
        if changed["text"] == before["text"] and not changed.get("words"):
            return
        self._apply_row_change(
            segment_id,
            before,
            changed,
            info=f"Изменён текст слова {word_index + 1} в сегменте {segment_id}.",
        )

    @Slot()
    def realignKaraoke(self):
        """Snap each media word toward the quiet of the actual audio.

        Whisper word timings on music drift.  This reruns no model: it decodes
        the media once to 16 k mono and nudges every word edge to the closest
        quiet moment.  Results persist row-by-row and re-emit ``segments``, so
        the editor, preview and ASS/MP4 export all follow the refined timing.
        """
        if not KARAOKE_PAGE_ENABLED:
            self._notice = "Караоке временно скрыто."
            self.changed.emit()
            return
        if self._aligning or self._rendering or self._jobs:
            return
        if not self._media_url:
            self._notice = "Сначала откройте аудио или видео."
            self.changed.emit()
            return
        source = QUrl(self._media_url).toLocalFile()
        if not source or not Path(source).is_file():
            self._notice = "Исходный медиафайл недоступен для выравнивания."
            self.changed.emit()
            return
        rows = [r for r in self._segments if (r.get("words") or [])]
        if not rows or not any(len(r["words"]) > 1 for r in rows):
            self._notice = "Пословная разметка не найдена: распознайте трек сначала."
            self.changed.emit()
            return
        self._aligning = True
        self._status = "Выравниваем слова к тишине аудио…"
        self.changed.emit()
        snapshot = [dict(r) for r in rows]

        def work():
            error = ""
            payload: list[dict] = []
            try:
                samples = decode_file(source)
                for row in snapshot:
                    words = align_words(row["words"], samples, 16000)
                    if words != row["words"]:
                        span_start = min(float(row["start"]), min(float(w["start"]) for w in words))
                        span_end = max(float(row["end"]), max(float(w["end"]) for w in words))
                        payload.append({
                            "id": row["id"],
                            "start": span_start,
                            "end": span_end,
                            "text": str(row["text"]),
                            "words": words,
                        })
            except Exception as exc:  # noqa: BLE001 - доставляем причину в UI
                error = str(exc)
            self.realignReady.emit({"error": error, "rows": payload})

        threading.Thread(target=work, name="dotaudio-karaoke-align", daemon=True).start()

    def _on_realign_ready(self, result):
        self._aligning = False
        error = str((result or {}).get("error") or "")
        if error:
            self._notice = f"Не удалось выровнять слова: {error}"
            self._status = "Ошибка выравнивания"
            self._record_log("error", self._notice)
        else:
            rows = list((result or {}).get("rows") or [])
            batch: list[tuple[int, dict, dict]] = []
            if self._session_id:
                for row in rows:
                    current = self._seg_row(row["id"])
                    if current is None:
                        continue
                    before = self._row_snapshot(current)
                    after = {
                        "id": row["id"],
                        "start": float(row["start"]),
                        "end": float(row["end"]),
                        "text": str(row["text"]),
                        "words": [dict(w) for w in (row.get("words") or [])],
                    }
                    self.store.update_segment_edit(self._session_id, row["id"], {
                        "start": after["start"],
                        "end": after["end"],
                        "text": after["text"],
                        "words": after["words"],
                    })
                    batch.append((row["id"], before, after))
                if batch:
                    self._segments = self.store.get_session(self._session_id)["segments"]
                    self.segmentsChanged.emit()
                    self._edit_undo.append(batch)
                    self._edit_undo = self._edit_undo[-100:]
                    self._edit_redo = []
            self._notice = "Слова выровнены к тишине." if batch else "Границы слов уже на тишине."
            self._status = "Готово"
            self._record_log("success", self._notice)
        self.changed.emit()

    def _clear_media_peaks(self) -> None:
        self._media_peaks_token += 1
        self._media_peaks = []
        self._media_peaks_duration = 0.0
        self.mediaPeaksChanged.emit()

    def _schedule_media_peaks(self, path: str) -> None:
        """Decode peaks in a worker; never from a Q_PROPERTY getter."""
        media = Path(path)
        if not media.is_file():
            self._clear_media_peaks()
            return
        self._media_peaks_token += 1
        token = self._media_peaks_token
        source = str(media.resolve())

        def work():
            error = ""
            peaks: list[float] = []
            duration = 0.0
            try:
                duration = float(probe_media_duration(source) or 0.0)
                if duration >= PEAKS_DECODE_MAX_SECONDS:
                    self.mediaPeaksReady.emit({
                        "token": token,
                        "peaks": [],
                        "duration": duration,
                        "error": "",
                    })
                    return
                samples = decode_file(source)
                peaks, duration = compute_peaks(samples, 16000, buckets=480)
            except Exception as exc:  # noqa: BLE001 - surface in UI notice
                error = str(exc)
            self.mediaPeaksReady.emit({
                "token": token,
                "peaks": peaks,
                "duration": duration,
                "error": error,
            })

        threading.Thread(target=work, name="dotaudio-media-peaks", daemon=True).start()

    def _on_media_peaks_ready(self, result) -> None:
        payload = result or {}
        if int(payload.get("token") or 0) != self._media_peaks_token:
            return
        self._media_peaks = [float(v) for v in (payload.get("peaks") or [])]
        self._media_peaks_duration = float(payload.get("duration") or 0.0)
        error = str(payload.get("error") or "")
        if error:
            self._record_log("warning", f"Волна медиа не построена: {error}")
        self.mediaPeaksChanged.emit()

    @Slot(str)
    def exportFile(self, format):
        if not self._segments or format not in ("txt", "srt", "vtt", "json"):
            return
        path, _ = QFileDialog.getSaveFileName(None, "Сохранить расшифровку", f"transcript.{format}",
                                             f"{format.upper()} (*.{format})")
        if path:
            try:
                segments = regroup_for_subtitles(self._segments) if format in ("srt", "vtt") else self._segments
                Path(path).write_text(export_transcript(segments, format), encoding="utf-8")
                self._notice = "Расшифровка сохранена."
                self._record_log("success", f"Экспорт: {Path(path).name}")
            except OSError as exc:
                self._notice = f"Не удалось сохранить файл: {exc}"
            self.changed.emit()

    @Slot()
    def exportKaraokeFile(self):
        if not KARAOKE_PAGE_ENABLED:
            self._notice = "Караоке временно скрыто."
            self.changed.emit()
            return
        if not self._segments:
            return
        path, _ = QFileDialog.getSaveFileName(
            None, "Сохранить караоке-субтитры", "karaoke.ass", "ASS subtitles (*.ass)"
        )
        if not path:
            return
        try:
            Path(path).write_text(export_ass(self._segments), encoding="utf-8")
            phrase_only = any(
                str(seg.get("text", "")).strip() and not (seg.get("words") or [])
                for seg in self._segments
            )
            if phrase_only:
                self._notice = (
                    "ASS сохранён: фразы без слов записаны пофразово "
                    "(без karaoke \\k). Для пословного режима нужна разметка слов."
                )
            else:
                self._notice = (
                    "Караоке-субтитры сохранены. Их можно открыть в FFmpeg, "
                    "OBS или видеоредакторе."
                )
            self._record_log("success", f"Караоке-экспорт: {Path(path).name}")
        except OSError as exc:
            self._notice = f"Не удалось сохранить ASS: {exc}"
        self.changed.emit()

    @Slot()
    def exportKaraokeVideo(self):
        if not KARAOKE_PAGE_ENABLED:
            self._notice = "Караоке временно скрыто."
            self.changed.emit()
            return
        if not self._segments or not self._media_url or self._rendering:
            return
        source = QUrl(self._media_url).toLocalFile()
        if not source or not Path(source).is_file():
            self._notice = "Исходный медиафайл недоступен для экспорта видео."
            self.changed.emit()
            return
        path, _ = QFileDialog.getSaveFileName(
            None, "Экспортировать караоке-видео", "karaoke.mp4", "MP4 video (*.mp4)"
        )
        if not path:
            return
        cover = QUrl(self._cover_url).toLocalFile() if self._cover_url else None
        self._rendering = True
        self._status = "Собираем караоке-видео в FFmpeg…"
        self._record_log("info", f"Запущен рендер караоке: {Path(path).name}")
        self.changed.emit()

        def render():
            ass_path = str(Path(path).with_suffix(".ass"))
            try:
                Path(ass_path).write_text(export_ass(self._segments), encoding="utf-8")
                render_video(source, ass_path, path, cover)
            except Exception as exc:
                self.renderFinished.emit(str(exc))
            else:
                self.renderFinished.emit("")

        threading.Thread(target=render, name="dotaudio-karaoke-render", daemon=True).start()

    def _on_render_finished(self, error):
        self._rendering = False
        if error:
            self._notice = f"Караоке-видео не создано: {error}"
            self._record_log("error", self._notice)
        else:
            self._notice = "Караоке-видео и ASS-трек сохранены рядом."
            self._record_log("success", self._notice)
        self._status = "Готово" if not error else "Ошибка экспорта"
        self.changed.emit()

    @Slot()
    def showIsland(self):
        self.islandRequested.emit()

    # ---- Отдельный режим «Транскрибация»: файл + говорящие, локально.
    # Аудио всегда распознаётся локальным faster-whisper, никогда не уходит
    # на сервер; только необязательные веса речи скачиваются один раз в
    # локальный кеш, если включено определение голосов.

    @Property("QVariantMap", notify=transcribeChanged)
    def transcribeState(self): return self._trans_state

    @Property("QVariantMap", notify=doctorChanged)
    def transcriptDoctor(self): return self._doctor

    @Property(str, notify=doctorChanged)
    def logFilePath(self):
        log = getattr(self, "_file_log", None)
        return str(log.path) if log is not None else ""

    @Property(str, notify=transcribeChanged)
    def transcribeMediaUrl(self) -> str:
        """file:// URL выбранного медиа для QML MediaPlayer.

        Без проверки существования: путь уже задан pick/clear/историей.
        Пустая строка, если файла ещё нет.
        """

        path = str(self._trans_state.get("path") or "")
        if not path:
            return ""
        return QUrl.fromLocalFile(path).toString()

    @Property("QVariantList", notify=transcribeChanged)
    def transcribeSegments(self): return self._trans_state["segments"]

    @Property("QVariantList", notify=transcribeChanged)
    def diarizeEngines(self):
        return [{"key": key, "label": label} for key, label in DIARIZE_ENGINES.items()]

    @Property("QVariantMap", notify=transcribeChanged)
    def diarizeStatus(self):
        """Готовность выбранного движка голосов и что делать, если его нет."""

        engine = str(self._settings.get("diarize_engine") or "off")
        label = DIARIZE_ENGINES.get(engine, DIARIZE_ENGINES["off"])
        base = {
            "engine": engine, "label": label, "ready": False,
            "checking": False, "message": "", "install": "", "hint": "",
        }
        if engine == "off":
            return {**base, "ready": True,
                    "message": "Голоса не определяются: только текст с таймкодами."}
        if engine == "ecapa":
            # find_spec не импортирует torch: проверка не должна стоить
            # секунд загрузки тяжёлого стека на каждое открытие страницы.
            from importlib.util import find_spec

            ready = find_spec("speechbrain") is not None
            return {
                **base,
                "ready": ready,
                "message": (
                    "SpeechBrain ECAPA готов · одна метка на фразу"
                    if ready
                    else "Не установлен SpeechBrain: движок голосов недоступен."
                ),
                "install": "" if ready else 'pip install -e ".[diarize]"',
                "hint": "" if ready else "Выполните команду в папке проекта и перезапустите приложение.",
            }
        if self._diarize_probing:
            return {**base, "checking": True, "message": "Проверяем рантайм NVIDIA NeMo…"}
        report = self._diarize_probe
        if not report:
            return {**base, "message": "Готовность NeMo ещё не проверена."}
        if report.get("available"):
            return {**base, "ready": True, "message": str(report.get("message") or "NeMo готов")}
        from dotaudio.nemo_diarize import install_command

        hints = {
            "not_installed": "Установите рантайм и нажмите «Проверить снова». "
                             "Модель весом около 140 МБ скачается при первом запуске.",
            "no_diarization": "Переустановите рантайм профилем, включающим диаризацию.",
        }
        reason = str(report.get("reason") or "")
        return {
            **base,
            "message": str(report.get("message") or "Рантайм NeMo недоступен."),
            "install": install_command() if reason == "not_installed" else "",
            "hint": hints.get(reason, "Нажмите «Проверить снова» после устранения причины."),
        }

    @Slot()
    def refreshDiarizeStatus(self):
        """Опросить рантайм NeMo в фоне: это запуск процесса, не импорт."""

        if self._diarize_probing or str(self._settings.get("diarize_engine")) != "nemo":
            return
        self._diarize_probing = True
        self.transcribeChanged.emit()

        def run():
            from dotaudio.nemo_diarize import probe

            try:
                report = probe()
            except Exception as exc:  # noqa: BLE001
                report = {"available": False, "reason": "broken",
                          "message": f"Не удалось проверить NeMo: {exc}"}
            self.diarizeProbed.emit(report)

        threading.Thread(target=run, name="dotaudio-nemo-probe", daemon=True).start()

    def _on_diarize_probed(self, report):
        self._diarize_probing = False
        self._diarize_probe = dict(report)
        self.transcribeChanged.emit()

    @Slot()
    def copyDiarizeInstall(self):
        command = str(self.diarizeStatus.get("install") or "")
        if not command:
            return
        QApplication.clipboard().setText(command)
        self.transcribeStatus.emit("Команда установки скопирована в буфер обмена.")

    @Slot(str)
    def setDiarizeEngine(self, engine):
        self.setSetting("diarize_engine", str(engine))
        self._diarize_probe = {}
        self.refreshDiarizeStatus()
        self.transcribeChanged.emit()

    @Slot()
    def openTranscriptInAssistant(self):
        """После транскрибации сразу открыть ассистента с этой записью."""

        session_id = str(self._trans_state.get("sessionId") or "")
        if not session_id:
            self.transcribeStatus.emit(
                "Сначала выполните транскрибацию - запись появится в истории."
            )
            return
        if self.store.get_session(session_id) is None:
            self.transcribeStatus.emit("Сохранённая запись не найдена.")
            return
        self.selectPage("assistant")
        self.openAssistantWithRecord.emit(session_id)

    @Slot()
    def pickTranscriptFile(self):
        """Раздельный выбор файла именно для транскрибации."""
        if self._jobs:
            return
        path, _ = QFileDialog.getOpenFileName(
            None, "Открыть аудио или видео для транскрибации", "",
            "Медиа (*.mp3 *.wav *.m4a *.flac *.ogg *.opus *.mp4 *.mkv *.webm *.mov *.aac)")
        if not path:
            return
        self.transcribeStatus.emit("Файл выбран. Нажмите «Расшифровать».")
        self._trans_state.update({"phase": "idle", "stage": "", "path": path,
                                  "file": str(Path(path).name), "error": "", "status": "",
                                  "trace": [], "speakers": [],
                                  "segments": [], "engine": "", "engineNote": "", "duration": 0.0,
                                  "sessionId": "", "progress": 0.0,
                                  "diarization": False, "origin": ""})
        self._schedule_media_peaks(path)
        self.transcribeChanged.emit()

    @Slot(str)
    def pickTranscriptFilename(self, path):
        """QML drag-and-drop либо путь из поля."""
        path = str(path)
        if path.startswith("file:"):
            path = QUrl(path).toLocalFile()
        media = Path(path)
        if not media.is_file() or media.suffix.lower() not in {
            ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".mp4", ".mkv", ".webm", ".mov", ".aac"}:
            self.transcribeStatus.emit("Выберите поддерживаемый аудио- или видеофайл.")
            self.transcribeChanged.emit()
            return
        self._trans_state.update({"phase": "idle", "stage": "", "path": str(media),
                                  "file": media.name, "error": "", "status": "",
                                  "trace": [], "speakers": [],
                                  "segments": [], "engine": "", "engineNote": "", "duration": 0.0,
                                  "sessionId": "", "progress": 0.0,
                                  "diarization": False, "origin": ""})
        self._schedule_media_peaks(str(media.resolve()))
        self.transcribeChanged.emit()

    @Slot()
    def runTranscript(self):
        """Распознайте выбранный файл локально (+ определите голоса)."""
        if self._jobs:
            reason = busy_job_reason(self._jobs)
            self._trans_state["error"] = reason
            self.transcribeStatus.emit(reason)
            self.transcribeChanged.emit()
            return
        if self._trans_state["phase"] == "working":
            return
        path = self._trans_state.get("path", "")
        if not path or not Path(path).is_file():
            self.transcribeStatus.emit("Сначала откройте аудио или видео.")
            self.transcribeChanged.emit()
            return
        self._trans_cancel.clear()
        model = str(self._settings.get("model") or "small")
        device = str(self._settings.get("device") or "auto")
        self._trans_started_at = time.monotonic()
        state = self._trans_state
        state.update({"phase": "working", "stage": "asr", "error": "", "status": "",
                      "trace": [], "segments": [],
                      "speakers": [], "diarization": False, "engine": "", "engineNote": "",
                      "sessionId": "", "progress": -1.0, "statusCode": "",
                      "component": "model", "requestedDevice": device,
                      "actualDevice": "", "elapsed": 0.0})
        self._trans_result_session_id = ""
        self._record_log("info", f"Транскрибация (локально): {Path(path).name}")
        self.transcribeChanged.emit()

        disk_info = Engine.disk_status(model)
        duration = probe_media_duration(path) or float(self._media_peaks_duration or 0.0)
        if duration > 0:
            state["duration"] = duration
            state["progress"] = 0.0
        start_note = transcript_start_note(
            Path(path),
            model=model,
            device=device,
            disk_ready=bool(disk_info.get("ready")),
            download_mb=MODEL_CATALOG.get(model, {}).get("download_mb"),
            duration_s=duration,
        )
        self.transcribeStatus.emit(start_note)
        if not disk_info.get("ready"):
            mb = MODEL_CATALOG.get(model, {}).get("download_mb")
            extra = f" ~{mb} МБ, нужен интернет" if mb else ""
            self.transcribeStatus.emit(
                f"Модель «{model}» не скачана ({extra}). Нажмите «Диагностика» → «Починить»."
            )

        def process():
            try:
                text = self._transcribe_local(path)
            except Exception as exc:  # noqa: BLE001
                text = f"Ошибка: {explain_transcribe_error(exc)}"
                self._record_log("error", text)
                try:
                    if self._file_log is not None:
                        self._file_log.write("error", traceback.format_exc())
                except OSError:
                    pass
            session_id = self._trans_result_session_id
            if self._trans_cancel.is_set():
                kept = bool(self._trans_result_session_id)
                self.transcribeTick.emit({"phase": "idle", "progress": 0.0, "stage": ""})
                self.transcribeStatus.emit(
                    "Распознавание отменено. Уже распознанные фразы сохранены в истории."
                    if kept
                    else "Распознавание отменено."
                )
            elif text.startswith("Ошибка"):
                self.transcribeTick.emit({
                    "phase": "idle", "progress": 0.0, "stage": "", "error": text,
                })
            else:
                self.transcribeTick.emit({
                    "phase": "done", "stage": "", "error": "", "progress": 1.0,
                })
                if session_id:
                    self.transcriptPersisted.emit(str(session_id))

        threading.Thread(target=process, name="dotaudio-transcribe", daemon=True).start()

    def _on_transcribe_tick(self, payload) -> None:
        """Применить снимок прогресса в GUI-потоке и уведомить QML."""

        if isinstance(payload, dict):
            self._trans_state.update(payload)
            if self._trans_state.get("phase") == "working":
                self._trans_state["elapsed"] = max(
                    0.0,
                    time.monotonic()
                    - float(getattr(self, "_trans_started_at", 0.0) or 0.0),
                )
            stage = str(payload.get("stage") or "")
            if stage:
                self._trans_state["component"] = "voices" if stage == "voices" else "asr"
            if payload.get("actualDevice"):
                self._trans_state["actualDevice"] = str(payload["actualDevice"])
            if payload.get("phase") == "done":
                model = str(self._settings.get("model") or "small")
                self._adopt_runtime_device(self.engine.last_device(model))
                self._trans_state["elapsed"] = max(
                    0.0,
                    time.monotonic()
                    - float(getattr(self, "_trans_started_at", 0.0) or 0.0),
                )
        self.transcribeChanged.emit()

    def _trans_stage(self, stage: str) -> None:
        """Показать, чем занят проход: словами или голосами."""

        payload: dict = {
            "stage": stage,
            "component": "voices" if stage == "voices" else "asr",
        }
        # ASR закончен, голоса ещё без доли: оставляем indeterminate.
        if stage == "voices":
            payload["progress"] = -1.0
        self.transcribeTick.emit(payload)

    def _on_voice_chunk(self, index: int, total: int) -> None:
        """Доля окон диаризации, чтобы час не висел на неопределённом прогрессе."""

        count = max(1, int(total))
        self.transcribeTick.emit({
            "stage": "voices",
            "progress": min(0.99, (int(index) + 1) / count),
        })

    @staticmethod
    def _probe_wav_duration(path: str) -> float:
        """Длительность WAV через stdlib wave; иначе 0 (не выдумываем)."""

        try:
            with wave.open(path, "rb") as handle:
                rate = int(handle.getframerate() or 0)
                frames = int(handle.getnframes() or 0)
            if rate > 0 and frames > 0:
                return frames / float(rate)
        except Exception:  # noqa: BLE001
            return 0.0
        return 0.0

    def _store_supports_speaker_column(self) -> bool:
        """Колонка speaker в Store: смотрим сигнатуру update_segment."""

        try:
            return "speaker" in inspect.signature(self.store.update_segment).parameters
        except (TypeError, ValueError):
            return False

    def _write_segment_to_store(
        self,
        session_id: str,
        segment_id: int,
        text: str,
        speaker: str,
    ) -> None:
        """Обновить сегмент: speaker kwargs, иначе legacy ``[Имя]`` в тексте."""

        body = str(text or "").strip()
        label = str(speaker or "").strip()
        if self._store_supports_speaker_column():
            self.store.update_segment(session_id, segment_id, body, speaker=label)
            return
        stored = f"[{label}] {body}" if label else body
        self.store.update_segment(session_id, segment_id, stored)

    def _recognize_file(self, path: str, session_id: str = "") -> tuple[list[dict], str, str]:
        """Локальный ASR + необязательные голоса. В базу не пишет."""

        duration = (
            probe_media_duration(path)
            or float(getattr(self, "_media_peaks_duration", 0.0) or 0.0)
            or self._probe_wav_duration(path)
        )
        long_session = is_long_form(duration)
        config = replace(
            self._config(media_mode=True),
            backend="local",
            word_timestamps=want_word_timestamps(
                duration, karaoke=KARAOKE_PAGE_ENABLED
            ),
            vad_filter=True if (long_session or duration <= 0) else None,
        )
        collected: list[dict] = []
        audio = None
        diarize = str(self._settings.get("diarize_engine") or "off")
        needs_clean_audio = bool(self._settings.get("noise_reduction"))
        if diarize != "off" or needs_clean_audio:
            try:
                from dotaudio.speaker_id import decode_audio

                audio = decode_audio(path)
                if duration <= 0 and audio is not None and len(audio) > 0:
                    duration = float(len(audio)) / float(SAMPLE_RATE)
                    long_session = is_long_form(duration)
                    config = replace(
                        config,
                        word_timestamps=want_word_timestamps(
                            duration, karaoke=KARAOKE_PAGE_ENABLED
                        ),
                        vad_filter=True if long_session else config.vad_filter,
                    )
            except Exception:  # noqa: BLE001
                audio = None
        if audio is not None and needs_clean_audio:
            try:
                audio = preprocess_audio(
                    audio,
                    PreprocessConfig(
                        enabled=True,
                        reduction_strength=float(
                            self._settings.get("noise_reduction_strength") or 0.75
                        ),
                        highpass_hz=float(
                            self._settings.get("noise_highpass_hz") or 0.0
                        ),
                    ),
                )
                self.transcribeStatus.emit("Аудио очищено от стационарного шума.")
            except Exception as exc:  # noqa: BLE001
                self._record_log("warning", f"Шумоподавление отключено для файла: {exc}")
        source = audio if audio is not None else path
        gate = TickGate() if long_session else None

        def on_segment(segment):
            segment = self._translate_segment(segment)
            row = {
                "start": float(segment.get("start", 0.0)),
                "end": float(segment.get("end", 0.0)),
                "text": str(segment.get("text", "")).strip(),
                "words": segment.get("words", []),
            }
            if segment.get("confidence") is not None:
                try:
                    row["confidence"] = float(segment.get("confidence"))
                except (TypeError, ValueError):
                    row["confidence"] = -1.0
            if segment.get("source_text"):
                row["source_text"] = segment.get("source_text")
            collected.append(row)
            if session_id and row["text"]:
                try:
                    self.store.append_segments(session_id, [row])
                except Exception:  # noqa: BLE001
                    pass
            end = float(row["end"])
            progress = min(0.99, end / duration) if duration > 0 else -1.0
            if gate is not None and not gate.allow():
                return
            self.transcribeTick.emit({
                "segments": [dict(item) for item in collected],
                "progress": progress,
                "duration": duration,
                "stage": "asr",
            })

        stop_beat = threading.Event()
        started = time.monotonic()

        def beat():
            while not stop_beat.wait(8.0):
                if self._trans_cancel.is_set():
                    return
                note = transcribe_wait_note(
                    time.monotonic() - started,
                    len(collected),
                    duration,
                )
                self.transcribeStatus.emit(note)

        threading.Thread(target=beat, name="dotaudio-transcribe-beat", daemon=True).start()
        try:
            results = self.engine.transcribe(
                source,
                config,
                self._trans_cancel,
                on_segment,
                lambda s: self.transcribeStatus.emit(s),
            )
        finally:
            stop_beat.set()
        # A registered pair is an explicit user action and applies to file
        # transcription as well as Live callbacks.  Previously only the
        # built-in en_ru mode reached this post-pass, so an imported zh→ru
        # model appeared selectable but silently left file text untranslated.
        descriptor = getattr(self, "_translation_descriptor", lambda: None)()
        if needs_post_translate(self._settings.get("speech_mode")) or descriptor is not None:
            results = [self._translate_segment(item) for item in results]
        collected = [item for item in collected if item["text"]] or results
        if self._trans_cancel.is_set():
            return [], "", ""
        if duration > 0 and collected:
            end = max(float(item.get("end", 0.0)) for item in collected)
            self.transcribeTick.emit({
                "segments": [dict(item) for item in collected],
                "progress": min(0.99, end / duration),
                "duration": duration,
                "stage": "asr",
            })
        elif collected:
            self.transcribeTick.emit({
                "segments": [dict(item) for item in collected],
                "progress": -1.0,
                "duration": duration,
                "stage": "asr",
            })
        # Whisper can silently settle on CPU after a CUDA load/decode error.
        # NeMo is a separate process, so passing the saved preference here
        # would make it try the same broken GPU again. Use the actual device
        # that handled ASR as the initial diarization hint.
        runtime_device = str(config.device or "auto")
        last_device = getattr(self.engine, "last_device", None)
        if callable(last_device):
            try:
                runtime_device = str(last_device(config.model) or runtime_device)
            except Exception:  # noqa: BLE001
                pass
        self.transcribeTick.emit({
            "component": "asr",
            "actualDevice": runtime_device,
        })
        if diarize == "nemo" and runtime_device.casefold() == "cuda":
            # The Whisper instance otherwise remains resident in VRAM while
            # the NeMo child process loads Sortformer. Releasing only the
            # in-process object avoids an avoidable CUDA OOM; model files stay
            # cached on disk and will be reused on the next transcription.
            release = getattr(self.engine, "release_cached_model", None)
            if callable(release):
                try:
                    if release():
                        self.transcribeStatus.emit(
                            "Освобождаем видеопамять перед определением голосов…"
                        )
                except Exception as exc:  # noqa: BLE001
                    self._record_log(
                        "warning",
                        f"Не удалось освободить видеопамять перед NeMo: {exc}",
                    )
        return self._identify_voices(
            path,
            collected,
            audio=audio,
            device=runtime_device,
        )

    def _transcribe_local(self, path: str) -> str:
        media = Path(path)
        session_id = self.store.create_session(
            media.name,
            "transcript",
            str(media),
            str(self._settings.get("model") or "small"),
        )
        self._trans_result_session_id = session_id
        self.transcribeTick.emit({"sessionId": session_id})
        rows, engine, note = self._recognize_file(path, session_id)
        if self._trans_cancel.is_set():
            session = self.store.get_session(session_id) or {}
            kept = any(
                str(item.get("text") or "").strip()
                for item in session.get("segments") or []
            )
            if kept:
                self.store.finish_session(session_id, "interrupted")
            else:
                self.store.delete_session(session_id)
                self._trans_result_session_id = ""
            return ""
        if not rows:
            self.store.delete_session(session_id)
            self._trans_result_session_id = ""
            model = str(self._settings.get("model") or "small")
            disk_ready = bool(Engine.disk_status(model).get("ready"))
            return "Ошибка: " + empty_transcript_reason(model, disk_ready)
        legend = self._speaker_legend(rows)
        duration_final = max(
            self._probe_wav_duration(path),
            max((float(row.get("end", 0.0)) for row in rows), default=0.0),
        )
        session_id = self._persist_transcript(path, rows, session_id=session_id)
        self._trans_result_session_id = session_id
        self.transcribeTick.emit({
            "segments": rows,
            "speakers": legend,
            "diarization": bool(legend),
            "engine": engine,
            "engineNote": note,
            "duration": duration_final,
            "sessionId": session_id,
            "progress": 1.0,
            "stage": "",
        })
        return ""

    def _transcript_store_payload(self, rows: list[dict]) -> list[dict]:
        """Сегменты страницы «Транскрибация» в формате Store."""

        use_speaker = self._store_supports_speaker_column()
        payload: list[dict] = []
        for row in rows:
            text = str(row.get("text") or "").strip()
            if not text:
                continue
            speaker = str(row.get("speaker") or "").strip()
            item: dict = {
                "start": float(row.get("start", 0.0)),
                "end": float(row.get("end", 0.0)),
                "text": text if use_speaker else (f"[{speaker}] {text}" if speaker else text),
                "words": row.get("words") or [],
            }
            try:
                item["confidence"] = float(row.get("confidence", -1))
            except (TypeError, ValueError):
                item["confidence"] = -1.0
            if use_speaker:
                item["speaker"] = speaker
            source = str(row.get("source_text") or "").strip()
            if source and source != text:
                item["source_text"] = source
            payload.append(item)
        return payload

    def _persist_transcript(self, path: str, rows: list[dict], session_id: str = "") -> str:
        """Записать результат страницы «Транскрибация» в историю.

        Текст хранится без префикса ``[Имя]``, если Store уже принимает
        колонку speaker. Иначе - совместимый fallback в тексте сегмента.
        """

        media = Path(path)
        payload = self._transcript_store_payload(rows)
        kept = [row for row in rows if str(row.get("text") or "").strip()]
        if not payload:
            return ""
        if session_id:
            identifiers = self.store.replace_segments(session_id, payload)
        else:
            session_id = self.store.create_session(
                media.name,
                "transcript",
                str(media),
                str(self._settings.get("model") or "small"),
            )
            identifiers = self.store.append_segments(session_id, payload)
        for row, seg_id in zip(kept, identifiers, strict=False):
            row["id"] = int(seg_id)
        self.store.finish_session(session_id, "completed")
        maybe_title = getattr(self, "_maybe_autotitle_session", None)
        if callable(maybe_title):
            maybe_title(session_id)
        self.transcribeStatus.emit(f"Готово. Сохранено в историю: {media.name}")
        return session_id

    def _maybe_autotitle_session(self, session_id: str) -> None:
        """Если название типовое (Микрофон и т.п.), взять первые слова расшифровки."""

        from dotaudio.assistant import is_generic_title, title_from_transcript

        session = self.store.get_session(session_id)
        if session is None:
            return
        if not is_generic_title(str(session.get("title") or "")):
            return
        suggested = title_from_transcript(session.get("segments") or [])
        if not suggested:
            return
        try:
            cleaned = self.store.rename_session(session_id, suggested)
        except ValueError:
            return
        if self._session_id == session_id:
            self._session_title = cleaned
        if self._trans_state.get("sessionId") == session_id:
            self._trans_state["file"] = cleaned

    def _identify_voices(
        self,
        path: str,
        segments: list[dict],
        audio=None,
        device: str | None = None,
    ) -> tuple[list[dict], str, str]:
        """Определить говорящих выбранным движком.

        Неудача диаризации не отменяет расшифровку: текст с таймкодами
        остаётся, а причина уходит в подпись под списком. Отмена во время
        разметки голосов трактуется так же, как отмена распознавания.
        """

        engine = str(self._settings.get("diarize_engine") or "off")
        if engine == "off" or not segments:
            return self._label_speakers(segments), "", ""
        self._trans_stage("voices")
        try:
            if engine == "nemo":
                # Keep the call without an extra keyword for older/plugin
                # test doubles; the real implementation accepts the hint.
                if device:
                    rows, note = self._voices_nemo(
                        path, segments, audio=audio, device=device
                    )
                else:
                    rows, note = self._voices_nemo(path, segments, audio=audio)
            else:
                rows, note = self._voices_ecapa(path, segments, audio=audio)
        except Exception as exc:  # noqa: BLE001
            if self._trans_cancel.is_set():
                return self._label_speakers(segments), "", ""
            reason = str(exc).strip() or "движок голосов не ответил"
            self._record_log("warning", f"Голоса не определены: {reason}")
            self.transcribeStatus.emit("Текст готов, голоса не определены.")
            return self._label_speakers(segments), "", f"Без определения голосов: {reason}"
        self.transcribeStatus.emit("Готово: текст и говорящие.")
        return self._label_speakers(rows), engine, note

    def _voices_nemo(
        self,
        path: str,
        segments: list[dict],
        audio=None,
        device: str | None = None,
    ) -> tuple[list[dict], str]:
        """Разметка дорожки моделью NVIDIA Sortformer через нативный рантайм."""

        from dotaudio.nemo_diarize import MAX_SPEAKERS, diarize_audio
        from dotaudio.speaker_id import assign_turns, decode_audio

        samples = audio if audio is not None else decode_audio(path)
        # Выбор устройства общий с Whisper: если пользователь увёл всё на
        # процессор, диаризация не должна втихую занимать видеокарту.
        turns = diarize_audio(
            samples,
            device=str(device or self._settings.get("device") or "auto"),
            cancel=self._trans_cancel,
            on_status=self.transcribeStatus.emit,
            on_chunk=self._on_voice_chunk,
        )
        rows = assign_turns(segments, turns)
        voices = len({row["role"] for row in rows if row.get("role") is not None})
        if not turns or voices == 0:
            raise RuntimeError("NeMo не разметил говорящих на этой записи")
        note = f"NVIDIA NeMo Sortformer · голосов: {voices}"
        split = len(rows) - len(segments)
        if split > 0:
            note += f" · фраз разделено по смене голоса: {split}"
        if voices >= MAX_SPEAKERS:
            note += f" · модель различает не больше {MAX_SPEAKERS}"
        return rows, note

    def _voices_ecapa(self, path: str, segments: list[dict], audio=None) -> tuple[list[dict], str]:
        """Прежний путь: один эмбеддинг на фразу и онлайн-кластеризация."""

        from platformdirs import user_cache_dir

        from dotaudio.speaker_id import apply_roles, decode_audio, diarize_segments

        samples = audio if audio is not None else decode_audio(path)
        roles = diarize_segments(samples, segments, user_cache_dir("dotaudio", "dotcore"))
        rows = apply_roles(segments, roles)
        voices = len({role for role in roles if role is not None})
        return rows, f"SpeechBrain ECAPA · голосов: {voices} · метка на фразу целиком"

    @staticmethod
    def _label_speakers(rows: list[dict]) -> list[dict]:
        """Роль движка с нуля -> номер и подпись, которые видит пользователь."""

        labelled = []
        for row in rows:
            role = row.get("role")
            key = int(role) + 1 if role is not None else None
            labelled.append({
                **row,
                "role": key,
                "speaker": default_speaker_label(key) if key else "",
            })
        return labelled

    @staticmethod
    def _speaker_legend(
        rows: list[dict],
        previous: list[dict] | None = None,
    ) -> list[dict]:
        """Легенда с числом реплик и временем речи каждого голоса."""

        prev_by_key = {
            int(item["key"]): item
            for item in (previous or [])
            if item.get("key") is not None
        }
        legend: dict[int, dict] = {}
        for row in rows:
            key = row.get("role")
            if not key:
                continue
            entry = legend.setdefault(
                int(key),
                {"key": int(key), "label": str(row.get("speaker") or ""), "count": 0, "seconds": 0.0},
            )
            if "kind" not in entry:
                prev = prev_by_key.get(int(key))
                if prev and prev.get("kind"):
                    entry["kind"] = prev["kind"]
            entry["count"] += 1
            entry["seconds"] += max(
                0.0, float(row.get("end", 0.0)) - float(row.get("start", 0.0))
            )
        ordered = sorted(legend.values(), key=lambda item: item["key"])
        return [{**item, "seconds": round(item["seconds"], 1)} for item in ordered]

    @Slot()
    def stopTranscript(self):
        self._trans_cancel.set()

    @Slot()
    def clearTranscript(self):
        if self._jobs or self._trans_state["phase"] == "working":
            return
        self._trans_state.update({"phase": "idle", "stage": "", "file": "", "path": "",
                                  "error": "", "status": "", "trace": [],
                                  "speakers": [], "segments": [],
                                  "diarization": False, "engine": "", "engineNote": "",
                                  "duration": 0.0, "sessionId": "", "progress": 0.0,
                                  "origin": ""})
        self._clear_media_peaks()
        self.transcribeChanged.emit()

    @Slot()
    def runTranscriptDoctor(self):
        if self._doctor.get("phase") == "running":
            return
        self._doctor.update({"phase": "running", "message": "Проверяем Whisper и устройство…",
                             "checks": [], "canFix": False, "fixLabel": "", "fixes": [], "ok": False})
        self.doctorChanged.emit()
        threading.Thread(target=self._run_doctor_worker, name="dotaudio-doctor", daemon=True).start()

    def _run_doctor_worker(self):
        model = str(self._settings.get("model") or "small")
        device = str(self._settings.get("device") or "auto")
        checks = []

        def push(item):
            if not item:
                return
            checks.append(item)
            self.doctorTick.emit({"checks": list(checks), "message": item.get("label") or "", "phase": "running"})

        busy = bool(
            self._jobs
            or self._trans_state.get("phase") == "working"
            or self._model_preparing
        )
        hw = dict(self._hardware or {})
        push(check_python())
        push(check_hardware(hw))
        validation = hardware_validation(model, hw, device=device)
        validation_state = str(validation.get("state") or "unknown")
        validation_ok = validation_state in {"ready", "fallback"}
        validation_reason = str(validation.get("reason") or "План запуска не подтверждён.")
        validation_recommendations = validation.get("recommendations") or []
        if validation_recommendations:
            validation_reason += " " + " ".join(str(item) for item in validation_recommendations[:2])
        validation_fix = ""
        if validation_state in {"insufficient", "unavailable"}:
            validation_fix = "cpu" if validation.get("device") == "cuda" else "smaller_model"
        push({
            "id": "model_hardware",
            "ok": validation_ok,
            "label": "Память и устройство модели",
            "detail": f"{validation_state}: {validation_reason}",
            "fix": validation_fix,
        })
        push(check_ctranslate2())
        push({"id": "device", "ok": True, "label": "Устройство ASR",
              "detail": f"настройка {device} · {hw.get('compute_label') or hw.get('computeHint') or 'нет сводки'}",
              "fix": ""})
        push(check_pyav())
        push(check_ffmpeg(self._data_dir))
        push(check_whisper_disk(model, catalog=MODEL_CATALOG))
        media = check_media_file(str(self._trans_state.get("path") or ""))
        if media:
            push(media)
        if busy:
            push(running_transcribe_check(str(self._trans_state.get("file") or "")))
        else:
            try:
                from dotaudio.engine import RecognitionConfig
                config = RecognitionConfig(model=model, device=device, language="ru",
                                           task="transcribe", backend="local")
                probe = self.engine.probe_runtime(config, on_status=lambda s: self.transcribeStatus.emit(s))
                push(whisper_runtime_check(probe, model))
            except Exception as exc:  # noqa: BLE001
                push({"id": "whisper_runtime", "ok": False, "label": "Whisper отвечает",
                      "detail": explain_transcribe_error(exc), "fix": "cpu"})
        summary = summarize_doctor(checks)
        phase = "ok" if summary["ok"] else "fail"
        extra = {
            "model": model,
            "device": device,
            "python": sys.version.split()[0],
        }
        self.doctorFinished.emit({
            "phase": phase,
            "message": summary["message"],
            "checks": checks,
            "canFix": summary["canFix"],
            "fixLabel": summary["fixLabel"],
            "fixes": summary["fixes"],
            "ok": summary["ok"],
            "report": export_diagnostic_report(
                {
                    "phase": phase,
                    "message": summary["message"],
                    "checks": checks,
                    "canFix": summary["canFix"],
                    "fixLabel": summary["fixLabel"],
                    "fixes": summary["fixes"],
                    "extra": extra,
                },
                format="text",
            ),
        })

    @Slot()
    def fixTranscriptDoctor(self):
        fixes = list(self._doctor.get("fixes") or [])
        if "cpu" in fixes and str(self._settings.get("device") or "") != "cpu":
            self.setSetting("device", "cpu")
            self._record_log("info", "Откат: устройство распознавания → процессор")
        if "prepare_model" in fixes:
            self._doctor_fix_pending = True
            self.prepareSelectedModel()
            self._doctor["message"] = "Скачиваем и загружаем модель Whisper…"
            self._doctor["phase"] = "running"
            self.doctorChanged.emit()
            return
        if "setup" in fixes:
            self._doctor["message"] = "Откройте автонастройку (кнопка в карточке анализа)."
            self.doctorChanged.emit()
            return
        self._record_log("info", "Откат применён.")
        self.runTranscriptDoctor()

    @Slot()
    def copyDoctorReport(self):
        text = export_diagnostic_report(self._doctor, format="text")
        QApplication.clipboard().setText(text)
        self._notice = "Отчёт анализа скопирован."
        self.changed.emit()
        self._record_log("info", "Отчёт анализа скопирован")

    @Slot()
    def copyTranscriptError(self):
        err = str(self._trans_state.get("error") or self._trans_state.get("status") or "")
        QApplication.clipboard().setText(err)
        self._notice = "Текст ошибки скопирован." if err else "Сейчас нет текста ошибки."
        self.changed.emit()

    @Slot()
    def copyRecentLogs(self):
        lines = [f"{e.get('time')} [{e.get('tone')}] {e.get('message')}" for e in self._logs[:80]]
        QApplication.clipboard().setText("\n".join(lines))
        self._notice = "Журнал скопирован."
        self.changed.emit()

    @Slot()
    def openLogFile(self):
        from PySide6.QtGui import QDesktopServices
        log = getattr(self, "_file_log", None)
        if log is None:
            self._notice = "Файл журнала ещё не создан."
            self.changed.emit()
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log.path)))

    @Slot(int, str)
    def editTranscriptSegment(self, index: int, text: str) -> None:
        """Править текст одной фразы в полной расшифровке."""

        segments = self._trans_state.get("segments") or []
        idx = int(index)
        if idx < 0 or idx >= len(segments):
            return
        cleaned = str(text or "").strip()
        if cleaned == str(segments[idx].get("text") or ""):
            return
        self._trans_push_undo()
        row = segments[idx]
        row["text"] = cleaned
        row["reviewed"] = True
        session_id = str(self._trans_state.get("sessionId") or "")
        seg_id = row.get("id")
        if session_id and seg_id is not None:
            self._write_segment_to_store(
                session_id,
                int(seg_id),
                cleaned,
                str(row.get("speaker") or ""),
            )
        self.transcribeChanged.emit()

    def _trans_push_undo(self) -> None:
        snap = deepcopy(list(self._trans_state.get("segments") or []))
        self._trans_edit_undo.append(snap)
        self._trans_edit_undo = self._trans_edit_undo[-40:]
        self._trans_edit_redo.clear()

    def _trans_apply_segments(self, rows: list[dict], *, persist: bool = True) -> None:
        legend = self._speaker_legend(rows, previous=self._trans_state.get("speakers"))
        self._trans_state["segments"] = rows
        self._trans_state["speakers"] = legend
        self._trans_state["diarization"] = bool(legend)
        if persist:
            self._trans_resync_store(rows)
        self.transcribeChanged.emit()

    def _trans_resync_store(self, rows: list[dict]) -> None:
        session_id = str(self._trans_state.get("sessionId") or "")
        if not session_id:
            return
        payload = []
        for row in rows:
            item = {
                "start": float(row.get("start", 0.0)),
                "end": float(row.get("end", 0.0)),
                "text": str(row.get("text") or "").strip(),
                "words": row.get("words") or [],
                "speaker": str(row.get("speaker") or "").strip(),
                "confidence": float(row.get("confidence", -1) or -1),
            }
            payload.append(item)
        try:
            ids = self.store.replace_segments(session_id, payload)
        except Exception as exc:  # noqa: BLE001
            self.transcribeStatus.emit(f"Не удалось сохранить правки: {exc}")
            return
        for row, seg_id in zip(rows, ids, strict=False):
            row["id"] = int(seg_id)

    @Property(bool, notify=transcribeChanged)
    def transcriptCanUndo(self) -> bool:
        return bool(self._trans_edit_undo)

    @Property(bool, notify=transcribeChanged)
    def transcriptCanRedo(self) -> bool:
        return bool(self._trans_edit_redo)

    @Property("QVariantMap", notify=transcribeChanged)
    def transcriptQuality(self):
        return quality_stats(list(self._trans_state.get("segments") or []))

    @Property("QVariantList", notify=changed)
    def transcriptExportPresets(self):
        return preset_list()

    @Property("QVariantMap", notify=transcribeChanged)
    def transcriptCompare(self):
        return dict(self._trans_compare)

    @Slot()
    def undoTranscriptEdit(self):
        if not self._trans_edit_undo:
            return
        current = deepcopy(list(self._trans_state.get("segments") or []))
        previous = self._trans_edit_undo.pop()
        self._trans_edit_redo.append(current)
        self._trans_apply_segments(previous)
        self.transcribeStatus.emit("Отмена правки расшифровки")

    @Slot()
    def redoTranscriptEdit(self):
        if not self._trans_edit_redo:
            return
        current = deepcopy(list(self._trans_state.get("segments") or []))
        nxt = self._trans_edit_redo.pop()
        self._trans_edit_undo.append(current)
        self._trans_apply_segments(nxt)
        self.transcribeStatus.emit("Повтор правки расшифровки")

    @Slot(int)
    def mergeTranscriptSegment(self, index: int):
        try:
            rows = merge_segments(list(self._trans_state.get("segments") or []), int(index))
        except ValueError as exc:
            self.transcribeStatus.emit(str(exc))
            return
        self._trans_push_undo()
        self._trans_apply_segments(rows)
        self.transcribeStatus.emit("Фразы склеены")

    @Slot(int, float)
    def splitTranscriptSegment(self, index: int, at_seconds: float):
        try:
            rows = split_segment(
                list(self._trans_state.get("segments") or []), int(index), float(at_seconds)
            )
        except ValueError as exc:
            self.transcribeStatus.emit(str(exc))
            return
        self._trans_push_undo()
        self._trans_apply_segments(rows)
        self.transcribeStatus.emit("Фраза разрезана")

    @Slot(int, float, float)
    def setTranscriptPhraseWindow(self, index: int, start: float, end: float):
        try:
            rows = set_phrase_window(
                list(self._trans_state.get("segments") or []),
                int(index),
                float(start),
                float(end),
            )
        except ValueError as exc:
            self.transcribeStatus.emit(str(exc))
            return
        self._trans_push_undo()
        self._trans_apply_segments(rows)

    @Slot(str, str, bool)
    def replaceInTranscript(self, find: str, replace: str, match_case: bool = False):
        rows, count = find_replace(
            list(self._trans_state.get("segments") or []),
            str(find or ""),
            str(replace or ""),
            match_case=bool(match_case),
        )
        if count <= 0:
            self.transcribeStatus.emit("Совпадений не найдено")
            return
        self._trans_push_undo()
        self._trans_apply_segments(rows)
        self.transcribeStatus.emit(f"Заменено вхождений: {count}")

    @Slot()
    def applyDictionaryToTranscript(self):
        segments = list(self._trans_state.get("segments") or [])
        if not segments:
            return
        changed = 0
        rows = deepcopy(segments)
        for row in rows:
            before = str(row.get("text") or "")
            after = apply_dictionary(before, self.dictionary)
            if after != before:
                row["text"] = after
                row["reviewed"] = True
                changed += 1
        if not changed:
            self.transcribeStatus.emit("Словарь ничего не изменил")
            return
        self._trans_push_undo()
        self._trans_apply_segments(rows)
        self.transcribeStatus.emit(f"Словарь применён к {changed} фразам")

    @Slot(int, bool)
    def markTranscriptReviewed(self, index: int, reviewed: bool = True):
        rows = mark_reviewed(
            list(self._trans_state.get("segments") or []), int(index), bool(reviewed)
        )
        self._trans_state["segments"] = rows
        self.transcribeChanged.emit()

    @Slot(str, "QVariantMap")
    def transcriptExportPreset(self, preset_key: str, options=None):
        segments = list(self._trans_state.get("segments") or [])
        if not segments:
            return
        overrides = dict(options or {})
        body, ext, stem = export_with_preset(
            segments,
            str(preset_key or "plain"),
            title=str(self._trans_state.get("file") or ""),
            source=str(self._trans_state.get("path") or ""),
            model=str(self._settings.get("model") or ""),
            options=overrides,
        )
        path, _ = QFileDialog.getSaveFileName(
            None,
            "Сохранить расшифровку",
            f"{stem}.{ext}",
            f"*.{ext}",
        )
        if not path:
            return
        if Path(path).suffix.lower() != f".{ext}":
            path = str(Path(path).with_suffix(f".{ext}"))
        try:
            Path(path).write_text(body, encoding="utf-8")
            self.transcribeStatus.emit(f"Сохранено: {Path(path).name}")
        except OSError as exc:
            self.transcribeStatus.emit(f"Не удалось сохранить: {exc}")
        self.transcribeChanged.emit()

    @Slot(str)
    def openTranscriptPhraseInAssistant(self, hint: str = ""):
        """Открыть ассистента с записью; hint - необязательная затравка вопроса."""

        self.openTranscriptInAssistant()
        text = str(hint or "").strip()
        if text and hasattr(self, "assistant") and self.assistant is not None:
            ask = getattr(self.assistant, "ask", None) or getattr(self.assistant, "sendPrompt", None)
            if callable(ask):
                try:
                    ask(text)
                except TypeError:
                    pass

    @Slot()
    def runTranscriptModelCompare(self):
        """Прогнать файл доступными Whisper-моделями и сравнить с текущим результатом."""

        if self._jobs or self._trans_state.get("phase") == "working":
            return
        if self._trans_compare.get("phase") == "working":
            return
        path = str(self._trans_state.get("path") or "")
        if not path or not Path(path).is_file():
            self.transcribeStatus.emit("Сначала откройте файл для сравнения моделей")
            return
        baseline = deepcopy(list(self._trans_state.get("segments") or []))
        if not baseline:
            self.transcribeStatus.emit("Сначала выполните расшифровку - она станет базой сравнения")
            return
        ready = [
            str(item.get("model") or "")
            for item in (self._model_library or [])
            if item.get("ready") and str(item.get("model") or "")
        ]
        current = str(self._settings.get("model") or "small")
        challengers = [name for name in ready if name != current][:3]
        if not challengers:
            # Если в кеше только текущая - всё равно прогоняем tiny/base как тест,
            # если они есть на диске после prepare; иначе сообщаем.
            challengers = [name for name in ("tiny", "base", "small") if name != current][:2]
        self._trans_compare = {
            "phase": "working",
            "progress": 0.0,
            "message": "Сравниваем модели…",
            "report": {},
        }
        self.transcribeChanged.emit()

        def work():
            reports = []
            total = max(1, len(challengers))
            for step, model_name in enumerate(challengers, start=1):
                self.transcribeTick.emit({})  # keep UI alive
                self._trans_compare = {
                    "phase": "working",
                    "progress": (step - 1) / total,
                    "message": f"Прогон {model_name} ({step}/{total})…",
                    "report": {},
                }
                # Direct emit via tick-like update
                try:
                    config = replace(
                        self._config(media_mode=True),
                        backend="local",
                        model=model_name,
                    )
                    rows = self.engine.transcribe(path, config, self._trans_cancel, None, None)
                    rows = [
                        {
                            "start": float(r.get("start", 0)),
                            "end": float(r.get("end", 0)),
                            "text": str(r.get("text") or "").strip(),
                            "words": r.get("words") or [],
                            "confidence": float(r.get("confidence", -1) or -1),
                        }
                        for r in rows
                        if str(r.get("text") or "").strip()
                    ]
                    report = diff_transcripts(
                        baseline,
                        rows,
                        baseline_model=current,
                        challenger_model=model_name,
                    )
                    reports.append(report)
                except Exception as exc:  # noqa: BLE001
                    reports.append(
                        {
                            "baselineModel": current,
                            "challengerModel": model_name,
                            "error": str(exc),
                            "winner": current,
                            "reason": f"ошибка прогона: {exc}",
                            "similarity": 0.0,
                            "changeCount": 0,
                            "changes": [],
                        }
                    )
            # Pick overall winner: most wins, else highest similarity challenger.
            wins: dict[str, int] = {}
            for item in reports:
                wins[str(item.get("winner") or current)] = wins.get(
                    str(item.get("winner") or current), 0
                ) + 1
            overall = max(wins, key=wins.get) if wins else current
            summary = {
                "phase": "done",
                "progress": 1.0,
                "message": f"Лучше всего: {overall}",
                "report": {
                    "overallWinner": overall,
                    "baselineModel": current,
                    "runs": reports,
                    "text": "\n\n".join(
                        serialize_compare_report(item)
                        for item in reports
                        if "error" not in item
                    ),
                },
            }
            self._trans_compare = summary
            self.transcribeTick.emit({"phase": self._trans_state.get("phase")})
            self.transcribeStatus.emit(summary["message"])

        threading.Thread(target=work, name="dotaudio-model-compare", daemon=True).start()

    @Slot(int, str)
    def setTranscriptSegmentSpeaker(self, index: int, label: str) -> None:
        """Назначить автора одной фразе; пустая строка снимает метку."""

        segments = self._trans_state.get("segments") or []
        idx = int(index)
        if idx < 0 or idx >= len(segments):
            return
        cleaned = " ".join(str(label or "").strip().split())
        row = segments[idx]
        if not cleaned:
            row["speaker"] = ""
            row["role"] = None
        else:
            found_key = None
            for item in self._trans_state.get("speakers") or []:
                if str(item.get("label") or "") == cleaned:
                    found_key = int(item["key"])
                    break
            if found_key is None:
                keys = [
                    int(item["key"])
                    for item in (self._trans_state.get("speakers") or [])
                    if item.get("key") is not None
                ]
                found_key = (max(keys) if keys else 0) + 1
            row["speaker"] = cleaned
            row["role"] = found_key
        self._trans_state["speakers"] = self._speaker_legend(
            segments,
            previous=self._trans_state.get("speakers"),
        )
        self._trans_state["diarization"] = bool(self._trans_state["speakers"])
        session_id = str(self._trans_state.get("sessionId") or "")
        seg_id = row.get("id")
        if session_id and seg_id is not None:
            self._write_segment_to_store(
                session_id,
                int(seg_id),
                str(row.get("text") or ""),
                str(row.get("speaker") or ""),
            )
        self.transcribeChanged.emit()

    @Slot(int, str)
    def setTranscriptSpeakerKind(self, key: int, kind: str) -> None:
        """Ручной вид роли: voice|male|female → Голос/Парень/Девушка N."""

        role = int(key)
        normalized = str(kind or "voice").strip().lower()
        if normalized not in ("voice", "male", "female"):
            normalized = "voice"
        speakers = self._trans_state.get("speakers") or []
        entry = next((item for item in speakers if int(item.get("key", -1)) == role), None)
        if entry is None:
            return
        entry["kind"] = normalized
        current = str(entry.get("label") or "")
        if is_default_speaker_label(current, role):
            self.renameTranscriptSpeaker(role, speaker_label_for_kind(role, normalized))
            entry["kind"] = normalized
            return
        self.transcribeChanged.emit()

    @Slot(int, str)
    def renameTranscriptSpeaker(self, key, label):
        label = " ".join(str(label or "").strip().split())
        if not label:
            return
        state = self._trans_state
        for sp in state["speakers"]:
            if int(sp["key"]) == int(key):
                sp["label"] = label
        for seg in state["segments"]:
            # Диаризация может пройти частично: у фразы без определённого
            # голоса роли нет, и переименование не должно её трогать.
            if seg.get("role") is None:
                continue
            if int(seg["role"]) == int(key):
                seg["speaker"] = label
        # История хранит говорящего отдельно или в тексте «[Имя] фраза».
        self._persist_transcript_speaker_labels()
        self.transcribeChanged.emit()

    def _persist_transcript_speaker_labels(self) -> None:
        """Переписать подписи говорящих в уже сохранённой transcript-сессии."""

        session_id = str(self._trans_state.get("sessionId") or "")
        if not session_id:
            return
        session = self.store.get_session(session_id)
        if session is None or session.get("mode") != "transcript":
            return
        use_speaker = self._store_supports_speaker_column()
        by_id: dict[int, tuple[str, str]] = {}
        by_span: dict[tuple[float, float], tuple[str, str]] = {}
        for row in self._trans_state.get("segments") or []:
            span = (
                round(float(row.get("start", 0.0)), 3),
                round(float(row.get("end", 0.0)), 3),
            )
            body = str(row.get("text") or "").strip()
            speaker = str(row.get("speaker") or "").strip()
            stored = body if use_speaker else (f"[{speaker}] {body}" if speaker else body)
            by_span[span] = (stored, speaker)
            if row.get("id") is not None:
                by_id[int(row["id"])] = (stored, speaker)
        for item in session.get("segments") or []:
            item_id = int(item["id"])
            if item_id in by_id:
                new_text, speaker = by_id[item_id]
            else:
                span = (round(float(item["start"]), 3), round(float(item["end"]), 3))
                pair = by_span.get(span)
                if pair is None:
                    continue
                new_text, speaker = pair
            if use_speaker:
                old_speaker = str(item.get("speaker") or "").strip()
                if new_text == item.get("text") and speaker == old_speaker:
                    continue
                self.store.update_segment(session_id, item_id, new_text, speaker=speaker)
            else:
                if new_text == item.get("text"):
                    continue
                self.store.update_segment(session_id, item_id, new_text)

    def _export_options_from_map(self, options=None) -> dict:
        """Слить сохранённые настройки с тем, что прислало окно сохранения."""

        raw = {
            option: self._settings.get(setting, DEFAULTS.get(setting))
            for setting, option in EXPORT_SETTING_KEYS.items()
        }
        for key, value in dict(options or {}).items():
            if value is not None:
                raw[str(key)] = value
        raw.setdefault("format", "txt")
        if str(raw.get("format") or "").strip().lower() not in EXPORT_FORMAT_KEYS:
            raw["format"] = "txt"
        opts = normalise_export_options(raw)
        opts["title"] = str(self._trans_state.get("file") or "")
        opts["source"] = str(self._trans_state.get("path") or "")
        opts["model"] = str(self._settings.get("model") or "")
        return opts

    def _persist_export_options(self, options: dict) -> None:
        mapping = {
            setting: options[option]
            for setting, option in EXPORT_SETTING_KEYS.items()
            if option in options
        }
        self._settings.update(mapping)
        self.store.save_settings(self._settings)

    def _export_file_stem(self) -> str:
        """Имя файла по имени записи, чтобы не сохранять всё как transcript."""

        source = str(self._trans_state.get("path") or "")
        title = str(self._trans_state.get("file") or "")
        stem = Path(source).stem if source else Path(title).stem
        cleaned = re.sub(r'[\\/:*?"<>|]+', "_", stem).strip(" ._")
        return cleaned or "transcript"

    @Property("QVariantList", notify=changed)
    def transcriptExportFormats(self):
        """Каталог видов файла: подпись, подсказка и что формат разрешает."""

        return export_format_list()

    @Property("QVariantMap", notify=changed)
    def transcriptExportChoices(self):
        """Содержимое выпадающих списков окна сохранения."""

        return export_option_choices()

    @Slot("QVariantMap", result="QVariantMap")
    def transcriptExportInfo(self, options=None):
        """Предпросмотр файла и его размер: без диалога и без записи на диск.

        Считается по тем же правилам, что и сохранение, поэтому в окне видно
        именно то, что попадёт в файл. Возвращает обрезанный для показа текст
        и полные счётчики.
        """

        segments = list(self._trans_state.get("segments") or [])
        empty = {
            "text": "",
            "notice": "",
            "lines": 0,
            "chars": 0,
            "phrases": 0,
            "truncated": False,
            "format": "txt",
            "ext": "txt",
            "filename": f"{self._export_file_stem()}.txt",
        }
        if not segments:
            return {**empty, "notice": "Нет фраз для сохранения."}
        try:
            opts = self._export_options_from_map(options)
            body, ext = render_export(segments, opts)
        except ValueError as exc:
            return {**empty, "notice": str(exc)}
        info = {
            "text": "",
            "notice": "",
            "lines": 0,
            "chars": len(body),
            "phrases": 0,
            "truncated": False,
            "format": str(opts["format"]),
            "ext": ext,
            "filename": f"{self._export_file_stem()}.{ext}",
        }
        if not body.strip():
            return {**info, "notice": "Нет фраз с выбранными фильтрами."}
        lines = body.splitlines()
        limit = int((options or {}).get("preview_lines") or 200)
        limit = max(10, min(2000, limit))
        info["lines"] = len(lines)
        info["phrases"] = len(export_rows(segments, opts))
        if len(lines) > limit:
            info["text"] = "\n".join(lines[:limit]) + "\n…"
            info["truncated"] = True
        else:
            info["text"] = body
        return info

    @Slot("QVariantMap", result=str)
    def transcriptExportPreview(self, options=None) -> str:
        """Короткий предпросмотр строкой: остался для прежних вызовов из QML."""

        info = self.transcriptExportInfo({**dict(options or {}), "preview_lines": 28})
        notice = str(info.get("notice") or "")
        return notice or str(info.get("text") or "")

    @Slot("QVariantMap")
    def transcriptExportWithOptions(self, options=None):
        """Сохранить расшифровку со всеми фильтрами форматирования."""

        segments = list(self._trans_state.get("segments") or [])
        if not segments:
            return
        try:
            opts = self._export_options_from_map(options)
            body, ext = render_export(segments, opts)
        except ValueError as exc:
            self.transcribeStatus.emit(str(exc))
            self.transcribeChanged.emit()
            return
        if not body.strip():
            self.transcribeStatus.emit("Нет фраз с выбранными фильтрами.")
            self.transcribeChanged.emit()
            return
        path, _ = QFileDialog.getSaveFileName(
            None,
            "Сохранить транскрибацию",
            f"{self._export_file_stem()}.{ext}",
            str(opts["filter"]),
        )
        if not path:
            return
        if Path(path).suffix.lower() != f".{ext}":
            path = str(Path(path).with_suffix(f".{ext}"))
        try:
            # CSV с кириллицей Excel открывает верно только с BOM; остальное
            # пишется чистым UTF-8.
            Path(path).write_text(body, encoding=str(opts["encoding"]))
        except OSError as exc:
            self.transcribeStatus.emit(f"Не удалось сохранить: {exc}")
            self.transcribeChanged.emit()
            return
        self._persist_export_options(opts)
        self.transcribeStatus.emit(f"Сохранено: {Path(path).name}")
        self.transcribeChanged.emit()

    @Slot(str, bool, bool, int)
    def transcriptExport(
        self,
        format: str = "txt",
        include_timestamps: bool = False,
        include_speakers: bool = True,
        speaker_key: int = 0,
    ):
        """Старый вызов из QML: формат, таймкоды, голоса, выбранный голос."""

        self.transcriptExportWithOptions(
            {
                "format": format,
                "include_timestamps": include_timestamps,
                "include_speakers": include_speakers,
                "speaker_key": speaker_key,
            }
        )

    @staticmethod
    def _attach_speakers_to_cues(
        source: list[dict], cues: list[dict]
    ) -> list[dict]:
        """Подставить speaker в cue после regroup_for_subtitles."""

        rows: list[dict] = []
        for cue in cues:
            mid = (float(cue["start"]) + float(cue["end"])) / 2.0
            speaker = ""
            for seg in source:
                if float(seg["start"]) <= mid < float(seg["end"]) or (
                    float(seg["start"]) <= mid <= float(seg["end"])
                    and abs(float(seg["end"]) - float(seg["start"])) < 1e-6
                ):
                    speaker = str(seg.get("speaker") or "").strip()
                    break
            rows.append({**cue, "speaker": speaker})
        return rows

    def shutdown(self):
        self._closing = True
        self.cancel()
        return not self._jobs
