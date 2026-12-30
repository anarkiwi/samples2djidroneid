# Пассивный скан 2.4 ГГц Wi-Fi (каналы 1–13), 29.12.2026 06:00:22 UTC

**Оборудование и режим съёма:** ANTSDR Rev.C (AD9361, libiio, Ethernet `ip:192.168.1.11`), только приём.
Центр ровно на канале, 20 MSPS, RF BW 20 МГц, manual gain 40 дБ, по 1.0 с на канал (20 000 000 отсчётов = 160 МБ cf32).
Передачи/подключения/деаутентификации не выполнялись, payload'ы не расшифровывались.

- Сырые записи (13 файлов × 160 МБ = 2.08 ГБ + JSON метаданных + `capture_summary.json`):
  `recordings/air_2g4_20261229T060022Z/ch01_2412MHz.cf32` … `ch13_2472MHz.cf32`
- Скрипт: `air_2g4_scan.py` (`--capture` / `--analyze-dir`), JSON: `out/air_2g4_20261229T060022Z.json`,
  диаграмма: `out/air_2g4_channels.png`, логи: `out/air_2g4_capture_log.txt`, `out/air_2g4_analyze_log.txt`.
- Захват всех 13 каналов занял 27.1 с (по 1.96–2.26 с на канал), все 13 файлов получены с ожидаемым размером
  (повторов не потребовалось). После съёма SDR возвращён в 56 MSPS / RF BW 56 МГц / LO 880 МГц
  (считано из `iio_attr`: `frequency=880000000`, `sampling_frequency=56000000`, `rf_bandwidth=56000000`;
  gain остался `manual 40.000000 dB`).
- Модули `wifi_phy.py` (OFDM legacy 802.11a/g) и `wifi_dsss.py` (DSSS 802.11b, 1 Мбит/с DBPSK, long preamble)
  не изменялись. MAC-разбор написан в `air_2g4_scan.py` и применяется только к PSDU с сошедшимся FCS.

## 1. Сводная таблица по каналам

Базовый уровень (10-й перцентиль RMS по 13 каналам): **−75.56 dBFS**.
Порог активности: `RMS > база+6 дБ` (−69.56) или (`max 1 мс > база+12 дБ` (−63.56) и `всплесков ≥ 3`);
статус ACTIVE также ставится, если декодирован хотя бы один кадр.
`act` = max 1-мс окно − шум (p10 1-мс окон), `ev` = число всплесков 1-мс окон выше шума на 6 дБ.
OFDM указан как `STF/LTF/SIG/FCS-ok/data_fail`; DSSS — `bursts/FCS-ok`.

