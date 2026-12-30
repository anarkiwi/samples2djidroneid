# samples2djidroneid — нативная сборка под Windows (без Docker)

Upstream (`anarkiwi/samples2djidroneid`) рассчитан на Linux Docker-образ: Ubuntu + Octave +
патченные скрипты `proto17/dji_droneid` + C++-хелпер `remove_turbo` (turbofec).
Здесь тот же пайплайн собран и проверен нативно под Windows 10 x64:

- **Octave 11.3.0** (portable zip, уже с пакетом `signal` — нужен `fir1`);
- **`D:\research\dji_droneid`** — пин `7fa0fc4` + патч `windows\dji_droneid_windows.patch`;
- **`D:\research\turbofec`** — пин `6de1f46` + патч `windows\turbofec_mingw.patch`, собран `libturbofec.a`;
- **`dji_droneid\cpp\remove_turbo.exe`** — собран w64devkit g++ (статически);
- **`samples2djidroneid_win.py`** — Windows-раннер (замена `samples2djidroneid.py`);
- **`record_antsdr_cf32.py`** — запись cf32 I/Q с ANTSDR (libiio) под этот декодер;
- **`selftest_mini2.py`** — проверка на публичном реальном семпле DroneID.

## Быстрый старт

```powershell
cd D:\research\samples2djidroneid

# 1) Проверка пайплайна на реальном DroneID-семпле (RUB-SysSec/DroneSecurity, mini2_sm)
python selftest_mini2.py                      # 30.72 MSPS
python selftest_mini2.py --samp-rate 15.36e6  # 15.36 MSPS

# 2) Запись 2 с эфира с ANTSDR (Rev.C, AD9364, ip:192.168.1.11)
python record_antsdr_cf32.py --seconds 2 --center 2429500000 --rate 30.72e6 --gain 40
# -> recordings\droneid_2429.500MHz_30.72MSPS_<UTC>.cf32 (+ .json с параметрами)

# 3) Декодирование (JSON-строки — по кадру на строку, в stdout)
python samples2djidroneid_win.py --samp-rate 30.72e6 recordings\droneid_2429.500MHz_30.72MSPS_<UTC>.cf32

# 4) Скан всех известных каналов DroneID (2.4 + 5.8 ГГц): запись 2 с/канал, потом офлайн-декод
python scan_droneid_channels.py --skip 2429.5 --rate 15.36e6 --seconds 2
```

`scan_droneid_channels.py` перед каждой записью проверяет, что SDR свободен: нет процессов
`iio_readdev`/`iio_attr` и в `..\cellscope-pluto` не появлялось свежих `*.raw`/`*.sigmf-data`
за последние 8 с (настраивается `--idle-gap`, `--neighbor-root`, `--no-guard`). Результаты
скана складываются в `recordings\scan_<UTC>\scan_results.json`.

Раннер сам находит Octave по пути `..\tools\octave-11.3.0-w64\octave-11.3.0-w64\mingw64\bin\octave-cli.exe`;
можно задать явно `--octave-cli <path>` или переменной окружения `OCTAVE_CLI`.
Полезные флаги: `--center-offset <Hz>` (если сигнал смещён от центра записи),
`--process-file <path>`, `--verbose` (показывать stderr Octave), `--timeout <s>`.

Выход: `no DroneID frames detected` и код 0, если кадров нет; иначе JSON-поля
`serial_no`, `latitude`, `longitude`, `height`, `altitude`, `velocity_*`, `yaw`,
`phone_app_latitude/longitude`, `home_latitude/longitude`, `product_type`, `crc` и т.д.

## Что сделано для Windows

1. **`process_file.m`** (патч из upstream + доработки):
   - аргументы через `argv()`: `<cf32> <sample_rate> <center_offset>`;
   - `remove_turbo.exe` вместо `remove_turbo` (суффикс `.exe` на Windows);
   - `/tmp/bits` заменён на `tempname()` (в Windows нет `/dev/shm` и `/tmp`);
   - вызов хелпера с кавычками (корректные пути);
   - убраны графики (`saveas`, `figure`) для headless-работы.
