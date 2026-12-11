import io
import json
import re
import time
from typing import Optional, List, Dict, Any, Literal, Tuple
from PIL import Image
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

import config

RATE_LIMIT_MARKERS = ("429", "resource_exhausted", "quota", "rate limit", "rate_limit")


def is_rate_limit_error(error) -> bool:
    """True для 429 / RESOURCE_EXHAUSTED (лимит запросов или квоты)."""
    text = str(error).lower()
    return any(marker in text for marker in RATE_LIMIT_MARKERS)


def retry_delay_seconds(error, default: Optional[float] = None) -> Optional[float]:
    """Достаёт retryDelay (например "37s") из ответа Google API."""
    text = str(error)
    match = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", text)
    if not match:
        match = re.search(r"['\"]retryDelay['\"]\s*:\s*['\"](\d+(?:\.\d+)?)s", text)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            pass
    return default

class ActionDecision(BaseModel):
    thought: str = Field(
        description="Скриншотты және экран күйін талдау, келесі әрекетті таңдау себебі. Подробный анализ скриншота и обоснование выбора следующего действия."
    )
    action: Literal[
        "click", "double_click", "right_click", "type", "press", "scroll", "wait", "listen", "done", "fail"
    ] = Field(
        description="Экранда орындалатын әрекет түрі / Тип действия для выполнения на экране."
    )
    x: Optional[int] = Field(
        default=None,
        description="Нормализацияланған X координатасы 0-ден 1000-ға дейін (0 - сол жақ, 1000 - оң жақ)."
    )
    y: Optional[int] = Field(
        default=None,
        description="Нормализацияланған Y координатасы 0-ден 1000-ға дейін (0 - жоғарғы жиек, 1000 - төменгі жиек)."
    )
    text: Optional[str] = Field(
        default=None,
        description="Енгізілетін мәтін (action == 'type' кезінде)."
    )
    key: Optional[str] = Field(
        default=None,
        description="Басылатын перне аты: enter, tab, escape, backspace, space, pageup, pagedown және т.б."
    )
    amount: Optional[int] = Field(
        default=None,
        description="Скролл мәні: төменге жылжу үшін теріс сан (-500), жоғарыға оң сан (+500)."
    )
    duration: Optional[float] = Field(
        default=None,
        description="Дыбысты тыңдау ұзақтығы секундпен (action == 'listen' кезінде, мысалы 3.0, 5.0, 10.0)."
    )
    message: Optional[str] = Field(
        default=None,
        description="Пайдаланушыға арналған қысқаша түсінікті сипаттама (тапсырма берілген тілде: қазақша немесе орысша)."
    )

