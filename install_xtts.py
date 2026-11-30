# ============================================================
# Установка модели XTTS v2 в папку проекта
# Запуск: python install_xtts.py
# ============================================================

import os
import sys

from xtts_download import download_xtts_files

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(BASE_DIR, "models", "xtts_v2")


def is_installed() -> bool:
    return (
        os.path.isfile(os.path.join(MODEL_DIR, "model.pth"))
        and os.path.isfile(os.path.join(MODEL_DIR, "config.json"))
    )


def download():
    print("=" * 50)
    print("  Установка XTTS v2 (~1.8 ГБ)")
    print("=" * 50)
    print(f"Папка: {MODEL_DIR}\n")

    if is_installed():
        print("Модель уже установлена!")
        return True

    print("Скачивание... (~1.8 ГБ, нужен интернет)\n")

    try:
        download_xtts_files(MODEL_DIR)
    except Exception as error:
        print(f"\nОшибка скачивания: {error}")
        print("\nЕсли ошибка про proxy/socks — отключите VPN/прокси и повторите.")
        print("Или скачайте вручную с https://huggingface.co/coqui/XTTS-v2")
        print(f"и положите файлы в: {MODEL_DIR}")
        return False

    if not is_installed():
        print("\nОшибка: model.pth / config.json не найдены после скачивания.")
        return False

    print("\n✓ Модель скачана!")
    return True


def test_load():
    print("\nПроверка загрузки в память (1–5 мин на CPU)...")
    try:
        import torch
        from xtts_engine import create_xtts_from_dir

        device = "cuda" if torch.cuda.is_available() else "cpu"
        print(f"Устройство: {device}")

        create_xtts_from_dir(MODEL_DIR)
        print("✓ Модель загружена в память — всё работает!")
        return True
    except Exception as error:
        print(f"Ошибка загрузки: {error}")
        return False


def main():
    if not download():
        sys.exit(1)

    answer = input("\nПроверить загрузку в память? (y/n): ").strip().lower()
    if answer in ("y", "yes", "д", "да"):
        if not test_load():
            sys.exit(1)

    print("\n" + "=" * 50)
    print("  Готово! Запустите: python assistant_gui.py")
    print("=" * 50)


if __name__ == "__main__":
    main()