| ch | МГц | RMS, dBFS | peak, dBFS | шум p10, dBFS | max 1 мс, dBFS | act, дБ | ev | OFDM STF/LTF/SIG/FCS/df | DSSS bursts/FCS | кадров | статус | что слышно |
|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---|---|
| 1 | 2412 | −70.1 | −53.3 | −76.1 | −62.3 | 13.8 | 49 | 521/0/0/0/0 | 98/57 | 57 | ACTIVE | beacon `<SSID-A>` (BSSID `…:<dev-2>`, DS=1), скрытый beacon (`…:<dev-2>`), probe_req, data/ACK |
| 2 | 2417 | −60.4 | −44.2 | −75.8 | −51.0 | 24.9 | 115 | 1239/0/0/0/0 | 526/29 | 29 | ACTIVE | beacon AP DS=4 и DS=1 (перекрытие), data, ACK |
| 3 | 2422 | −56.6 | −39.8 | −75.6 | −46.8 | 28.8 | 61 | 2248/1/0/0/0 | 231/46 | 46 | ACTIVE | beacon AP DS=4 + скрытый, probe_resp, probe_req, data, ACK |
| 4 | 2427 | −57.6 | −43.5 | −76.3 | −47.3 | 29.0 | 100 | 3437/0/0/0/0 | 137/17 | 17 | ACTIVE | beacon AP DS=4 + скрытый, data, ACK |
| 5 | 2432 | −58.2 | −43.7 | −76.2 | −48.3 | 27.9 | 63 | 2083/0/0/0/0 | 70/12 | 12 | ACTIVE | beacon AP DS=4 + скрытый, data |
| 6 | 2437 | −61.8 | −48.4 | −76.2 | −53.3 | 22.9 | 64 | 1003/0/0/0/0 | 71/20 | 20 | ACTIVE | beacon AP DS=4 + скрытый, data, ACK |
| 7 | 2442 | −70.0 | −55.6 | −72.8 | −64.7 | 8.1 | 29 | 61009/0/0/0/0 | 4/0 | 0 | — | Wi-Fi не декодирован; слабый подъём шума (см. §5) |
| 8 | 2447 | −65.8 | −45.2 | −71.5 | −49.8 | 21.7 | 58 | 30622/0/0/0/0 | 49/8 | 8 | ACTIVE | 8× probe_req (iPhone, SA `02:00:00:00:01:01`); 41 burst не декодирован |
| 9 | 2452 | −70.1 | −56.0 | −71.3 | −62.9 | 8.3 | 17 | 47220/0/0/0/0 | 4/0 | 0 | ACTIVE (энергия) | Wi-Fi не декодирован, стационарный шум/помеха |
| 10 | 2457 | −71.9 | −58.5 | −72.6 | −68.7 | 3.9 | 0 | 90091/0/0/0/0 | 2/0 | 0 | — | Wi-Fi не декодирован, стационарный шум/помеха |
| 11 | 2462 | −75.6 | −59.8 | −76.5 | −69.3 | 7.2 | 1 | 8130/0/0/0/0 | 4/0 | 0 | — | пусто/шум |
| 12 | 2467 | −75.6 | −61.5 | −76.2 | −71.7 | 4.4 | 0 | 1772/0/0/0/0 | 1/0 | 0 | — | пусто/шум |
| 13 | 2472 | −74.9 | −52.7 | −76.0 | −58.0 | 18.0 | 6 | 857/0/0/0/0 | 8/2 | 2 | ACTIVE | 2× probe_req (`<phone-SSID-1>`, `<phone-SSID-2>`); 6 burst не декодировано |

Итого по всем каналам: **191 кадр с валидным FCS**, все 191 — **DSSS 1 Мбит/с**; OFDM FCS-ok = 0.
- OFDM: 250 232 STF-кандидата → 196 439 отброшено как `not_stf_like` (не многопозиционный STF), 53 792 — `ltf_below_threshold`,
  1 — `signal_fail` (ch3); `n_ltf_ok=1`, `n_signal_ok=0`, `n_fcs_ok=0`, `n_data_fail=0`.
- DSSS: 1 205 burst'ов → 191 FCS-ok (15.9%), 1 014 не декодированы.

## 2. Найденные сети (только из beacon / probe_resp с FCS ok)

| SSID | BSSID | DS channel (IE 3) / HT primary | Слышен на ch | Кадров (beacon / probe_resp) | Лучший `preamble_dbfs` | Защита (RSN) | Прочее |
|---|---|---|---:|---:|---:|---|---|
| `<SSID-A>` | `02:00:00:00:01:02` | 4 / 4, secondary above (+20 МГц → ch8) | 2, 3, 4, 5, 6 | 34 / 1 | −51.3 dBFS (probe_resp, ch3); beacon'ы −64.5…−76.8 | RSN v1: group CCMP-128, pairwise CCMP-128, AKM PSK + FT-PSK + SAE + FT-SAE (WPA2/WPA3 transition) | WMM, HT (MCS max 32, LDPC, без short GI), VHT cap+op, beacon interval 100 TU (102.4 мс), cap 0x1c11 (ESS, Privacy, Short Slot, APSD, RM) |
| `<SSID-A>` | `02:00:00:00:01:03` | 1 / 1, secondary above (+20 МГц → ch5) | 1, 2 | 11 / 0 | −75.5 dBFS | то же | то же; второй AP/радио той же сети, слышен слабо |
| *(скрытый, SSID IE длины 0)* | `02:00:00:00:01:04` | 4 / 4, secondary above | 3, 4, 5, 6 | 6 / 0 | −68.1 dBFS | RSN v1: group CCMP-128, pairwise CCMP-128, AKM PSK + SAE, RSN cap 0x0080, PMKID count 0, group mgmt cipher BIP-CMAC-128 | WMM, HT (MCS max 32, LDPC), VHT, 100 TU, cap 0x0411, vendor `50:ff:20:1c` |
| *(скрытый, SSID IE длины 0)* | `02:00:00:00:01:05` | 1 / 1, secondary above | 1 | 1 / 0 | −76.1 dBFS | то же | то же; услышан один beacon |

