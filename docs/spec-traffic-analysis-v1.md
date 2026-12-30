# Спецификация v1: анализ трафика и поведенческая классификация (ANTSDR Rev.C)

**Статус:** спецификация к реализации, ревизия 2 (заменяет собой план из `traffic-analysis-behavioral-classification.md` как исполняемый документ; исходный план остаётся обзором).
**Дата:** 29.12.2026.
**Железо:** ANTSDR Rev.C (Z7020-AD9364, 1T1R), libiio, `ip:192.168.2.1`, Windows 10 x64, Python 3.13.
**Область:** пассивный приём, без передачи/глушения/расшифровки. Только то, что реально помещается в текущий SDR и текущий канал связи с ним.

> **Что изменено в ревизии 2 (по критике первой редакции):**
> 1. Приоритет улик переформулирован: основа v1 — идентификаторы (DroneID/Remote ID BLE/Wi-Fi) + management/энергетика + coverage; поведенческие признаки — вторичны (R2 — единственное поведенческое правило для `DRONE_LINK`, score ≤ 0.75, только при `drone_like_*`; современные 11n/ac/ax-дроны без ID наш legacy-PHY не классифицирует — это явный `caveat`).
> 2. Правила упрощены: R2 использует 3 составных критерия (≥ 2 из 3) вместо 5 порогов; пороги объявлены гипотезами до пилота.
> 3. Добавлен режим сессии из нескольких снимков (2 с каждый) с суммированием `T_obs` и `gaps`; одиночный снимок остаётся частным случаем.
> 4. Профиль `wifi5` по умолчанию переведён на 20 MSPS (вдвое меньше данных, чем 30.72); 30.72 — только для 2.4 (3 перекрывающихся канала) и DroneID. Phase 0 обязан проверить Ethernet/GbE, устойчивый поток, максимальную длину снимка и BLE-частоту (в ревизии 3 уточнено: 2 MSPS не поддерживается, используется 4 MSPS).
> 5. Исправлены ошибки объёма: cs16 2 с @ 30.72 = 245.8 МБ (не 123); 20 MSPS = 160 МБ; 15.36 = 122.9 МБ; пилот 8–15 ГБ.
> 6. Политика хранения: размеченные сессии (raw) сохраняются локально до конца пилота/ML; удаление через 30 дней — только для неразмеченных исследовательских записей.
> 7. Добавлены перечень кодов `evidence[]`, правило порядка сущностей, критерии приёмки near-live и проверка BLE-частоты в Phase 0 (в ревизии 3: 4 MSPS вместо 2).
>
> **Ревизия 3 (29.12.2026, фактическая проверка на железе и по стандартам):**
> 1. **Ethernet ANTSDR доступен:** `ip:192.168.1.11` (хост `192.168.1.100`, Ethernet 9), `iio_attr`/`iio_readdev` работают. Замеры: 20 MSPS 0.5 с — 0.82 с; 20 MSPS 2 с — 2.66 с; **20 MSPS 10 с — 13.3 с** (≈ 60 МБ/с, устойчиво ≈ 15 MSPS complex16 — 20 MSPS в непрерывном потоке **не держится**); 30.72 MSPS 1 с — 2.08 с; 4 MSPS 1 с — 1.11 с (BLE — почти реальное время). Вывод: быстрые 2-с снимки 20 MSPS и BLE-поток 4 MSPS по Ethernet работают; непрерывный 20 MSPS-поток не гарантируется. Near-live: Ethernet, цикл 2-с снимков 20 MSPS, цель ≤ 8 с/канал; RNDIS (`ip:192.168.2.1`) — fallback (снимки, ≤ 15 с).
> 2. **BLE: 2 MSPS не поддерживается** — `sampling_frequency=2000000` не применяется, readback остаётся 56000000; минимум 2.5 MSPS, 4 MSPS работает. Профиль `ble` переведён на **4 MSPS** (4 отсчёта/символ, 1 с = 16 МБ cs16).
> 3. **BLE Remote ID:** только AD `0x16` Service Data с 16-бит UUID `0xFFFA` (little-endian `FA FF`), app code `0x0D`; вариант `0xFF`/company `0xFFFF` из ревизии 2 удалён как неподтверждённый.
> 4. **802.11b:** long PLCP preamble+header — 1 Мбит/с DBPSK (подтверждено IEEE 802.11b-1999); short PLCP preamble имеет header на 2 Мбит/с DQPSK и в v1 не входит.
> 5. Дополнительно проверено (10 с @ 20 MSPS по Ethernet — 13.3 с; 1 с @ 4 MSPS — 1.11 с) и зафиксировано в `docs/link_bench.md`. Остальные проверки Phase 0 (макс. длина снимка 3/5 с, 10 с @ 30.72 MSPS, RF BW/алиасы, 4 MSPS BLE в реальном эфире, кадры реального PHY) остаются в силе.

---

## 0. Критика исходного плана (что исправлено в этой спеке)

| № | Утверждение/решение в плане | Проверка / проблема | Решение в спеке |
|---|---|---|---|
| K1 | «30.72 MSPS в 2.4 ГГц даёт 3 полных 20 МГц канала» (ch5/6/7) | Формально в полосу 30.72 МГц (±15.36) действительно помещаются три **перекрывающихся** канала с центрами 2432/2437/2442 МГц, но «полных независимых канала» там нет: ch5/6/7 перекрываются. Каналы 1/6/11 (70 МГц) одним захватом не покрываются. | Явно: channelizer умеет извлекать каналы с центрами в пределах `|Δf| ≤ 6 МГц` от центра захвата (например, −5/0/+5); для 1/6/11 нужны отдельные захваты. В отчёте — реальные центры каналов, а не «3 полных». |
| K2 | «Живой worker 30.72 MSPS, окна 10 с, 50–70 сессий × 10 с» | Не подтверждено железом. RNDIS (426 Мбит/с): 0.5 с @ 20 MSPS — 1.71 с; 0.5 с @ 30.72 MSPS — 2.47 с (≈ 23–25 МБ/с). Ethernet `ip:192.168.1.11` (ревизия 3): 20 MSPS 2 с — 2.66 с; 20 MSPS 10 с — 13.3 с (устойчиво ≈ 15 MSPS, не 20); 30.72 MSPS 1 с — 2.08 с; 4 MSPS 1 с — 1.11 с. 2 с @ 30.72 — буферизованный снимок; 10-секундный снимок 30.72 (2.46 ГБ) не проверен. | 30.72 MSPS в реальном времени недоступен; непрерывный 20 MSPS по Ethernet не держится (≈ 15 MSPS), но 2-с снимки 20 MSPS быстрые (2.66 с), BLE 4 MSPS — почти реальное время. v1 — офлайн-анализ снимков ≤ 2 с; v1.1 near-live — Ethernet, цикл 2-с снимков 20 MSPS + fallback RNDIS. Датасет — серии 2-секундных снимков. |
| K3 | «`wifi_phy.py` уже возвращает FCS-ok кадры; на 5785 за день 3 получим MAC-события» | Неверно: на реальной записи `wifi_5_5785_30.72.cf32` (2 с) текущий `wifi_phy.py` находит **311 STF-регионов и 0 декодированных кадров** (LTF-корреляция не проходит). Это заготовка, а не рабочий приёмник. | Phase 0 — жёсткий гейт: сначала синтетический TX/RX-тест и реальный FCS-ok кадр на 5 ГГц (при необходимости — новая запись от собственного AP). Без прохождения гейта MAC/фичи не начинаем. |
| K4 | «2.4 ГГц CCK/beacon и BLE Remote ID — потом (P1/P2)» | Это не мелочь: большинство 2.4-ГГц beacon'ов и Wi-Fi Remote ID Beacon передаются на 1 Мбит/с DSSS/CCK, который OFDM-декодер не видит; BLE Remote ID — самый частый транспорт RID. Если их отложить, R1 на 2.4 ГГц почти не работает, а BLE-дроны не видны вообще. | v1: честно фиксировать `blind_spots`. BLE Remote ID (GFSK на том же SDR) и DSSS 1 Мбит/с (DBPSK) — обязательные задачи Phase 3, не «когда-нибудь». Wi-Fi Beacon RID без DSSS не считать рабочим на 2.4. |
| K5 | `coverage.decode_ratio = n_fcs_ok / n_stf_regions`, поле `frames_total` в примере = 14 при `stf_candidates` = 31 | Смешаны разные вещи: STF-кандидаты — не кадры (сюда попадают VHT/HE, ложные срабатывания, обрезанные сигналы); «покрытие» — это ещё и время/каналы, а не только доля декодирования. `frames_total` в примере ниоткуда не следует. | Раздельные метрики: `time_coverage` (наблюдаемое время), `phy_decode_ratio = fcs_ok / stf_candidates`, `signal_ratio = signal_ok / stf_candidates`, `blind_spots[]`. Никаких `frames_total`. |
| K6 | Класс `UNKNOWN_SUSPICIOUS` для «мало данных» и для «аномалии» | Семантически плохо: короткая запись или тишина — не «подозрительно». UI начнёт пугать серым шумом. | Верхний класс `UNKNOWN`, внутри `reason_code`: `insufficient_coverage`, `unsupported_traffic`, `anomalous_energy`, `drone_like_unconfirmed`, `conflicting_evidence`. «Подозрительность» — только у аномальных причин. |
| K7 | `p_drone_link`, `p_ordinary_wifi`, `p_unknown` в примере `Assessment` | До калибровки это не вероятности; план сам признаёт, что ML ещё нет. | В v1 только `score_drone` (0..1, порядковая эвристика) + `evidence_level`. Поля `p_*` запрещены до калибровки на датасете. |
| K8 | R2: `asymmetry > 0.6` как признак дрона | Знак асимметрии зависит от того, кто AP: если дрон — AP, видео идёт downlink (FromDS, A>0); если AP — пульт/телефон, видео идёт uplink (ToDS, A<0). Один только порог 0.6 даёт ложные срабатывания на видеозвонках/камерах. | В признаках хранить `downlink_frac`/`asymmetry` со знаком и роли; правило использует `|asymmetry|` **вместе** с drone-like именем/OUI и вторым поведенческим признаком, а не как самостоятельное доказательство. |
| K9 | «30.72 MSPS, RF BW 40 МГц» без оговорок | При полосе RF 40 МГц и частоте 30.72 MSPS нужно проверять, что аналоговый фильтр не пропускает энергию за ±15.36 МГц (иначе алиасы). В `record_antsdr_cf32.py` по умолчанию 40 МГц. | Для 30.72 MSPS использовать RF BW ≤ 30.72 МГц (например 30 МГц) либо проверить отсутствие алиасов; зафиксировать в capture metadata и тесте. |
| K10 | План датасета: 60–150 ГБ, 10-секундные сессии 30.72 MSPS | На D: свободно 95 ГБ; 10 с при 30.72 MSPS = 2.46 ГБ cf32 (и это не помещается в буфер). | Пилот ≤ 20 ГБ: серия 2-секундных снимков в **cs16** (2 с @ 30.72 = 245.8 МБ; @ 20 MSPS = 160 МБ; @ 15.36 = 122.9 МБ), cf32 — производный формат. Для 5 ГГц — 20 MSPS по умолчанию. Лимит свободного места — обязательная проверка перед записью. |
| K11 | OUI-база «`data/oui.csv`» без источника | `n0rma/oui.py` читает Linux-файлы `/usr/share/...`, на Windows их нет; полная IEEE OUI имеет свою лицензию. | В комплекте — маленькая курируемая таблица префиксов производителей дронов/камер (проверенные DJI/Parrot/Autel/Skydio и т.п.); полная OUI-база — опционально, путь в конфиге. Неизвестный префикс — нормальный результат. |
| K12 | `mac_random_frac` по LAA-биту для всех MAC | У BSSID локально администрируемый бит часто означает виртуальный BSSID (гостевой SSID), а не рандомизацию. | LAA-бит считать признаком рандомизации только для клиентских MAC (TA/SA вне BSSID); для BSSID — просто флаг `bssid_laa`, не «random». |
| K13 | `airtime_frac = Σ duration_us / (T_obs·1e6)` как точная величина | Для 11n/ac/ax кадры не декодируются, значит это **нижняя оценка** видимой занятости; `duration_us` берётся из L-SIG. | Называть `visible_airtime_frac_lower_bound`, в UI/отчётах помечать `≥`. |
| K14 | «STF-регионы без декода → coverage», но в `wifi_phy.py` они выбрасываются | `decode_stream()` при `fcs_ok=False` делает `continue`, `refine_packet()==None` не логируется; метрик нет. | `scan_stream()` обязан вернуть все стадии: `stf_candidates[]` с исходом (`ltf_fail`, `signal_fail`, `data_fail`, `truncated`, `fcs_ok`), временем, причиной. |
| K15 | 10–15-дневный MVP включает live-интеграцию, Remote ID, датасет, ML | Нереалистично при нерабочем PHY и без железа для положительного класса; live на 30.72 невозможен (K2). | Пересобранный график: Phase 0 (гейт PHY) → Phase 1 (MAC/события) → Phase 2 (сессии/признаки/правила/CLI) → Phase 3 (ID: BLE/DSSS/DroneID) → Phase 4 (пилот/настройка) → v1.1 (live/UI) → v2 (ML). |

