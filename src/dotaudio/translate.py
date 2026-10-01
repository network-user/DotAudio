"""Speech modes and local OPUS-MT translation (CTranslate2).

Whisper transcribes the selected language. Modes ``en_ru`` and ``ru_en`` then
translate on device with Marian OPUS-MT converted to CTranslate2. A custom
CTranslate2 pair is used only when its descriptor is registered. No network
at translate time; each built-in zip is downloaded once into the app data
directory.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

from dotaudio.model_registry import (
    ModelDescriptor,
    ModelRegistry,
    ModelValidationError,
    TranslationPair,
    normalize_language_code,
)

# speech_mode → (language, task) for RecognitionConfig.
# en_ru keeps ASR on English; the controller then runs local MT.
SPEECH_MODES: dict[str, tuple[str, str]] = {
    "ru": ("ru", "transcribe"),
    "en": ("en", "transcribe"),
    "en_ru": ("en", "transcribe"),
    "multilingual": ("auto", "transcribe"),
    "ru_en": ("ru", "transcribe"),
}

# Цикл: русский, английский, автоязык Whisper, затем оба локальных перевода.
SPEECH_MODE_ORDER = ("ru", "en", "multilingual", "en_ru", "ru_en")

SPEECH_MODE_LABELS = {
    "ru": "Русский",
    "en": "English",
    "en_ru": "EN → RU",
    "ru_en": "RU → EN",
    "multilingual": "Другой язык",
}

SPEECH_MODE_HINTS = {
    "ru": "Распознавание русской речи как есть",
    "en": "Распознавание английской речи как есть",
    "en_ru": "Английская речь → русский текст (локальный перевод)",
    "ru_en": "Русская речь → английский текст (локальный перевод)",
    "multilingual": "Whisper определяет выбранный язык; для перевода в русский добавьте свою MT-модель",
}

POST_TRANSLATE = {
    "en_ru": ("en", "ru"),
    "ru_en": ("ru", "en"),
}

# Official OPUS-MT Marian package (Helsinki-NLP / CSC). Downloaded once, then
# converted with the ct2-opus-mt-converter that ships with ctranslate2.
OPUS_EN_RU_URL = "https://object.pouta.csc.fi/OPUS-MT-models/en-ru/opus-2020-02-11.zip"
OPUS_EN_RU_SIZE_BYTES = 298_000_000  # approximate; progress still works without exact size
OPUS_RU_EN_URL = "https://object.pouta.csc.fi/OPUS-MT-models/ru-en/opus-2020-02-11.zip"
MT_KIND = "mt"
MT_PAIR = "en-ru"
MT_PAIRS: dict[str, dict[str, object]] = {
    "en-ru": {
        "url": OPUS_EN_RU_URL,
        "bytes": OPUS_EN_RU_SIZE_BYTES,
        "zip": "opus-en-ru.zip",
    },
    "ru-en": {
        "url": OPUS_RU_EN_URL,
        "bytes": OPUS_EN_RU_SIZE_BYTES,
        "zip": "opus-ru-en.zip",
    },
}

BUILTIN_TRANSLATION_PAIR = TranslationPair(
    source="en",
    target="ru",
    model_id="builtin-en-ru",
    label="EN → RU (OPUS-MT)",
    builtin=True,
)


def translation_pairs(registry: ModelRegistry | None = None) -> tuple[TranslationPair, ...]:
    """Return the bounded built-in and user-registered translation pairs.

    The built-in EN→RU path is always present. User models extend the list;
    they do not replace or mutate the existing speech modes. RU→EN stays a
    speech mode with its own OPUS-MT package (see ``MT_PAIRS``).
    """

    pairs = [BUILTIN_TRANSLATION_PAIR]
    if registry is not None:
        pairs.extend(registry.translation_pairs())
    return tuple(pairs)


supported_translation_pairs = translation_pairs


def normalize_speech_mode(value: object) -> str:
    mode = str(value or "ru").strip().lower().replace("-", "_")
    return mode if mode in SPEECH_MODES else "ru"


def speech_mode_label(value: object) -> str:
    return SPEECH_MODE_LABELS[normalize_speech_mode(value)]


def speech_mode_hint(value: object) -> str:
    return SPEECH_MODE_HINTS[normalize_speech_mode(value)]


def next_speech_mode(current: object) -> str:
    mode = normalize_speech_mode(current)
    if mode not in SPEECH_MODE_ORDER:
        return SPEECH_MODE_ORDER[0]
    index = SPEECH_MODE_ORDER.index(mode)
    return SPEECH_MODE_ORDER[(index + 1) % len(SPEECH_MODE_ORDER)]


def language_task_for(mode: object) -> tuple[str, str]:
    return SPEECH_MODES[normalize_speech_mode(mode)]


def speech_mode_from_language_task(language: object, task: object) -> str:
    """Recover speech_mode from older language/task settings."""

    lang = str(language or "ru").strip().lower()
    work = str(task or "transcribe").strip().lower()
    # Старая задача Whisper translate не хранила направление. Новый RU→EN
    # включается только явным speech_mode.
    if work == "translate":
        return "en"
    if lang == "en":
        return "en"
    if lang == "ru":
        return "ru"
    return "multilingual"


def needs_post_translate(mode: object) -> bool:
    return normalize_speech_mode(mode) in POST_TRANSLATE


def post_pair(mode: object) -> tuple[str, str] | None:
    return POST_TRANSLATE.get(normalize_speech_mode(mode))


def _pair_name(pair: str | None) -> str:
    key = str(pair or MT_PAIR)
    if key not in MT_PAIRS:
        raise ValueError(f"unsupported translation pair: {pair}")
    return key


def mt_root(data_dir: Path, pair: str | None = None) -> Path:
    return Path(data_dir) / "models" / MT_KIND / _pair_name(pair)


def marian_dir(data_dir: Path, pair: str | None = None) -> Path:
    return mt_root(data_dir, pair) / "marian"


def ct2_dir(data_dir: Path, pair: str | None = None) -> Path:
    return mt_root(data_dir, pair) / "ct2"


def source_spm_path(data_dir: Path, pair: str | None = None) -> Path:
    return marian_dir(data_dir, pair) / "source.spm"


def target_spm_path(data_dir: Path, pair: str | None = None) -> Path:
    return marian_dir(data_dir, pair) / "target.spm"


def model_ready(data_dir: Path | None, pair: str | None = None) -> bool:
    if data_dir is None:
        return False
    root = Path(data_dir)
    model = ct2_dir(root, pair)
    return (
        model.is_dir()
        and (model / "model.bin").is_file()
        and source_spm_path(root, pair).is_file()
        and target_spm_path(root, pair).is_file()
    )


def model_status(data_dir: Path | None, pair: str | None = None) -> dict:
    """Disk status for one OPUS-MT pair. No network."""

    key = _pair_name(pair)
    if data_dir is None:
        return {"ready": False, "phase": "missing", "message": "Каталог данных не задан", "pair": key}
    root = Path(data_dir)
    if model_ready(root, key):
        return {"ready": True, "phase": "ready", "message": "Локальный переводчик готов", "pair": key}
    zip_name = str(MT_PAIRS[key]["zip"])
    zip_path = mt_root(root, key) / zip_name
    if zip_path.is_file():
        return {"ready": False, "phase": "packed", "message": "Архив скачан, ждёт конвертацию", "pair": key}
    if marian_dir(root, key).is_dir():
        return {
            "ready": False,
            "phase": "marian",
            "message": "Модель распакована, ждёт конвертацию",
            "pair": key,
        }
    return {
        "ready": False,
        "phase": "missing",
        "message": "Нужна однократная загрузка локальной модели перевода (~300 МБ)",
        "pair": key,
    }


def _find_marian_bundle(extracted: Path) -> Path:
    """Return the directory that contains Marian OPUS files after unzip."""

    if (extracted / "source.spm").is_file() and (extracted / "model.npz").is_file():
        return extracted
    for child in sorted(extracted.rglob("source.spm")):
        parent = child.parent
        if (parent / "model.npz").is_file() or (parent / "decoder.yml").is_file():
            return parent
    raise RuntimeError("в архиве OPUS-MT не найдены source.spm / model.npz")


def _run_ct2_converter(marian: Path, output: Path) -> None:
    """Convert Marian OPUS-MT weights to CTranslate2 on disk."""

    if output.exists():
        shutil.rmtree(output, ignore_errors=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "ctranslate2.converters.opus_mt",
        "--model_dir",
        str(marian),
        "--output_dir",
        str(output),
        "--quantization",
        "int8",
    ]
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0 or not (output / "model.bin").is_file():
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(detail or "не удалось конвертировать модель перевода")


def download_and_prepare(
    data_dir: Path,
    *,
    pair: str | None = None,
    url: str = "",
    on_progress: Callable[[dict], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float = 60.0,
) -> Path:
    """Download one OPUS-MT pair once, convert to CT2, return the CT2 directory."""

    key = _pair_name(pair)
    spec = MT_PAIRS[key]
    root = Path(data_dir)
    if model_ready(root, key):
        return ct2_dir(root, key)

    bundle = mt_root(root, key)
    bundle.mkdir(parents=True, exist_ok=True)
    zip_path = bundle / str(spec["zip"])
    extract_tmp = bundle / "_extract"
    marian = marian_dir(root, key)
    output = ct2_dir(root, key)

    if not zip_path.is_file() or zip_path.stat().st_size < 1_000_000:
        _download_file(
            url or str(spec["url"]),
            zip_path,
            on_progress=on_progress,
            cancel=cancel,
            timeout=timeout,
            expected=int(spec["bytes"]),
        )

    if cancel is not None and cancel.is_set():
        raise RuntimeError("загрузка переводчика отменена")

    if on_progress is not None:
        on_progress({"phase": "extract", "ratio": 0.0, "message": "Распаковываем модель перевода"})

    if extract_tmp.exists():
        shutil.rmtree(extract_tmp, ignore_errors=True)
    extract_tmp.mkdir(parents=True, exist_ok=True)
    from dotaudio.archiveutil import safe_extract_zip

    safe_extract_zip(zip_path, extract_tmp)
    found = _find_marian_bundle(extract_tmp)
    if marian.exists():
        shutil.rmtree(marian, ignore_errors=True)
    shutil.move(str(found), str(marian))
    shutil.rmtree(extract_tmp, ignore_errors=True)

    if on_progress is not None:
        on_progress({"phase": "convert", "ratio": 0.0, "message": "Конвертируем модель под локальный движок"})

    _run_ct2_converter(marian, output)
    if not model_ready(root, key):
        raise RuntimeError("после конвертации модель перевода не готова")
    if on_progress is not None:
        on_progress({"phase": "ready", "ratio": 1.0, "message": "Локальный переводчик готов"})
    return output


def _download_file(
    url: str,
    target: Path,
    *,
    on_progress: Callable[[dict], None] | None,
    cancel: threading.Event | None,
    timeout: float,
    expected: int,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    done = part.stat().st_size if part.exists() else 0
    headers = {"Accept-Encoding": "identity"}
    if done:
        headers["Range"] = f"bytes={done}-"
    name = Path(urlparse(url).path).name or target.name

    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        with client.stream("GET", url, headers=headers) as response:
            if response.status_code == 416 and part.exists():
                part.replace(target)
                return
            if done and response.status_code == 200:
                done = 0
                part.unlink(missing_ok=True)
            response.raise_for_status()
            length = response.headers.get("Content-Length")
            total = expected
            if length and length.isdigit():
                total = done + int(length)
            mode = "ab" if done else "wb"
            with part.open(mode) as handle:
                for chunk in response.iter_bytes(1024 * 1024):
                    if cancel is not None and cancel.is_set():
                        handle.flush()
                        raise RuntimeError("загрузка переводчика отменена")
                    handle.write(chunk)
                    done += len(chunk)
                    if on_progress is not None:
                        on_progress(
                            {
                                "phase": "download",
                                "bytes": done,
                                "total": total,
                                "ratio": (done / total) if total else 0.0,
                                "file": name,
                                "message": "Скачиваем локальную модель перевода",
                            }
                        )
    part.replace(target)


def _mt_chunks(text: str, limit: int = 480) -> list[str]:
    """Split a long line so the decoder is not cut off at its token cap."""

    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return [cleaned] if cleaned else []
    parts: list[str] = []
    rest = cleaned
    while rest:
        if len(rest) <= limit:
            parts.append(rest)
            break
        window = rest[:limit]
        cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "), window.rfind("; "))
        if cut < limit // 3:
            cut = window.rfind(" ")
        if cut < limit // 3:
            cut = limit
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [part for part in parts if part]


class Translator:
    """Cached local EN↔RU translator plus an explicit custom model.

    Built-in OPUS-MT pairs ``en-ru`` and ``ru-en`` are cached per direction.
    A custom pair is used only when its :class:`ModelDescriptor` is selected
    or registered for a pair that is not one of those packages. The descriptor
    is validated as a CTranslate2 directory before any native engine is loaded.
    Injectable ``translate_fn`` covers tests.
    """

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        translate_fn: Callable[[str, str, str], str] | None = None,
        # Legacy test hook from the MyMemory prototype.
        fetch: Callable[[str], dict] | None = None,
        registry: ModelRegistry | None = None,
        model_registry: ModelRegistry | None = None,
        model_id: str | None = None,
        model: ModelDescriptor | None = None,
    ) -> None:
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._translate_fn = translate_fn
        self._fetch = fetch
        if registry is not None and model_registry is not None and registry is not model_registry:
            raise ValueError("Укажите только один реестр переводческих моделей")
        self._registry = registry or model_registry
        self._model_id = str(model_id or "").strip() or None
        if model is not None and not isinstance(model, ModelDescriptor):
            raise TypeError("model должен быть ModelDescriptor")
        if model is not None and self._model_id is not None and model.id != self._model_id:
            raise ValueError("model и model_id указывают на разные модели")
        self._model = model
        self._cache: dict[tuple[str, str, str, str], str] = {}
        self._lock = threading.Lock()
        self._engines: dict[str, tuple] = {}
        self._ct2 = None
        self._source_spm = None
        self._target_spm = None
        self._loaded_model_key: tuple[str, str] | None = None
        self.last_error = ""

    @property
    def data_dir(self) -> Path | None:
        return self._data_dir

    def set_data_dir(self, data_dir: Path | None) -> None:
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self.release()

    @property
    def registry(self) -> ModelRegistry | None:
        return self._registry

    @property
    def model_id(self) -> str | None:
        return self._model_id or (self._model.id if self._model is not None else None)

    def set_model(self, model: ModelDescriptor | None) -> None:
        if model is not None and not isinstance(model, ModelDescriptor):
            raise TypeError("model должен быть ModelDescriptor")
        self._model = model
        self._model_id = model.id if model is not None else None
        self.release()

    def pairs(self) -> tuple[TranslationPair, ...]:
        return translation_pairs(self._registry)

    def _configured_model(self) -> ModelDescriptor | None:
        if self._model is not None:
            return self._model
        if self._model_id is not None:
            if self._registry is None:
                raise ModelValidationError(
                    "Для переводчика не задан реестр пользовательских моделей",
                    code="registry_not_configured",
                )
            return self._registry.require(self._model_id)
        return None

    def _resolve_model(self, source: str, target: str) -> ModelDescriptor | None:
        configured = self._configured_model()
        if configured is not None:
            pair = (configured.source_language, configured.target_language)
            if pair != (source, target):
                raise ModelValidationError(
                    f"Модель {configured.id} не переводит {source} → {target}",
                    code="model_pair_mismatch",
                    problems=(f"Модель заявлена для {pair[0]} → {pair[1]}",),
                )
            return configured
        if (source, target) == ("en", "ru"):
            return None
        if self._registry is not None:
            custom = self._registry.resolve_pair(source, target)
            if custom is not None:
                return custom
        raise ModelValidationError(
            f"Для пары {source} → {target} нет зарегистрированной локальной модели",
            code="translation_pair_not_found",
            problems=(
                "Добавьте проверенный CTranslate2-каталог в ModelRegistry и укажите его языки",
            ),
        )

    def ready(self, pair: str | None = None) -> bool:
        if self._translate_fn is not None or self._fetch is not None:
            return True
        if pair is not None:
            return model_ready(self._data_dir, pair)
        try:
            configured = self._configured_model()
        except ModelValidationError:
            return False
        if configured is not None:
            return bool(configured.validate())
        return model_ready(self._data_dir)

    def status(self, pair: str | None = None) -> dict:
        if self._translate_fn is not None or self._fetch is not None:
            return {
                "ready": True,
                "phase": "ready",
                "message": "Тестовый переводчик",
                "pair": pair or MT_PAIR,
            }
        if pair is None:
            try:
                configured = self._configured_model()
            except ModelValidationError as exc:
                return {
                    "ready": False,
                    "phase": "invalid",
                    "code": exc.code,
                    "message": str(exc),
                }
            if configured is not None:
                report = configured.validate()
                return {
                    **report.as_dict(),
                    "phase": "ready" if report.valid else "invalid",
                    "model": configured.id,
                    "pair": configured.pair.code,
                    "message": (
                        "Пользовательская модель перевода готова"
                        if report.valid
                        else "Пользовательская модель не прошла проверку CTranslate2"
                    ),
                }
        return model_status(self._data_dir, pair)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
        self.last_error = ""

    def release(self) -> None:
        with self._lock:
            self._cache.clear()
            self._engines.clear()
            self._ct2 = None
            self._source_spm = None
            self._target_spm = None
            self._loaded_model_key = None

    def ensure(
        self,
        on_progress=None,
        cancel: threading.Event | None = None,
        pair: str | None = None,
    ) -> None:
        if pair is None:
            configured = self._configured_model()
            if configured is not None:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("подготовка пользовательской модели отменена")
                configured.validate().raise_for_error()
                return
        key = _pair_name(pair)
        if self.ready(key):
            return
        if self._data_dir is None:
            raise RuntimeError("не задан каталог для модели перевода")
        download_and_prepare(self._data_dir, pair=key, on_progress=on_progress, cancel=cancel)
        self.release()

    def translate(self, text: str, source: str, target: str) -> str:
        cleaned = " ".join(str(text or "").split())
        if not cleaned:
            return ""
        try:
            src = normalize_language_code(source)
            dst = normalize_language_code(target)
        except ModelValidationError as exc:
            self.last_error = str(exc)
            return cleaned
        if not src or not dst or src == dst:
            return cleaned
        pair_name = f"{src}-{dst}"
        descriptor: ModelDescriptor | None = None
        explicit = self._model is not None or self._model_id is not None
        if explicit or pair_name not in MT_PAIRS:
            if (
                not explicit
                and self._registry is None
                and self._model is None
                and self._model_id is None
            ):
                # Substring EN→RU is asserted by tests; RU→EN is the other built-in.
                self.last_error = "поддерживается перевод EN→RU и RU→EN"
                return cleaned
            try:
                descriptor = self._resolve_model(src, dst)
            except ModelValidationError as exc:
                self.last_error = str(exc)
                return cleaned
        chunks = _mt_chunks(cleaned)
        if len(chunks) > 1:
            return " ".join(self.translate(part, src, dst) for part in chunks)
        cache_id = descriptor.id if descriptor is not None else f"builtin-{pair_name}"
        key = (cleaned.casefold(), src, dst, cache_id)
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            self.last_error = ""
            return hit
        try:
            rendered = self._request(cleaned, src, dst, descriptor)
        except Exception as exc:  # noqa: BLE001 - surface load/decode faults
            self.last_error = str(exc) or exc.__class__.__name__
            return cleaned
        if not rendered:
            self.last_error = self.last_error or "пустой ответ переводчика"
            return cleaned
        self.last_error = ""
        with self._lock:
            self._cache[key] = rendered
        return rendered

    def _request(
        self,
        text: str,
        source: str,
        target: str,
        descriptor: ModelDescriptor | None = None,
    ) -> str:
        if self._translate_fn is not None:
            return str(self._translate_fn(text, source, target) or "").strip()
        if self._fetch is not None:
            payload = self._fetch(text)
            data = payload.get("responseData") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                raise RuntimeError("переводчик вернул неожиданный ответ")
            return str(data.get("translatedText") or "").strip()
        if descriptor is not None:
            return self._translate_custom(text, descriptor)
        return self._translate_builtin(text, f"{source}-{target}")

    def _load_builtin(self, pair: str) -> tuple:
        cached = self._engines.get(pair)
        if cached is not None:
            return cached
        if self._data_dir is None or not model_ready(self._data_dir, pair):
            raise RuntimeError("локальная модель перевода ещё не установлена")
        import ctranslate2
        import sentencepiece as spm

        source = spm.SentencePieceProcessor()
        target = spm.SentencePieceProcessor()
        if not source.Load(str(source_spm_path(self._data_dir, pair))):
            raise RuntimeError("не удалось открыть source.spm")
        if not target.Load(str(target_spm_path(self._data_dir, pair))):
            raise RuntimeError("не удалось открыть target.spm")
        engine = ctranslate2.Translator(
            str(ct2_dir(self._data_dir, pair)),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=0,
        )
        loaded = (source, target, engine)
        self._engines[pair] = loaded
        return loaded

    def _translate_builtin(self, text: str, pair: str) -> str:
        with self._lock:
            source, target, engine = self._load_builtin(pair)
            return _decode(source, target, engine, text)

    def _load_custom(self, descriptor: ModelDescriptor) -> None:
        model_key = (str(descriptor.path), descriptor.id)
        if self._ct2 is not None and self._loaded_model_key == model_key:
            return
        descriptor.validate().raise_for_error()
        model_path = descriptor.path
        source_path = descriptor.tokenizer_path("source")
        target_path = descriptor.tokenizer_path("target")
        if self._ct2 is not None:
            # Called while ``_translate_custom`` owns the lock. Clear inline
            # instead of taking the same lock again when the pair changes.
            self._cache.clear()
            self._ct2 = None
            self._source_spm = None
            self._target_spm = None
            self._loaded_model_key = None
        import ctranslate2
        import sentencepiece as spm

        source = spm.SentencePieceProcessor()
        target = spm.SentencePieceProcessor()
        if not source.Load(str(source_path)):
            raise RuntimeError("не удалось открыть source.spm")
        if not target.Load(str(target_path)):
            raise RuntimeError("не удалось открыть target.spm")
        self._source_spm = source
        self._target_spm = target
        self._ct2 = ctranslate2.Translator(
            str(model_path),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=0,
        )
        self._loaded_model_key = model_key

    def _translate_custom(self, text: str, descriptor: ModelDescriptor) -> str:
        with self._lock:
            self._load_custom(descriptor)
            source = self._source_spm
            target = self._target_spm
            engine = self._ct2
            if source is None or target is None or engine is None:
                raise RuntimeError("локальная модель перевода ещё не установлена")
            return _decode(source, target, engine, text)


def _decode(source, target, engine, text: str) -> str:
    tokens = source.encode(text, out_type=str)
    results = engine.translate_batch([tokens], beam_size=1, max_decoding_length=512)
    hypothesis = results[0].hypotheses[0] if results and results[0].hypotheses else []
    return str(target.decode(hypothesis) or "").strip()


_default = Translator()


def translate_text(text: str, source: str, target: str, *, translator: Translator | None = None) -> str:
    engine = translator or _default
    return engine.translate(text, source, target)


def apply_post_translate(
    segment: dict,
    mode: object,
    *,
    translator: Translator | None = None,
) -> dict:
    """Return a copy with text translated when the speech mode needs it."""

    pair = post_pair(mode)
    if pair is None:
        return segment
    source, target = pair
    original = str(segment.get("text") or "").strip()
    if not original:
        return segment
    rendered = translate_text(original, source, target, translator=translator)
    if rendered == original:
        return segment
    updated = {**segment, "text": rendered, "source_text": original}
    if "words" in updated:
        updated = {**updated, "words": []}
    return updated


def apply_translation(
    segment: dict,
    source: str,
    target: str,
    *,
    translator: Translator | None = None,
) -> dict:
    """Translate one segment with an explicitly selected local model pair.

    Unlike :func:`apply_post_translate`, this helper is for user-registered
    pairs and therefore does not infer a pair from a speech-mode name.
    Original text and word timings are kept only when they remain meaningful;
    translated words are not fabricated from source timings.
    """

    original = str(segment.get("text") or "").strip()
    if not original:
        return segment
    rendered = translate_text(original, source, target, translator=translator)
    if rendered == original:
        return segment
    updated = {**segment, "text": rendered, "source_text": original}
    if "words" in updated:
        updated["words"] = []
    return updated


__all__ = [
    "BUILTIN_TRANSLATION_PAIR",
    "POST_TRANSLATE",
    "SPEECH_MODE_HINTS",
    "SPEECH_MODE_LABELS",
    "SPEECH_MODE_ORDER",
    "SPEECH_MODES",
    "Translator",
    "apply_post_translate",
    "apply_translation",
    "language_task_for",
    "model_ready",
    "model_status",
    "next_speech_mode",
    "needs_post_translate",
    "normalize_speech_mode",
    "post_pair",
    "speech_mode_from_language_task",
    "speech_mode_hint",
    "speech_mode_label",
    "supported_translation_pairs",
    "translate_text",
    "translation_pairs",
]