Общие детали beacon'ов:
- **Supported Rates (IE 1)**: 1, 2, 5.5, 11 Мбит/с (все basic помечены) — 802.11b; **Extended Supported Rates (IE 50)**: 6, 9, 12, 18, 24, 36, 48, 54 Мбит/с.
  Т.е. AP объявляют и DSSS, и OFDM-скорости, но все пойманные beacon/probe_resp фактически переданы на 1 Мбит/с DSSS.
- **TX-скорость** всех 191 декодированных кадров — 1 Мбит/с (DBPSK, long preamble). Распределение скоростей DSSS: `{1 Мбит/с: 191}`; OFDM: пусто.
- SSID `<SSID-A>` — это буквально 12 ASCII-символов из IE SSID (`<SSID-A-hex>`), не BSSID.
- BSSID `<MAC-B-prefix>:xx:xx` отличаются от `<MAC-A-prefix>:xx:xx` установленным locally-administered битом (первый октет `<A>`→`<B>`) и несут пустой SSID и WPA3-совместимый RSN (PSK+SAE, BIP-CMAC-128). Похоже на виртуальные/дополнительные BSSID тех же точек (multi-BSSID / WPA3), но это наблюдение, а не доказанный факт.
- `probe_resp` (1 кадр, ch3, t=0.7117 с): BSSID `02:00:00:00:01:02`, SSID `<SSID-A>`, адрес получателя `02:00:00:00:01:06` (тот же клиент, что слал probe_req на ch3), DS=4, длина PSDU 360 байт. Физически AP работает на ch4, а probe_resp декодирован из записи ch3 благодаря перекрытию 20-МГц каналов (+5 МГц от центра ch3) — как и beacon'ы этого AP на ch2–ch6.

### Перекрытие каналов
AP на DS=4 (`<MAC-A>:…` и скрытый `<MAC-B>:…`) слышен на ch2–ch6: при 20 МГц полосе и шаге каналов 5 МГц сигнал с центром 2427 МГц попадает в приём ch2 (2417, +10 МГц), ch3 (+5), ch4 (0), ch5 (−5), ch6 (−10). Поэтому SSID/BSSID повторяются в нескольких каналах — это один и тот же AP, а не разные сети. «Настоящий» канал AP определяется по IE DS Parameter Set (и HT Operation primary): **ch4** для `…:<dev-1>` и **ch1** для `…:<dev-2>`. Аналогично пара скрытых BSSID: DS=4 и DS=1.

## 3. Probe requests (клиенты → broadcast, 17 кадров, 1 Мбит/с DSSS)

| SA (рандомизированный MAC) | Канал | SSID в probe_req (IE SSID) | Кадров | `preamble_dbfs` |
|---|---:|---|---:|---|
| `02:00:00:00:01:07` | 1 | `TOTOLINK N150RT` (1×, 73 байта), пустой SSID (2×) | 3 | −74.7…−75.9 |
| `02:00:00:00:01:06` | 3 | `<phone-SSID-2>` (1×), пустой SSID (3×) | 4 | −75.5…−76.6 |
| `02:00:00:00:01:01` | 8 | `<phone-SSID-2>` (4×), `<phone-SSID-1>` (2×), пустой SSID (2×) | 8 | −69.1…−71.5, один на −49.5 |
| `02:00:00:00:01:08` | 13 | `<phone-SSID-1>` (1×), `<phone-SSID-2>` (1×) | 2 | −74.8, −75.4 |