Что в исходном плане **оставлено без изменений**: пассивность и запрет расшифровки; приоритет DroneID/Remote ID над поведением; обязательное отображение покрытия и слепых зон; сессионная разметка и group split; запрет синтетического датасета Aloui как реальных меток; три верхнеуровневых класса (с уточнением `UNKNOWN`); разделение быстрого энергетического UI и фонового анализа.

---

## 1. Цели и границы v1

### 1.1 Цель

По одной или нескольким пассивным IQ-записям (cf32/cs16) с текущего SDR выдать:
1. список декодированных кадров/кандидатов и покрытие;
2. сессии/сущности (BSSID, клиент, direct-link);
3. признаки и итоговую оценку `Assessment` для каждой сущности:
   - `class ∈ {DRONE_LINK, ORDINARY_WIFI, UNKNOWN}`;
   - `evidence_level` и `reason_code`;
   - `score_drone ∈ [0,1]` (порядковый, не вероятность);
   - `evidence[]` (коды, значения, вклад, текст);
   - `coverage` и `blind_spots[]`.

**Приоритет улик в v1 (важно для правил и ожиданий):**
1. **Идентификаторы:** DJI DroneID (адаптер `--dji`), ASTM F3411 Remote ID по BLE (legacy) и Wi-Fi Beacon (OFDM/DSSS 1 Мбит/с).
2. **PHY/management/энергетика/coverage:** FCS-ok management-кадры, `signal_ok`-кандидаты (в т.ч. HT/VHT/HE), энергетика канала, `blind_spots`.
3. **Поведенческие признаки** (размеры/направление/retry/TID/IFI и т.п.) — **вторичны**: они видны только для legacy OFDM DATA и не работают для современных 11n/ac/ax-дронов. R2 — единственное правило, способное дать `DRONE_LINK` без ID, и только при `drone_like_*` + ≥ 2 поведенческих условиях; при отсутствии ID и drone-like признаков поведение само по себе не даёт `DRONE_LINK`.

### 1.2 Входит в v1 (обязательно)

- Офлайн-анализ cf32/cs16 записей 20/30.72 MSPS (и 15.36 для энергетики/DroneID).
- Channelizer: извлечение 20 МГц каналов из 30.72 MSPS снимка при `|Δf| ≤ 6 МГц` (например, −5/0/+5 МГц для 2.4 ГГц).
- Legacy 802.11a/g OFDM PHY (6–54 Мбит/с), FCS-проверка, сбор кандидатов и причин отказа.
- MAC-парсер: заголовок, адреса/роли, QoS, sequence, IEs management-кадров.
- Remote ID Wi-Fi Beacon (ASTM F3411, vendor IE `FA:0B:BC`/`90:3A:E6`) с валидатором структуры.
- **Remote ID BLE** на том же SDR: GFSK-приём advertising-каналов 37/38/39 (2402/2426/2480 МГц), AD `0x16` Service Data (UUID `0xFFFA`), app code `0x0D`, тот же валидатор ASTM F3411 (решение владельца от 29.12.2026; вариант `0xFF` удалён в ревизии 3 как неподтверждённый).
- **802.11b DSSS 1 Мбит/с (DBPSK, Barker)** для 2.4-ГГц beacon/probe response, в т.ч. Wi-Fi Remote ID Beacon (решение владельца от 29.12.2026).
- OUI/heuristics для drone-like SSID/MAC; клиентские/серверные сессии; признаки; правила; CLI `analyze_traffic.py`.
- **Сессия из нескольких снимков:** `--session <manifest.json>` (2+ снимка одного канала/набора каналов) с суммированием `T_obs`, `gaps` и признаков; одиночный `--file` — частный случай.
- Тесты без SDR (синтетический 802.11 TX/RX, юнит-тесты MAC/Remote ID/сессий/признаков/правил).
- Опциональный адаптер результатов `samples2djidroneid_win.py` (если передан `--dji`).

### 1.3 Не входит в v1 (явно за границей)

- Реальное время, живой WebSocket-дашборд, интеграция в `wifi_live_web.py` (v1.1).
- 802.11n/ac/ax (HT/VHT/HE), 40/80/160 МГц, A-MPDU/AMSDU, LDPC/STBC/beamforming.
- 802.11b CCK 2/5.5/11 Мбит/с и short preamble (в v1 только DSSS 1 Мбит/с DBPSK с long preamble; до готовности DSSS — честный `blind_spot`, но по решению владельца DSSS 1 Мбит/с входит в v1).
- Wi-Fi NAN Remote ID (в v1 детектируется OUI/IE `50:6F:9A`, парсинг — после проверки формата; BLE RID входит в v1).
- Wi-Fi Direct/P2P-специфичный разбор действия кадров (только признак direct-link).
- ML, калибровка вероятностей, SHAP (v2 после ≥100–200 размеченных сессий).
- Пеленгация/дальность (у нас 1 RX; RSSI в dBFS относителен).
- Расшифровка WPA2/3, деаутентификация, любая передача.

### 1.4 Критерии успеха v1

1. Phase 0 пройдена: на синтетике декодируются все 8 скоростей, на реальном 5-ГГц снимке (5785 или новой записи от собственного AP) есть ≥ 10 FCS-ok кадров с корректным SSID/BSSID; на тихом 5180 — 0 ложных `DRONE_LINK` и 0 FCS-ok (допустимы STF-кандидаты с `ltf_fail`).
2. `analyze_traffic.py` на 5785 (2 с) и 2437 (2 с) создаёт `events.ndjson`, `features.jsonl`, `assessment.json`, `summary.md`; повторный запуск даёт побайтно тот же результат (кроме UTC-полей).
3. Для каждого `Assessment` заполнены `class`, `reason_code` (для `UNKNOWN`), `score_drone`, `evidence[]`, `coverage`, `blind_spots`, `summary`.
4. Тишина/малое покрытие → `UNKNOWN/insufficient_coverage`, а не `ORDINARY_WIFI` и не `DRONE_LINK`.
5. Ни один тест v1 не обращается к SDR.

---

## 2. Модель данных и семантика

### 2.1 Классы и уровни доказательности

`class`:
- `DRONE_LINK` — дрон/пульт/FPV-линк. `evidence_level`:
  - `id_confirmed` — декодирован DJI DroneID (только если передан `--dji` или есть identifier-событие);
  - `id_broadcast` — валидный ASTM F3411 Remote ID (неаутентичен, пометка `unauthenticated: true`);
  - `behavioral` — drone-like имя/OUI + поведенческий профиль, без ID.
- `ORDINARY_WIFI` — достаточное наблюдение обычного Wi-Fi, положительных улик дрона нет. `evidence_level = "none"`. `score_drone ≤ 0.35`.
- `UNKNOWN` — `evidence_level = "insufficient"`; `reason_code`:
  - `insufficient_coverage` — мало данных/тишина/низкое покрытие;
  - `unsupported_traffic` — есть OFDM/энергия, но наш PHY не декодирует (11n/ac/ax, CCK и т.п.);
  - `anomalous_energy` — аномальная энергия без 802.11-преамбул;
  - `drone_like_unconfirmed` — drone-like имя/OUI/одиночный RID без подтверждения поведением/повторяемостью;
  - `conflicting_evidence` — улики противоречат друг другу.

`score_drone` — детерминированная эвристика 0..1 из правил (см. §7), **не вероятность**. В v1 запрещены поля `p_drone_link`/`p_ordinary_wifi`/`p_unknown`.

### 2.2 Время и канал

- Первичное время — номер отсчёта: `t_capture_s = sample_index / sample_rate_hz` (double). UTC — только для отображения (`ts_utc = capture.started_utc + t_capture_s`).
- Для 30.72 MSPS channelizer: выходной поток 20 MSPS; `t_capture_s` считается от начала исходного захвата; каналы различаются полем `channel.offset_hz = channel_center_hz − capture_center_hz`.
- В v1 один файл = один `capture_id` (имя файла + SHA-256 первых/всех данных по желанию). Склеивание нескольких снимков в одну «сессию» — v1.1.

### 2.3 Каналы (справочник)

- 2.4 ГГц: канал `ch` → центр `2412 + 5·(ch−1)` МГц, ch 1..13.
- 5 ГГц: 20 МГц каналы 36..165 по стандартной сетке (как в `survey_wifi_channels.CHANNELS_5`).
- В событии канала: `band` (`"2.4"`/`"5"`), `channel` (номер или `null`, если центр не на сетке), `center_hz`, `capture_center_hz`, `offset_hz`.

---

## 3. Аппаратный профиль и режимы захвата

### 3.1 Измеренные ограничения (обязательны к учёту)

- **Проверено 29.12.2026 (ревизия 3):**
  - RNDIS `ip:192.168.2.1` (426 Мбит/с): 0.5 с @ 20 MSPS — 1.71 с; 0.5 с @ 30.72 MSPS — 2.47 с (≈ 23–25 МБ/с) → только буферизованные снимки.
  - Ethernet `ip:192.168.1.11` (хост `192.168.1.100`, Ethernet 9): 20 MSPS 0.5 с — 0.82 с; **20 MSPS 2 с — 2.66 с**; **20 MSPS 10 с — 13.3 с** (≈ 60 МБ/с, устойчиво ≈ 15 MSPS — 20 MSPS в непрерывном потоке не держится); 30.72 MSPS 1 с — 2.08 с (не реальное время); **4 MSPS 1 с — 1.11 с** (BLE почти реальное время). `iio_attr`/`iio_readdev` по обоим URI работают.
  - `sampling_frequency=2000000` **не применяется** (readback остаётся 56000000); минимум 2.5 MSPS, 4 MSPS работает.
