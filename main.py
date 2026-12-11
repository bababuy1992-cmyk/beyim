import sys
import os
import time
from typing import Optional

import config
import audio_capture
from screen_capture import get_open_windows, WindowInfo
from ai_client import GeminiAgentClient
from agent import BrowserAgent

BANNER = r"""
===================================================================
       ____  ___   ____                                          
      / __ )/   | / __ \___  __  ______ ___                      
     / __  / /| |/ /_/ / _ \/ / / / __ __ \                     
    / /_/ / ___ / _, _/  __/ /_/ / / / / / /                     
   /_____/_/  |/_/ |_|\___/\__, /_/ /_/ /_/                      
                          /____/                                 
      AI Browser & GUI Agent (Powered by Gemini Vision)          
===================================================================
"""

def prompt_api_key():
    """Запрашивает API ключ у пользователя, если он не задан в .env."""
    if config.is_express_backend():
        key = config.EXPRESS_API_KEY
        if not key:
            print("\n[!] Выбран GEMINI_BACKEND=express, но не задан API-ключ.")
            print("    Google Cloud Console → Express Mode → APIs & Services → Credentials")
            print("    Скопируйте ключ и укажите в .env: EXPRESS_API_KEY=ваш_ключ\n")
            key = input("Введите ваш Google Cloud API Key (Express Mode): ").strip()
            if not key:
                print("[X] Ключ не введен. Завершение работы.")
                sys.exit(1)
            config.save_api_key(key)
            config.EXPRESS_API_KEY = key
            print("[+] Ключ сохранен в .env!\n")
        print("\n[+] Backend: Vertex AI Express Mode (API-ключ, без billing и project ID)")
        return key

    if config.is_vertex_backend():
        if not config.GOOGLE_CLOUD_PROJECT:
            print("\n[X] Выбран GEMINI_BACKEND=vertex, но не задан GOOGLE_CLOUD_PROJECT.")
            print("    Укажите ID проекта Google Cloud в .env и выполните:")
            print("    gcloud auth application-default login\n")
            sys.exit(1)
        print(
            f"\n[+] Backend: Vertex AI | проект: {config.GOOGLE_CLOUD_PROJECT} "
            f"| регион: {config.GOOGLE_CLOUD_LOCATION}"
        )
        return ""

    if config.GEMINI_API_KEY:
        return config.GEMINI_API_KEY

    print("\n[!] Вы не задали ключ GEMINI_API_KEY.")
    print("Получить бесплатный ключ можно здесь: https://aistudio.google.com/\n")
    key = input("Введите ваш Gemini API Key: ").strip()
    if not key:
        print("[X] Ключ не введен. Завершение работы.")
        sys.exit(1)

    config.save_api_key(key)
    print("[+] Ключ успешно сохранен в .env!\n")
    return key

def select_target_window() -> Optional[int]:
    """Предлагает пользователю выбрать одно окно браузера или весь экран."""
    print("\n--- Выбор цели для управления ---")
    windows = get_open_windows()

    print("[0] ВЕСЬ ЭКРАН (или если нужного активного окна нет)")
    if windows:
        for idx, win in enumerate(windows, start=1):
            short_title = win.title[:60] + "..." if len(win.title) > 60 else win.title
            print(f"[{idx}] {short_title} ({win.width}x{win.height})")
    else:
        print("  (Активных окон браузера не найдено, будет использован весь экран)")

    while True:
        choice = input("\nВыберите номер окна [по умолчанию 0]: ").strip()
        if not choice or choice == "0":
            return None
        if choice.isdigit():
            val = int(choice)
            if 1 <= val <= len(windows):
                selected = windows[val - 1]
                print(f"[+] Выбрано окно: {selected.title}")
                return selected.hwnd
        print("[!] Неверный ввод, введите число из списка.")

def select_mode() -> bool:
    """Выбор между пошаговым подтверждением и полной автономией."""
    print("\n--- Тип исполнения действий ---")
    print("[1] Полный автомат (ИИ сам пишет, кликает, скроллит)")
    print("[2] Пошаговый режим (программа показывает, что хочет сделать, и ждет нажатия Enter)")
    choice = input("Выберите режим [1/2, по умолчанию 1]: ").strip()
    if choice == "2":
        return True
    return False

def main():
    print(BANNER)

    api_key = prompt_api_key()
    target_hwnd = select_target_window()

    try:
        ai_client = GeminiAgentClient(
            api_key=api_key,
            model_name=config.GEMINI_MODEL,
            backend=config.GEMINI_BACKEND,
            project=config.GOOGLE_CLOUD_PROJECT,
            location=config.GOOGLE_CLOUD_LOCATION,
        )
    except Exception as e:
        print(f"[X] Ошибка создания клиента Gemini: {e}")
        return

    print(f"[*] Модель: {config.GEMINI_MODEL} | {ai_client.describe_backend()}")
    ok, connection_message = ai_client.test_connection()
    if ok:
        print(f"[+] {connection_message}")
    else:
        print(f"[!] {connection_message}")
        if "429" in connection_message:
            print("[*] Продолжаю запуск: агент сам подождёт и повторит запрос.")
        else:
            return

    print("\n--- Постановка задачи ---")
    goal = input("Что нужно сделать? (Нажмите Enter, чтобы продиктовать голосом): ").strip()
    
    while not goal:
        wav_data = audio_capture.record_microphone(duration=6.0)
        if wav_data:
            wav_bytes, _ = wav_data
            print("[*] Распознавание...")
            goal = ai_client.transcribe_audio(wav_bytes)
            if goal:
                print(f"[+] Распознано (голос): {goal}")
                break
        
        if not goal:
            goal = input("Пожалуйста, введите задачу (или нажмите Enter для записи): ").strip()

    confirm = select_mode()

    agent = BrowserAgent(
        ai_client=ai_client,
        target_hwnd=target_hwnd,
        confirm_actions=confirm,
        step_delay=config.STEP_DELAY,
        max_steps=config.MAX_STEPS,
        save_screenshots=config.SAVE_SCREENSHOTS
    )

    if audio_capture.is_audio_available():
        print("[+] Звук будет слышен (WASAPI Loopback): ВКЛЮЧЕН (бот слышит воспроизводимый звук)")
    else:
        print("[!] Звук будет слышен: системный звук не найден")

    print("\n[i] ВНИМАНИЕ, ПОКА ИИ РАБОТАЕТ:")
    print("    - Нажмите [F8] или [Pause]: чтобы в любой момент прервать его ход")
    print("      и взять на себя управление, или отменить выполнение!")
    print("    - Нажатие [Ctrl+C]: экстренно завершит бота и вернет контроль.")
    print("    - Аварийный Fail-Safe: резко переведите мышь в верхний левый угол (0, 0).\n")
    print("Запуск через 3 секунды... Переключитесь на нужное окно, если требуется.")
    for i in range(3, 0, -1):
        print(f"{i}...")
        time.sleep(1)

    try:
        agent.run(goal)
    except KeyboardInterrupt:
        print("\n[!] Работа принудительно остановлена (Ctrl+C).")
    except Exception as e:
        print(f"\n[X] Непредвиденная ошибка: {e}")

if __name__ == "__main__":
    main()