- Все 4 MAC — локально администрируемые (рандомизированные) адреса; `<phone-SSID-1>` (именно с маленькой `p` в первом байте) и `<phone-SSID-2>` — имена персональных точек доступа, которые клиенты ищут в эфире.
- `TOTOLINK N150RT` встречается **только** в probe_req; beacon'ов с таким SSID в записях нет — это запрашиваемое клиентом имя, а не подтверждённая активная сеть.
- В probe_req присутствуют IE: SSID (0), Supported Rates (1), Extended Supported Rates (50), DS Parameter (3) и Vendor Specific (221).

## 4. Data- и контрольные кадры (FCS ok, только заголовки; payload зашифрован)

| Тип / подтип | Кол-во | Направление | Protected=1 | Длина PSDU (MPDU), байт | Payload (MPDU−заголовок), байт |
|---|---:|---|---:|---|---|
| `data/data` | 69 | AP→STA (FromDS) | 69 | 80, 98, 108, 128, 168 (MPDU 76…164) | 52, 70, 80, 100, 140 |
| `data/qos_data` | 13 | FromDS 12, ToDS 1 | 13 | 82, 100 (MPDU 78, 96) | 52, 70 |
| `data/null` | 1 | STA→AP (ToDS) | **0** | 28 (MPDU 24) | 0 |
| `ctrl/ack` | 38 | — | — | 14 (MPDU 10) | — |
| `mgmt/beacon` | 52 | — | — | 345, 366 | — |
| `mgmt/probe_resp` | 1 | — | — | 360 | — |
| `mgmt/probe_req` | 17 | — | — | 58, 73, 77, 86, 90 | — |

- **Всего 82 data-кадра**: 81 с битом Protected=1 (зашифрованы, payload не расшифровывался), 1 незащищённый — `Null Data` (ToDS, PwrMgmt=1, без payload) от `02:00:00:00:01:09` к AP `02:00:00:00:01:03` (ch1, t=0.0392 с).
- Направления: 81 `AP→STA (FromDS)` (addr2 = BSSID AP, addr3 = адрес источника, addr1 = получатель, в т.ч. broadcast `ff:ff:ff:ff:ff:ff` и IPv6 multicast `02:00:00:00:01:0a`, `02:00:00:00:01:0b`), 2 `STA→AP (ToDS)`:
  - Null Data `02:00:00:00:01:09` → `02:00:00:00:01:03` (ch1, t=0.0392 с);
  - QoS Data `02:00:00:00:01:09` → `02:00:00:00:01:03` (addr3 `02:00:00:00:01:0c`), PSDU 82 байта, payload 52 байта, Protected=1 (ch1, t=0.5905 с).
- **ACK (38 шт., PSDU 14 байт)**: получатели (RA) — `02:00:00:00:01:0d` (2), `02:00:00:00:01:0e` (12), `02:00:00:00:01:0f` (2), `02:00:00:00:01:10` (8), `02:00:00:00:01:09` (1), `02:00:00:00:01:11` (10), `02:00:00:00:01:02` (2), `02:00:00:00:01:03` (1). Часть ACK адресована AP (подтверждение кадров от клиентов), часть — клиентским STA.
- **Трансмиттеры (addr2)**: `02:00:00:00:01:02` — 86 кадров (34 beacon, 1 probe_resp, 41 data, 10 QoS data); `02:00:00:00:01:03` — 36 (11 beacon, 23 data, 2 QoS data); скрытые `<MAC-B>:…` — 6 beacon, `<MAC-B>:<dev-2>` — 1 beacon; клиент `02:00:00:00:01:09` — 2 (Null + QoS Data, ToDS). Клиенты `02:00:00:00:01:11`, `02:00:00:00:01:0e`, `02:00:00:00:01:10` видны только как получатели (addr1): 7+10, 1+12 и 2+8 QoS Data + ACK соответственно; их собственные передачи (вероятно, CCK или другой канал) не декодированы.
- **Ещё один BSSID-подобный передатчик**: `02:00:00:00:01:12` — 5 data-кадров FromDS (ch1, ch3) в роли addr2 (плюс 1 кадр в addr3), beacon'ы от него не декодированы. Вероятно, ещё один BSSID той же группы AP (OUI `<OUI-A>`, как у `…:<dev-1>`/`…:<dev-2>`), но без beacon это только предположение.

