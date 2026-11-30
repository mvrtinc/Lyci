# Realtime-режим Люси

Проактивный помощник реального времени: Люси видит активное окно, слышит
пользователя постоянно и может быть перебита голосом в любой момент.

## Как включить

1. Установить зависимости:

   ```powershell
   pip install -r requirements.txt
   ```

2. В `config.json` включить режим (или поставить галочку в настройках —
   «Режим реального времени»):

   ```json
   {
     "realtime_enabled": true,
     "realtime_vision_enabled": true,
     "realtime_ocr_enabled": true,
     "realtime_vlm_enabled": false
   }
   ```

3. Перезапустить Люси. Старый голосовой цикл при этом не запускается:
   микрофоном владеет только `AudioManager`.

Проверка без GUI:

```powershell
cd lyci_assistant
python -m realtime.main
```

## Архитектура

```mermaid
flowchart LR
    subgraph GUI["Qt-поток"]
        W[DesktopPetWindow]
        W -->|monitor_pause_changed| CTX
    end

    subgraph RT["Поток realtime-loop (asyncio)"]
        V[VisionManager]
        C[ContextManager]
        P[ReplyPipeline]
        R[RealtimeService]
    end

    subgraph MIC["VAD-поток"]
        A[AudioManager]
    end

    subgraph OCRPOOL["lucy-ocr (1 поток)"]
        O[Windows OCR / RapidOCR]
    end

    V -->|capture в to_thread| C
    V -->|OCR-задача| O
    O -->|текст кадра| V
    C -->|prompt_block| P
    A -->|utterance| P
    A -->|barge_in: epoch++, tts.stop| C
    P -->|generate_reply в to_thread| P
    P -->|speak_async| T[TTSEngine]
    T -->|stop ≤ 20 мс| A
    R --> V
    R --> A
```

```mermaid
sequenceDiagram
    participant U as Пользователь
    participant A as AudioManager (VAD)
    participant C as ContextManager
    participant P as ReplyPipeline
    participant T as TTS

    P->>T: speak_async(ответ)
    C->>C: speaking = true
    U->>A: говорит поверх Люси
    A->>A: 3 кадра речи подряд (~96 мс)
    A->>C: bump_epoch(), speaking = false
    A->>T: stop() (pygame stop)
    A->>P: фраза продолжает записываться
    P->>P: старый epoch → ответ не озвучивается
    A->>P: utterance после паузы 600 мс
    P->>T: новый ответ
```

### Проактивные сообщения

Фоновые сообщения OODA (утро, дайджест, напоминания) озвучиваются через тот же
`ReplyPipeline`: если Люси уже отвечает или говорит, сообщение остаётся в
уведомлении трея и в логе, но не перебивает диалог.

### Почему не блокируется GUI

- Qt-поток только принимает сигналы; весь asyncio живёт в `realtime-loop`.
- Захват экрана, OCR и `generate_reply` выполняются в отдельных потоках.
- OCR — один воркер с backpressure: новый кадр не ставится, пока
  распознаётся предыдущий, поэтому очередь не растёт.
- Аудио-колбэк PortAudio только копирует кадр в очередь.
- Barge-in останавливает звук прямо из VAD-потока, не дожидаясь
  планировщика asyncio.

## Настройки

| Ключ | По умолчанию | Смысл |
| --- | --- | --- |
| `realtime_enabled` | `false` | Включить режим реального времени |
| `realtime_vision_enabled` | `true` | Мониторинг активного окна |
| `realtime_ocr_enabled` | `true` | Локальный OCR (без облака) |
| `realtime_vlm_enabled` | `false` | Описание скриншота через VLM (изображения уходят в API) |
| `realtime_vision_interval_active` | `0.9` | Интервал кадров при активности, с |
| `realtime_vision_interval_idle` | `2.0` | Интервал кадров при простое, с |
| `realtime_barge_in_ms` | `96` | Устойчивая речь до перебивания (3 кадра × 32 мс) |
| `realtime_end_silence_ms` | `600` | Пауза, завершающая фразу |
| `realtime_barge_in_min_rms` | `0.012` | Порог громкости для barge-in |
| `realtime_audio_device` | `""` | Имя или индекс микрофона (`sounddevice`) |

## Производительность

- Захватывается только активное окно; fallback — весь монитор.
- Для хеша и VLM кадр уменьшается до 800 px, а OCR получает исходное
  разрешение: Windows OCR теряет мелкий текст после сильного сжатия.
- Основной OCR — `Windows.Media.Ocr` (русский язык, ~0.3 с на кадр),
  fallback — RapidOCR (кроссплатформенный, кириллицу читает хуже).
- OCR запускается только при заметном изменении кадра (dHash, порог 24 бита).
- Если OCR медленный (> 5 с на кадр, например RapidOCR), интервал
  автоматически растёт до 20 с, а окно и процесс продолжают обновляться
  чаще.
- При бездействии > 30 с интервал кадров увеличивается.
- Пункт трея «Пауза мониторинга экрана» полностью останавливает захват
  (микрофон и barge-in продолжают работать).
- Для слабых машин: `realtime_ocr_enabled: false` — останутся заголовок окна,
  имя процесса и (опционально) VLM.

## Проверка barge-in

1. Надеть наушники: динамики дают эхо собственного TTS и ложные срабатывания.
2. Задать длинный ответ (например, «расскажи подробно про векторные базы»).
3. Перебить Люси на 1.5, 5 и 15 секунде ответа.
4. Ожидаемо: звук обрывается практически сразу, Люси замолкает и слушает;
   повторять фразу не нужно — она уже записывается.
5. В логе искать строку:

   ```text
   barge_in latency_ms=...
   ```

   Это время от решения VAD до остановки `pygame.mixer`. Цель — ≤ 200 мс.

Если перебивание не срабатывает:

- проверьте `realtime_audio_device` и уровень микрофона;
- уменьшите `realtime_barge_in_min_rms` (например, до `0.008`);
- уменьшите `realtime_barge_in_ms` до `64` (2 кадра) — быстрее, но выше риск
  ложных срабатываний от шума.

## Тесты

```powershell
cd lyci_assistant
python -m pytest -q tests/test_realtime.py
```

Покрыто: контекст и его устаревание, dHash, barge-in из VAD-потока,
отбрасывание устаревших ответов после перебивания, команда выхода.