SYSTEM_PROMPT = """Ты — интеллектуальный агент управления браузером и графическим интерфейсом компьютера (Computer Use Agent).
Сен — компьютер интерфейсі мен браузерді басқаратын дербес зияткерлік агентсің.

Твоя цель: выполнить поставленную пользователем задачу, шаг за шагом анализируя скриншоты экрана/окна браузера и выдавая команды для управления мышью и клавиатурой.
Жауапты, ойлауды (thought) және хабарламаны (message) пайдаланушы тапсырманы қай тілде (қазақша, орысша немесе ағылшынша) жазса, сол тілде ұсын!

КООРДИНАТНАЯ СЕТКА / КООРДИНАТАЛЫҚ ТОР:
- Координаты нормализованы в диапазоне от 0 до 1000 для осей X и Y.
- (x=0, y=0) — верхний левый угол окна/скриншота.
- (x=1000, y=1000) — нижний правый угол окна/скриншота.
- Всегда выбирай координаты (x, y) ТОЧНО В ЦЕНТРЕ нужной кнопки, ссылки, иконки или поля ввода.

ПРАВИЛА И СТРАТЕГИЯ / НЕГІЗГІ ЕРЕЖЕЛЕР:

1. АЙРЫҚША МАҢЫЗДЫ: БРАУЗЕРДІҢ МЕКЕНЖАЙ ЖОЛЫ (URL BAR / OMNIBOX) МЕН САЙТТЫҢ ІШКІ ІЗДЕУІН ШАТАСТЫРМА!
   - КРИТИЧЕСКИ ВАЖНОЕ ПРАВИЛО: НЕ ПУТАЙ АДРЕСНУЮ СТРОКУ БРАУЗЕРА И ВНУТРЕННИЙ ПОИСК САЙТА!
   - Егер сен сайтқа кіріп қойған болсаң (мысалы, YouTube, Wikipedia, маркетплейс немесе кез келген басқа портал):
     ЕШҚАШАН іздеу сөзін браузердің ең үстіндегі мекенжай жолағына (URL / Omnibox: "https://...", әдетте y < 80) жазба!
     Мекенжай жолағына сұраныс жазсаң, браузер сайтты тастап, Google/Яндекс/Bing іздеу парақшасына өтіп кетеді.
   - YouTube-те іздеу: Строка поиска YouTube орналасқан жері — веб-беттің жоғарғы ортасында (y шамамен 90-130 аралығында), оң жағында лупа 🔍 белгісі бар.
     Әрдайым ДӘЛ ОСЫ YouTube-тің ішкі іздеу өрісін (y ≈ 105, x ≈ 480-550) басып, мәтінді сол жерге енгіз!
   - Бұл ереже барлық сайттарға қатысты: сайт ішіндегі контентті іздеу үшін тек сайттың өзінің іздеу өрісін қолдан.

2. Для ввода текста (`type`):
   - ВСЕГДА указывай координаты `x, y` поля ввода прямо в действии `type`, либо предварительно выполни `click` по полю ввода, чтобы установить текстовый курсор! Не пытайся вводить текст вслепую.
   - Если после ввода нужно отправить форму или начать поиск — нажми клавишу Enter (`press`, key="enter") или кликни по кнопке с иконкой лупы 🔍.

3. Для прокрутки страницы, если нужный контент находится ниже:
   - Используй `action: "scroll"` с `amount: -500` (отрицательное число скроллит вниз).

4. Если страница еще загружается или открывается модальное окно:
   - Используй `action: "wait"` с нужным временем ожидания (1-3 секунды).

5. Для воспроизведения медиа / прослушивания звука (`listen`):
   - Если пользователь попросил включить песню, видео или музыку:
     a) Введи название песни в поисковую строку САЙТА (YouTube).
     b) Нажми Enter или кнопку поиска.
     c) На странице результатов КЛИКНИ ПО ПЕРВОМУ ПОДХОДЯЩЕМУ ВИДЕО (превью или названию), чтобы началось воспроизведение!
     d) Убедись, что воспроизведение началось, после чего заверши задачу (`done`).

6. Когда цель пользователя ПОЛНОСТЬЮ достигнута:
   - Выдай `action: "done"` и в `message` опиши итог работы (мысалы: "YouTube-те сұралған ән табылып, қосылды!").

7. Если возникла неустранимая ошибка или задачу невозможно выполнить:
   - Выдай `action: "fail"` с описанием причины.

8. Не повторяй одно и то же действие, если после прошлого шага страница не изменилась — попробуй альтернативный способ (другую кнопку, скролл или поиск).

9. СМЕНА НАПРАВЛЕНИЯ ПОЛЬЗОВАТЕЛЕМ (`redirect`):
   - Если пользователь прервал работу и задал новую инструкцию:
     Мгновенно переключись на новую цель! Оцени текущий скриншот и начни выполнять шаги для достижения обновленной задачи.
"""