- Подтверждённые снимки: 2 с @ 30.72 MSPS (245.76 МБ cf32) — работают (RNDIS); 20 MSPS 2 с — работают (Ethernet, 2.66 с); 2 с @ 15.36 MSPS — работают. Максимальная длина буферизованного снимка (`MAX_SNAPSHOT_S`, по умолчанию 2 с) и возможность 3–5 с проверяются в Phase 0; до проверки запрос > 2 с при 30.72 MSPS — ошибка с понятным сообщением.
- Следствие: v1 — офлайн-анализ буферизованных снимков. Для live (v1.1) транспорт по умолчанию — **Ethernet `ip:192.168.1.11`**: быстрые 2-с снимки 20 MSPS (2.66 с) и/или BLE-поток 4 MSPS (1.11 с на 1 с); непрерывный 20 MSPS-поток не гарантируется (≈ 15 MSPS), 30.72 MSPS live не заявлять. CPU-анализ может не успевать — анализ в фоне, UI с задержкой/`age_s`; RNDIS — fallback только для снимков.
- Для наблюдения поведения: сессия из нескольких независимых снимков по 2 с (с паузами), а не один 10-секундный поток; `T_obs` = суммарное время снимков, паузы учитываются в `coverage.gaps`; в v1 поддерживается `--session`.
- BLE-профиль: **`fs = 4 MSPS`** (4 отсчёта на символ LE 1M; 2 MSPS не поддерживается, 2.5 MSPS — минимум, 4 — ближайшая удобная). 1 с = 16 МБ cs16; по Ethernet 16 МБ/с — легко.

### 3.2 Профили v1

| Профиль | fs | Центр | Полоса RF | Назначение |
|---|---|---|---|---|
| `wifi5` (по умолчанию) | **20 MSPS** (снимок ≤ 2 с; 1 с = 80 МБ cs16 / 160 МБ cf32; 2 с = 160/320 МБ) | центр 20 МГц канала 5 ГГц | 20 МГц | 1 канал; OFDM/MAC/фичи; вдвое меньше данных и быстрее передача, чем 30.72 |
| `wifi5-wide` | 30.72 MSPS (снимок ≤ 2 с) | центр 20 МГц канала 5 ГГц | 30–32 МГц | только если нужен запас/совместимость с DroneID-записями; иначе не использовать |
| `wifi24` | 30.72 MSPS (снимок ≤ 2 с) | центр среднего из трёх перекрывающихся каналов (например 2437 → ch5/6/7) | 30–32 МГц | channelizer −5/0/+5 МГц; 3 перекрывающихся канала |
| `wifi24-single` | 20 MSPS (снимок) | центр выбранного канала 2.4 | 20 МГц | один канал 2.4 (альтернатива, если 30.72 не нужен) |
| `wifi24-15` | 15.36 MSPS | центр канала | 20 МГц | только энергетика/DroneID (не для 20 МГц OFDM) |
| `ble` | **4 MSPS** (снимок 0.5–1 с; 1 с = 16 МБ cs16) | 2402 / 2426 / 2480 МГц (каналы 37/38/39) | ~4 МГц (проверить flat-АЧХ; можно 2.5–4 МГц) | BLE Remote ID (GFSK), 1 канал за снимок |

Запрещено: запускать захват без `wait_for_idle`/согласования; параллелить `iio_readdev`; использовать 40 МГц RF BW при 30.72 MSPS без проверки алиасов.

---

## 4. Архитектура v1 (офлайн)

```text
cf32/cs16 + capture.json
        │
        ├─(fs>20 и wifi24)─► channelize_20m(offset −5/0/+5 МГц) ─► x20 (20 MSPS, complex64)
        │                                                           │
        └─(fs==20, один канал)─────────────────────────────────────┤
                                                                    ▼
                                          wifi_phy.scan_stream(x20, channel_info)
                                                                    │
                    ┌───────────────────────────────────────────────┼──────────────────────────────┐
                    ▼                                               ▼                              ▼
             PhyCandidate (все STF)                         FrameEvent (FCS ok)          stats/coverage
                    │                                               │
                    │                                     wifi_mac.parse_psdu()
                    │                                               │
                    │                              ┌────────────────┼─────────────────────┐
                    │                              ▼                ▼                     ▼
                    │                        MAC/IEs            Remote ID           identifier (опц. DroneID)
                    │                              │                │
                    └──────────────► events.ndjson ◄────────────────┘
                                          │
                              wifi_sessions (сессии, роли)
                                          │
                              wifi_features (признаки, coverage)
                                          │
                              wifi_rules (R0–R5, evidence)
                                          │
                              assessment.json + features.jsonl + summary.md
```

Пакет остаётся плоским (как в проекте): модули в корне `D:\research\samples2djidroneid`, тесты — в `tests/`.

---

## 5. Спецификация модулей

### 5.1 `wifi_phy.py` (расширение существующего)

**Обязательные публичные функции/типы:**

```python
@dataclass
class ChannelInfo:
    band: str | None          # "2.4" | "5" | None
    channel: int | None
    center_hz: float
    capture_center_hz: float
    offset_hz: float          # center_hz - capture_center_hz
    sample_rate_hz: float

def channelize_20m(x: np.ndarray, fs: float, offset_hz: float) -> np.ndarray:
    """complex64 @ 20 MSPS. Сдвиг на -offset_hz, ФНЧ, ресемплинг. |offset_hz| <= 6e6 при fs=30.72e6."""
def scan_stream(x: np.ndarray, channel: ChannelInfo, *, max_candidates: int | None = None) -> dict:
    """x @ 20 MSPS. Возвращает {'frames': [...], 'candidates': [...], 'stats': {...}}."""
```

- `decode_stream()` и CLI сохраняют обратную совместимость (обёртка над `scan_stream`, печать как раньше).
- **Channelizer:** сдвиг `x[n]·exp(−j2π·offset_hz·n/fs)`, ФНЧ с плоской АЧХ в ±9 МГц и подавлением ≥ 60 дБ к ±10 МГц (кастомный FIR, не полагаться на дефолтный `resample_poly` без проверки EVM на крайних поднесущих), ресемплинг 30.72→20 (125/192). Выход детерминирован; `t=0` выхода соответствует `t=0` входа (проверить тестом с тоном/импульсом). Для `|offset_hz| > 6.0e6` при 30.72 — `ValueError` (канал не помещается).
- **Детектор:** STF-метрика (существующая) → все регионы устойчиво выше порога; `min_len` и порог в конфиге; не отбрасывать регионы, где не прошёл LTF. Каждому кандидату присваивать `t_capture_s` (начало STF или LTF1 — зафиксировать одно и то же; рекомендуется `t_ltf`).
- **Кадр:** LTF-корреляция → SIGNAL (parity/rate/length) → DATA → FCS (CRC32 residue `0x2144DF1C`). Если FCS не прошёл, кадр не попадает в `frames`, но кандидат остаётся в `candidates` с `outcome="data_fail"`. Если SIGNAL не прошёл — `outcome="signal_fail"`. Если LTF не найден — `outcome="ltf_fail"`. Обрезанный хвост — `truncated`.
- **Поля `FrameEvent` от PHY:** `rate_mbps`, `modulation`, `coding_rate`, `length_bytes` (PSDU = MPDU включая FCS), `mpdu_bytes = length_bytes − 4`, `n_sym`, `duration_us = 20 + 4·n_sym` (полная длительность кадра; для legacy OFDM), `cfo_hz`, `snr_est_db`, `evm_mean`, `ltf_corr`, `preamble_dbfs`, `preamble_noise_db`.
- **Поля кандидата:** `t_capture_s`, `t_ltf_sample`, `outcome`, `ltf_corr`, `stf_peak`, `preamble_dbfs` (если доступно), `channel`, `capture_id`.
- **Статистика (`stats`):** `n_samples`, `t_obs_s`, `n_stf_candidates`, `n_ltf_ok`, `n_signal_ok`, `n_fcs_ok`, `n_data_fail`, `phy_decode_ratio = n_fcs_ok / max(n_stf_candidates,1)`, `blind_spots` (заполняет вызывающий слой по профилю захвата).
- **Ограничения:** поддерживается только legacy OFDM (6–54); 15.36 MSPS для PHY не поддерживается (нужен `fs ≥ 20e6`); при `fs=30.72` — только через `channelize_20m`. Не поддерживаются: DSSS/CCK, HT/VHT/HE, A-MPDU. L-SIG-only для VHT-кадров в v1: кандидат с `signal_ok`, `data_fail`; отдельный разбор L-SIG не обязателен.
- **Производительность:** на 2 с @ 30.72 (3 канала) — целевое время анализа ≤ 60 с на текущем ПК (офлайн). Допустимая оптимизация: не декодировать кандидатов, если `stf_peak` ниже порога; ранний выход. Ускорение через C/NumPy — по мере необходимости, не в ущерб тестам.
- **Тесты (Phase 0, без SDR):** синтетический TX-генератор в `tests/wifi_tx_sim.py` (STF/LTF/SIGNAL/DATA для всех 8 MCS, интерливер/скремблер/Витерби как в `wifi_phy`) → RX декодирует; CFO ±50 кГц, SNR от 10 до 30 дБ; все 8 скоростей; негативы: шум, пустой сигнал, кадр с битой FCS. Реальные фикстуры — короткие срезы (≤ 100 мс, ≤ 20 МБ) из проверенной записи, см. §9.

### 5.2 `wifi_mac.py` (новый)

```python
@dataclass
class MacFrame:
    type: str            # "mgmt" | "ctrl" | "data" | "ext"
    subtype: str         # "beacon", "probe_req", "probe_resp", "assoc_req", "assoc_resp", "auth", "deauth", "action", "data", "qos_data", "null", "ack", ...
    subtype_code: int
    to_ds: bool; from_ds: bool
    retry: bool; protected: bool; more_data: bool; power_mgmt: bool; order: bool
    duration_field: int
    addr1: str; addr2: str; addr3: str; addr4: str | None
    seq: int; frag: int
    qos_tid: int | None
    role: str            # "ap" | "client" | "direct" | "wds" | "unknown"
    direction: str       # "up" | "down" | "mgmt" | "direct" | "unknown"
    bssid: str | None
    client: str | None
    ssid: str | None     # только у management
    mgmt: dict | None    # fixed + parsed IEs (beacon_interval_tu, capability, ds_channel, rsn, ht, vht, he, vendor_ies, remote_id)
    payload_len: int     # байт после MAC-заголовка (для data — зашифровано; не интерпретировать)
    fcs_ok: bool
def parse_psdu(psdu: bytes, phy: dict | None = None) -> MacFrame
def parse_ies(data: bytes) -> list[dict]     # [{id, len, data(hex), oui?, oui_type?}]
```

- MAC-адреса — строки lower-case `aa:bb:cc:dd:ee:ff`.
- Frame Control: 16 бит little-endian: protocol(2) | type(2) | subtype(4) | flags: ToDS(1), FromDS(1), MoreFrag(1), Retry(1), PwrMgmt(1), MoreData(1), Protected(1), Order(1) (порядок битов как в стандарте: ToDS — bit 8 ... Order — bit 15 согласно little-endian представлению).
- Роли/направление:
  - mgmt: `direction="mgmt"`; BSSID = addr3 для beacon/probe_resp (и addr3 для probe_req = BSSID, addr2 = client); SSID/TIM/DS из IEs.
  - data: ToDS=1,FromDS=0 → `role="client"`, `direction="up"`, `bssid=addr1`, `client=addr2`; ToDS=0,FromDS=1 → `role="ap"`, `direction="down"`, `bssid=addr2`, `client=addr1`; 0,0 → `role="direct"`, `direction="direct"`, `bssid=addr3`, `client=addr2` (SA); 1,1 → `role="wds"`, `bssid=None`, addr4 читается.
  - QoS Data/Null (subtype 8–15): 2 байта QoS Control, TID = QoS[0] & 0x0F; A-MSDU Present бит; HT Control (4 байта) при Order=1 и QoS — сдвиг заголовка учитывать.
  - ctrl: ACK/CTS/RTS/BlockAck — минимальный парсинг (type/subtype/addr1/addr2); не влияет на `client_count`.