2. **`normalized_xcorr_fast.m`** — переписан на FFT + скользящие суммы (та же нормированная
   корреляция, O(N log N)). Причина: стоковый цикл Octave по каждому отсчёту обрабатывал
   0.25 с записи на 30.72 MSPS за **248 с** (~16 мин на секунду эфира). FFT-версия — **2.5 с**
   (ускорение ~100×), результаты корреляции совпадают (пик ZC там же).
3. **turbofec**:
   - SSE3/SSE4.1/AVX2-путь включается `-DHAVE_SSE3 -DHAVE_SSE4_1 -DHAVE_AVX2`;
   - **без `PACK_LE`** (big-endian упаковка бит байта) — именно так `remove_turbo` проходит
     CRC-24 и выдаёт корректный payload; с `PACK_LE` был CRC error;
   - MinGW-фиксы: `_aligned_malloc/_aligned_free` (вместо `memalign`), `__always_inline`
     для `conv_sse.h`.
4. **`decode_djidroneid.py`** и `samples2djidroneid.py` — без изменений (последний не используется,
   его роль выполняет `samples2djidroneid_win.py`).

## Воспроизводимая сборка

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\research\samples2djidroneid\windows\build_windows.ps1
```

Скрипт клонирует/переключает репозитории на пин-коммиты, нормализует переводы строк,
накладывает патчи из `windows\`, собирает `libturbofec.a` и `remove_turbo.exe`.
Если Octave ещё не распакован: скачать `octave-11.3.0-w64.zip` (~815 МБ) с
`https://ftp.gnu.org/gnu/octave/windows/` и распаковать в
`D:\research\tools\octave-11.3.0-w64\` (внутри будет `octave-11.3.0-w64\mingw64\bin\octave-cli.exe`).
Проверено: сборка с нуля в пустом каталоге (`-ResearchRoot <tmp>`) + `selftest_mini2.py` → PASS.

## Проверка (фактические результаты)

| Проверка | Результат |
|---|---|
| `selftest_mini2.py --samp-rate 30.72e6` | декодировано **10 кадров**, `serial_no='SysSecWasHere '`, seq 786…, app GPS 51.447176, 7.266528; совпадает с эталонным приёмником DroneSecurity |
| `selftest_mini2.py --samp-rate 15.36e6` | тоже 10 кадров, те же поля |
| `mavic_air_2` (пакет 2 из семпла DroneSecurity, 15.36 MSPS) | декодирован: `serial_no='1WNBH3900201N1'`, дрон 51.446334, 7.267216 |
| Реальная запись с ANTSDR Rev.C: 2 с, 2429.5 МГц, 30.72 MSPS (61.44 млн отсчётов) | запись 5.7 с, декодирование 20.8 с, `no DroneID frames detected` (дрона в эфире не было), код 0 |
| FFT-версия против стокового `normalized_xcorr_fast` | оба находят 10 бурстов; FFT-версия в ~100× быстрее |

## Проверка энергетического обзора Wi‑Fi (28.12.2026)

`survey_wifi_channels.py` — только энергетический обзор (RMS/пик/1 мс окна), не декодирование
802.11. Проверка на реальных записях 30.72 MSPS (`recordings\wifi_verify_20261228\`, сводка в
`verify_summary.json`):

- **Синтетика для `analyze_cf32`**: шум −74 dBFS → activity 0.1 дБ, events 0; периодические
  1 мс всплески каждые 102.4 мс → activity 22.1 дБ, events 5 → ACTIVE; одиночный 1 мс глитч →
  events 1 → не ACTIVE; непрерывный сигнал −61.7 dBFS → ACTIVE по RMS. Логика проходит.
- **2.4 ГГц, центр 2437 МГц, 2 с**: каналы 3–7 (2422–2442 МГц) — RMS −61.1…−66.8 dBFS,
  1 мс окна выше шума в 20–33% случаев (128–186 всплесков), автокорреляция огибающей даёт
  периодичность ~48–50 мс и гармонику ~97–98 мс; спектр активных блоков поднят на 2421.9–2450.5 МГц.
  Это реальный Wi‑Fi‑трафик (перекрывающиеся 20 МГц каналы), не шум.
- **5 ГГц, центр 5785 МГц, 2 с**: канал 157 активен — RMS −70.8 dBFS при шуме −75.8, max 1 мс
  −54.9 dBFS (+20.9 дБ), 10.3% окон выше шума, 147 всплесков, периодичность ~49–50/99 мс;
  спектр активных блоков 5776.7–5793.3 МГц (совпадает с каналом 157: 5775–5795 МГц). В обычном
  усреднённом PSD за 2 с сигнал почти не виден (+8 дБ) из‑за малой скважности — поэтому обзор
  должен смотреть на 1 мс окна, а не только на средний PSD.
- **Контроль, 5 ГГц центр 5180 МГц (канал 36), 1 с**: RMS −75.8 при шуме −76.1 dBFS, 1 событие
  (одиночный 1 мс глитч +14 дБ), периодичности нет → не Wi‑Fi. Этот случай выявил слабость
  критерия «max 1 мс окна» и привёл к правке `survey_wifi_channels.py`: добавлены `events` и
  `frac_above`, активность = `rms > baseline+6 дБ` ИЛИ (`max1ms > baseline+12 дБ` И `events >= 3`).

## Ограничения и замечания

- Декодер — только **DJI DroneID OcuSync 2.0** (не Wi-Fi Remote ID, не O4/шифрованные).
- Вход — только **cf32** (interleaved float32 I/Q) на **15.36 или 30.72 MSPS**. Если пишете с
  другой частотой (например, 50 MSPS), нужен ресемплинг (см. `selftest_mini2.py`, `scipy.signal.resample_poly`).
- **Память/время**: `find_zc_indices_by_file.m` хранит корреляцию по всему файлу
  (`~16 байт/отсчёт`): 2 с на 30.72 MSPS ≈ 1 ГБ + FFT-буферы; на 15.36 MSPS вдвое меньше.
  Рабочий диапазон — записи 1.3–2 с (период DroneID ~600 мс). Для длинных записей нужна
  потоковая пороговая обработка по чанкам (не сделана).
- **Частоты DroneID** (2.4 ГГц): 2414.5, 2429.5, 2434.5, 2444.5, 2459.5, 2474.5 МГц;
  (5.8 ГГц): 5721.5…5831.5 МГц (шаг 15 МГц). Один захват 30.72 MSPS = 30.72 МГц полосы
  (реально ~24–26 МГц полезной): центральный канал + частично соседние; 15.36 MSPS — один канал.
- `--center-offset`: сдвиг записи по частоте перед декодированием, Гц (отсчёты умножаются на
  `exp(+j·2π·offset·n/fs)`). Передавайте `+f`, если сигнал DroneID находится на `f` Гц **ниже**
  центра настройки, и `-f`, если **выше**. Проверено: семпл со сдвигом −3 МГц декодируется при
  `--center-offset 3000000`, со сдвигом +3 МГц — при `--center-offset -3000000` (по 10 кадров).
- Запись с ANTSDR идёт через `iio_readdev`; проверено на `ip:192.168.1.11` (то же устройство
  доступно на `ip:192.168.2.1` и `usb:1.5.5`). Один канал RX (AD9364, 1T1R), 70 МГц–6 ГГц,
  до 61.44 MSPS.
- **Важно:** `record_antsdr_cf32.py` перенастраивает SDR (LO, частоту дискретизации, полосу,
  усиление). Если с этим же ANTSDR параллельно работает другая сессия/задача — сначала
  согласуйте доступ: запись оборвёт/испортит её приём. Декодирование (`samples2djidroneid_win.py`,
  `selftest_mini2.py`) работает только с файлами и SDR не трогает.
- Всё пассивно: декодер только принимает; передавать DroneID в эфир нельзя.
