# BLE Remote ID на SDR (этап B) — реализация и офлайн-проверка

**Дата:** 29.12.2026. **Статус:** код и тесты готовы (офлайн, SDR не использовался — занят соседним окном).

## Что сделано

| Файл | Назначение |
|---|---|
| `ble_remoteid.py` | приём BLE legacy advertising (1 Мбит/с GFSK) + разбор ASTM F3411 Remote ID из Service Data `0x16` / UUID `0xFFFA` / app `0x0D` |
| `ble_scan_run.py` | 3 канала 37/38/39 (2402/2426/2480 МГц), 0.5–1 с, 4 MSPS, захват через `record_antsdr_cf32.py`, запись `out/identifiers_ble.json` |
| `tests/ble_tx_sim.py` | синтетический GFSK-модулятор (BT=0.5, ±250 кГц, CFO, AWGN) для тестов |
| `tests/test_ble_remoteid.py` | 11 тестов: эталонный вектор CRC/whitening, декод, шум/CFO, изоляция каналов, битый CRC, агрегация, invalid RID, ADV_EXT_IND (blind spot) |
| `record_antsdr_cf32.py` | добавлен `--rate 4e6` (4 MSPS) |
| `wifi_live_web.py` / `wifi_live.html` | `out/identifiers_ble.json` подмешивается в `/api/channel_info` → панель «Идентификаторы» (бейдж BLE, AdvA, каналы 37/38/39); статус BLE-скана в заголовке панели |

## Проверка корректности (без SDR)

- Эталонный вектор `JiaoXianjun/BTLE` (btle_tx, канал 37):
  PDU `422006050403020119095344522f426c7565746f6f74682f4c6f772f456e65726779`
  → CRC на воздухе `e8 7d 36` (совпадает), whitened PDU+CRC для ch37/38/39 совпадает побайтно
  (`cff251a4…`, `94e54225…`, `5d174c5a…`).
- GFSK loopback 4 MSPS: пакет с Remote ID (Basic ID/Location, 25-байтные сообщения в 31-байтном AD)
  декодируется при SNR 12 дБ и CFO +60 кГц; при подмене CRC — 0 пакетов; пакет ch37 не декодируется
  при сканировании ch38 (правильный seed whitening).
- `ble_scan_run.py --analyze-only` на синтетических cf32 (ch37: Basic ID + Location, ch38: Basic ID)
  → один агрегированный `remote_id` (AdvA, `valid_packs=3`, каналы `[37, 38]`, координаты и basic_id).
- `channel_info_state()` с этим JSON → `remote_ids` содержит запись `transport=ble`, `source=ble_remoteid`,
  `ble`-сводка с каналами и `caveats=["ble_extended_not_decoded","unauthenticated"]`.
- ADV_EXT_IND с валидным CRC распознаётся как extended, считается в `stats.n_extended_seen` и не попадает в
  `packets` (blind spot); тест `test_extended_advertising_counted_but_not_decoded`.
- Все тесты: `pytest tests -q` → **33 passed, 11 subtests**; синтаксис JS в `wifi_live.html` проверен (esprima).

## Реальная проверка на SDR (29.12.2026, 10:35 UTC)

`python ble_scan_run.py --seconds 0.8` (4 MSPS, gain 40, каналы 37/38/39, захват через `record_antsdr_cf32.py`):
- ch37 (2402 МГц): 13 пакетов, все CRC24 ok (ADV_NONCONN_IND с manufacturer data, ADV_IND, SCAN_REQ);
- ch38 (2426 МГц): 2 пакета (ADV_IND + ADV_SCAN_RSP, local name «MOONDROP PILL»);
- ch39 (2480 МГц): 11 пакетов (SCAN_REQ);
- Remote ID (Service Data 0xFFFA / app 0x0D) — 0 записей; `out/identifiers_ble.json` записан и
  подхвачен GUI (`ble.captured=true`, счётчики пакетов по каналам).
- **CRC24/деwhitening/демод работают на реальном эфире** (десятки реальных BLE-пакетов с валидной CRC).

## Ограничения и что ещё не сделано

- **BLE 5 extended advertising (ADV_EXT_IND/AUX) не декодируется** — фиксируется `caveat: ble_extended_not_decoded`;
  если Remote ID идёт только в extended-пакетах, по BLE он не виден.
- Legacy-реклама ограничена 31 байтом: один 25-байтный pack на пакет (Basic ID / Location / System / Operator ID
  приходят отдельными пакетами); агрегация объединяет их по `adv_a` (AdvA), как в реальном вещателе.
- **Реальная проверка на SDR ещё не выполнялась** (SDR занят соседним окном): нужен короткий прогон
  `python ble_scan_run.py --seconds 0.8` — проверить CRC24 на реальных BLE-вещателях (телефон/трекер),
  затем на дроне с включённым Remote ID.
- Автоматическое расписание BLE после 2.4-обхода — после этапа G (SDR-арбитр); пока запуск вручную.

## Запуск (когда SDR свободен)

```
python ble_scan_run.py --seconds 0.8 --uri ip:192.168.1.11
```

Результат: `out/identifiers_ble.json` (автоматически подхватывается GUI при следующем `/api/channel_info`).