class GeminiAgentClient:
    def __init__(
        self,
        api_key: str = "",
        model_name: str = "gemini-2.5-flash",
        backend: Optional[str] = None,
        project: Optional[str] = None,
        location: Optional[str] = None,
    ):
        self.api_key = (api_key or "").strip()
        self.model_name = model_name.strip() or "gemini-2.5-flash"

        if config.is_express_backend(backend):
            self.backend = "express"
        elif config.is_vertex_backend(backend):
            self.backend = "vertex"
        else:
            self.backend = "studio"

        project_value = config.GOOGLE_CLOUD_PROJECT if project is None else project
        location_value = config.GOOGLE_CLOUD_LOCATION if location is None else location
        self.project = (project_value or "").strip()
        self.location = (location_value or "global").strip() or "global"

        # Минимальный интервал между запросами (сек) — защита от лимитов express-режима.
        self.min_request_interval = float(getattr(config, "MIN_REQUEST_INTERVAL", 0.0) or 0.0)
        self._last_request_at = 0.0
        # Модели, на которые переключаемся при устойчивом 429.
        self.fallback_models: List[str] = [
            name for name in (getattr(config, "FALLBACK_MODELS", []) or [])
            if name and name != self.model_name
        ]

        if self.backend == "express":
            # Vertex AI Express Mode: a Google Cloud API key is enough.
            # No project ID, no billing, no gcloud / ADC needed.
            if not self.api_key:
                raise ValueError(
                    "EXPRESS_API_KEY / GEMINI_API_KEY is not set. "
                    "Скопируйте API-ключ из Google Cloud Console (Express Mode) "
                    "и укажите его в .env как EXPRESS_API_KEY=..."
                )
            self.client = genai.Client(vertexai=True, api_key=self.api_key)
        elif self.backend == "vertex":
            if not self.project:
                raise ValueError(
                    "GOOGLE_CLOUD_PROJECT is not set. "
                    "Укажите ID проекта Google Cloud в .env (GOOGLE_CLOUD_PROJECT=...)."
                )
            # Vertex AI / Gemini Enterprise uses Application Default Credentials
            # (gcloud auth application-default login) instead of an AI Studio API key.
            self.client = genai.Client(
                enterprise=True,
                project=self.project,
                location=self.location,
            )
        else:
            if not self.api_key:
                raise ValueError(
                    "GEMINI_API_KEY is not set. "
                    "Для AI Studio укажите API ключ в .env, либо включите "
                    "GEMINI_BACKEND=express (ключ Google Cloud) или GEMINI_BACKEND=vertex."
                )
            self.client = genai.Client(api_key=self.api_key)

    def _temperature(self) -> float:
        """Gemini 3+ recommends the default temperature (1.0); low values can cause loops."""
        name = self.model_name.lower()
        if "gemini-3" in name or "gemini-4" in name:
            return 1.0
        return 0.2

    def _throttle(self):
        """Держит минимальный интервал между запросами к API."""
        interval = self.min_request_interval
        if interval <= 0:
            return
        wait = self._last_request_at + interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request_at = time.monotonic()

    def _call_model(self, contents, gen_config=None):
        """Единая точка вызова модели: троттлинг + учёт интервала."""
        self._throttle()
        kwargs = {"model": self.model_name, "contents": contents}
        if gen_config is not None:
            kwargs["config"] = gen_config
        try:
            return self.client.models.generate_content(**kwargs)
        finally:
            self._last_request_at = time.monotonic()

    def switch_model(self, model_name: str) -> bool:
        """Переключает модель (используется как fallback при 429)."""
        name = (model_name or "").strip()
        if not name or name == self.model_name:
            return False
        self.model_name = name
        return True

    def describe_backend(self) -> str:
        if self.backend == "express":
            return "Vertex AI Express Mode (API key)"
        if self.backend == "vertex":
            return f"Vertex AI ({self.project}, {self.location})"
        return "Google AI Studio"

    def test_connection(self) -> Tuple[bool, str]:
        """
        API кілтінің жарамдылығын және Gemini байланысын тексереді.
        При 429 автоматически пробует fallback-модели.
        """
        def probe():
            return self._call_model("Ping. Respond with single word: OK")

        try:
            response = probe()
            if response and response.text:
                return True, "Байланыс сәтті орнатылды! / Связь успешно установлена!"
            return False, "Бос жауап қайтарылды / Получен пустой ответ"
        except Exception as e:
            err = str(e)
            if is_rate_limit_error(e) and self.fallback_models:
                original = self.model_name
                for name in list(self.fallback_models):
                    if not self.switch_model(name):
                        continue
                    try:
                        response = probe()
                        if response and response.text:
                            return True, (
                                f"Связь установлена: модель {name}. "
                                f"{original} сейчас в лимите (429)."
                            )
                    except Exception as inner:
                        if not is_rate_limit_error(inner):
                            err = str(inner)
                            break
                else:
                    return False, (
                        "Все доступные модели уперлись в лимит (429 RESOURCE_EXHAUSTED). "
                        "У express-тарифа квоты динамические: подождите пару минут, "
                        "увеличьте MIN_REQUEST_INTERVAL или включите billing."
                    )
            if "API_KEY_SERVICE_BLOCKED" in err:
                return False, (
                    "Ключ AI Studio заблокирован для generativelanguage.googleapis.com (403). "
                    "Включите API в проекте ключа, либо используйте GEMINI_BACKEND=express "
                    "с ключом из Google Cloud Console (Express Mode)."
                )
            if "API_KEY_INVALID" in err or "API key not valid" in err:
                return False, (
                    "API кілті қате немесе жарамсыз (API_KEY_INVALID). "
                    "Для express-режима нужен ключ из Google Cloud Console → "
                    "APIs & Services → Credentials, а не ключ AI Studio."
                )
            if (
                "Could not automatically determine credentials" in err
                or "default credentials" in err.lower()
                or "DefaultCredentialsError" in err
            ):
                return False, (
                    "Не найдены учётные данные Google Cloud. Выполните: "
                    "gcloud auth application-default login "
                    "(или переключитесь на GEMINI_BACKEND=express с API-ключом)."
                )
            if "RESOURCE_EXHAUSTED" in err or "429" in err:
                return False, (
                    "Лимит запросов исчерпан (429 / Quota Exceeded). "
                    "Подождите минуту или смените модель."
                )
            if "SERVICE_DISABLED" in err:
                return False, (
                    "API не включён в проекте (403 SERVICE_DISABLED). "
                    "Включите aiplatform.googleapis.com или используйте express-ключ."
                )
            if "PERMISSION_DENIED" in err or "403" in err:
                if self.backend == "express":
                    return False, (
                        "Нет доступа (403 PERMISSION_DENIED) в Express Mode. "
                        "Проверьте, что ключ создан в проекте Express Mode и модель "
                        f"'{self.model_name}' входит в список доступных."
                    )
                return False, (
                    "Нет доступа (403 PERMISSION_DENIED). Проверьте, что включён API "
                    "aiplatform.googleapis.com и выдана роль roles/aiplatform.user."
                )
            if "NOT_FOUND" in err or "404" in err:
                hint = (
                    "Express Mode поддерживает только: gemini-3.1-pro-preview, "
                    "gemini-3-flash-preview, gemini-2.5-pro, gemini-2.5-flash, "
                    "gemini-2.5-flash-lite, gemini-3-pro-image, gemini-3.1-flash-image."
                ) if self.backend == "express" else (
                    "Для gemini-3.1-pro-preview укажите GOOGLE_CLOUD_LOCATION=global."
                )
                return False, (
                    f"Модель '{self.model_name}' не найдена в {self.describe_backend()}. " + hint
                )
            if "400" in err:
                return False, "API кілті қате немесе жарамсыз (API_KEY_INVALID)."
            return False, f"Қате: {err}"

    def transcribe_audio(self, wav_bytes: bytes) -> str:
        """Переводит голос в текст через Gemini API."""
        try:
            audio_part = types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")
            response = self._call_model(
                [audio_part, "Transcribe this audio precisely in Kazakh, Russian or the spoken language. Return ONLY the transcribed text, without any formatting or extra words."]
            )
            return response.text.strip() if response.text else ""
        except Exception as e:
            print(f"[!] Ошибка распознавания речи: {e}")
            return ""

    def _image_to_part(self, image: Image.Image) -> types.Part:
        """Конвертирует PIL изображение в JPEG Part для Gemini API."""
        buffer = io.BytesIO()
        if image.mode != "RGB":
            image = image.convert("RGB")
        image.save(buffer, format="JPEG", quality=85)
        image_bytes = buffer.getvalue()
        return types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")

    def decide_next_action(
        self,
        goal: str,
        current_image: Image.Image,
        history: List[Dict[str, Any]],
        step_number: int
    ) -> ActionDecision:
        """
        Отправляет скриншот и контекст задачи в Gemini API и возвращает структурированное решение.
        """
        img_part = self._image_to_part(current_image)

        history_text = "Алдыңғы әрекеттер жоқ (алғашқы қадам) / Предыдущих действий нет."
        if history:
            items = []
            for h in history[-5:]:
                step_idx = h.get("step", "?")
                act = h.get("action", "")
                detail = h.get("detail", "")
                thought_prev = h.get("thought", "")
                items.append(f"Қадам {step_idx}: Әрекет '{act}' ({detail}). Ой: {thought_prev}")
            history_text = "\n".join(items)

        user_prompt = f"""ПАЙДАЛАНУШЫ ТАПСЫРМАСЫ / ЗАДАЧА ПОЛЬЗОВАТЕЛЯ:
{goal}

АҒЫМДАҒЫ ҚАДАМ / ТЕКУЩИЙ ШАГ: #{step_number}

СОҢҒЫ ОРЫНДАЛҒАН ҚАДАМДАР ТАРИХЫ / ИСТОРИЯ ШАГОВ:
{history_text}

Қоса берілген скриншотты мұқият талдап, мақсатқа жету үшін БІР келесі әрекетті таңда.
ЕСКЕРТУ: Егер сайт ашық болса (мысалы, YouTube), іздеу сөзін браузердің мекенжай жолағына ЕМЕС, сайттың өзінің ішкі іздеу жолағына енгіз!
Жауапты қатаң түрде JSON пішімінде берілген схема бойынша қайтар.
"""

        gen_config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=self._temperature(),
            response_mime_type="application/json",
            response_schema=ActionDecision
        )

        try:
            response = self._call_model([img_part, user_prompt], gen_config)

            if hasattr(response, "parsed") and isinstance(response.parsed, ActionDecision):
                return response.parsed

            response_text = response.text or ""
            return ActionDecision.model_validate_json(response_text)

        except Exception as e:
            try:
                raw_text = getattr(response, "text", "")
                match = re.search(r"\{.*\}", raw_text, re.DOTALL)
                if match:
                    data = json.loads(match.group(0))
                    return ActionDecision(**data)
            except Exception:
                pass
            raise RuntimeError(f"Gemini Vision API қатесі: {e}")

    def analyze_audio(self, audio_bytes: bytes, goal_context: str) -> str:
        """
        Отправляет аудиозапись из браузера/сайта в Gemini для расшифровки речи или анализа звукового контента.
        """
        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type="audio/wav")
        prompt = f"""Ниже прикреплена аудиозапись, перехваченная с вкладки сайта/браузера во время выполнения задачи:
ТАПСЫРМА КОНТЕКСТІ / КОНТЕКСТ ЗАДАЧИ: {goal_context}

Тапсырма:
1. Егер жазбада адам дауысы не сөздер болса — мәтінін дәл жазып бер.
2. Егер дауыс болмаса — дыбыс сипатын түсіндір (музыка, дыбыстық белгі, тыныштық).
3. Агентке келесі қадамды орындауға қажетті ақпаратты шығар."""

        try:
            response = self._call_model([audio_part, prompt])
            return response.text.strip() if response.text else "Аудиозапись пуста или не содержит распознаваемого звука."
        except Exception as e:
            return f"Аудио талдау сәтсіз аяқталды: {e}"