## 5. Что декодируется, а что нет

**Декодируется:**
- DSSS 802.11b на 1 Мбит/с (DBPSK, long preamble): beacon, probe_req, probe_resp, data, QoS data, Null, ACK — целиком MAC-заголовок, IEs (SSID, DS channel, rates, RSN, HT/VHT, vendor), FCS.
- Из beacon'ов извлекаются: SSID, BSSID/адреса, capability, beacon interval, DS channel, HT primary/secondary, supported/extended rates, RSN (шифры, AKM, PMKID count, group mgmt cipher), WMM, HT capabilities (MCS max, LDPC), VHT presence, vendor OUIs.

**Не декодируется / ограничения:**
1. **OFDM legacy (802.11a/g)**: 0 кадров с валидным FCS из 250 232 STF-кандидатов. Практически все кандидаты — ложные (`not_stf_like` 196 439, `ltf_below_threshold` 53 792), один прошёл LTF, но упал на SIGNAL (`signal_fail`, ch3). В 1-с окне не встретилось ни одного legacy-OFDM кадра; OFDM-скорости 6…54 Мбит/с лишь объявлены в beacon'ах. HT/VHT-кадры (802.11n/ac, 40 МГц) декодер не поддерживает в принципе.
2. **DSSS/CCK на 2 / 5.5 / 11 Мбит/с**: 1 014 из 1 205 burst'ов не декодированы (декодер `wifi_dsss.py` умеет только 1 Мбит/с DBPSK long preamble). Особенно много: ch2 (526 burst'ов, декодировано 29), ch3 (231/46), ch4 (137/17), ch8 (49/8), ch13 (8/2). Это могут быть CCK-кадры (probe_req/resp, data на 2/5.5/11 Мбит/с), короткий preamble, обрезанные/слабые burst'ы или импульсные помехи — по 1-Мбит/с декодеру отличить их нельзя.
3. **Зашифрованные payload'ы**: 81 из 82 data-кадров имеют Protected=1 (CCMP-128); содержимое не расшифровывалось — доступны только тип, адреса, длины, ToDS/FromDS, Protected, Retry, MoreData, PwrMgmt, QoS. Единственный незащищённый data-кадр — Null Data без payload.
4. **Каналы 7, 9, 10, 11 (2442–2462 МГц)**: Wi-Fi кадров нет; шумовой пол на 3–5 дБ выше базового (−71…−73 против −76 dBFS), стационарный (на ch10 `act`=3.9 дБ, всплесков 0). OFDM-детектор из-за этого выдаёт десятки тысяч ложных STF-кандидатов (ch7 61 009, ch9 47 220, ch10 90 091, ch11 8 130), все отбракованы (`not_stf_like`/`ltf_below_threshold`). Похоже на широкополосную помеху/повышенный шум приёмника, не на 802.11-трафик. ch7 формально не проходит порог активности (RMS −70.0 чуть ниже −69.56), но по энергии это «пограничный» канал: 29 всплесков, `act`=8.1 дБ, кадров 0.
5. **ch8**: 8 probe_req от одного клиента (iPhone) декодированы на 1 Мбит/с, но 41 из 49 burst'ов — нет (вероятно, CCK-кадры того же/других клиентов), beacon'ов на ch8 нет.
6. **5 ГГц** в эту задачу не входил.

## 6. Примеры PSDU (hex, первые байты; FCS в конце PSDU проверен)

