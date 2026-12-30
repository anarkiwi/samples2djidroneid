# Анализ трафика и поведенческая классификация дронов на ANTSDR Rev.C

**Статус:** инженерный план; существующий код не изменялся, SDR не запускался.  
**Дата:** 29.12.2026.  
**Область:** пассивный приём на ANTSDR Rev.C (AD9364, 1T1R, libiio, 15.36/30.72 MSPS в текущих скриптах), рабочий каталог `D:\research`, основной проект `samples2djidroneid`.  
**Цель:** отличить по наблюдаемому трафику (а) дрон / пульт / FPV-видеолинк, (б) обычные Wi-Fi-устройства и (в) неопознанное/подозрительное, с оценкой уверенности и понятным объяснением.

> Главный принцип: **не пытаться расшифровывать WPA2/WPA3 и не делать вид, что «нет DroneID» означает «нет дрона»**. Максимально используем три уровня доказательств: (1) декодируемые идентификаторы (DJI DroneID, ASTM F3411 Remote ID), (2) физический уровень и 802.11 MAC-заголовки, которые видны без расшифровки, (3) поведение сессии во времени. Поведенческие признаки — это приоритизация и объяснение, а не замена идентификатору.

---

## 0. Краткие выводы

1. **Сейчас реально доступно:**
   - энергетика канала (1 мс окна, 256-биновый спектр, 50 мс кадры, живой дашборд) — `survey_wifi_channels.py`, `wifi_live_web.py`, `wifi_live.html`;
   - пассивная запись cf32 (`record_antsdr_cf32.py`) и офлайн-декодер **DJI DroneID OcuSync 2.0** (`samples2djidroneid_win.py`, `scan_droneid_channels.py`);
   - заготовка **своего 802.11a/g OFDM-декодера** `wifi_phy.py`: возвращает PHY-метаданные и PSDU с проверкой FCS, но **не разбирает MAC-заголовки**, не поддерживает 802.11n/ac/ax, DSSS/CCK и A-MPDU, не является потоковым и не имеет тестов в репозитории;
   - в `n0rma` есть готовые **парсеры ASTM F3411 Remote ID** для Wi-Fi vendor IE (OUI `FA:0B:BC`) и BLE service data `0xFFFA`, а также эвристики OUI/SSID. Это парсеры для хостового Wi-Fi/BLE-сканера, а не SDR-детектор; в SDR-пайплайн их нужно встроить и проверить.
2. **Главный пробел для пункта 4** — не классификатор, а **слой событий**: PHY → MAC-заголовок → каноническое событие → сессия (BSSID/клиент/направление) → признаки окна → правила/скоринг → объяснение. Без MAC-парсера и channelizer'а «анализ трафика» сведётся к энергетике.
3. **Практичный MVP (1–2 недели):** офлайн/полу-онлайн CLI-анализ записанных cf32: `wifi_mac.py` + `wifi_events.py` + `wifi_features.py` + `wifi_rules.py` + `analyze_traffic.py`; использовать 30.72 MSPS для 20 МГц Wi-Fi; для 2.4 ГГц добавить извлечение 3 полных 20 МГц каналов из одного 30.72 MSPS захвата; для 5 ГГц — один канал. Затем встроить фоновый worker и сообщение `assessment` в `wifi_live_web.py` / `wifi_live.html`.
4. **Первый приоритет в правилах:** DJI DroneID (валидное декодирование) и ASTM F3411 Remote ID (валидная структура + повторяемость) → высокая уверенность; «похожий на дрон» SSID/OUI/P2P + поведенческий профиль → средняя; только аномальная энергетика без декодирования → `UNKNOWN_SUSPICIOUS`, не «дрон».
5. **Ограничения, которые нельзя обойти дизайном:** шифрование payload; 2.4 ГГц beacon'ы часто DSSS/CCK 1 Мбит/с (наш OFDM-приёмник их не видит); 802.11n/ac/ax data и 80 МГц VHT/HE не декодируются legacy-приёмником; один канал за раз; хопинг теряет короткие кадры; MAC-рандомизация; удалённый ID не аутентичен и его может не быть; DJI DroneID — только OcuSync 2.0. Поэтому в интерфейсе всегда показываем **покрытие наблюдения** и пишем «не обнаружено», а не «чисто».

---

## 1. Что уже есть в рабочем каталоге

### 1.1 `samples2djidroneid`

| Компонент | Что делает (проверено по коду/документации) | Ограничения для пункта 4 | Как используем |
|---|---|---|---|
| `record_antsdr_cf32.py` | Настраивает AD9364 через `iio_attr`, снимает `iio_readdev`, конвертирует cs16 → cf32; пишет `.cf32` и `.json` (`center_hz`, `sample_rate_hz`, `gain_db`, `rf_bandwidth_hz`, `samples`, `rms_dbfs`, `captured_utc`). Поддерживает 15.36/30.72 MSPS. | Один RX; перестраивает SDR; guard вынесен в сканеры. | Источник сырья и метаданных для анализа. |
| `wifi_live_web.py` | FastAPI + WebSocket; `LiveEngine` управляет потоком `iio_readdev` или файлом; `_frame_message()` считает 1 мс огибающую и 256-биновый спектр; режимы `single` и `survey` (обход 38 каналов, dwell 0.6 с, 0.1 с settle); SDR-guard. | Нет PHY/MAC-декодирования; 50 мс кадр — это энергетика, не кадры 802.11; survey 0.6 с слишком короток для поведения. | Точка интеграции фонового анализа и UI. |
| `survey_wifi_channels.py` | `analyze_cf32()`: RMS, peak, max 1 мс, `activity_db`, `frac_above`, `events`; обзор 2.4/5 ГГц; активность относительно baseline полосы. | Только энергетика; не различает Wi-Fi и не-Wi-Fi; 15.36 MSPS по умолчанию. | Быстрый фильтр «где есть активность»; признаки L1. |
| `scan_droneid_channels.py` | Записывает 2 с на каждый известный канал DroneID (2.4: 2399.5, 2414.5, 2429.5, 2434.5, 2444.5, 2459.5, 2474.5 МГц; 5.8: 5721.5, 5731.5, 5741.5, 5756.5, 5761.5, 5771.5, 5786.5, 5801.5, 5816.5, 5831.5 МГц), затем офлайн параллельно запускает `samples2djidroneid_win.py`; guard `wait_for_idle()`. | Долгий офлайн-декод; только DroneID; во время записи SDR занят. | Отдельный «глубокий» детектор DroneID; его JSON-результаты подаём в общий слой событий. |
| `samples2djidroneid_win.py`, `decode_djidroneid.py` | Офлайн-запуск Octave-пайплайна и разбор кадров; JSON-поля: `framelen`, `msgtype`, `version`, `seqno`, `state_info`, `serial_no`, `longitude`, `latitude`, `height`, `altitude`, `velocity_*`, `yaw`, `phone_app_latitude/longitude`, `home_latitude/longitude`, `product_type`, `crc` и др. | Только OcuSync 2.0; вход cf32 15.36/30.72; по `WINDOWS_PORT.md` 2 с на 30.72 MSPS декодировались ~20.8 с; требует патченный `dji_droneid`, Octave и `turbofec`. | Источник сильнейшего признака `dji_droneid_decoded`. |
| `wifi_phy.py` | Чистый NumPy/SciPy 802.11a/g OFDM: `stf_metric()`, `find_stf_regions()`, `refine_packet()`, `parse_signal_bits()`, `decode_frame_at()`, `decode_stream()`; проверяет FCS; возвращает `mbps`, `modulation`, `rate`, `length`, `n_sym`, `cfo_hz`, `snr_est_db`, `evm_mean`, `psdu`, `preamble_dbfs`, `preamble_over_noise_db`, `ltf_corr`. | Только legacy OFDM (6…54 Мбит/с); нет MAC-парсера; нет channelizer'а; нет потоковой обработки; нет 11n/ac/ax, DSSS/CCK, A-MPDU; `decode_stream()` при `fs != 20e6` ресемплит **весь** массив и не сдвигает частоту; вызов из CLI по умолчанию ожидает `--fs 20e6`; в `tests/` нет тестов `wifi_phy`. | Ядро L2 для legacy-кадров; требует отладки/валидации и обвязки. |
| `wifi_live.html` | 7 карточек энергетики, обзор каналов, спектр, водопад, огибающая; WebSocket-команды `start/survey/stop/set_channel/status`; обрабатывает `status`, `frame`, `channel`. | Нет панели трафика/классификации. | Добавить панель `assessment` и покрытие/причины. |
| `WINDOWS_PORT.md` | Фиксирует проверенные факты: реальная запись 2 с 2429.5 МГц/30.72 MSPS без дрона → `no DroneID frames detected`; `selftest_mini2.py` декодирует 10 кадров; энергетический обзор 28.12.2026 на реальных записях; предупреждение об общем доступе к SDR. | — | Проверенная опора для плана и тестов. |

**Реальные записи, уже лежащие в `recordings/` (проверено):**
- `wifi_verify_20261228/wifi_24_2437_30.72.cf32` — 2 с, 30.72 MSPS, центр 2437 МГц; по `verify_summary.json`: активны каналы 3–7, RMS −61.1…−66.8 dBFS, периодичность огибающей ~48–50/97–99 мс.
- `wifi_verify_20261228/wifi_5_5785_30.72.cf32` — 2 с, 30.72 MSPS, центр 5785 МГц (канал 157): активен канал 157, `frac_above=0.103`, 147 всплесков, периодичность ~49–50/99 мс, спектр активности 5776.7–5793.3 МГц.
- `wifi_verify_20261228/wifi_5_5180_30.72.cf32` — 1 с, 30.72 MSPS, центр 5180 МГц: почти тишина, один 1 мс глитч (используется как отрицательный контроль).
- `scan_20261228T085307Z/` — 16 каналов DroneID по 2 с, 15.36 MSPS; во всех `n_frames=0`, `empty=true`.
- `recordings/droneid_2429.500MHz_30.72MSPS_*.cf32` — 2 записи по 2 с без DroneID.

### 1.2 `n0rma` и соседние проекты

