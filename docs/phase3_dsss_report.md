# Phase 3 (часть): `wifi_dsss.py` — 802.11b DSSS 1 Мбит/с

**Дата:** 29.12.2026.

## Что сделано

- Новый модуль `wifi_dsss.py`: приём 802.11b **1 Мбит/с DBPSK, long preamble** на 20 MSPS IQ:
  - Barker-11, чип-рейт 11 Мчип/с, символ 1 Мбит/с;
  - поиск long preamble: 128 sync + SFD `0xF3A0` (на воздухе LSB-first);
  - распределённый скремблер `x^7 + x^4 + 1` (самосинхронизирующийся);
  - PLCP-заголовок 48 бит: SIGNAL (`0x0A`), SERVICE, LENGTH (мкс), CRC-16 (`0x8408`, init/fin 0xFFFF);
  - PSDU `LENGTH/8` байт + проверка FCS (CRC-32);
  - поиск burst'ов по энергии, timing-поиск по 4 лучшим фазам, carrier recovery через квадрат символов, перебор инверсии;
  - вывод — словарь в том же формате, что у OFDM-кадров (`rate_mbps=1.0`, `modulation="dsss_dbpsk"`, `length_bytes`, `mpdu_bytes`, `duration_us`, `fcs_ok`, `psdu`, `t_capture_s`).
- CLI: `python wifi_dsss.py recordings\<file> --fs 20e6 [--verbose]`.
- Ограничения: только 1 Мбит/с long preamble; 2/5.5/11 Мбит/с (CCK/DQPSK), short preamble и PBCC не поддерживаются.

## Проверка на реальной записи телефона (2.4 ГГц, ch6, 2437 МГц)

Файл: `recordings/air_20261229/air_phone2024_2437MHz_20msps.cf32` (2 с, 20 MSPS, gain 30).
Результат `wifi_dsss.dsss_scan`: **37 кадров с валидным FCS** из 45 burst-сегментов (decode ratio 0.82), время 6.7 с.

- Типы кадров: beacon `0x0080` — 21, data `0x4208` — 6, ACK `0x00d4` — 4, `0x0050` — 4, `0x6208` — 2.
- Beacon: длина 366 байт, SSID **`<SSID-A>`**, BSSID **`02:00:00:00:01:02`**, интервал ~70–100 мс; второй BSSID `02:00:00:00:01:15` (2 beacon'а, SSID пустой/скрытый).
- `duration_us = 192 + LENGTH`; для 366-байтового beacon LENGTH = 2928 мкс → 3120 мкс.

## Значение

- Закрыт слепой угол 2.4 ГГц: idle-beacon'ы и Wi-Fi Remote ID Beacon (если он на 1 Мбит/с) теперь декодируются.
- MAC-парсер (Phase 1) сможет обрабатывать `psdu` DSSS-кадров без изменений.
- Для 5-ГГц гейта по-прежнему нужен 5-ГГц AP/hotspot: DSSS относится только к 2.4 ГГц.

## Что дальше

- Интегрировать `dsss_scan` в общий `scan_stream`/`analyze_traffic` (сейчас отдельный вызов), добавить `blind_spots` обновление (`dsss_1m_ok`, `cck_2_5_11_not_decoded`).
- Добавить синтетический тест DSSS в `tests/` (планируется).
- 5-ГГц гейт: переключить телефонный hotspot на 5 ГГц или включить 5-ГГц радиомодуль роутера.