- Beacon `02:00:00:00:01:02` (ch2, PSDU 366 байт, 1 Мбит/с):
  `80000000 ffffffffffff d49c5327d223 d49c5327d223 90f5 …` — FC 0x0080 (beacon), addr1 broadcast, addr2/addr3 = BSSID, далее fixed 12 байт (`timestamp`, interval `6400`=100 TU, cap `111c`=0x1c11) и IE: `000c <SSID-A-hex>` (SSID `<SSID-A>`), `0108 82848b960c121824` (rates), `0301 04` (DS=4), …, `2d1a …` (HT cap), `3d…` (HT op), `bf…`/`c0…` (VHT), `3064 …` (vendor 00:0c:e7), `dd…` (WMM)…
- Скрытый beacon `02:00:00:00:01:04` (ch3, 345 байт): `80000000 ffffffffffff d69c5377d223 d69c5377d223 30d5 … 6400 1104 0000 0108 82848b96…` — IE SSID длины 0 (`0000`), cap 0x0411.
- Probe request `02:00:00:00:01:07` (ch1, 73 байта, SSID `TOTOLINK N150RT`):
  `40000000 ffffffffffff 0e46459c83d3 ffffffffffff e0ab 000f 544f544f4c494e4b204e3135305254 …` (FC 0x0040, addr1/addr3 broadcast, addr2 = SA).
- Probe response (ch3, 360 байт): `50000000 be77eac1f657 d49c5327d223 d49c5327d223 50ae …` (RA = клиент, BSSID = AP).
- Data FromDS (ch1, 98 байт): `08420000 ffffffffffff d49c5327e301 d49c5327e627 a070 …` — FC 0x4208 (data, FromDS, Protected=1), addr1 broadcast, addr2 = BSSID, addr3 = источник.
- QoS Data ToDS (ch1, 82 байта): `88413a01 d49c5327e301 ba6f21ea9fcc d49c5327e821 d00b 0000 …` — FC 0x4188 (QoS Data, ToDS, Protected=1).
- Null Data ToDS (ch1, 28 байт): `48113a01 d49c5327e301 ba6f21ea9fcc d49c5327e301 10a6` — FC 0x1148 (Null, ToDS, PwrMgmt=1, Protected=0), payload отсутствует.
- ACK (14 байт): `d4000000 8627f6f79cfd …` — FC 0x00d4, RA `02:00:00:00:01:10`.

## 7. Проверка и воспроизводимость

```
# захват (SDR, ~27 с; в конце сам возвращает 56 MSPS / 56 МГц / LO 880 МГц)
python -X utf8 air_2g4_scan.py --capture --seconds 1.0 --gain 40
# офлайн-анализ без SDR (повторный прогон по сохранённым файлам, ~2.5 мин)
python -X utf8 air_2g4_scan.py --analyze-dir recordings/air_2g4_20261229T060022Z --png out/air_2g4_channels.png
```
- Повторный запуск `--analyze-dir` на тех же файлах дал идентичные счётчики (191 кадр, 4 сети, 250 232 STF-кандидата).
- Дополнительно проверен офлайн-запуск на отдельном каталоге с копиями только ch1 и ch13 (`--analyze-dir <tmp> --png none`): 59 кадров (57 + 2), 2 сети, 2 SSID — SDR не использовался.
- В отчёте и JSON нет SSID/BSSID, не извлечённых из PSDU с валидным FCS: `<SSID-A>` (IE SSID), `TOTOLINK N150RT`, `<phone-SSID-1>`, `<phone-SSID-2>` (IE SSID в probe_req); BSSID — addr3/addr2 beacon'ов и probe_resp. Скрытая сеть имеет пустой IE SSID и обозначена как `""` (`hidden: true`).
- `preamble_dbfs` — оценка мощности по короткому окну (128 отсчётов для OFDM, ~400 для DSSS) в dBFS при gain 40 дБ; это не калиброванный RSSI, сравнение уровней между кадрами ориентировочное (±несколько дБ).
- Файлы: `air_2g4_scan.py`, `out/air_2g4_20261229T060022Z.json` (все метрики, кадры с PSDU-префиксами, сети, адреса, probe_req), `out/air_2g4_channels.png`, `out/air_2g4_capture_log.txt`, `out/air_2g4_analyze_log.txt`, `recordings/air_2g4_20261229T060022Z/`, `docs/air_2g4_report.md`.