| Проект / файл | Что там есть | Можно ли использовать напрямую | Вывод для нас |
|---|---|---|---|
| `n0rma/n0rma/remoteid.py` | `parse_pack()`, `parse_message()`, `from_ble_service_data()`, `from_wifi_vendor_ie(data_hex)`. Разбирает 25-байтовые сообщения ASTM F3411 и message pack; поля `basic_id`, `id_type`, `ua_type`, `lat/lon`, `speed_ms`, `alt_m`, `height_agl_m`, `status`, `operator_lat/lon`, `operator_id`, `description`. | Парсеры чистые, без сетевых зависимостей. `from_wifi_vendor_ie()` ждёт hex-строку; в SDR-пути удобнее добавить bytes-обёртку. | Берём парсинг в слой событий. **Не** считать его криптографически проверенным: аутентификации/CRC в этом коде нет; нужна проверка правдоподобия (валидные типы, длина pack, повторяемость, рост счётчика). |
| `n0rma/n0rma/det_wifi.py` | `DRONE_SSID`, `CAMERA_SSID` (регулярки), `parse_iw()`, `WifiDetector` через `iw`/`nmcli`, поиск vendor IE `fa:0b:bc`. | Это Linux-сканер хостового Wi-Fi-адаптера, не SDR. Регулярки и логику можно переиспользовать. | Взять `DRONE_SSID`/`CAMERA_SSID` как эвристики с пометкой «слабая/средняя улика». |
| `n0rma/n0rma/oui.py` | `is_random()` (локально администрируемый бит), `vendor()`, `classify()`; списки `DRONE_VENDORS`, `CAMERA_VENDORS`, `IOT_VENDORS`; читает `/usr/share/ieee-data/oui.txt` и `/usr/share/nmap/nmap-mac-prefixes`. | На Windows этих файлов нет; нужен локальный OUI-справочник или таблица из `n0rma`. | `is_random` и списки вендоров переносим; OUI-базу кладём в `data/`. |
| `n0rma/n0rma/det_ble.py` | `classify_adv()` и `BLEDetector` на `BleakScanner` (Linux/BlueZ); Remote ID BLE service data `0xFFFA` с app code `0x0D`. | Это BLE-адаптер хоста, не наш SDR. | Полезно как эталон полей Remote ID и как отдельный «внешний» сенсор в будущем; в текущий SDR-пайплайн не входит. |
| `n0rma/n0rma/det_sdr.py` | RTL-SDR (`rtl_power`) 136 МГц–1.32 ГГц, обнаружение всплесков по baseline. | Не покрывает 2.4/5.8 ГГц; другой приёмник. | Не используем; полезен только как пример baseline-логики. |
| `DroneSecurity` | Референсный приёмник DJI DroneID OcuSync 2.0 (NDSS'23), примеры `samples/mini2_sm`, `samples/mavic_air_2`, описание структуры: Zadoff-Chu, 0.644 мс пакеты, ~600 мс интервал. | Его формат DroneID — не Wi-Fi Remote ID; исходники полезны как эталон декодера. | Используем локальные семплы для регрессии DroneID; в статьях — обоснование «DroneID не равен Remote ID». |
| `dji_droneid` | reverse-engineering DroneID: 2.4/5.8 частоты, ~600 мс период, ~10 МГц (15.56 МГц с guard), 9 OFDM-символов, ZC. | WIP; не про Wi-Fi трафик. | Подтверждает PHY-сигнатуру DroneID для кандидатных признаков. |
| `SkyFusion-CUAS` | Полностью синтетическая симуляция мультисенсорного слияния (РЛС/РЧ/ОЭ), EKF, оценка угрозы, объяснимые вклады факторов. | Реальных RF-данных нет; это не источник сигналов. | Полезен концептуально: «журнал улик» и объяснение вклада факторов; не источник метрик и не датасет. |
| `drone-detector` | Компьютерное зрение (YOLO/RF-DETR) по изображениям/видео. | Не RF. | Не относится к задаче; полезен только как пример честного разбора false alarms/утечек. |
| `rf-uav-detection-hybrid-dl` | Учебный гибрид 1D-ResNet + 2D-CNN на датасете Aloui et al. (Mendeley, DOI 10.17632/y3nv3ycdcv.1, CC BY 4.0). По локальному `REVIEW_RU.md` и `DATA.md`: метка = высота bbox, длина «IQ» = высоте PNG, IQ синтезирован из спектрограмм, 95.6% тестовых кропов имеют соседа из той же спектрограммы в train; классы — пороги высоты, а не реальные Drone/Wi-Fi/BT. | **Нельзя** использовать как источник правды или метрик. | Негативный контроль методологии: group split по сессии/записи, запрет synthetic-as-real, проверка утечек. |

### 1.3 Что из этого следует

- **DroneID и Remote ID — разные вещи.** `DroneSecurity` прямо подчёркивает: DJI DroneID — выделенный протокол, не Wi-Fi/BLE Remote ID; наш декодер покрывает только OcuSync 2.0. Наличие DroneID — сильная улика, отсутствие — ничего не говорит о Remote ID и наоборот.
- **Энергетический обзор уже работает, но не является классификацией трафика.** Всплески на 1 мс — это не кадры 802.11; они могут быть beacon'ами, DATA, Bluetooth, микроволновкой, помехой.
- **`wifi_phy.py` — хорошая заготовка, но пока не «готовый приёмник 802.11».** По коду он декодирует только legacy OFDM, возвращает PSDU, но не MAC; для реального трафика нужны channelizer, MAC-парсер, обработка неудачно декодированных кадров и проверка на существующих записях.
- **В коде сканеров URI по умолчанию `ip:192.168.1.11`.** В `WINDOWS_PORT.md` отмечено, что то же устройство доступно на `ip:192.168.2.1` и `usb:1.5.5`; для текущей конфигурации везде явно передавать `--uri ip:192.168.2.1` (это не меняет guard-логику).

---

## 2. Доступные слои данных на ANTSDR и что из них извлекать

### 2.1 Слои

| Слой | Что реально доступно на нашем SDR | Что извлекаем | Ограничение |
|---|---|---|---|
| **L0. IQ** | cf32 15.36/30.72 MSPS, один RX; живой поток 50 мс блоками или файл. | Сырьё для energy, PHY, channelizer. | Один канал за раз; 15.36 МГц — меньше 20 МГц; 30.72 МГц — комфортно для 20 МГц OFDM. |
| **L1. Энергетика и спектр** | 1 мс огибающая, 1024-точечный FFT → 256 бинов, 2 с rolling; уже в `wifi_live_web.py`. | RMS, шумовой пол, max 1 мс, `frac_above`, `events`, огибающая, грубая спектральная занятость (occupancy), периодичность. | 1 мс не разрешает форму 0.64 мс DroneID-всплеска; `events` — число пересечений порога, не число кадров. |
| **L2. 802.11 PHY** | Legacy 802.11a/g OFDM 6…54 Мбит/с (L-SIG + DATA) через `wifi_phy.py`. | `fcs_ok`, rate, modulation, длина PSDU, `cfo_hz`, `snr_est_db`, `evm_mean`, preamble power; число STF-кандидатов и доля успешных декодирований. | Нет 802.11b DSSS/CCK, 11n HT, 11ac VHT, 11ax HE, A-MPDU; 2.4 beacon'ы часто CCK 1 Мбит/с; 5 ГГц management — OFDM. |
| **L3. 802.11 MAC** | Заголовок кадра (24/30/32+ байта) и FCS; адреса, type/subtype, flags, duration, seq, QoS TID. | Тип/подтип, ToDS/FromDS, retry, protected, длительность, адреса, seq/frag, TID; для незашифрованных management — IEs (SSID, rates, DS, RSN, HT/VHT, vendor). | При WPA2/3 payload зашифрован → нет IP/портов/приложений/LLC; для protected management body может быть защищён (802.11w); 11n/ac/ax data не декодируются нашим PHY. |
| **L4. Broadcast-идентификаторы** | DJI DroneID OcuSync 2.0 (офлайн-декодер); ASTM F3411 Remote ID в Wi-Fi Beacon vendor IE (парсер `n0rma`) — если beacon декодирован. BLE Remote ID — пока нет в SDR-пайплайне. | `serial_no`, координаты/высота/скорость/home-координаты (DroneID); `basic_id`, `ua_type`, координаты, operator, статус (Remote ID). | DroneID — только часть DJI; Remote ID не аутентичен и отсутствует у многих; 2.4 Wi-Fi Remote ID может быть в CCK-beacon; BLE требует отдельного GFSK-приёмника/адаптера. |
| **L5. Поведение** | Всё, что выведено из L1–L3 за окна 1/5/30 с и сессии. | Направление и объём, airtime, длины/retry/rate, интервалы, периодичность, probe/assoc/beacon, число клиентов, асимметрия, стабильность. | Не видит зашифрованное приложение; зависит от покрытия и хопинга. |
| **L6. Оценка** | Пока нет. | Класс, калиброванная уверенность, журнал улик, объяснение, покрытие. | В MVP — правиловая Байесова/логит-подобная эвристика; ML — после набора сессий. |

### 2.2 Что физически видно при нашей полосе

- **15.36 MSPS**: комплексная полоса 15.36 МГц, тогда как 20 МГц OFDM занимает ~16.6–17.8 МГц; крайние поднесущие обрезаются, декодирование 11a/g неустойчиво. 15.36 годится для энергетики и для DroneID (~10 МГц), но **не** для полноценного 20 МГц Wi-Fi приёмника.
- **30.72 MSPS** (рекомендуемый режим для этого пункта; RF BW 40 МГц, как в `record_antsdr_cf32.py`): полная полоса 30.72 МГц.
  - В 5 ГГц (шаг каналов 20 МГц): в полосу полностью помещается **один** 20 МГц канал; соседние — только частично. Для декодирования записи нужен канал, выставленный в центр (например, 5785 МГц для ch157).
  - В 2.4 ГГц (шаг 5 МГц): при центре на сетке 5 МГц в полосу полностью помещаются **три** 20 МГц канала (например, при 2437 МГц это ch5=2432, ch6=2437, ch7=2442); каналы со сдвигом ±10 МГц и более видны лишь частично и для FCS-декодирования не годятся (но их энергия полезна). Это надо учитывать: `wifi_phy.decode_stream()` сам по себе декодирует только центр; нужен `channelize` на ±5 МГц.
- **Один RX, 1T1R**: нет когерентного многоканала и пеленгации; RSSI/preamble power — относительная величина в dBFS, зависит от gain/АРУ/частоты; направление и точное расстояние не извлекаем. Для классификации используем только относительную динамику и сравнение внутри одного захвата.
- **Формат файлов**: cf32 little-endian interleaved I/Q, `.json` содержит параметры захвата; для `wifi_phy.py` без `.json` нужно передавать `--fs`, `--seconds` и учитывать, что CLI по умолчанию `--fs 20e6`.

---

## 3. Признаки: что считать и что ожидать

Ниже — целевой набор признаков. Столбец «ожидание» — инженерная гипотеза для проверки на данных, а не гарантированное свойство. Для всех окон фиксируем `T_obs` (наблюдаемое время за вычетом перестроек/пропусков) и `coverage`.

Обозначения:
- `p_k` — мощность k-го 1 мс окна в dBFS; `E_k = 10 log10(mean(|x|²))`.
- `noise = P10(p)`, порог `T_E = noise + 6 дБ`, `frac_above = mean(p_k > T_E)`, `events = число фронтов 0→1`.
- `bytes` — длина PSDU без 4 байт FCS (`length - 4`); при агрегации (пока не поддерживается) длина агрегата.
- `airtime` — `duration_us / 1e6` из PHY (L-SIG), сумма за окно, делённая на `T_obs`.
- Все признаки считаются **на канал** и **на сущность** (BSSID/клиент/пара), не «вообще по эфиру».

### 3.1 L1: энергетика, спектр, временная структура

| ID | Признак | Формула / окно / единицы | Ожидание: дрон/пульт/FPV | Ожидание: обычный Wi-Fi | Ловушки |
|---|---|---|---|---|---|
| E1 | `rms_dbfs`, `noise_dbfs`, `max1ms_dbfs`, `activity_db` | уже есть: `10log10(mean power)`, `P10`, `max`, `max-noise`; окно 0.5–2 с | Может быть любой; само по себе не различает | Активность зависит от нагрузки | Шумовой пол зависит от gain/канала; не сравнивать между сессиями без нормировки |
| E2 | `frac_above`, `events`, `duty_cycle` | доля 1 мс окон выше `T_E`; число фронтов; 1–5 с | FPV-видео: высокая/непрерывная занятость; DroneID: редкие короткие всплески | Beacon'ы: низкая/средняя; data: переменная | 1 мс окна грубые; `events` ≠ кадры |
| E3 | `burst_len_ms` (median/P90), `gap_ms` | длины серий выше `T_E`; для DroneID нужно 0.05–0.1 мс разрешение (STFT/огибающая) | DroneID: ~0.6 мс на всплеск; FPV: длинные серии/непрерывно | Зависит от кадров/агрегации | На 1 мс DroneID «размазывается» в 1–2 бина |
| E4 | `ibi_median_ms`, `ibi_iqr_ms`, `periodicity_peak` | интервалы между всплесками; нормированная автокорреляция огибающей: `max_lag ACF(lag)`; окно ≥3 с | DroneID: ~600 мс; beacon'ы: ~102.4 мс (или иной настроенный интервал); FPV: периодичность кадров видео/управления | AP beacon'ы периодичны; data — нет | Периодичность может давать чужой AP; нужен MAC-слой |
| E5 | `occupied_bw_99_mhz`, `bandwidth_class` | ширина полосы, содержащей 99% excess power над медианой PSD; классы `<3`, `3–14`, `14–25`, `>25` МГц | DroneID: ~10 МГц; FPV/аналог: часто 4–10 МГц или шире; Wi-Fi: ~16.6–17.8 МГц (20 МГц), 40/80 — шире | 20/40/80 МГц OFDM; BLE ~2 МГц | Перекрытие каналов 2.4 ГГц; 80 МГц VHT/HE увидим только как широкую энергию |
| E6 | `psd_entropy`, `spectral_flatness` | энтропия/плоскостность среднего PSD в окне 100–500 мс | Широкополосный/OFDM-подобный сигнал | OFDM/DSSS | Не различает DroneID и Wi-Fi без полосы/формы |
| E7 | `non_wifi_burst_ratio` | доля всплесков энергии, для которых не найдено ни одного 802.11 STF-преамбула/декода; окно 2–10 с | Кандидат на не-Wi-Fi (FHSS/аналог/проприетарный) | Низкая, если покрытие хорошее | 2.4 CCK-beacon'ы тоже дадут «non-Wi-Fi» — не путать с дроном |
| E8 | `droneid_candidate_score` | число/доля всплесков с шириной 8–16 МГц (занимаемая ~10 МГц, с guard до ~15.6 МГц), длительностью 0.4–1.0 мс и `ibi` 600±120 мс; окно ≥3 с | Растёт при DroneID | Обычно нет | Это только **префильтр**; подтверждение — `samples2djidroneid_win.py` |
| E9 | `activity_regularity` | автокорреляция/энтропия интервалов; отношение P90/P10 длительностей | Управляющий линк периодичен; видео — стабильный поток | Веб/видео-стрим тоже может быть стабильным | Не использовать без направленности/идентификатора |

### 3.2 L2: PHY-метаданные 802.11 (на кадр, из `wifi_phy.py` + доработки)

| Поле | Как получаем | Зачем / что даёт | Ограничение |
|---|---|---|---|
| `fcs_ok` | остаток CRC32 = `0x2144DF1C` в `decode_frame_at()` | Отсев битых кадров, метрика качества | Сейчас `decode_stream()` **отбрасывает** кадры с `fcs_ok=false`, а STF-регионы без декода не возвращает — для coverage нужно вернуть статистику попыток |
| `mbps`, `modulation`, `coding_rate`, `n_sym`, `length`, `duration_us` | L-SIG (24 бита) + таблица `RATES` | Скорость/модуляция/длина; `n_sym = ceil((16 + 8·length + 6)/n_dbps)` (как в `parse_signal_bits`), полная длительность кадра `duration_us = 20 + 4·n_sym` (преамбула+SIGNAL 20 мкс, далее по 4 мкс на OFDM-символ) | Только legacy 6…54; для HT/VHT L-SIG — «legacy spoof»; `duration_us` — оценка по L-SIG, а не измерение занятости эфира |
| `cfo_hz`, `snr_est_db`, `evm_mean`, `ltf_corr` | `refine_packet()` и `decode_frame_at()` | Качество приёма, отсев ложных STF | `snr_est_db` — грубая оценка по LTF; EVM — диагностика |
| `preamble_dbfs`, `preamble_over_noise_db` | энергия LTF / медианный шум | Относительный уровень, сравнение в сессии | Не dBm; зависит от gain/АЧХ |
| `stf_regions`, `stf_fail_reason` | **нужно добавить** (сейчас не сохраняются) | `coverage = n_fcs_ok / n_stf_regions`; причина отказа (`signal`, `fcs`, `truncated`) | Без этого нельзя отличить «тихо» от «есть 11n/ac, но не декодируется» |
| `channel_offset_hz` | **нужно добавить** (channelizer) | Привязка кадра к 20 МГц каналу в 2.4/5 ГГц | Для 30.72 MSPS 2.4 — 3 полных канала |
| `l_sig_only` (позже) | L-SIG без DATA | Оценка длительности/занятости для HT/VHT/HE без декодирования payload | Не даёт MAC-адресов |

### 3.3 L3: MAC-поля, доступные без расшифровки

Заголовок 802.11 не шифруется (шифруется тело после заголовка, у WPA2/3 есть свой CCMP/GCMP заголовок уже в зашифрованной части). Поэтому из **каждого** успешно декодированного кадра (legacy) извлекаем:

| Поле | Размер / примечание | Использование в признаках |
|---|---|---|
| Protocol Version, Type, Subtype | 2 байта Frame Control | `frame_type`: mgmt / ctrl / data; `subtype`: beacon, probe req/resp, assoc req/resp, auth, deauth, action, data, QoS data, null, ACK, RTS/CTS, BlockAck… |
| ToDS, FromDS | 2 бита | Направление и роли адресов; `ToDS=1,FromDS=0` → client→AP; `0,1` → AP→client; `1,1` → WDS (нужен addr4) |
| MoreFrag, Retry, PwrMgmt, MoreData, Protected, Order | 6 бит | `retry_rate`, `protected_frac`, `power_save`, `more_data`, наличие HT Control |
| Duration/ID | 2 байта | Длительность среды/ID для PS-Poll; вспомогательно |
| Addr1 (RA), Addr2 (TA), Addr3 (BSSID/DA/SA) | 3×6 байт | Ключ сущности/сессии; роли AP/клиент; BSSID; OUI/рандомизация |
| Addr4 (SA) | 6 байт только при `ToDS=FromDS=1` | WDS/мост; отдельный случай |
| Sequence Control | 2 байта: fragment (4 бита), sequence (12 бит) | `seq_gap_rate`, `retry_dup` (retry с тем же seq), `frag_frac`, грубая оценка потерь |
| QoS Control | 2 байта для QoS Data/Null (subtype 8–15) | `tid` 0–15 (TID 4–7 — видео/голос), `amsdu_present` |
| HT Control | 4 байта при `Order=1` | Факт наличия (содержимое в MVP не нужно) |
| FCS | последние 4 байта PSDU | Проверка целостности; в `bytes` не включаем |

Правила ролей (для data-кадров):
- `ToDS=1, FromDS=0`: `addr1 = BSSID (RA)`, `addr2 = клиент (SA)`, `addr3 = DA`; направление **uplink** (клиент → AP).
- `ToDS=0, FromDS=1`: `addr1 = клиент (DA/RA)`, `addr2 = BSSID (TA/SA)`, `addr3 = SA`; направление **downlink** (AP → клиент).
- `ToDS=0, FromDS=0`: IBSS/adhoc/direct; `addr1=DA`, `addr2=SA`, `addr3=BSSID`; отдельный флаг «direct link» (важен для Wi-Fi Direct/пультов).
- `ToDS=1, FromDS=1`: WDS; `addr4` присутствует; не путать с обычным AP.

**Ограничения MAC-метаданных:** при `Protected=1` тело Data зашифровано, поэтому **недоступны** IP-адреса, порты, DNS, HTTP, RTP, TLS SNI, имена приложений, содержимое; для protected action/deauth тело тоже может быть недоступно. Всё, что можно утверждать о приложении, — только статистическая гипотеза по форме трафика (размеры/направление/периодичность), и её нельзя выдавать за факт.

### 3.4 L3/L4: management, IEs и идентификаторы

| Источник | Что извлекаем | Как используем | Оговорка |
|---|---|---|---|
| Beacon (0x08), Probe Response (0x05) | Fixed: timestamp, beacon interval (TU), capability; IE: SSID, Supported Rates, DS Parameter Set, TIM, RSN, HT/VHT Capabilities/Operation, Vendor Specific | BSSID, SSID, канал, `beacon_interval`, `protected_frac` (RSN), наличие 11n/ac | Beacon'ы 2.4 часто CCK 1 Мбит/с → не декодируются; 5 ГГц — OFDM, доступны |
| Probe Request (0x04) | SSID (часто broadcast), Supported Rates, DS, HT/VHT IEs, Vendor IEs | `probe_req_count`, `directed_probe_frac`, `probe_ssid_diversity`, признак поиска дрон-подобной SSID, P2P/random MAC | Много обычных телефонов шлют probe с рандомными MAC; не считать probe признаком дрона |
| Association/Auth/Reassoc/Deauth/Disassoc/Action | Capability, status, reason, IEs | `assoc_count`, `auth_count`, `deauth_count`, `status`; нормальность соединения; P2P/roaming | 802.11w может защищать body action/deauth; заголовок виден |
| Vendor IE (221) | OUI 3 байта + payload; `FA:0B:BC` → Remote ID Wi-Fi; `50:6F:9A` (Wi-Fi Alliance, P2P/NAN) и WPS и др. | Идентификатор Remote ID; P2P/Wi-Fi Direct как признак пульта/камеры/телефона | OUI можно подделать; P2P есть у многих обычных устройств |
| ASTM F3411 Remote ID Wi-Fi | `from_wifi_vendor_ie(payload_hex)` из `n0rma.remoteid`: `basic_id`, `ua_type`, `lat/lon`, `alt_m`, `height_agl_m`, `speed_ms`, `status`, `operator_lat/lon`, `operator_id`, `description` | Сильная улика «broadcast claims drone»; сохраняем с пометкой **unauthenticated**; проверяем повторяемость и правдоподобие | Нет аутентификации; проверка CRC/счётчика в `n0rma` не реализована — добавить проверки структуры/серии |
| OUI/SSID эвристики | `DRONE_VENDORS` / `DRONE_SSID` из `n0rma`; `CAMERA_SSID`; `is_random()` | `vendor_label`, `drone_like_ssid`, `mac_random`; слабые/средние признаки | Ложные срабатывания: `DJI_*` у соседа/демо, `camera` у обычной IP-камеры, OUI подделывается |
| DJI DroneID (вне 802.11) | JSON от `samples2djidroneid_win.py`: `serial_no`, `seqno`, координаты, `crc` | `DJI_DRONEID_DECODED` — сильнейшая улика; в признаки окна — `droneid_frames`, `droneid_interval_ms` | Только OcuSync 2.0; офлайн; отдельные частоты; не путать с Wi-Fi кадрами |
| BLE Remote ID (`0xFFFA`) | `from_ble_service_data()` (payload: app code 0x0D + counter + pack) | В будущем — отдельный сенсор BLE (хост-адаптер или SDR GFSK) | Сейчас SDR-пайплайн BLE не принимает; 20 МГц OFDM не подходит |

### 3.5 L5: поведенческие признаки сессий (метаданные, без расшифровки)

Окна: `1 с` (быстрая реакция), `5 с` (основное решение), `30 с` (медленный контекст). Для каждой сущности/сессии считаем только по наблюдаемому времени; если `T_obs` меньше порога — `coverage=low`, класс `UNKNOWN_SUSPICIOUS`.

| ID | Признак | Формула / определение | Ожидание: дрон/пульт/FPV (Wi-Fi-часть) | Ожидание: обычный Wi-Fi | Комментарий |
|---|---|---|---|---|---|
| B1 | `n_frames`, `n_mgmt`, `n_ctrl`, `n_data`, `type_frac` | counts за окно; доли | Если воздушный линк Wi-Fi: доминируют data + ACK/BlockAck; management мало после подключения | AP: заметная доля beacon/probe; клиенты: probe/auth/data | `n_frames` зависит от PHY-покрытия; всегда рядом `decode_coverage` |
| B2 | `bytes_dl`, `bytes_ul`, `asymmetry` | `A = (B_dl − B_ul)/(B_dl + B_ul)`; ∈[−1,1] | Видео с дрона на пульт/телефон: часто `A > 0` (downlink больше); управление — малый uplink | Телефон/ТВ-стрим тоже даёт `A > 0`; загрузка/камера — наоборот | Не использовать одиночно; комбинировать с ID/SSID/периодичностью |
| B3 | `airtime_frac`, `airtime_asym` | `Σ duration_us / (T_obs·1e6)`; по направлениям | FPV/видео: высокая и стабильная занятость; управление периодично | Веб/видео может быть высокой; IoT — низкой | `duration_us` из L-SIG; для 11n/ac не видно |
| B4 | `mean_phy_rate`, `rate_hist`, `mod_entropy` | распределение `mbps`/модуляций по data-кадрам | Если legacy-видео: низкие/средние rates; но современные дроны часто 11n/ac → не увидим | IoT/старые устройства — низкие rates; современные — 11n/ac (не видим) | Смещение выборки: видим только декодируемое |
| B5 | `len_mean`, `len_p50`, `len_p90`, `len_entropy` | длина PSDU (байты) по data-кадрам; энтропия гистограммы | Видео: крупные кадры + регулярность; управление: мелкие периодические | Смешанные размеры, высокая вариативность; но видеострим похож | Шифрование не мешает длинам PHY |
| B6 | `retry_rate`, `retry_burst_max`, `seq_gap_rate` | доля `Retry=1` среди data; max подряд; пропуски sequence | Хороший линк: низкий retry; при движении/помехах растёт | Зависит от среды; не специфично | Потери кадров при хопинге тоже дают `seq_gap` |
| B7 | `protected_frac`, `open_data_frac` | доля data с `Protected=1`; доля открытых data | Почти все современные — protected; открытые data — редкость/IoT | Почти все protected | Не признак дрона; полезно для понимания, что payload недоступен |
| B8 | `qos_tid_entropy`, `tid_video_frac` | распределение TID 0…15; доля TID 4–7 | Видео/голос: TID 4–7 чаще | Видеозвонки/стриминг тоже | Не специфично, но полезно для профиля «медиапоток» |
| B9 | `null_data_frac`, `pspoll_count`, `blockack_count` | доли/числа | Power save/сон | Обычные клиенты часто используют | Скорее контекст |
| B10 | `mgmt_frac`, `beacon_count`, `probe_req_count`, `probe_resp_count` | counts/доли mgmt | AP дрона: beacon'ы + probe resp; пульт/телефон: probe/auth | Инфраструктурный AP: beacon'ы, много probe от клиентов | 2.4 CCK-beacon'ы не увидим |
| B11 | `probe_ssid_diversity`, `directed_probe_frac`, `broadcast_probe_frac` | число уникальных SSID в probe request; доля directed | Пульт/телефон ищет конкретный SSID дрона | Телефон в ТЦ ищет десятки SSID; дома — 1–3 | Приватность: SSID может содержать чувствительные имена; хранить с ограничениями |
| B12 | `assoc_count`, `auth_count`, `deauth_count` | counts/окно | Одно соединение на линк, редко переподключения | AP: много клиентов/переподключений | ACK/assoc требуют декодирования mgmt |
| B13 | `client_count`, `pair_count`, `bssid_count` | уникальные MAC в ролях клиента/AP; пары | Дрон-AP часто 1 клиент (пульт/телефон); прямой линк | Домашний AP: несколько клиентов; но может быть 1 | Не абсолютно; у Drone AP может быть 2 (пульт+телефон) |
| B14 | `ifi_mean_ms`, `ifi_cv`, `ifi_entropy`, `periodicity_peak` | интервалы между data-кадрами; CV = std/mean; энтропия log-гистограммы; ACF | Управление периодично; видео — квази-стабильный поток | Веб/мессенджеры — «взрывной» трафик; видео — тоже стабильный | Считать по каждому направлению отдельно |
| B15 | `active_duration_s`, `seen_time_frac`, `first_seen_age` | время от первого до последнего кадра / `T_obs`; сколько окна присутствует | Мобильный линк появляется/исчезает; новый BSSID | Домашний AP присутствует постоянно | Хопинг и пропуски искажают |
| B16 | `rssi_mean`, `rssi_std`, `rssi_trend_db_s` | `preamble_dbfs` по кадрам; std; наклон линейной регрессии | Движение дрона/пульта → вариация; но и человек с телефоном | Статичный AP — стабильно | Некалиброванно; не использовать как дальность/направление |
| B17 | `mac_random_frac`, `oui_known_frac`, `vendor_label` | локально администрируемый бит у клиента/AP; OUI lookup | Рандомизация не исключает дрона; DJI OUI — сильная, но подделываемая улика | Телефоны часто рандомизируют; AP — редко | OUI-база нужна локально на Windows |
| B18 | `beacon_interval_ms`, `beacon_jitter_ms` | из IE (TU×1.024 мс) и фактические интервалы | AP дрона тоже периодичен | Обычно 102.4 мс | Не различает; полезно для качества |
| B19 | `decode_coverage`, `undecodable_fraction`, `abstain_reason` | `n_fcs_ok / n_stf_regions`; `1 − coverage`; причина | Если дрон на 11n/ac/ax — данные не декодируются, coverage низкий | На legacy-трафике выше | **Обязательное** поле каждого assessment |
| B20 | `has_droneid`, `has_remote_id_wifi`, `droneid_age_s`, `remote_id_age_s` | флаги/возраст из L4 | Прямые идентификаторы | Ложно лишь при подделке/ошибке парсера | Сильнейшие признаки; выносим в отдельный блок «идентификатор» |

### 3.6 Сводка «сигнатура → интерпретация»

| Наблюдение | Вероятная интерпретация | Что не даёт оснований утверждать |
|---|---|---|
| Валидно декодирован DroneID (CRC/структура, повторяемость ~600 мс) | Дрон DJI с OcuSync 2.0 | Не говорит, есть ли Wi-Fi, и не покрывает другие модели |
| Валидный ASTM F3411 pack в Wi-Fi Beacon vendor IE `FA:0B:BC`, повторяется | Broadcast заявляет Remote ID | Может быть подделан; не гарантирует наличие дрона физически; 2.4 CCK-beacon не увидим |
| Энергия: ~10 МГц всплески ~0.6 мс каждые ~600 мс, 802.11 не декодируется | Кандидат DroneID | Обычный широкополосный импульс/помеха; нужен декодер |
| 5 ГГц: стабильный OFDM-поток 20 МГц, направленность downlink, 1 клиент, свежий BSSID, SSID/OUI дрон-подобные | Похоже на Wi-Fi-дрон/пульт | Телефон+роутер с видеостримом; IP-камера; Wi-Fi Direct |
| Много BSSID, beacon'ы, probe от разных клиентов, смешанные размеры/типы, нормальное assoc/auth | Обычная Wi-Fi инфраструктура | Зашифрованный дрон может выглядеть так же на уровне MAC |
| Энергия в 2.4/5 ГГц вне 802.11-преамбул, скачки/широкополосные всплески, нет MAC | Неопознанная RF-активность (возможен FPV/аналог/проприетарный линк) | Нельзя называть дроном без дополнительных улик |
| Тишина в канале | Нет активности в наблюдаемой полосе/время | Дрон может работать на другом канале/быть выключен/использовать другую полосу |

---

## 4. Архитектура пайплайна

### 4.1 Поток данных

```mermaid
flowchart LR
    subgraph ACQ["Приём (SDR или файл)"]
        IQ["cf32 / живой iio_readdev<br/>15.36 или 30.72 MSPS"]
    end

    subgraph FAST["Быстрый путь (UI, 50 мс)"]
        EN["1 мс огибающая + 256-бин PSD<br/>wifi_live_web._frame_message"]
    end

    subgraph SLOW["Аналитический путь (фон, блоки 100–250 мс)"]
        CH["Channelizer 20 МГц<br/>offset -5/0/+5 МГц для 2.4"]
        PHY["802.11a/g PHY<br/>wifi_phy: STF/CFO/L-SIG/FCS"]
        MAC["802.11 MAC-парсер<br/>заголовок, IEs, Remote ID"]
        FAIL["События STF без декода<br/>coverage и причина"]
    end

    subgraph IDS["Идентификаторы (асинхронно)"]
        DJI["DJI DroneID<br/>samples2djidroneid_win.py / scan"]
        RID["n0rma.remoteid<br/>ASTM F3411"]
    end

    subgraph CORE["Ядро анализа"]
        EV["Канонические события<br/>NDJSON / SQLite"]
        SESS["Сессии и роли<br/>BSSID/клиент/направление"]
        FEAT["Признаки окон<br/>1 с / 5 с / 30 с"]
        RULES["Правила-бейзлайн<br/>+ журнал улик"]
        ML["ML-модель (позже)<br/>калибровка по сессиям"]
        OUT["Assessment<br/>класс + уверенность + причины + coverage"]
    end

    UI["wifi_live.html<br/>энергетика + панель классификации"]

    IQ --> EN --> EV
    IQ --> CH --> PHY
    PHY -->|FCS ok| MAC --> EV
    PHY -->|STF/SIGNAL fail| FAIL --> EV
    MAC --> RID --> EV
    DJI --> EV
    EV --> SESS --> FEAT --> RULES --> OUT
    FEAT --> ML --> OUT
    EN --> UI
    OUT --> UI
```

### 4.2 Модули и ответственность

| Модуль (новый/изменяемый) | Ответственность | Ключевые функции/структуры |
|---|---|---|
| `wifi_phy.py` (доработать) | PHY-декод и «неудачные» PHY-события | `channelize_20mhz(x, fs, offset_hz) -> np.ndarray@20e6`; `scan_stream(...) -> (frames, phy_candidates, stats)`; сохранить обратную совместимость `decode_stream()` и CLI |
| `wifi_mac.py` (новый) | Разбор PSDU: MAC-заголовок, адреса/роли, IEs, Remote ID, FCS | `parse_psdu(psdu: bytes, phy: dict) -> MacFrame`; `parse_ies(payload: bytes) -> list[Ie]`; `extract_remote_id(ie) -> dict|None`; `lookup_oui(mac)`; `is_random_mac(mac)` |
| `wifi_events.py` (новый) | Канонические события + NDJSON | dataclass/TypedDict `EnergyEvent`, `PhyCandidate`, `FrameEvent`, `DroneIdEvent`, `RemoteIdEvent`, `Assessment`; `schema_version`; конвертеры из старых JSON/`wifi_phy`/n0rma |
| `wifi_sessions.py` (новый) | Сессии, роли, ключи, TTL, хопинг | `SessionTracker.observe(event) -> updates`; ключи `(channel, bssid)`, `(channel, bssid, client)`; роли AP/client/direct; `tune_id`, `observed_ms`, `gap`; истечение по TTL |
| `wifi_features.py` (новый) | Признаки окна и сессии | `extract_window_features(events, t0, t1, coverage) -> dict`; `extract_session_features(session, window)`; версии признаков |
| `wifi_rules.py` (новый) | MVP-правила и объяснения | `assess_entity(entity, features, ids) -> Assessment`; `Evidence(code, value, direction, text)`; пороги в `config/traffic_rules.json` |
| `wifi_classifier.py` (позже) | Калиброванная ML-модель и fallback | `load_model()`, `predict(features)`, `calibrate(...)`; при отсутствии модели — только `wifi_rules` |
| `analyze_traffic.py` (новый) | Офлайн-CLI по файлу/каталогу | `python analyze_traffic.py --file ... --rate 30.72e6 --center-mhz 5785 [--dji] [--outdir ...]`; выдаёт `events.ndjson`, `features.jsonl`, `assessment.json`, `summary.md` |
| `capture_session.py` (новый, обёртка) | Размеченная запись | Вызывает `record_antsdr_cf32.py`, пишет `manifest.json` (сценарий, метка, канал, дистанция, антенна, заметки, UTC) |
| `wifi_live_web.py` (доработать) | Фоновая очередь анализа, WS-сообщения | `LiveEngine.analysis_queue`, `_analysis_worker()`, буфер блоков, `assessment` в WS, поля `coverage`/`dropped_blocks` в `status`/`frame` |
| `wifi_live.html` (доработать) | Панель классификации | `handleAssessment(m)`, таблица сущностей: класс, уверенность, причины, coverage, «только энергия»/«нет декода» |
| `tests/test_wifi_mac.py`, `tests/test_wifi_features.py`, `tests/test_wifi_rules.py`, `tests/test_channelizer.py` (новые) | Регрессия без SDR | Синтетические PSDU/IE, golden JSON, проверка ролей/направлений, Remote ID pack, границы окон |

### 4.3 Схема события и оценки (пример)

`FrameEvent` (NDJSON, одна строка — один кадр):

```json
{
  "schema": "s2d.traffic.frame.v1",
  "ts_utc": "2026-12-29T10:00:00.123456Z",
  "t_capture_s": 0.123456,
  "channel": {"band": "5", "channel": 157, "center_hz": 5785000000.0, "capture_center_hz": 5785000000.0, "offset_hz": 0.0},
  "phy": {"rate_mbps": 6.0, "modulation": "bpsk", "coding_rate": "1/2", "length_bytes": 102, "duration_us": 160.0, "fcs_ok": true, "snr_db": 18.2, "evm": 0.081, "cfo_hz": -1240.0, "preamble_dbfs": -44.3},
  "mac": {"type": "mgmt", "subtype": "beacon", "to_ds": false, "from_ds": false, "retry": false, "protected": false, "more_data": false, "power_mgmt": false, "order": false, "duration_us": 0, "addr1": "ff:ff:ff:ff:ff:ff", "addr2": "aa:bb:cc:dd:ee:ff", "addr3": "aa:bb:cc:dd:ee:ff", "seq": 123, "frag": 0, "qos_tid": null},
  "mgmt": {"ssid": "example", "beacon_interval_tu": 100, "ds_channel": 157, "rsn": true, "ht": true, "vht": false, "remote_id": null},
  "session": {"bssid": "aa:bb:cc:dd:ee:ff", "client": null, "direction": "mgmt"},
  "capture": {"file": "wifi_5_5785_30.72.cf32", "rate_hz": 30720000.0, "gain_db": 40.0}
}
```

`Assessment` (агрегат по сущности; в JSON и в WS):

```json
{
  "schema": "s2d.traffic.assessment.v1",
  "ts_utc": "2026-12-29T10:00:05.000000Z",
  "entity": {"kind": "wifi_pair", "channel": 157, "bssid": "aa:bb:cc:dd:ee:ff", "client": "11:22:33:44:55:66"},
  "class": "UNKNOWN_SUSPICIOUS",
  "evidence_level": "insufficient_coverage",
  "p_drone_link": 0.22,
  "p_ordinary_wifi": 0.38,
  "p_unknown": 0.40,
  "confidence": 0.40,
  "coverage": {"observed_s": 2.0, "t_obs_s": 2.0, "frames_total": 14, "frames_decoded": 9, "stf_candidates": 31, "decode_ratio": 0.29, "abstain_reasons": ["low_decode_ratio", "short_window"]},
  "identifiers": {"dji_droneid": false, "remote_id_wifi": false, "last_droneid_age_s": null},
  "evidence": [
    {"code": "UNDECODABLE_OFDM_ACTIVITY", "value": 0.71, "effect": "suspicious", "text": "71% STF-кандидатов не декодированы (возможно 11n/ac/ax или помеха)"},
    {"code": "NO_DRONE_ID", "value": null, "effect": "neutral", "text": "DroneID в этой записи не проверялся/не обнаружен; Remote ID не найден"}
  ],
  "summary": "Наблюдения недостаточно для классификации: канал 157, 2 с, низкое покрытие декодирования."
}
```

### 4.4 Окна, сессии, роли, хопинг и потери кадров

**Окна:**
- Хранить события с 50%-перекрытием: окна 1 с (шаг 0.5 с), 5 с (шаг 1 с), 30 с (шаг 5 с). Для каждого окна — `t0/t1`, `T_obs`, `coverage`.
- Признаки — только по событиям внутри окна; скорость (`bytes/s`, `frames/s`) делить на `T_obs`, а не на `t1−t0`, если были перестройки/пропуски.
- Для беспроводного канала с хопингом окно не должно «склеивать» разные каналы. Ключ окна: `(channel, entity)`.

**Сессии:**
- `DeviceKey`: `(band, channel, mac)`; `SessionKey`: `(channel, bssid, client_or_null)`.
- Роль определяется по кадрам: beacon/probe response/assoc response → AP/BSSID; probe request/assoc request/data ToDS → клиент; data FromDS → AP.
- Таймаут неактивности: 5–10 с (параметр). При хопинге сессия не убивается сразу, а получает `gap`; при возврате на канал — новая `observation` с тем же ключом. Для `probe request` с рандомным MAC не пытаться связать разные MAC в одного «клиента» без SSID/IE-подписи.
- Для 802.11 Direct/IBSS (`ToDS=FromDS=0`, P2P IE) — отдельный тип сессии `direct_link`; это не AP и не клиент инфраструктуры; помечать как `direct/unknown`, а не автоматически «дрон».

**Хопинг (важно):**
- Режим `survey` в `wifi_live_web.py` (dwell 0.6 с + 0.1 с settle) даёт **только энергетический обзор** и, в лучшем случае, отдельные кадры. Для 20 МГц 802.11-кадра 0.6 с недостаточно для устойчивого захвата probe/assoc/data и тем более поведения; 0.6 с dwell + 0.1 с settle теряет ~14% времени на каждом канале плюс время перестройки. Классификацию в этом режиме помечать `coverage=low`, `class=UNKNOWN_SUSPICIOUS` с причиной `survey_dwell_too_short`.
- Для поведения — **parked-режим**: 30.72 MSPS, центр 20 МГц канала, наблюдение ≥ 3–5 с (лучше 5–10 с). В 2.4 ГГц выбирать центр, кратный 5 МГц, чтобы получить 3 полных канала (например, 2437 → ch5/6/7); для ch1/6/11 нужны отдельные захваты (центр 2437 даёт ch5-7, ch1/6/11 — нет).
- Для DroneID — **не хопить**: парковаться на 2 с на каждый известный канал DroneID (как `scan_droneid_channels.py`), декодировать офлайн; во время парковки Wi-Fi-анализ по этому же IQ может идти параллельно, если канал пересекается с Wi-Fi (например, 2429.5 МГц — это область ch4–ch5 2.4 ГГц).
- При хопинге обязательно вести `tune_id`, `center_hz`, `tune_time`, `settle_time`, `observed_from/to`; события, попавшие в settle, отбрасывать. В `status` и `Assessment` отдавать `coverage` и `dropped_blocks` (если фоновый worker не успевает — дропать старые блоки, а не копить очередь).

**Потеря кадров:**
- `seq_gap_rate` и `retry_rate` — только вспомогательные; при хопинге и низком SNR потери кадров неотличимы от пропусков наблюдателя.
- `decode_coverage` обязателен; если `n_fcs_ok` мало или `decode_ratio` низкий, правила не имеют права выдавать `ORDINARY_WIFI` с высокой уверенностью; максимум `UNKNOWN_SUSPICIOUS` или низкая уверенность.
- Для TX-нагрузки использовать `airtime_frac` из `duration_us` (устойчивее к числу потерянных кадров, чем `frames/s`), но при агрегации/11n это только видимая часть.

### 4.5 Классы, правила, уверенность и объяснения

**Три целевых класса верхнего уровня:**
- `DRONE_LINK` — дрон / пульт / FPV-видеолинк (внутри: `confirmed_id` для DroneID, `broadcast_id` для Remote ID, `probable`, `drone`, `controller`, `video_link`, `unknown_link`).
- `ORDINARY_WIFI` — обычное Wi-Fi-устройство/инфраструктура (AP, клиент, IoT, камера — но камера помечается как подтип, а не «дрон»).
- `UNKNOWN_SUSPICIOUS` — неопознанное/подозрительное: аномальная энергетика, не декодируется, недостаточно покрытия, конфликт улик.

**Правила MVP (приоритет сверху вниз):**

| Правило | Условие | Результат | Комментарий |
|---|---|---|---|
| R0 | `DJI_DRONEID_DECODED`: есть валидный JSON DroneID (CRC/декод прошёл), хотя бы 1 кадр | `DRONE_LINK`, `evidence_level=confirmed_id`, высокая уверенность | Сильнейшая улика; сохраняем серийный номер/время/частоту; координаты — только локально с учётом приватности |
| R1 | `REMOTE_ID_WIFI_VALID`: в beacon vendor IE OUI `FA:0B:BC` распарсен валидный pack; желательно ≥2 сообщения/повторяемость, правдоподобные типы/координаты | `DRONE_LINK`, `evidence_level=broadcast_id`, `id_unauthenticated=true`, высокая уверенность | Это **заявление передатчика**, не подтверждение личности; при сомнительной структуре/одном сообщении — `UNKNOWN_SUSPICIOUS`, `drone_like_network` |
| R2 | `DRONE_LIKE_VENDOR` (DJI-подобный SSID/OUI/P2P) **и** `behavioral_profile` (например, `asymmetry>0.6`, высокая воздушная занятость, 1 клиент, стабильный медиапоток) **и** coverage достаточен | `DRONE_LINK`, `evidence_level=probable`, средняя уверенность | SSID/OUI сами по себе — недостаточно (R2b → `UNKNOWN_SUSPICIOUS`, причина `drone_like_network_no_id`) |
| R3 | `ORDINARY_PROFILE`: достаточное покрытие, есть декодированные mgmt/data, разнообразные клиенты/probe/assoc, нет ID-улик, поведение не аномально | `ORDINARY_WIFI`, уверенность ограничена coverage (например, ≤0.8) | «Обычный» — не абсолют; при низком покрытии — `UNKNOWN_SUSPICIOUS` |
| R4 | `UNDECODABLE_ANOMALY`: энергия/спектр указывают на устойчивую не-802.11 или не декодируемую активность (широкополосные/узкие всплески, FHSS-подобное, нет преамбул), ID нет | `UNKNOWN_SUSPICIOUS`, `evidence_level=suspicious`, низкая/средняя уверенность | Не называть дроном; при `droneid_candidate_score` — `suspect_droneid_need_decode` |
| R5 | Иначе (мало данных/наблюдение < 2–5 с/coverage низкий/конфликт) | `UNKNOWN_SUSPICIOUS`, `evidence_level=insufficient_coverage`, низкая уверенность | UI показывает причину и что нужно (дольше наблюдать, 30.72 MSPS, проверить DroneID) |

**Уверенность:**
- В MVP уверенность — это **калиброванная эвристика**, а не «вероятность из головы». Рекомендуется считать `logit(class)` как сумму вкладов улик с фиксированными весами из конфига и отображать `sigmoid`/softmax; но до набора данных называть это `score`, а после калибровки на отдельной сессионной выборке — `p`.
- Обязательно разделять **уверенность класса** и **уровень доказательства**: `confirmed_id` (декодирован DroneID), `broadcast_id` (валидный, но неаутентичный Remote ID), `probable` (поведение+vendor), `suspicious` (только аномалия), `insufficient_coverage`.
- В `Assessment` всегда:
  - `coverage` (сколько наблюдали, сколько кадров декодировано из STF-кандидатов, причины abstain);
  - `evidence[]` — каждая улика с кодом, значением и человекочитаемым вкладом;
  - `counter_evidence[]`/`caveats[]` — что не проверено (например, «2.4 ГГц CCK-beacon не декодируется», «DroneID не проверялся», «WPA2 payload недоступен»);
  - `summary` — одно-два предложения по-русски, например: «Похоже на Wi-Fi-дрон: SSID DJI_…, 1 клиент, 82% downlink, 5 с; Remote ID в декодированных beacon не найден — вывод не подтверждён.»

**Почему не одна общая ML-модель сразу:** на старте нет размеченных сессий; сложные модели на 3–5 записях переобучаются и дают ложную уверенность. Правила прозрачны, их можно проверить, и они дают понять, каких данных не хватает. ML подключаем после MVP, когда есть ≥100 сессий с group split.

### 4.6 ML: когда и как

- **Когда:** после MVP и набора датасета (раздел 7); минимально 100–200 размеченных сессий, из них хотя бы 30–50 с дроном/пультом в разных режимах (если своего дрона нет — модель не обучать на «дрон», а оставить правила и собирать данные).
- **Что предсказывать:** `p_drone_link`, `p_ordinary_wifi`, `p_unknown` (3 класса) + отдельно `p_droneid`, `p_remote_id` не учить (это правила), а использовать как входные/выходные признаки с масками.
- **Модели-кандидаты:** логистическая регрессия / `HistGradientBoostingClassifier` (scikit-learn) на 20–40 признаках; вход — **только** признаки окна (не сырой IQ), чтобы сохранить объяснимость и малый объём данных. Сырой IQ/спектрограммы — только после проверки, что метки не утекают из препроцессинга.
- **Обучение:** group split по `session_id`; отдельно проверять device-out и band-out (обучение на 5 ГГц, тест на 2.4 — и наоборот); калибровка (Platt/isotonic) на отдельной калибровочной выборке сессий; порог abstain подбирать по FPR на обычных сессиях.
- **Объяснения:** для правил — журнал улик; для дерева — SHAP/permutation importance на уровне сессий; в UI всегда показывать топ-3 вклада и coverage.
- **Запрет:** не использовать синтетический датасет Aloui как реальные метки; не делать случайный split по окнам/кадрам; не оценивать качество по accuracy при дисбалансе.

---

## 5. Что и как интегрировать в существующие модули

### 5.1 `wifi_live_web.py`

Сейчас `_acq_file()`, `_acq_antsdr()`, `_acq_antsdr_survey()` читают IQ блоками по 50 мс и вызывают `_frame_message()`; WebSocket отправляет только `frame`/`channel`/`status`. Изменения (после MVP-модулей):

1. Добавить в `LiveEngine.__init__`:
   - `analysis_queue: queue.Queue(maxsize=...)`, `analysis_thread`, `analysis_enabled`, `session_tracker`, `latest_assessment`, `analysis_stats`.
2. В `_acq_file()`/`_acq_antsdr()` после получения `seg` (50 мс) класть копию в кольцевой буфер/очередь **неблокирующе**; при переполнении — дропать самый старый блок и увеличивать `dropped_blocks`. UI-поток не должен ждать PHY.
3. Аналитический worker накапливает 200 мс (при 30.72 MSPS — 6.144 млн отсчётов, ~49 МБ cf32; лучше 100 мс = 3.072 млн, ~24.5 МБ) с перекрытием 20–50% и вызывает:
   - `channelize_20mhz()` для offset(-5,0,+5) МГц (2.4) или 0 (5 ГГц);
   - `wifi_phy.scan_stream()` → `wifi_mac.parse_psdu()` → `wifi_events`;
   - `SessionTracker` → `extract_window_features()` → `assess_entity()`.
4. Результат класть в `latest_assessment` и рассылать `{"type":"assessment", ...}` через `emit_threadsafe()`; в `frame`/`status` добавить `analysis`: `{enabled, backlog_blocks, dropped_blocks, coverage_hint}`.
5. Для `survey`-режима: анализ теми же инструментами, но Dwell 0.6 с → помечать `coverage=low` и не считать поведенческие признаки; для нормальной классификации добавить отдельный режим `monitor` (dwell 3–5 с, parked) или использовать `single`-режим.
6. DroneID в живом дашборде: **не** вызывать Octave-декодер синхронно. Варианты: (а) отдельная кнопка/команда `deep_scan` на время останавливает поток, пишет файл на 2 с и запускает `decode_channel()` в фоне; (б) отдельный офлайн-скрипт `analyze_traffic.py --dji`. В live-режиме можно показывать только PHY-кандидат `droneid_candidate_score`, а не «подтверждено».
7. `--uri` по умолчанию в текущем коде `ip:192.168.1.11`; для текущей конфигурации использовать `--uri ip:192.168.2.1`. Не менять guard без согласования.

**Важно по производительности:** `wifi_phy.stf_metric()` и `decode_stream()` на NumPy могут не успеть за реальным временем на 30.72 MSPS. В MVP допускается «полу-онлайн»: live-поток пишется в файл/буфер, анализ догоняет с задержкой; UI показывает `analysis_lag_s`. Не блокировать поток приёма. Если задержка растёт — уменьшить долю обрабатываемых блоков (например, только при наличии энергии выше порога), увеличить размер блока или перейти на офлайн-режим.

### 5.2 `wifi_live.html`

- Добавить секцию `panel` «Трафик и классификация»: таблица сущностей `class / confidence / evidence_level / entity / channel / reasons / coverage`; цветовые бейджи: зелёный `ORDINARY_WIFI`, оранжевый `DRONE_LINK`, серый/жёлтый `UNKNOWN_SUSPICIOUS`, отдельные значки «DroneID подтверждён» и «Remote ID (неаутентично)».
- В `ws.onmessage`: `else if (m.type === "assessment") handleAssessment(m);`
- Показывать не только класс, но и **что не проверено**: «только энергия», «2.4 CCK beacon не декодируется», «DroneID не проверялся», «coverage 0.29».
- Существующие карточки энергетики оставить как быстрый слой; не смешивать `ACTIVE` (энергия) с классом `DRONE_LINK`.

### 5.3 `samples2djidroneid_win.py` / `scan_droneid_channels.py`

- Не менять формат JSON DroneID (он уже используется `scan_results.json`); в `wifi_events.py` добавить адаптер `droneid_event_from_json(payload, channel_mhz, capture_meta)`.
- `scan_droneid_channels.decode_channel()` уже возвращает `frames`, `n_frames`, `empty`, `decode_s`; использовать его как есть в офлайн-оркестраторе `analyze_traffic.py --dji`.
- В `Assessment` для DroneID сохранять только необходимые поля (серийный номер, время, частота, seq); координаты/operator — по политике приватности (локально, без передачи вовне; в UI можно показывать без записи в публичные отчёты).

### 5.4 `n0rma` (заимствование, не зависимость)

- В `samples2djidroneid` добавить `remoteid.py` (или `third_party/n0rma_remoteid.py`) с функциями `parse_pack`, `from_wifi_vendor_ie_bytes`, `from_ble_service_data`; сохранить ссылку на MIT-лицензию `n0rma` и не тянуть `bleak`/Linux-зависимости в основной пакет.
- Регулярки `DRONE_SSID`, `CAMERA_SSID`, список `DRONE_VENDORS` и `is_random` перенести в `wifi_mac.py`/`data/heuristics.json` с пометкой «эвристика».
- Локальная OUI-таблица: `data/oui.csv` (префикс, вендор, категория) — потому что `n0rma/oui.py` читает `/usr/share/...`, которых на Windows нет.

---

## 6. MVP на 1–2 недели

### 6.1 План по дням (ориентир; один инженер, без SDR на этапе разработки)

| День | Работа | Результат / критерий готовности |
|---|---|---|
| 1 | Зафиксировать схему событий (`wifi_events.py`) и контракт `Assessment`; написать `wifi_mac.py` с парсером Frame Control/адресов/seq/QoS/IE | Юнит-тесты на синтетических PSDU (beacon/probe/data/ToDS/FromDS/ретрансмиссия); `pytest` зелёный |
| 2 | Добавить Remote ID IE разбор (n0rma) и OUI/random MAC; тесты на Remote ID pack | `parse_ies()` находит `FA:0B:BC`, `remoteid` возвращает `basic_id/ua_type/координаты`; некорректные pack не роняют парсер |
| 3 | `wifi_phy.py`: `channelize_20mhz()` + `scan_stream()` с возвратом STF-кандидатов и причин отказа, не ломая `decode_stream()` | На синтетическом OFDM-кадре и на реальной записи 5 ГГц (5785/30.72, `recordings/wifi_verify_20261228/`) получаем FCS-ok кадры и MAC-события; на 2.4 (2437/30.72) — 3 канала (ch5/6/7) |
| 4 | `wifi_sessions.py`: роли, ключи, TTL, `observed_ms`, `gap`; `wifi_features.py`: базовые признаки (B1–B7, B10–B11, B14, B19) | На реальных записях формируются сессии и `features.jsonl`; нет падений на пустом канале (5180/1 с) |
| 5 | `wifi_rules.py`: R0–R5, `Evidence` и `summary`; `analyze_traffic.py` | `python analyze_traffic.py --file ...` создаёт `events.ndjson`, `features.jsonl`, `assessment.json`; повторный запуск детерминирован |
| 6–8 | Небольшой размеченный пилот: 3 сценария (роутер/телефон, дрон/пульт если есть, фон) по 3–5 сессий; `manifest.json`; ручная проверка | ≥15–20 сессий; отчёт: сколько кадров декодировано, какие типы, какие ложные тревоги; уточнить пороги |
| 9–10 | Интеграция в `wifi_live_web.py` (фоновый worker, `assessment` в WS) и `wifi_live.html` (панель) | В живом/файловом режиме панель обновляется без блокировки энергетики; при отставании виден `analysis_lag_s`; есть `coverage` |
| 11–12 | Оформление: тесты, README-раздел, `docs/DATASET.md`; прогон на всех существующих записях | Тесты без SDR; офлайн-прогон на 2.4/5 ГГц/тишине; зафиксированы известные ограничения |

### 6.2 Критерии готовности MVP

1. Ни один компонент MVP не требует SDR для тестов и не запускает захват автоматически.
2. На реальных записях 5 ГГц (5785, 30.72) и 2.4 ГГц (2437, 30.72) `analyze_traffic.py` выдаёт непустые события/сессии/оценки; на тихой записи 5180 — пустые события без ложного `DRONE_LINK`.
3. Для каждого `Assessment` есть `class`, `confidence`, `coverage`, `evidence[]`, `summary`.
4. `wifi_phy.py` и `wifi_mac.py` покрыты тестами; известные ограничения (CCK, 11n/ac, A-MPDU) явно отражены в `coverage`/`caveats`.
5. В дашборде энергетика и классификация разделены; `ACTIVE` не трактуется как дрон.

### 6.3 Что позже (после MVP)

- **P1:** 0.1 мс огибающая/спектр для формы DroneID-всплеска; `droneid_candidate_score`; асинхронный запуск `decode_channel()` из CLI.
- **P1:** L-SIG-only события для 11n/ac/ax (оценка длительности/занятости без MAC) и улучшение `coverage`.
- **P1:** BLE Remote ID через отдельный хост-адаптер (n0rma/Bleak) или SDR GFSK-режим (после проверки, что AD9364/прошивка это позволяют); не смешивать с текущим 20 МГц OFDM-потоком.
- **P2:** 802.11b DSSS/CCK приёмник для 2.4 beacon'ов (сложно; отдельный коррелятор/эквалайзер); пока честно указывать слепое пятно.
- **P2:** 40/80 МГц VHT/HE: как минимум энергетическая/преамбульная классификация; полноценный VHT/HE декодер — большой отдельный проект.
- **P2:** ML-модель после 100+ сессий; калибровка; SHAP; сравнение с правилами на одном split.
- **P3:** A-MPDU/BlockAck парсинг (если появится поддержка 11n PHY), многоканальный сбор с несколькими SDR (не текущее железо).

---

## 7. Датасет и разметка на нашем SDR

### 7.1 Что и как хранить

Каталог:
```text
dataset/
  sessions/
    20270110T120000Z_drone_hover_2g4_ch6/
      capture.cf32
      capture.json        # автоматически из record_antsdr_cf32.py
      manifest.json       # ручная разметка + параметры сценария
      notes.md            # что происходило, таймлайн, проблемы
      events.ndjson       # генерируется analyze_traffic.py
      assessment.json     # генерируется analyze_traffic.py
  manifest_index.jsonl    # сводка по всем сессиям
```

`manifest.json` (минимум):
```json
{
  "session_id": "20270110T120000Z_drone_hover_2g4_ch6",
  "started_utc": "2027-01-10T12:00:00Z",
  "duration_s": 10.0,
  "band": "2.4",
  "center_mhz": 2437.0,
  "sample_rate_hz": 30720000.0,
  "rf_bw_hz": 40000000.0,
  "gain_db": 40.0,
  "antenna": "omni / направленная (указать)",
  "environment": "indoor | outdoor | office | home",
  "labels": [
    {"entity": "scenario:drone", "class": "DRONE_LINK", "subtype": "drone|controller|video_link", "mac": null, "ssid": "DJI_...", "present_from_s": 1.0, "present_to_s": 9.0, "drone_model": "...", "remote_id": "on|off|unknown"}
  ],
  "negatives": ["phone", "router", "iot_camera"],
  "operator": "initials",
  "notes": "..."
}
```
- Метка ставится **на сессию/интервал**, а не на отдельное окно или кадр; окна наследуют метку с учётом `present_from/to`.
- Для сущностей, которые видны в эфире, в `manifest` можно вручную указать известные MAC/BSSID/SSID (со своего роутера/дрона), но **не** подгонять модель под конкретный MAC — в признаки MAC попадает только как OUI/random-бит и ключ сессии.
- Если в сессии несколько источников (дрон + телефон + роутер), размечаем каждого отдельно и отдельно считаем «сессия содержит дрон».

### 7.2 Сценарии и объём (целевой пилот)

Расчёт объёма: 15.36 MSPS cf32 = 122.88 МБ/с; 30.72 MSPS = 245.76 МБ/с. 10 с на 15.36 = 1.23 ГБ; 10 с на 30.72 = 2.46 ГБ. Ниже — минимум для пилота; расширять по мере появления дрона.

| Группа | Сценарии | Сессии × длительность | Полоса / каналы | Зачем |
|---|---|---|---|---|
| **D. Дрон/пульт (свой или доступный)** | выключен/на земле (моторы off), на земле с включённым видео, висение/полёт, активное видео + управление; пульт отдельно; телефон-пульт | 12–20 сессий × 10 с; 2–3 повтора на режим | 2.4: 30.72 МГц, центр 2437 (ch5–7) и/или 2429.5 (пересечение с DroneID); 5: 5785/5745/5825 по каналу видео; отдельно 2 с на каналах DroneID | Главный класс; проверить R0/R2 и найти поведенческие отличия |
| **R. Домашний/офисный роутер** | только beacon'ы (idle), веб/загрузка, видеострим/видеозвонок, несколько клиентов | 10–12 сессий × 10 с | 2.4 (ch1/6/11) и 5 (36/149/157) | Обычный Wi-Fi и «похожий на дрон» видеопоток |
| **P. Телефон/ноутбук** | idle, YouTube/видеозвонок, скачивание, hotspot, probe-активность, рандомизация MAC | 10–12 сессий × 10 с | 2.4 и 5 | Ложные срабатывания на асимметрию/видео, MAC-рандомизация |
| **I. IoT/камера** | IP-камера/видеоняня (поток), умная колонка, принтер, датчик | 5–8 сессий × 10 с | 2.4 и 5 (по факту) | Трудные негативы: камера тоже даёт видеопоток |
| **B. Фон/тишина** | пустая комната/улица, только шум, одиночные глитчи | 6–8 сессий × 5–10 с | 2.4 и 5, разные каналы | Порог ложных тревог, базовая линия |
| **U. Неопознанное/не-Wi-Fi** | аналоговый FPV/видеопередатчик (если есть и разрешено), Bluetooth-колонка, микроволновка, неизвестный широкополосный сигнал | 5–8 сессий × 10 с | 2.4/5 | Класс `UNKNOWN_SUSPICIOUS`, проверка, что не называем дроном |
| **M. Смешанные сцены** | дрон рядом с работающим роутером/телефоном; видео на телефоне одновременно с дроном | 5–8 сессий × 10–20 с | 2.4 и/или 5 | Многосущностная сессионизация, конфликтующие улики |

Итого пилот: **~50–70 сессий**, 10–20 минут чистого эфира; в зависимости от доли 30.72 MSPS это **~60–150 ГБ**. Для полноценной модели — 150–250 сессий и ≥3 разных экземпляра дрона/пульта/роутера/телефона; без доступа к дрону честно обучать только `ORDINARY_WIFI`/`UNKNOWN` и правила для ID.

**Обязательные трудные негативы:** телефон с видеозвонком (асимметрия downlink), IP-камера (постоянный видеопоток), Wi-Fi Direct/принтер (direct link), hotspot телефона (SSID/новый BSSID), 2.4-роутер с beacon 1 Мбит/с (проверка слепого пятна), 5 ГГц 80 МГц VHT/HE (не декодируется нашим PHY).

### 7.3 Протокол записи и разметки

1. **Перед сессией:** записать `manifest.json` (сценарий, устройства, канал, gain, антенна, дистанция/ориентир), включить логирование UTC; SDR-guard обязателен (не мешать соседним задачам).
2. **Таймлайн:** 10 с фона → включить устройство → 10 с работы → выключить → 10 с фона; отмечать `present_from_s/present_to_s` по секундомеру/логу; лучше автоматизировать отметки (нажатие клавиши пишет UTC в `notes.md`).
3. **Синхронизация:** часы ПК и телефона/пульта по NTP; помнить, что `captured_utc` в `.json` — UTC старта записи; для live-событий использовать `t_capture_s` (номер отсчёта/fs) как основное время, UTC — для отображения.
4. **Несколько повторов:** менять расстояние/ориентацию/загрузку; фиксировать, включён ли Remote ID и DroneID (по возможности).
5. **Пилотная проверка:** сначала 10–15 сессий, прогнать `analyze_traffic.py`, посмотреть, какие поля реально декодируются; только потом масштабировать. Не тратить терабайты на записи, которые заведомо нечем разметить.
6. **Хранение:** сырьё — cf32 (можно gzip/архив после обработки); для ML достаточно `events.ndjson`/`features.jsonl` + `manifest`; сырьё хранить с ограниченным доступом (MAC/SSID/координаты — персональные/чувствительные данные).

### 7.4 Онлайн-датасеты и референсы

| Ресурс | Что даёт | Как использовать | Ограничения |
|---|---|---|---|
| `DroneSecurity` samples `mini2_sm`, `mavic_air_2` (локально в `D:\research\DroneSecurity\samples`) | Реальные IQ DroneID OcuSync 2.0 | Регрессия DroneID-декодера, проверка формата событий; уже используется `selftest_mini2.py` | Не Wi-Fi трафик, нельзя использовать для обучения поведению |
| `proto17/dji_droneid`, `anarkiwi/samples2djidroneid` | Референсные реализации/патчи DroneID | Сверка полей, частот, периода | Только OcuSync 2.0 |
| OpenDroneID (`opendroneid.org`, GitHub `opendroneid`) | Спецификации/референсные реализации ASTM F3411, тестовые сообщения | Юнит-тесты парсера Remote ID (Wi-Fi/BLE), эталонные pack | Нужны собственные реальные записи; не все реализации передают одинаковые типы сообщений |
| ASTM F3411 / EN 4709; IEEE 802.11-2012 (clause 18) | Стандарты полей и PHY | Источник истины для парсера MAC/IE/Remote ID | — |
| Kismet (`dot11_parsers`, в т.ч. `dot11_ie_221_dji_droneid.h`) | Открытые парсеры 802.11/DroneID | Сверка парсинга IE/адресов, генерация эталонных pcap с monitor-mode картой | Не SDR-датасет; не заменяет наши записи |
| `gr-ieee802-11` (B. Bloessl) | Референс PHY/декодера, на который ссылается `wifi_phy.py` | Сверка bit order/interleaver/CRC на синтетике | Не готовый продуктовый приёмник |
| `wifi_verify_20261228` (локально) | Реальные 2.4/5 ГГц записи 30.72 MSPS, включая тишину | Первые офлайн-тесты PHY/MAC и отрицательный контроль | Нет дрона; 2 с — мало для поведения |
| Aloui et al., Mendeley DOI `10.17632/y3nv3ycdcv.1` (локально `rf-uav-detection-hybrid-dl/_data`) | Синтетические спектрограммы/IQ, CC BY 4.0 | Только как negative control методологии; не как реальные метки | По `REVIEW_RU.md`: метка = высота bbox, утечка групп, IQ синтезирован |
| DroneRF/DroneRFb, RFUAV (упомянуты в локальном `REVIEW_RU.md`) | Публичные RF-датасеты для fingerprinting дронов | Потенциально для сравнения RF-признаков (не Wi-Fi MAC) | Другая задача/железо; проверить лицензии и отсутствие утечек перед использованием |

---

## 8. Метрики качества и валидация

### 8.1 Единица анализа и split

- **Единица split — сессия записи**, а не окно/кадр. Все окна одной сессии попадают только в train, val или test. Дополнительно:
  - `GroupKFold` по `session_id` (и по `device_id`, если один дрон/роутер в разных сессиях);
  - `device-out`: тест на новом экземпляре дрона/телефона/роутера;
  - `band-out`: обучение на 5 ГГц → тест на 2.4 (и наоборот), чтобы выявить зависимость от канала;
  - `time-out`: более поздние сессии в тест.
- Никаких случайных split по кадрам/окнам; никаких окон с перекрытием из одной сессии в разных частях.

### 8.2 Метрики

| Группа | Метрики | Как считать / зачем |
|---|---|---|
| Классификация | Precision/Recall/F1 по каждому классу, macro-F1, confusion matrix 3×3, PR-AUC (для `DRONE_LINK` и `UNKNOWN_SUSPICIOUS`), ROC-AUC | На уровне окна и на уровне сессии (агрегация окон); сессионные метрики важнее |
| Ложные тревоги | FPR на обычных сессиях; число ложных эпизодов `DRONE_LINK` в час; доля обычных сессий с хотя бы одним ложным `DRONE_LINK` | Отдельно для фоновых, роутеров, телефонов, камер; это главный практический показатель |
| Обнаружение | Recall по сценариям/режимам (idle/видео/полёт), время до первого правильного `Assessment` при пороге, чувствительность к SNR/дистанции | Показывает задержку и условия |
| Покрытие/отказы | `decode_ratio`, доля `insufficient_coverage`, доля `UNKNOWN_SUSPICIOUS` | Без них высокий recall достигается ценой «всё подозрительное» |
| Калибровка | Brier score, ECE (Expected Calibration Error), reliability diagram; доля ошибок при confidence ≥ 0.8/0.9 | Только после калибровки; до неё метрики «score» не называть вероятностью |
| Стабильность | метрики по band (2.4 vs 5), каналу, окну (1/5/30 с), по моделям устройств | Выявляет переобучение на конкретный канал/устройство |

Формулы: `Precision = TP/(TP+FP)`, `Recall = TP/(TP+FN)`, `ECE = Σ_b (n_b/N)·|acc(b) − conf(b)|`, `Brier = (1/N)Σ(p_i − y_i)²`. Доверительные интервалы — bootstrap по сессиям (не по окнам).

### 8.3 План сравнения (ablation)

1. `always majority` / `always UNKNOWN` — baseline.
2. Только энергетика (E1–E9) → правила.
3. + PHY/MAC (B1–B19) → правила.
4. + идентификаторы (DroneID/Remote ID) → правила (полный MVP).
5. ML на тех же признаках без ID / с ID; сравнить с правилами на одном session split.
6. Отдельно измерить вклад каждого семейства (убрать Remote ID, убрать DroneID, убрать поведение) — это покажет, что реально работает, а не «магия».

### 8.4 Что считать успехом пилота

Не «точность 99%», а:
- на 5 ГГц/30.72 MSPS удаётся декодировать management-кадры и извлекать SSID/BSSID/адреса (минимум на записи 5785);
- на реальных данных нет ни одного ложного `confirmed_id` (DroneID — валидация декодера/CRC и тесты) и ни одного некорректно распарсенного `broadcast_id` (Remote ID — структурные проверки и тесты);
- на 2.4 ГГц измерено и задокументировано слепое пятно CCK (сколько beacon'ов не видно);
- на `DRONE_LINK` с доступным дроном есть воспроизводимый сигнал (ID или профиль), а на трудных негативах (видеозвонок, IP-камера) нет систематических `DRONE_LINK` с высокой уверенностью;
- метрики и coverage воспроизводимы на session split; все скрипты работают без SDR.

---

## 9. Риски, ложные срабатывания, ограничения

| Риск / ограничение | Механизм | Что делаем / как снижаем |
|---|---|---|
| **WPA2/3 шифрование** | Payload data недоступен; IP/порты/протоколы не видны | Классифицируем по MAC-метаданным и PHY; в UI пишем «payload зашифрован, вывод по метаданным»; не пытаемся дешифровать |
| **MAC-рандомизация** | Часть клиентов (телефоны) использует случайные MAC; OUI бесполезен | `is_random()`; не привязываться к MAC как к личности; отслеживать сессии по `(channel,bssid,client)` с TTL; не считать «рандомный MAC = дрон» |
| **OUI/SSID можно подделать** | `DJI_*`, OUI, vendor IE, Remote ID — всё в эфире | Идентификатор — сильная улика, но Remote ID помечать «unauthenticated»; `confirmed_id` для DroneID — при валидном декоде; OUI/SSID — только префикс для R2/`UNKNOWN_SUSPICIOUS` |
| **2.4 ГГц DSSS/CCK beacon'ы** | 802.11b 1 Мбит/с beacon не декодируется OFDM-приёмником; нет MAC/SSID, только энергия | Честный `coverage=low` для 2.4; планировать CCK-приёмник (P2); для 5 ГГц management OFDM доступен; не называть «тишиной» отсутствие декода |
| **802.11n/ac/ax data (HT/VHT/HE), 80 МГц** | Наш декодер только legacy 11a/g; L-SIG может выглядеть как legacy, но DATA не декодируется | Считать STF-кандидаты и `decode_ratio`; в `Assessment` писать «есть недекодируемая OFDM-активность»; не делать вывод «нет трафика»; P1 — L-SIG-only, P2 — энергетика/широкие каналы |
| **A-MPDU/агрегация, LDPC, STBC, beamforming** | Не поддерживаются текущим PHY | Не парсить как одиночный MPDU; `coverage` падает; в будущем отдельный PHY |
| **Один канал, 1T1R, хопинг** | Теряются короткие кадры/beacon'ы; нельзя одновременно видеть все каналы; нет пеленгации | Parked-режим 3–5 с; 2.4 — 3 канала из 30.72; DroneID — 2 с на канал; `coverage`/`observed_ms`; не считать rates через пропуски |
| **Перекрытие 2.4 каналов** | Соседние 20 МГц сети перекрываются (ch1–ch5 и т.д.), взаимные помехи | Channelizer + энергетика; декодировать полные 20 МГц каналы; не считать «свой» канал по центральной частоте без DS/IE |
| **Шум/помехи/микроволновка/Bluetooth** | Дают энергию и всплески, похожие на «трафик» | Не-Wi-Fi активность → `UNKNOWN_SUSPICIOUS`; не путать с дроном; проверять `STF` и форму спектра |
| **Ложные «дрон» из-за видео** | Телефон/ТВ/камера дают асимметричный downlink/видеопоток | Комбинировать B2/B3 с ID/vendor/P2P/числом клиентов; трудные негативы в датасете; правила не ставят `DRONE_LINK` только по асимметрии |
| **Ложные «обычный Wi-Fi»** | Зашифрованный дрон с 11ac/ax выглядит как обычный AP/клиент; Remote ID отсутствует | `ORDINARY_WIFI` — ограниченная уверенность; в причинах писать «ID не обнаружен в декодированных кадрах, покрытие X»; при низком покрытии — `UNKNOWN_SUSPICIOUS` |
| **DroneID не все дроны и не в любое время** | Только OcuSync 2.0; другие DJI/производители, O4, Wi-Fi-only, аналог — мимо | Писать «DroneID не проверялся/не найден» отдельно от класса; не считать отсутствие DroneID отсутствием дрона |
| **Remote ID не аутентичен и не обязателен** | Можно подделать; многие дроны не вещают или вещают только BLE | Parser + проверки правдоподобия/повторяемости; отдельный `broadcast_id` с пометкой unauthenticated; BLE — отдельный сенсор |
| **Утечка данных/переобучение** | Случайный split по окнам, один и тот же дрон в train/test, synthetic labels | Group split по сессии/устройству; отдельные band/device/time split; не использовать Aloui как реальные метки; аудит как в `REVIEW_RU.md` |
| **Недостаток данных** | Мало дронов/сценариев; классовый дисбаланс | Сначала правила и покрытие; ML не запускать без достаточного числа сессий; отчёт с support и confidence intervals |
| **Производительность Python/NumPy** | PHY на 30.72 MSPS может не успевать в реальном времени; Octave-декодер DroneID ~20 с на 2 с | Live — только энергетика; анализ в фоне/офлайн; дроп очереди с отчётом; DroneID — отдельный офлайн-этап |
| **Несогласованность настроек** | Разный gain/частота/полоса ломает сравнение мощности | Хранить gain/rate/center/RF BW в capture metadata; сравнивать только относительные величины; baseline отдельно по каналу/полосе |
| **Общий SDR** | Параллельные сессии/задачи ломают приём | Сохранять guard `wait_for_idle`; сначала согласовать доступ; не запускать захват из офлайн-тестов |

### 9.1 Юридические и этические оговорки

- **Только пассивный приём.** Никакой передачи, глушения, спуфинга, инъекции кадров, «активного сканирования» или воздействия на дрон/пульт/сеть. Проект — detect-only; это соответствует и `n0rma` («no jamming, no spoofing»), и осторожной формулировке `WINDOWS_PORT.md`.
- **Никакой расшифровки WPA2/3 и защищённых management-кадров.** Анализируем только открытые заголовки/IE и метаданные; не сохраняем зашифрованный payload.
- **Приватность.** MAC-адреса, SSID, координаты DroneID/Remote ID и операторские координаты — чувствительные данные. Обработка локальная; в отчёты/логи по умолчанию не писать полные MAC/SSID/координаты без необходимости; ограниченный срок хранения; маскирование/хеширование для датасета; доступ только уполномоченным.
- **Правовой режим.** Радиоприём и обработка могут регулироваться национальным законодательством (тайна связи, персональные данные, правила использования радиочастот). Записи делать только в разрешённом окружении и на легально работающих устройствах; при сомнениях — согласовать с юристом/ответственным.
- **Не делать вывод «чисто».** Отсутствие обнаружения означает «в наблюдаемой полосе/время/при данном покрытии не увидели»; UI и отчёты должны явно перечислять слепые зоны (2.4 CCK, 11ac/ax, другие каналы, BLE, DroneID-не-OcuSync2, выключенный дрон).
- **Remote ID и DroneID — заявления/данные передатчика, а не юридическое доказательство.** Особенно Remote ID не аутентичен; координаты и ID могут быть поддельными. Формулировка «broadcast claims a drone (unverified)» из `n0rma` — правильный образец.

---

## 10. Ссылки и референсы

**Локальные материалы (проверены):**
- `D:\research\samples2djidroneid\README.md`, `WINDOWS_PORT.md`, `record_antsdr_cf32.py`, `scan_droneid_channels.py`, `survey_wifi_channels.py`, `wifi_live_web.py`, `wifi_live.html`, `wifi_phy.py`, `samples2djidroneid_win.py`.
- `D:\research\n0rma\n0rma\remoteid.py`, `det_wifi.py`, `det_ble.py`, `oui.py`, `README.md`.
- `D:\research\DroneSecurity\README.md`, `samples/mini2_sm`, `samples/mavic_air_2`, `src/`.
- `D:\research\dji_droneid\README.md`.
- `D:\research\SkyFusion-CUAS\README.md`, `docs/DESIGN.md` (синтетическая симуляция; только концепции слияния/объяснений).
- `D:\research\rf-uav-detection-hybrid-dl\README.md`, `DATA.md`, `REVIEW_RU.md`, `audit_leakage_report.json`.
- `D:\research\samples2djidroneid\recordings\wifi_verify_20261228\verify_summary.json`, `wifi_24_2437_30.72.cf32`, `wifi_5_5785_30.72.cf32`, `wifi_5_5180_30.72.cf32`.

**Публикации, стандарты, инструменты:**
- N. Schiller, M. Chlosta, M. Schloegel, N. Bars, T. Eisenhofer, T. Scharnowski, F. Domke, L. Schönherr, T. Holz. *Drone Security and the Mysterious Case of DJI's DroneID*. NDSS 2023. PDF: https://www.ndss-symposium.org/wp-content/uploads/2023/02/ndss2023_f217_paper.pdf (ссылка из `DroneSecurity/README.md`).
- *Anatomy of DJI's Drone ID Implementation*: https://petapixel.com/assets/uploads/2022/08/Anatomy-of-DJI-Drone-ID-Implementation1.pdf (ссылка из `samples2djidroneid/README.md`).
- ASTM F3411 (Remote ID for UAS), EN 4709; обзор для операторов: https://www.faa.gov/uas/getting_started/remote_id/drone_pilots (ссылка из `DroneSecurity/README.md`).
- OpenDroneID: https://www.opendroneid.org и https://github.com/opendroneid (референсные реализации/тестовые данные ASTM F3411; ссылка из `DroneSecurity/README.md`).
- IEEE 802.11-2012, clause 18 (OFDM PHY) — указан в `wifi_phy.py`; IEEE 802.11 (актуальные редакции) — для MAC/IE.
- proto17/dji_droneid: https://github.com/proto17/dji_droneid ; anarkiwi/samples2djidroneid: https://github.com/anarkiwi/samples2djidroneid (upstream, указаны в README).
- gr-ieee802-11 (B. Bloessl): https://github.com/bastibl/gr-ieee802-11 (упомянут в `wifi_phy.py` как сверка PHY-конвенций).
- Kismet / `dot11_parsers` / `dot11_ie_221_dji_droneid.h`: https://github.com/kismetwireless/kismet (ссылка из `samples2djidroneid/README.md`).
- `n0rma`: https://github.com/sloppytopp/n0rma (MIT; локальная копия в `D:\research\n0rma`).
- Aloui R., Ghouil C., Hamdi B., Mhatli S., Llamas-Garro I. *Synthetic RF Spectrograms and IQ Signals for UAV Detection (2.4 GHz band)*, Mendeley Data, DOI `10.17632/y3nv3ycdcv.1`, CC BY 4.0; локальный разбор — `rf-uav-detection-hybrid-dl\DATA.md`, `REVIEW_RU.md`.
- DroneRF / DroneRFb, RFUAV — публичные RF-датасеты, упомянутые в локальном `REVIEW_RU.md`; перед использованием проверять лицензии/состав (в этом плане не проверялись).

---

## Приложение A. Что НЕ делать (короткий чек-лист)

- Не запускать захват/SDR в рамках офлайн-разработки и тестов; для проверки использовать существующие cf32.
- Не менять `record_antsdr_cf32.py`/guard так, чтобы можно было обойти `wait_for_idle`; не запускать второй `iio_readdev` при активной сессии.
- Не выдавать `ACTIVE` энергетики за обнаружение дрона; не выдавать `UNKNOWN_SUSPICIOUS` за «дрон»; не выдавать `ORDINARY_WIFI` за «чисто».
- Не парсить зашифрованный payload, не пытаться деаутентифицировать/расшифровывать, не передавать ничего в эфир.
- Не обучать ML на окнах из одной сессии в train и test; не использовать синтетический датасет как реальные метки.
- Не добавлять новые зависимости, требующие Linux/BlueZ/`iw`/`nmcli`, в основной Windows-пайплайн; брать только чистые парсеры/списки.
- Не обещать поддержку 2.4 CCK, 11n/ac/ax и 80 МГц в MVP; отражать это в `coverage` и `caveats`.