- Management fixed fields: beacon/probe_resp: timestamp(8), beacon_interval(2), capability(2), затем IEs. Probe_req: IEs с байта 24. Action: category/action + IEs/тело (для NAN пометить OUI `50:6F:9A`, не парсить в v1).
- IEs: id 0 SSID, 1 rates, 3 DS, 5 TIM, 48 RSN, 45 HT Cap, 61 HT Operation, 191 VHT Cap, 192 VHT Operation, 255 HE, 221 vendor specific (OUI + type + data), 127 extended capabilities. Достаточно сохранить id/len/data(hex), а распарсенные поля — для SSID, DS, RSN presence, HT/VHT presence.
- Remote ID: vendor IE 221, OUI `fa:0b:bc` (и как legacy `90:3a:e6`), OUI type `0x0d`, counter, message pack → `remoteid.validate_wifi_ie(payload) -> dict` (см. §5.3). OUI можно подделать — не влияет на `fcs_ok`/MAC-валидность.
- OUI/heuristics: `data/oui_drone.csv` (маленькая таблица: префикс, вендор, категория `drone|camera|iot`); `is_random_client(mac)` — только для клиентских адресов (LAA-бит первого октета); для BSSID — `bssid_laa` без ярлыка «random». Регулярки SSID — перенести `DRONE_SSID`/`CAMERA_SSID` из `n0rma.det_wifi` в `data/heuristics.json` (с пометкой «эвристика, слабая улика»).
- Некорректный/обрезанный PSDU не должен бросать исключение — возвращать `None`/флаг `parse_ok=false` (в `candidates`/логах).

### 5.3 `remoteid.py` (новый; парсер и валидатор ASTM F3411)

- База: `n0rma/n0rma/remoteid.py` (MIT, сохранить атрибуцию в заголовке файла). Добавить bytes-API: `from_wifi_vendor_ie_bytes(raw: bytes)`, `from_ble_service_data_bytes(raw: bytes)`; существующий `parse_pack` не менять по смыслу.
- Формат Wi-Fi IE: после OUI (3 байта) идут `[0x0D][counter][message pack]`; pack: `0xF?`: `size` (обычно 25), `count` (1..9), далее `count` сообщений по `size`; либо одно сообщение 25 байт.
- Валидатор `validate_pack(pack: bytes) -> {"valid": bool, "errors": [...], "messages": [...]}`:
  - pack-структура: `0xF?`, `size ≥ 25` (обычно 25), `count ≥ 1`, `len == 3 + size*count` (лишние байты — ошибка, не молча игнорировать);
  - типы сообщений `0..5`: тип 0 Basic ID (id_type 1..4, ua_type 0..15, ASCII-печать в basic_id, хотя бы один непробельный символ); тип 1 Location/Vector (status 0..3; lat ∈ [−90,90], lon ∈ [−180,180] либо 0/0 как «неизвестно»; alt/height: 0xFFFF — unknown, иначе конечное значение); тип 2 Self-ID (ASCII); тип 3 System (operator lat/lon валидны или 0); тип 4 Operator ID (ASCII); тип 5 Message Pack (несколько сообщений);
  - повторяемость: одинаковый `basic_id` в ≥ 2 валидных pack-ах в разных кадрах (или ≥ 2 сообщениях) — иначе `single_pack_only` (не ошибка структуры, но недостаточно для R1);
  - `authenticated=false` всегда; `unauthenticated=true`.
- NAN (`50:6F:9A` + service ID hash `88:69:19:9D:92:09`) — детектировать как `nan_remote_id_candidate`, не парсить в v1 (P2).

### 5.4 `wifi_events.py` — канонические события (NDJSON, schema v1)

Все JSON-строки — UTF-8, одна строка = одно событие; поля с `null` допускаются. Общие поля: `schema`, `capture_id`, `t_capture_s`, `ts_utc`, `channel` (объект `ChannelInfo` как dict).

1) `s2d.traffic.frame.v1`:
```json
{
  "schema": "s2d.traffic.frame.v1",
  "capture_id": "wifi_5_5785_30.72",
  "t_capture_s": 0.123456,
  "ts_utc": "2026-12-29T10:00:00.123456Z",
  "channel": {"band": "5", "channel": 157, "center_hz": 5785000000.0, "capture_center_hz": 5785000000.0, "offset_hz": 0.0, "sample_rate_hz": 30720000.0},
  "phy": {"rate_mbps": 6.0, "modulation": "bpsk", "coding_rate": "1/2", "length_bytes": 102, "mpdu_bytes": 98,
          "n_sym": 34, "duration_us": 156.0, "fcs_ok": true, "snr_est_db": 18.2, "evm_mean": 0.08,
          "cfo_hz": -1200.0, "ltf_corr": 0.93, "preamble_dbfs": -44.3, "preamble_noise_db": 22.1},
  "mac": {"parse_ok": true, "type": "mgmt", "subtype": "beacon", "subtype_code": 8,
          "to_ds": false, "from_ds": false, "retry": false, "protected": false, "more_data": false,
          "power_mgmt": false, "order": false, "duration_field": 0,
          "addr1": "ff:ff:ff:ff:ff:ff", "addr2": "aa:bb:cc:dd:ee:ff", "addr3": "aa:bb:cc:dd:ee:ff",
          "addr4": null, "seq": 123, "frag": 0, "qos_tid": null,
          "role": "ap", "direction": "mgmt", "bssid": "aa:bb:cc:dd:ee:ff", "client": null,
          "payload_len": 78},
  "mgmt": {"ssid": "example", "beacon_interval_tu": 100, "ds_channel": 157, "rsn": true, "ht": true, "vht": false,
           "vendor_ouis": ["fa0bbc"], "remote_id": null}
}
```
Для data-кадров: `mgmt=null`; `payload_len` — длина зашифрованного/открытого тела после MAC-заголовка (не интерпретировать); `remote_id` отсутствует.

2) `s2d.traffic.phy_candidate.v1` — каждый STF-кандидат (включая неудачные):
```json
{"schema": "s2d.traffic.phy_candidate.v1", "capture_id": "...", "t_capture_s": 0.5,
 "channel": {...}, "outcome": "ltf_fail|signal_fail|data_fail|truncated|fcs_ok",
 "ltf_corr": 0.21, "stf_peak": 0.71, "preamble_dbfs": -52.0,
 "signal": null, "reason": "ltf_below_threshold"}
```
Если SIGNAL прошёл, но DATA/FCS — нет: `signal` = `{rate_mbps, length_bytes, n_sym}`, `outcome="data_fail"`.

3) `s2d.traffic.remoteid.v1` — из management IE (валидный или нет):
```json
{"schema": "s2d.traffic.remoteid.v1", "capture_id": "...", "t_capture_s": 0.5, "channel": {...},
 "source": "wifi_beacon_ie", "oui": "fa0bbc", "counter": 7, "valid": true, "errors": [],
 "messages": [{"type": "basic_id", "basic_id": "ABC123", "id_type": "serial", "ua_type": "helicopter/multirotor"}],
 "basic_id": "ABC123", "lat": null, "lon": null, "operator_lat": null, "operator_lon": null,
 "unauthenticated": true, "bssid": "aa:bb:cc:dd:ee:ff"}
```

4) `s2d.traffic.identifier.v1` — сильные идентификаторы (DroneID-адаптер и будущий BLE RID):
```json
{"schema": "s2d.traffic.identifier.v1", "capture_id": "...", "ts_utc": "...",
 "source": "dji_droneid", "valid": true, "n_frames": 3, "serial_no": "1WNB...",
 "detail": {"crc": true, "seqnos": [1, 2, 3]}}
```
Координаты DroneID/Remote ID в событиях хранить только локально; в `summary.md`/публичные отчёты не выводить (приватность).

**Сортировка NDJSON:** по `(capture_id, channel.center_hz, t_capture_s, schema, hash-стабильный ключ)`; стабильная детерминированность.

### 5.5 `wifi_sessions.py` (новый)

- Ключи:
  - `AP`: `(channel_key, bssid)`; `channel_key = (band, center_hz)` (не номер канала, если центр не на сетке).
  - `PAIR`: `(channel_key, bssid, client)` для data-кадров ToDS/FromDS.
  - `DIRECT`: `(channel_key, min(addr2,addr3), max(addr2,addr3))` для 0,0-direct (не смешивать с AP).
  - `CLIENT_PROBE`: `(channel_key, addr2)` — только для статистики probe, не считать AP-сессией и не связывать с AP по одному MAC.
- Роли: beacon/probe_resp/assoc_resp → BSSID = AP; probe_req → addr2 = client; data ToDS=1/FromDS=0 → client=addr2; FromDS=1 → client=addr1. `client_count` = уникальные клиенты в data-кадрах (не по probe с рандомным MAC).
- TTL/наблюдение: для v1 (один снимок) `observed_s = t_obs_s`; хранить `first_t`, `last_t`, `n_frames`, `gaps` (в v1 пусто; интерфейс для v1.1). В `Session` — счётчики по типам/направлениям, байты, airtime (нижняя оценка), списки интервалов data (для IFI), задержки, `beacon_intervals`, `probe_ssids` (set).
- На каждый кадр обновлять соответствующую сущность; `PhyCandidate` не создаёт сессию, но участвует в `coverage`.
- `beacon` с одинаковым BSSID на перекрывающихся каналах (если один кадр декодирован в двух каналах channelizer) — дедупликация: ключ `(t_ltf_round=round(t*20e6), seq, addr2, length_bytes)`; оставлять экземпляр с большим `snr_est_db`/`ltf_corr`, помечать `duplicate_of`. (Кадр физически не может быть «в двух каналах» одновременно; дубли появляются из-за перекрытия фильтров.)

### 5.6 `wifi_features.py` (новый)

Для каждой сущности (AP, PAIR, DIRECT) и всего захвата/сессии (channel-level) считать словарь признаков с именами и семантикой ниже. Все признаки — `float|int|bool|str|list`; отсутствующее значение — `null`. В v1 оценка — по всей сессии (одиночный снимок — сессия из одного снимка): `T_obs = Σ длительностей снимков`, `t_span = конец последнего − начало первого`, `gaps = t_span − T_obs`. Окна 1 с — только как дополнительные поля (без влияния на правила).

**C. Покрытие (для capture/сессии и каждой сущности):**
- `n_snapshots`, `t_obs_s`, `t_span_s`, `gaps_total_s`, `gaps[]` (интервалы между снимками: `[t_start_s, t_end_s]`), `n_stf_candidates`, `n_ltf_ok`, `n_signal_ok`, `n_fcs_ok`, `n_data_fail`, `n_signal_fail`, `n_ltf_fail`, `phy_decode_ratio = n_fcs_ok / max(n_stf_candidates,1)`, `signal_ratio = n_signal_ok / max(n_stf_candidates,1)`, `blind_spots[]` (строки из Приложения B, например `cck_2g4_not_decoded`, `ht_vht_he_not_decoded`, `ble_extended_not_decoded`, `only_one_20mhz_slice`, `wpa_payload_hidden`).
- `legacy_only_visibility` (bool) = `true`, если данные сущности получены только из legacy OFDM (всегда для v1; влияет на caveats R2/R3).

**E. Энергетика/канал (channel-level, из channelized потока или готовых метрик `analyze_cf32`):**
- `rms_dbfs`, `noise_dbfs` (P10 1 мс), `max1ms_dbfs`, `activity_db`, `frac_above`, `events` — переиспользовать формулы `survey_wifi_channels.analyze_cf32`.
- `burst_count_per_s`, `periodicity_peak` (нормированная ACF огибающей 1 мс на лагах 20–1000 мс), `periodicity_lag_ms` — только как вспомогательные (не доказательство).

**F. MAC/трафик (по сущности):**
- `n_frames`, `n_mgmt`, `n_ctrl`, `n_data`, `n_qos_data`, `n_beacons`, `n_probe_req`, `n_probe_resp`, `n_auth`, `n_assoc`, `n_deauth`, `n_action`.
- `mpdu_bytes_total` (Σ `mpdu_bytes`), `data_bytes_total`, `data_bytes_up`, `data_bytes_down`, `data_bytes_direct`; `downlink_frac = data_bytes_down / max(data_bytes_up+data_bytes_down,1)`; `asymmetry = (down − up)/(down + up)` (0 при отсутствии data).
- `visible_airtime_frac_lower_bound = Σ duration_us / (t_obs_s·1e6)` по всем FCS-ok кадрам сущности; помечать как нижнюю оценку; для AP — по data-кадрам и отдельно всего.
- `protected_frac` (data), `retry_frac` (data), `qos_media_tid_frac` (доля QoS Data с TID 4–7 среди QoS data), `tid_hist` (dict 0..15 → count).
- `rate_hist` (dict Mbps → count для data), `rate_mean_mbps`; `len_p50_data`, `len_p90_data`, `len_entropy_data` (Shannon по 32 лог-бинам размеров MPDU data-кадров; 0 если < 5 кадров).
- `client_count` (уникальные client по data), `pair_count`; `probe_ssid_diversity` (число уникальных SSID в probe_req от клиентов этой сущности), `directed_probe_frac`.
- `seq_gap_frac` — доля переходов seq с разрывом > 1 среди data-кадров сущности (вспомогательный, при потерях/хопинге ненадёжен).
- `beacon_interval_ms_median`, `beacon_interval_jitter_ms` (по фактическим временам beacon'ов; при < 3 beacon — null).
- `ifi_p50_ms`, `ifi_cv` (CV = std/mean интервалов между data-кадрами в одном направлении; интервалы через границу снимков/паузы **исключаются**; считается по направлению с ≥ 30 кадрами; иначе null), `data_rate_bps = data_bytes_total·8 / t_obs_s`.
- `rssi_mean_dbfs`, `rssi_std_db` (по `preamble_dbfs` кадров сущности; относительные величины).
- `drone_like_ssid` (bool), `drone_like_oui` (bool), `vendor_labels[]`, `mac_random_client_frac` (доля уникальных клиентов с LAA), `bssid_laa` (bool для AP).
- `remote_id_valid_packs`, `remote_id_distinct_basic_ids`, `remote_id_broadcast` (bool).

**Правила формирования значений:** если данных недостаточно — `null` и признак не участвует в правиле (не подменять нулём); в `features.jsonl` писать `computed_from: {n_frames_data, t_obs_s}`.

### 5.7 `wifi_rules.py` и конфиг `config/traffic_rules.json`

Вход: `entity`, словарь признаков, список identifier-событий (RID/DroneID), `blind_spots`. Выход: `Assessment` (см. §2, §7.3). Пороги — в JSON; значения ниже — **начальные для пилота**, менять только с обновлением версии конфига и прогоном регрессии.

Порядок (первое сработавшее правило задаёт класс; ниже — только если выше не сработало):

| Правило | Условие (v1 default) | Результат |
|---|---|---|
| **R0 DroneID** | есть identifier `source=dji_droneid`, `valid=true`, `n_frames ≥ 1` | `DRONE_LINK`, `evidence_level=id_confirmed`, `score_drone=0.99`, evidence `DJI_DRONEID_DECODED` |
| **R1 Remote ID** | `remote_id_valid_packs ≥ 2` и `remote_id_distinct_basic_ids ≥ 1` (повторяемость в ≥ 2 кадрах) | `DRONE_LINK`, `evidence_level=id_broadcast`, `score_drone=0.90`, `unauthenticated=true`, evidence `REMOTE_ID_BROADCAST_VALID` + caveat «неаутентично» |
| **R1b RID неполный** | `remote_id_valid_packs == 1` при отсутствии R0/R1, либо есть ошибки структуры | `UNKNOWN`, `reason_code=drone_like_unconfirmed`, `score_drone=0.45`, evidence `REMOTE_ID_SINGLE_OR_MALFORMED` |
| **R2 Drone-like + поведение (вторичное правило)** | `drone_like_ssid or drone_like_oui` **и** `t_obs_s ≥ 1.5` **и** `n_fcs_ok ≥ 20` **и** `n_data ≥ 20` **и** ≥ 2 из 3 составных критериев: **(A)** `client_count == 1 and pair_count == 1`; **(B)** медиа-поток: (`|asymmetry| ≥ 0.5` и `data_bytes_total ≥ 65536`) **или** (`visible_airtime_frac_lower_bound ≥ 0.25` и `len_p50_data ≥ 500`); **(C)** `ifi_cv ≤ 0.6` при ≥ 30 data-кадрах в одном направлении | `DRONE_LINK`, `evidence_level=behavioral`, `score_drone = min(0.75, 0.55 + 0.05·k)` (k = 2 или 3), evidence по каждому выполненному критерию + caveats `legacy_only_visibility`, `no_drone_id_in_decoded_frames` |
| **R2b Drone-like без поведения** | `drone_like_ssid or drone_like_oui` (или direct link с drone-vendor), но R2 не выполнен | `UNKNOWN`, `reason_code=drone_like_unconfirmed`, `score_drone = min(0.45, 0.20 + 0.10·k)` (k — число выполненных критериев R2) |
| **R3 Ordinary** | не R0–R2b; `phy_decode_ratio ≥ 0.4`; `n_fcs_ok ≥ 10`; `t_obs_s ≥ 1.0`; есть управленческий/инфраструктурный профиль: (`n_beacons ≥ 1` или `n_probe_req+n_probe_resp ≥ 3` или `client_count ≥ 1`) и нет аномального признака (`n_stf_candidates ≥ 10` и `phy_decode_ratio < 0.2` — не R3) | `ORDINARY_WIFI`, `evidence_level=none`, `score_drone=0.10` (если не было `drone_like_*`) или ≤ 0.30; evidence `ORDINARY_PROFILE`, `NO_DRONE_ID_OBSERVED` (нейтральный, с caveat о покрытии) |
| **R4 Unsupported / anomalous** | (a) `n_stf_candidates ≥ 10` и `phy_decode_ratio < 0.2` и `n_fcs_ok < 5` → `UNKNOWN`, `reason_code=unsupported_traffic`, `score_drone=0.30`; (b) `n_stf_candidates < 10` и `activity_db ≥ 12` и `events ≥ 3` (аномальная энергия без STF) → `UNKNOWN`, `reason_code=anomalous_energy`, `score_drone=0.35` | `UNKNOWN` с указанным `reason_code`; evidence `UNDECODABLE_OFDM_ACTIVITY`/`ANOMALOUS_ENERGY_NO_PREAMBLE` |
| **R5 Default** | всё остальное | `UNKNOWN`, `reason_code=insufficient_coverage`, `score_drone=0.15` (или `drone_like_unconfirmed` 0.3, если `drone_like_*`), evidence `LOW_COVERAGE`/`NO_ACTIVITY` |

Обязательные ограничения правил:
- **Поведение вторично.** R2 — единственное правило, дающее `DRONE_LINK` без ID; оно требует `drone_like_*` и ≥ 2 из 3 критериев и ограничено `score_drone ≤ 0.75`. Без `drone_like_*` поведенческий профиль (асимметрия, видео, один клиент) сам по себе **не** даёт `DRONE_LINK`: максимум `ORDINARY_WIFI` или `UNKNOWN`.
- `score_drone` никогда не равен 1.0, кроме R0 (0.99); `ORDINARY_WIFI` не выдаётся при `drone_like_*` без снятия подозрения.
- R0/R1 работают даже при низком PHY-покрытии (идентификатор важнее).
- Если `t_obs_s < 1.0` или `n_fcs_ok < 5` — допустимы только R0/R1b/R5; поведенческие правила не применяются.
- Пороговые значения §5.7/Приложения A — **гипотезы до пилота**, а не результат измерений; менять только с увеличением `version` конфига и прогоном регрессионных тестов. После Phase 4 (пилот) фиксируется `traffic-rules-1.0`.
- Каждое `Assessment` содержит `evidence[]` (коды — Приложение C; положительные, отрицательные, покрытие) и `caveats[]`: например «WPA2/3 payload не анализируется», «2.4 CCK 2/5.5/11 Мбит/с и short preamble не декодируются», «DSSS 1 Мбит/с: только long preamble», «DroneID не проверялся» (если `--dji` не передан), «HT/VHT/HE не декодируются — современный дрон без ID может быть не виден», «legacy OFDM DATA: поведенческие признаки смещены к старым устройствам».
- `ORDINARY_WIFI` при `legacy_only_visibility=true` всегда имеет caveat «вывод только по legacy OFDM/management; HT/VHT/HE и BLE-не-ID не исключены».
- `score` не вероятностный: в v1 не писать «вероятность»; в UI — «оценка/уровень улик».
- Порядок сущностей в `assessment.json`: сначала `AP`, затем `PAIR` (сортировка по `bssid`, `client`), затем `DIRECT` (по паре адресов); внутри — по `channel.center_hz`. Дубликаты сущностей не создавать.

---

## 6. CLI `analyze_traffic.py` (v1)

```text
# одиночный снимок
python analyze_traffic.py --file <cf32|cs16> --fs 20000000 --center-mhz 5785 \
  [--band 2.4|5] [--channel <n>] [--offsets -5,0,5] [--seconds N] \
  [--outdir out/<name>] [--config config/traffic_rules.json] [--dji] [--verbose]

# сессия из нескольких снимков (предпочтительно для поведения)
python analyze_traffic.py --session dataset/sessions/<id>/session.json \
  [--config config/traffic_rules.json] [--dji] [--verbose]
```

- Вход: одиночный `--file` или `--session <session.json>` — список снимков `[{file, fs, center_mhz, band, channel, started_utc, offsets_mhz, label?}, ...]` с общим `session_id` и `capture_id` для каждого снимка. `--dir` (обход каталога) — v1.1. `--fs`/`--center-mhz` брать из соседнего `.json` (`sample_rate_hz`, `center_hz`), если есть и не заданы явно; в `--session` параметры берутся из манифеста.
- Профиль по умолчанию для одиночного 5-ГГц канала — **20 MSPS** (`wifi5`); 30.72 MSPS включать только для `--offsets` в 2.4 или для DroneID-совместимых записей.
- `--offsets` (МГц) для 30.72 MSPS: по умолчанию для band 2.4 и центра на сетке 5 МГц — `-5,0,5` (каналы ch−1, ch, ch+1 — проверить, что центры в пределах ±6 МГц); для 5 ГГц — `0`. Каждому offset — свой `ChannelInfo`: `center_hz = capture_center_hz + offset·1e6`; номер канала определять по сетке (2.4/5), если центр совпадает; иначе `null`.
- `--session`: снимки одного канала склеиваются в одну временную шкалу: `t_session = snapshot_start_s + t_capture_s`, `snapshot_start_s` — из манифеста (по `started_utc` относительно первого снимка; если UTC нет — последовательно по длительностям снимков); `T_obs = Σ длительностей`, паузы → `coverage.gaps`. Сущности (BSSID/клиент) объединяются по ключу между снимками; IFI не считается через паузы. Одиночный `--file` — сессия из одного снимка.
- `--dji`: только если `fs ∈ {15.36e6, 30.72e6}` и файл подходит декодеру; запустить `scan_droneid_channels.decode_channel(path, fs)` (или `samples2djidroneid_win.py`), преобразовать JSON-кадры в `identifier`-события; ошибки декодера не должны ронять анализ (писать в `warnings`, `identifier` отсутствует). Время декодера — десятки секунд; не включать по умолчанию.
- `--seconds N`: взять первые N секунд (для быстрых тестов); при `N > 2` и 30.72 — предупреждение о лимите снимка.
- Выход в `--outdir` (по умолчанию `out/traffic/<capture_id или session_id>/`):
  - `events.ndjson` — frame/candidate/remoteid/identifier события (в каждом есть `capture_id`, `snapshot_start_s`);
  - `features.jsonl` — по одной строке на сущность + channel-level (для сессии — агрегат по снимкам + `per_snapshot[]`);
  - `assessment.json` — `{schema:"s2d.traffic.assessment.v1", capture|session:{...}, channel_assessments:[...], entities:[Assessment...], warnings:[...]}`;
  - `summary.md` — человекочитаемо: таблица сущностей (class, reason, score, evidence_level, n_frames/n_fcs, coverage, blind spots), топ-5 улик, что не проверено;
  - `capture_analysis.json` — метаданные прогона (версии, конфиг, хэши, время).
- Код возврата: 0 — анализ выполнен (даже если всё `UNKNOWN`); 2 — ошибка входа/неподдерживаемый формат; 3 — внутренняя ошибка (с traceback в stderr).
- Детерминизм: без случайных величин; UTC берётся из `.json` захвата, иначе `null`; в `assessment.json` не включать время запуска (в `capture_analysis.json` можно).

### 6.1 Формат `Assessment` (v1, пример)

```json
{
  "schema": "s2d.traffic.assessment.v1",
  "capture_id": "wifi_5_5785_30.72",
  "entity": {"kind": "ap", "band": "5", "center_hz": 5785000000.0, "bssid": "aa:bb:cc:dd:ee:ff", "client": null, "channel": 157},
  "class": "UNKNOWN",
  "reason_code": "insufficient_coverage",
  "evidence_level": "insufficient",
  "score_drone": 0.15,
  "evidence": [
    {"code": "LOW_DECODE_RATIO", "value": 0.29, "effect": "coverage", "text": "Декодировано 9 из 31 STF-кандидата"},
    {"code": "NO_DRONE_ID_OBSERVED", "value": null, "effect": "neutral", "text": "DroneID не проверялся; Remote ID в декодированных beacon не найден"}
  ],
  "caveats": ["WPA2/3 payload не анализируется", "HT/VHT/HE не декодируются", "2.4 CCK beacon не декодируется"],
  "coverage": {"n_snapshots": 1, "t_obs_s": 2.0, "t_span_s": 2.0, "gaps_total_s": 0.0,
               "n_stf_candidates": 31, "n_ltf_ok": 12, "n_signal_ok": 10, "n_fcs_ok": 9,
               "phy_decode_ratio": 0.29, "blind_spots": ["ht_vht_he_not_decoded", "ble_extended_not_decoded", "only_one_20mhz_slice"]},
  "summary": "Канал 157, 2 с: 9 кадров legacy OFDM, SSID example; улик дрона нет, но покрытие низкое (29%) — вывод не сделан."
}
```

---

## 7. Интеграция с существующим кодом

- `wifi_phy.py`: добавить `ChannelInfo`, `channelize_20m`, `scan_stream`; `decode_stream` оставить обёрткой; CLI `--fs`, `--center-mhz`, `--offset-mhz` (v1: один offset). Исправить статистику и возврат кандидатов.
- `survey_wifi_channels.py`: переиспользовать `analyze_cf32` для энергетических признаков (на файле/срезе; для channelized потока — вынести общую функцию `energy_metrics(x, fs)` без чтения файла).
- `n0rma/remoteid.py`: не импортировать из `n0rma` по пути (пакет не в sys.path) — скопировать/адаптировать в `samples2djidroneid/remoteid.py` с MIT-атрибуцией; регулярки `DRONE_SSID`/`CAMERA_SSID` вынести в `data/heuristics.json`.
- `scan_droneid_channels.py`: `--dji` использует `decode_channel`; формат JSON DroneID не менять.
- `wifi_live_web.py` / `wifi_live.html`: **не трогать в v1**. В v1.1 — «near-live» цикл снимков (см. §5.11): фоновый worker с очередью, `analysis_lag_s`/`coverage`, без блокировки UI и без заявлений о реальном времени 30.72 MSPS.

### 5.9 `ble_remoteid.py` (новый, входит в v1)

- Приём advertising-каналов BLE: 37 = 2402 МГц, 38 = 2426 МГц, 39 = 2480 МГц; **`fs = 4 MSPS`** (2 MSPS устройство не принимает — проверено; 2.5 MSPS — минимум, 4 MSPS даёт 4 отсчёта/символ), один канал за снимок; 1 с на канал = 16 МБ cs16; по Ethernet 16 МБ/с — легко. Профиль захвата `ble`: `fs=4e6`, gain 40–50 дБ, 0.5–1 с на канал; RF BW ~4 МГц (проверить в Phase 0, что нет АЧХ-провала/алиасов).
- Демодулятор: дискриминатор `angle(x[n+1]·conj(x[n]))`, GFSK BT=0.5 (LE 1M, dev ±250 кГц), 4 отсчёта/символ, оценка CFO по преамбуле, поиск `AA = 0x8E89BED6` (на воздухе байты `D6 BE 89 8E`), PDU: header 2 байта (type, length), payload, CRC24 (init `0x555555` для advertising). Dewhitening — LFSR `x^7+x^4+1`, seed `0x40 | channel`. Принимать только пакеты с **валидным CRC24**; сохранять `addr` (AdvA), `pdu_type`, `rssi_dbfs`.
- Разбор AD-структур: **только `0x16` Service Data** — 16-бит UUID little-endian `FA FF` (`0xFFFA`), затем app code `0x0D`, counter, message pack. Вариант `0xFF`/company `0xFFFF` в ревизии 3 удалён как неподтверждённый (в ASTM/OpenDroneID Bluetooth RID — Service Data `0xFFFA`). Парсер и валидатор — общий `remoteid.validate_pack()`, событие `s2d.traffic.remoteid.v1` с `source="ble_service_data"`.
- Обязательно: юнит-тест на синтетическом BLE-пакете (модулятор в тесте, dewhiten+CRC), тест на реальном вещателе (телефон/трекер) для проверки CRC до появления дрона; при отсутствии валидного CRC пакет не считается событием.
- Ограничение: extended advertising (BLE 5, secondary channels) — не в v1; legacy advertising (ADV_IND/ADV_NONCONN_IND/ADV_SCAN_IND/SCAN_RSP) — в v1. Если BLE Remote ID идёт только extended — фиксировать `blind_spot: ble_extended_not_decoded`.

### 5.10 `wifi_dsss.py` (новый, входит в v1)

- 802.11b 1 Мбит/с, длинная преамбула: PHY: 11 Мчип/с Barker (11 чипов), DBPSK 1 Мбит/с; вход 20 MSPS (или channelized 20 МГц).
- Приём: корреляция с Barker-последовательностью → символы 1 МГц; поиск long preamble (128 бит sync + SFD `0xF3A0`), PLCP header 48 бит (SIGNAL, SERVICE, LENGTH, CRC16; header на 1 Мбит/с DBPSK), затем payload `LENGTH` байт на 1 Мбит/с. Проверка CRC16 заголовка и FCS (CRC32) PSDU.
- Выход — те же `FrameEvent`/`candidate` с `phy.rate_mbps = 1.0`, `phy.modulation = "dsss_dbpsk"`, `phy.coding_rate = "1/2"` (или `"n/a"`), чтобы MAC-парсер и признаки работали без изменений.
- В v1 декодируются только 1 Мбит/с long preamble (проверено по IEEE 802.11b-1999: long PLCP preamble+header передаются на 1 Мбит/с DBPSK). Short preamble имеет header на 2 Мбит/с DQPSK и в v1 не входит; для 2/5.5/11 Мбит/с (CCK/DQPSK) и short preamble — `blind_spot`, кандидаты по энергии не создаём (сложно отличить от помехи).
- Приёмка: синтетический 1 Мбит/с beacon (Barker+DBPSK) декодируется; на реальной 2.4-записи число декодированных beacon'ов сравнивается с энергетическим числом AP; если реальные AP в записи только 11g OFDM — тест на синтетике обязателен.

### 5.11 Live-режим (v1.1, «near-live»)

По решению владельца live нужен. Проверка ревизии 3: **Ethernet `ip:192.168.1.11`** — 2-с снимок 20 MSPS занимает 2.66 с, но непрерывный 20 MSPS не держится (10 с за 13.3 с, устойчиво ≈ 15 MSPS); 30.72 MSPS — тем более нет; **BLE 4 MSPS — почти реальное время** (1 с за 1.11 с); RNDIS — только fallback. Проектируем near-live с приоритетом Ethernet и снимков:
- Транспорт по умолчанию для `monitor` — **Ethernet `ip:192.168.1.11`, 20 MSPS** (5 ГГц — один канал; 2.4 — один канал 20 МГц за раз либо 30.72-снимок для 3 перекрывающихся). Если Ethernet недоступен — RNDIS-снимки 2 с.
- Режим `snapshot-loop` (гарантированный): SDR паркуется на выбранный канал, делает буферизованный снимок 2 с (cs16 во временный файл), сразу запускает анализ в фоновом процессе/потоке; UI получает `assessment` с `captured_at`, `t_obs_s`, `n_snapshots`, `age_s`, `coverage`, `unswept`. Цель обновления одного канала: **≤ 8 с по Ethernet (20 MSPS)** и ≤ 15 с на RNDIS-fallback; фактический цикл зависит от `link_bench` и скорости анализа (анализ может перекрываться со следующим захватом; если не успевает — дроп старых блоков с явным счётчиком).
- Потоковый вариант: для **BLE 4 MSPS** — штатный (16 МБ/с, 1 с за 1.11 с): непрерывный приём в буфер/очередь с анализом пакетов. Для **Wi-Fi 20 MSPS** непрерывный поток допустим только если Phase 0 подтвердит устойчивые ≥ 20 MSPS (сейчас 10 с за 13.3 с — нельзя); иначе только `snapshot-loop`. При отставании анализа — дроп старых блоков/переход на `snapshot-loop` и пометка `degraded=true`. 30.72 MSPS в поток не заявлять.
- Для быстрого «энергетического» UI можно сохранить существующий потоковый режим на пониженной частоте (≤ 6–8 MSPS по RNDIS, если подтверждена устойчивость; по Ethernet — 20 MSPS), но без PHY-декода он помечается `energy_only=true`.
- Цикл каналов: 2.4 (центр 2437 → ch5/6/7 через 30.72-снимок или по одному 20 MSPS; при необходимости отдельные снимки для ch1/6/11) → 5 ГГц (выбранные каналы) → BLE (37/38/39 по 0.5–1 с, 4 MSPS; для BLE можно отдельный быстрый цикл, т.к. 16 МБ/с); DroneID-каналы — отдельным расписанием/по кнопке, т.к. декодер медленный.
- Никаких обещаний «мгновенного обнаружения»: в UI показывать возраст последнего наблюдения и какие каналы/диапазоны не опрашивались (`coverage.unswept`).
- Взаимодействие с существующим `wifi_live_web.py`: `snapshot-loop` добавляется как новый режим `monitor`; SDR-guard сохраняется; аудио/энергетические карточки остаются; `ACTIVE` не смешивается с классом.
- `record_antsdr_cf32.py`: не менять поведение по умолчанию; для v1 добавить в документацию ограничение на длительность 30.72 (≤ 2 с) и RF BW ≤ 30.72 МГц при 30.72 MSPS; `--keep-cs16` использовать для архива.

---

## 8. Тестирование и приёмка

### 8.1 Уровни тестов (все без SDR)

1. **PHY loopback (pytest):** `tests/wifi_tx_sim.py` генерирует 802.11a/g кадры (STF/LTF/SIGNAL/DATA) для 8 MCS (6…54), с опциями `--cfo`, `--snr`; `wifi_phy.decode_stream` (через `channelize_20m` при `fs=30.72`) возвращает исходный PSDU и `fcs_ok=true`. Проверить: все 8 MCS; CFO ±50 кГц; SNR 12/20/30 дБ; шум → 0 кадров; битая FCS не попадает в `frames`, но есть `candidate(data_fail)`.
2. **Channelizer:** синтетический кадр на offset −5/0/+5 МГц при fs=30.72; декодируется на нужном offset, отсутствует на соседних; `t_capture_s` совпадает с эталоном ±1 мкс (проверка задержки ресемплинга); offset +10 МГц → `ValueError`.
3. **MAC:** синтетические PSDU (собираются в тесте): beacon (SSID, DS, RSN, vendor IE RID), probe_req/resp, data ToDS/FromDS/0,0/1,1, QoS с TID, Order/HT Control, addr4, retry, protected; проверить поля/роли/направления; обрезанный PSDU → `parse_ok=false`/None без исключений.
4. **Remote ID:** валидный pack (Basic ID + Location), невалидный размер, count=0, мусорные координаты, одиночный/повторный → `valid`, `errors`, повторяемость. Взять эталонные сообщения OpenDroneID (open source) как golden; проверить, что `n0rma`-парсер не падает на мусоре.
5. **Сессии/признаки:** синтетический поток событий: AP+2 клиента, AP+1 клиент с видео-профилем, direct-link, probe-only; проверить `client_count`, `asymmetry` (знак/величина), `airtime`, IFI, дедупликацию дублей. Отдельный тест `--session` из 2 снимков по 2 с с паузой 3 с: `t_obs_s=4`, `t_span_s=7`, `gaps_total_s=3`, IFI не содержит интервала через паузу, сущности объединены по ключу, `n_snapshots=2`.
6. **Правила:** таблица «вход → класс/reason/evidence_level/score»: R0, R1 (2 pack), R1b (1 pack), R2 (drone-like + 2 из 3 критериев; score ≤ 0.75), R2b, R3, R4a/b, R5; проверить, что `ORDINARY_WIFI` невозможен при low coverage и при `drone_like_*`, что без `drone_like_*` асимметричный видеопоток не даёт `DRONE_LINK`, что `legacy_only_visibility` всегда даёт caveat, что R2b/R3 не выдают `DRONE_LINK`; проверить все коды `evidence[]` из Приложения C.
7. **BLE/DSSS (Phase 3):** синтетический BLE-пакет (GFSK на 4 MSPS → дискриминатор → dewhiten → CRC24 → AD `0x16` Service Data UUID `0xFFFA`, app code `0x0D`) и синтетический DSSS 1 Мбит/с beacon (Barker+DBPSK → PLCP long preamble → CRC32) декодируются, MAC/RID-парсеры принимают результат.
8. **E2E:** `analyze_traffic.py` на трёх существующих записях + на новой контрольной записи; повтор на сессии из 3 снимков.
9. **Регрессия детерминизма:** два запуска → одинаковые NDJSON/JSON (кроме UTC-полей).

### 8.2 Phase 0 gate (обязателен до написания MAC/фич)

- Синтетика: все 8 MCS проходят loopback.
- Реальный 5 ГГц: на `wifi_5_5785_30.72.cf32` (2 с) после исправления — либо ≥ 10 FCS-ok кадров с SSID/BSSID (тогда используются существующие данные), либо, если в записи нет legacy-кадров, **новая контрольная запись 2 с @ 20 MSPS (профиль `wifi5`; допустимо 30.72 MSPS) на канале собственного 5-ГГц AP** (idle + 1 клиент) даёт ≥ 10 FCS-ok кадров. Без этого гейт не пройден.
- Реальный 2.4: на `wifi_24_2437_30.72.cf32` channelizer −5/0/+5 выдаёт кандидатов по каналам (и, если в записи есть legacy OFDM, FCS-ok кадры); измерить, сколько beacon'ов CCK потеряно (по энергетике/ожиданию).
- Тишина: `wifi_5_5180_30.72.cf32` → 0 FCS-ok; `UNKNOWN/insufficient_coverage`, 0 ложных `DRONE_LINK`.
- Лимит снимка и линк (часть уже проверена 29.12.2026, результаты — в `docs/link_bench.md`):
  - **проверено:** Ethernet `ip:192.168.1.11` доступен; 20 MSPS 2 с — 2.66 с; 20 MSPS 10 с — 13.3 с (устойчиво ≈ 15 MSPS, непрерывный 20 MSPS не держится); 30.72 MSPS 1 с — 2.08 с; 4 MSPS 1 с — 1.11 с; RNDIS 0.5 с @ 20 MSPS — 1.71 с, @ 30.72 — 2.47 с; 2 MSPS BLE не поддерживается (readback 56 MSPS), 2.5/4 MSPS работают;
  - **осталось проверить:** максимальная длина буферизованного снимка при 30.72 (2 с подтверждено; проверить 3 и 5 с) и при 20 MSPS; потери/джиттер при 10-с потоке 30.72 MSPS по Ethernet (не для real-time, только для оценки времени снимка); захват BLE на 4 MSPS (реальный BLE-эфир, CRC24, RF BW 4 МГц); RF BW ≤ 30.72 МГц при 30.72 MSPS без алиасов (тон за полосой).
- Проверить энергетику/декодирование 20 MSPS-снимка 5 ГГц (новый контрольный снимок) — не хуже, чем 30.72.

### 8.3 Критерии приёмки v1

- Все тесты §8.1 зелёные; PHY/MAC/Remote ID покрыты ≥ 85% строк (по возможности).
- `analyze_traffic.py` на 5785 и 2437 завершается за ≤ 60 с на запись 2 с (30.72 MSPS с тремя offset; для 20 MSPS — ≤ 40 с) и выдаёт полный набор выходов; сессия из 3 снимков — ≤ 150 с.
- **Поведенческая классификация вторична:** есть тест, что без `drone_like_*` и без ID асимметричный видеопоток/один клиент не дают `DRONE_LINK`; R2 при `drone_like_*` + 2 из 3 критериев даёт `DRONE_LINK` с `evidence_level=behavioral` и `score_drone ≤ 0.75`; все `Assessment` с поведенческими уликами содержат caveat `legacy_only_visibility` и «HT/VHT/HE не декодируются».
- Phase 3 (входит в v1): `wifi_dsss.py` декодирует синтетический 1 Мбит/с beacon и ≥ 1 реальный beacon на 2.4-записи (если такой есть); `ble_remoteid.py` проходит синтетический тест (dewhiten+CRC24) и даёт валидный CRC24 на реальном BLE-вещателе; BLE RID-события проходят тот же валидатор, что и Wi-Fi RID. При отсутствии реального RID-вещателя тест на синтетике обязателен, а в отчёте — `caveat: ble_rid_real_broadcaster_not_verified`.
- v1.1 (near-live): на контрольном цикле из 2 каналов и BLE обновление одного Wi-Fi-канала **≤ 8 с по Ethernet (2-с снимок 20 MSPS)** и ≤ 15 с на RNDIS-fallback; в каждом сообщении есть `age_s`, `coverage`, `unswept`, `energy_only`; при переполнении очереди старые снимки дропаются с явным счётчиком, UI не блокируется. Непрерывный 20 MSPS-режим по Ethernet допускается только после подтверждения устойчивых ≥ 20 MSPS (в проверке 10 с за 13.3 с — не подтверждено), поэтому гарантированный режим — `snapshot-loop`; BLE 4 MSPS может идти потоком.
- На тихой записи — `UNKNOWN/insufficient_coverage`; на записи только с VHT/HE (если PHY их не декодирует) — `UNKNOWN/unsupported_traffic`, не `ORDINARY_WIFI` и не `DRONE_LINK`.
- Ручная проверка 3–5 записей: все FCS-ok кадры имеют валидный MAC-парсинг; `summary.md` не содержит координат/лишних MAC (приватность).

---

## 9. Пилотный датасет (исправленный под реальное железо)

- **Бюджет:** свободно 95 ГБ на D:; лимит пилота — 20 ГБ. Формат архива — **cs16** (int16 I/Q, 4 байта/сэмпл): 2 с @ 30.72 MSPS = 245.8 МБ; 2 с @ 20 MSPS = 160 МБ; 2 с @ 15.36 MSPS = 122.9 МБ; 1 с @ 4 MSPS (BLE; 2 MSPS не поддерживается) = 16 МБ. cf32 получать конвертером при анализе (или писать сразу для мелких срезов). Для 5 ГГц и одиночных 2.4-каналов по умолчанию — 20 MSPS.
- **Единица сессии:** папка `dataset/sessions/<id>/` с одним или несколькими снимками (`snap_00.cs16`, `snap_01.cs16`, …), `session.json` (список снимков, fs/center/rf_bw/gain/UTC, паузы), `manifest.json` (сценарий, устройства, метки, present_from/to), `notes.md`. Для «поведения» — 3–5 последовательных снимков по 2 с на одном канале с паузами (фиксировать UTC/`tune_id` каждого), а не один длинный поток; для 2.4 с 30.72 каждый снимок даёт 3 перекрывающихся канала.
- **Объём пилота:** 40–60 снимков (2 с) на 2.4 и 5 ГГц: фон/тишина (8–10), роутер idle/видео/загрузка (10–12), телефон idle/видеозвонок/YouTube (8–10), IP-камера/IoT (5–6), DroneID-каналы 2 с (как есть), дрон/пульт (10–15 снимков в режимах idle/видео/полёт). При среднем ~0.2 ГБ на снимок это **≈ 8–15 ГБ cs16** — укладывается в лимит 20 ГБ; перед записью проверять свободное место (нужно ≥ 15 ГБ запаса).
- **Дрон есть** (решение владельца): положительные снимки обязательны; до их появления R2 не настраивается и ML не обучается — проверяются R0/R1 и негативы. Зафиксировать модель/пульт, диапазоны, включён ли Remote ID и DroneID, режимы видео.
- **Разметка:** на уровне снимка/интервала, манифест с `session_id`, `device_id`, `scenario`, `labels[]`; MAC/SSID в манифесте — только для служебных целей, в признаки как идентификаторы не попадают (только OUI/random/имя-эвристика). Group split по `session_id`/`device_id`; band-out и time-out — в v2.

---

## 10. Этапы, трудоёмкость, выходы

| Этап | Содержание | Выход / gate | Оценка |
|---|---|---|---|
| **Phase 0 — PHY gate + замеры линка** | Синтетический TX + тесты; отладка `wifi_phy` (LTF/SIGNAL/DATA/FCS); `channelize_20m`; `scan_stream` с кандидатами/статистикой; замеры: Ethernet (20 MSPS 2 с = 2.66 с; 20 MSPS 10 с = 13.3 с → поток ≈ 15 MSPS; 30.72 1 с = 2.08 с; 4 MSPS 1 с = 1.11 с) и RNDIS; осталось: макс. длина снимка (3/5 с), 4 MSPS BLE в реальном эфире, полоса/алиасы, контрольный снимок 20 MSPS 5 ГГц | Все 8 MCS на синтетике; ≥10 FCS-ok на реальном 5 ГГц (5785 или новая запись от своего AP); тишина 5180 — 0; channelizer −5/0/+5; заполнен `docs/link_bench.md`; профили и `MAX_SNAPSHOT_S` зафиксированы | 2–5 дней (гейт; при проблемах с PHY — до выяснения) |
| **Phase 1 — MAC и события** | `wifi_mac.py`, `remoteid.py` (парсер+валидатор), `wifi_events.py`; тесты | `parse_psdu` на синтетике и реальных кадрах; RID-валидaтор; NDJSON-схемы | 2–3 дня |
| **Phase 2 — сессии/фичи/правила/CLI** | `wifi_sessions.py`, `wifi_features.py`, `wifi_rules.py`, `config/traffic_rules.json`, `analyze_traffic.py` (`--file` и `--session`); E2E на существующих записях | `assessment.json`/`summary.md`; тесты R0–R5 (упрощённые R2: 3 критерия); тест сессии из 2–3 снимков; детерминизм; критерии §8.3 | 3–5 дней |
| **Phase 3 — идентификаторы и слепые зоны (входит в v1)** | (а) `ble_remoteid.py`: BLE Remote ID GFSK на SDR (**4 MSPS**, каналы 37/38/39, AD `0x16` UUID `0xFFFA`); (б) `wifi_dsss.py`: DSSS 1 Мбит/с DBPSK long preamble для 2.4 beacon/RID; (в) DroneID-адаптер `--dji`; (г) OUI/heuristics | BLE RID декодируется на синтетике и реальном вещателе (CRC24 ok); DSSS 1 Мбит/с декодирует beacon (синтетика + реальная запись); `--dji` на семплах | 3–6 дней |
| **Phase 4 — пилот и настройка** | Контрольная запись 5 ГГц от своего AP; 40–60 снимков cs16 (включая положительные с дроном/пультом); разметка; прогон; уточнение порогов (версия конфига); отчёт | Отчёт о покрытии/ложных тревогах; замороженный конфиг v1 | 3–5 дней |
| **v1.1 — near-live/UI** | Режим `monitor` в `wifi_live_web.py`: транспорт по умолчанию Ethernet `ip:192.168.1.11`; цикл 2-с снимков 20 MSPS, фоновая очередь, `assessment` в WS, панель в `wifi_live.html` (§5.11); без блокировки UI; цель обновления канала ≤ 8 с (Ethernet) / ≤ 15 с (RNDIS fallback); BLE 4 MSPS — потоком; Wi-Fi 20 MSPS потоком — только после подтверждения устойчивых ≥ 20 MSPS (сейчас нет) | UI показывает `age_s`/`coverage`/`unswept`; `energy_only` явно отделён; SDR-guard сохранён; критерий приёмки v1.1 в §8.3 | после v1 |
| **v2 — ML** | ≥100–200 размеченных сессий, group/device/band split, калибровка, сравнение с правилами | Калиброванные вероятности + SHAP; только после проверки | после датасета |

**Первый шаг — Phase 0.** Начинать с MAC/правил до прохождения PHY-гейта нельзя: без реального потока FCS-ok кадров признаки и пороги будут строиться на воздухе.

---

## 11. Решения владельца (29.12.2026) и политика по умолчанию

1. **Дрон/пульт есть** → Phase 4 включает положительные снимки (idle/на земле, видео, полёт) на 2.4 и 5 ГГц + 2 с на каналах DroneID; перед записью фиксировать модель, диапазоны, включён ли Remote ID, режим видео. До записи R2 остаётся непроверенным на реальных данных.
2. **Контрольная запись 5 ГГц от своего AP разрешена** → Phase 0 включает снимок 2 с @ **20 MSPS** (профиль `wifi5`; при необходимости 30.72) на канале своего AP (idle + клиент с трафиком) для PHY-гейта; хранить в `dataset/ref_5g/` с манифестом.
3. **BLE Remote ID и DSSS 1 Мбит/с — в v1** (Phase 3 обязательна, не «потом»): `ble_remoteid.py` + `wifi_dsss.py` (§5.9–5.10). Это расширяет v1 на ~3–6 дней; без них v1 считался бы неполным для 2.4 ГГц и BLE-дронов.
4. **Хранение сырых данных (ответ «не знаю») — политика по умолчанию, пока владелец не изменит:**
   - сырые IQ-записи (cf32/cs16) — только локально, **не** в git и не в публичные отчёты. Неразмеченные исследовательские записи в `dataset/raw/` — 30 дней; **размеченные сессии** в `dataset/labeled/` (и `dataset/ref_5g/`) хранятся локально до конца пилота и обучения ML (нужны для повторной проверки/переразметки), после чего — отдельное решение владельца (удалить сырьё, оставив `events`/`features`/манифест, или продлить). Доступ к `dataset/labeled/` — только на этой машине;
   - полные MAC/SSID/координаты — только в локальных `events.ndjson`, `features.jsonl`, `manifest.json` (доступ на машине); в `summary.md` и любых публичных материалах MAC маскировать (`aa:bb:cc:…`), SSID чужих сетей заменять на `<ssid>`/хеш, координаты DroneID/Remote ID и оператора не выводить;
   - для ML-датасета хранить агрегированные признаки и метки; MAC — хеш с солью, SSID — только булевы/регекс-флаги и хеш; сырьё — временно, по мере разметки;
   - `--dji` координаты и серийники — локально; в `summary.md` можно серийник (маскированный) и факт «DroneID подтверждён», без координат;
   - перед публикацией любого отчёта — ручная проверка на MAC/SSID/координаты. Владелец может ослабить/ужесточить правило, но это должно быть зафиксировано в `capture_analysis.json` (`privacy_profile`).
5. **Live нужен** → v1.1 «near-live» (§5.11). Проверено 29.12.2026: Ethernet ANTSDR `ip:192.168.1.11` доступен; 2-с снимок 20 MSPS — 2.66 с, но непрерывный 20 MSPS не держится (10 с за 13.3 с, ≈ 15 MSPS); 30.72 MSPS — нет; BLE 4 MSPS — почти реальное время (1 с за 1.11 с). Транспорт по умолчанию — **Ethernet**; гарантированный режим — цикл 2-с снимков 20 MSPS (цель ≤ 8 с/канал), RNDIS — fallback ≤ 15 с. Wi-Fi 20 MSPS потоком — только после подтверждения устойчивых ≥ 20 MSPS; BLE 4 MSPS можно потоком. Энергетический потоковый UI без PHY — только `energy_only`. 30.72 MSPS live не заявлять; задержка < 1–2 с при необходимости — отдельная задача.
6. **OUI-база** — по умолчанию только курируемая `data/oui_drone.csv` (без внешних зависимостей и лицензионных вопросов); полную OUI-базу подключать опционально путём к локальному `manuf`/CSV через конфиг (не требуется для v1).

**Остаются открытыми только детали, не блокирующие старт:** модель дрона/пульта и режимы для Phase 4; конкретный канал своего 5-ГГц AP для контрольной записи; нужно ли в v1.1 расписание каналов (по умолчанию: 2.4 — центр 2437 (ch5–7) + отдельные 1/6/11; 5 ГГц — 36/149/157; BLE 37/38/39).

---

## Приложение A. Конфиг `config/traffic_rules.json` (значения по умолчанию v1)

```json
{
  "version": "traffic-rules-1.0",
  "thresholds": {
    "min_t_obs_s_behavior": 1.5,
    "min_fcs_ok_behavior": 20,
    "min_data_frames_behavior": 20,
    "r2_min_conditions": 2,
    "min_t_obs_s_general": 1.0,
    "min_fcs_ok_general": 10,
    "ordinary_min_decode_ratio": 0.4,
    "unsupported_min_stf_candidates": 10,
    "unsupported_max_decode_ratio": 0.2,
    "anomaly_min_activity_db": 12.0,
    "anomaly_min_events": 3,
    "asymmetry_abs": 0.5,
    "asymmetry_min_bytes": 65536,
    "airtime_lower_frac": 0.25,
    "len_p50_data_bytes": 500,
    "ifi_cv_max": 0.6,
    "ifi_min_frames": 30
  },
  "scores": {"r0": 0.99, "r1": 0.90, "r2_base": 0.55, "r2_step": 0.05, "r2_cap": 0.75,
             "r1b": 0.45, "r2b_base": 0.20, "r2b_step": 0.10, "r2b_cap": 0.45, "r3": 0.10,
             "r4a": 0.30, "r4b": 0.35, "r5": 0.15},
  "oui_table": "data/oui_drone.csv",
  "heuristics": "data/heuristics.json"
}
```

## Приложение B. Обязательные `blind_spots` в v1

- `cck_2g4_not_decoded` — 802.11b CCK 2/5.5/11 Мбит/с и short preamble не декодируются; DSSS 1 Мбит/с DBPSK декодируется (`wifi_dsss.py`).
- `ht_vht_he_not_decoded` — 802.11n/ac/ax data не декодируются; видны как STF/SIGNAL-кандидаты (`data_fail`).
- `ble_extended_not_decoded` — BLE Remote ID принимается только в legacy advertising (каналы 37/38/39); extended advertising BLE 5 не декодируется.
- `ble_channel_dwell` — BLE-каналы опрашиваются по очереди (0.5–1 с на канал), поэтому пакет на неопрашиваемом канале может быть пропущен.
- `only_one_20mhz_slice` — при fs=20 MSPS виден только один 20 МГц канал.
- `dji_only_ocusync2` — DroneID-адаптер покрывает только OcuSync 2.0 и запускается только по `--dji`.
- `wpa_payload_hidden` — payload data при Protected=1 не анализируется.
- `legacy_only_visibility` — поведенческие признаки доступны только для legacy OFDM DATA; 11n/ac/ax DATA, CCK 2/5.5/11 и extended BLE не видны; отсутствие поведенческих улик не означает отсутствие дрона.

## Приложение C. Коды `evidence[]` и их эффекты

Каждый элемент `evidence[]`: `{"code": "...", "value": <число|строка|null>, "effect": "positive_drone|negative_drone|coverage|neutral|caveat", "text": "..."}`. Свободные коды не допускаются — только из списка (расширение — с версией схемы).

| Код | Когда | effect |
|---|---|---|
| `DJI_DRONEID_DECODED` | R0: identifier `dji_droneid`, `valid=true`, `n_frames≥1` | positive_drone |
| `REMOTE_ID_BROADCAST_VALID` | R1: ≥2 валидных pack, повторяемость; `unauthenticated=true` | positive_drone |
| `REMOTE_ID_SINGLE_OR_MALFORMED` | R1b: 1 pack или ошибки структуры | neutral/caveat |
| `DRONE_LIKE_NAME_OR_OUI` | сработал `drone_like_ssid` или `drone_like_oui` | positive_drone (слабый) |
| `SINGLE_CLIENT_PAIR` | критерий R2 (A): один клиент/пара | positive_drone (слабый) |
| `MEDIA_LIKE_FLOW` | критерий R2 (B): асимметрия+объём или airtime+длина | positive_drone |
| `REGULAR_DATA_FLOW` | критерий R2 (C): низкий `ifi_cv` при ≥30 кадрах | positive_drone |
| `ORDINARY_PROFILE` | R3: декодируемый инфраструктурный профиль | negative_drone |
| `NO_DRONE_ID_OBSERVED` | R3: ID-улики не найдены в декодированных кадрах | neutral (с caveat о покрытии) |
| `UNDECODABLE_OFDM_ACTIVITY` | R4a: STF-кандидаты есть, декодирование низкое | coverage |
| `ANOMALOUS_ENERGY_NO_PREAMBLE` | R4b: энергия без STF-кандидатов | coverage (suspicious) |
| `LOW_COVERAGE` | R5: мало данных/тишина | coverage |
| `LOW_DECODE_RATIO` | `phy_decode_ratio` ниже порога | coverage |
| `CONFLICTING_EVIDENCE` | улики противоречат друг другу | neutral |
| `LIMITED_LEGACY_VISIBILITY` | всегда при `legacy_only_visibility=true` | caveat |
| `WPA_PAYLOAD_HIDDEN` | в записи есть Protected data | caveat |
| `DRONEID_NOT_CHECKED` | `--dji` не передан или декодер не запускался | caveat |
| `BLE_EXTENDED_NOT_DECODED` | BLE-профиль без extended advertising | caveat |
| `ID_UNAUTHENTICATED` | R1: Remote ID не аутентичен | caveat |

Если позже добавляется новый код, он сначала попадает в этот перечень и в тест полноты (каждый код из правил присутствует в приложении).
