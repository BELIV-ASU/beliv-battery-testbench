# Equipment List

## Battery Pack

| Parameter | Value |
|---|---|
| Cell model | A123 Systems 26650 M1B |
| Chemistry | LiFePO4 (Lithium Iron Phosphate) |
| Configuration | 12S (12 cells in series) |
| Nominal voltage | 38.4V (3.2V/cell) |
| Fully charged | 43.2V (3.6V/cell) |
| Cutoff voltage | 30.0V (2.5V/cell) |
| Capacity | 2.6 Ah |
| Energy | ~99.8 Wh |
| Max continuous discharge | 10A (3.85C) |
| Max pulse discharge | 20A (7.7C, 10s) |
| Operating temperature | -30°C to +60°C |
| Why chosen | Most characterized LiFePO4 cell in open literature |

---

## BMS — ENNOID BMS

| Parameter | Value |
|---|---|
| Manufacturer | ENNOID |
| Boards | Master + Slave |
| Cell voltage accuracy | ±0.25 mV |
| Current measurement | Shunt resistor, ±0.1A |
| Temperature sensors | 3 per slave board, ±1°C |
| Communication | USB CDC-ACM, 115200 baud |
| Sampling rate | 1 Hz |
| Jetson port | `/dev/ttyUSB0` |
| Frame length | 64 bytes |
| Poll command | `0x02 0x01 0xF7 0x9F 0xF8 0x03` |
| Frame header | `0x02 0x4A 0xF7 0x00` |

---

## Electronic Load — Multicomp Pro MP710259

| Parameter | Value |
|---|---|
| Manufacturer | Multicomp Pro (rebadged Korad KEL103) |
| Model | MP710259 |
| Firmware | V3.30 |
| Max power | 300W |
| Max voltage | 120V |
| Max current | 30A |
| Modes | CC, CV, CR, CW, Dynamic |
| Communication | USB (ttyACM), RS232, LAN |
| Jetson port | `/dev/ttyACM0` |
| Baud rate | 9600 |
| Command prefix | Requires leading colon e.g. `:MEAS:VOLT?` |
| Input ON behavior | Responds to SCPI queries |
| Input OFF behavior | Streams V/A/W continuously |

**Key SCPI Commands:**
```
:MEAS:VOLT?    → read voltage
:MEAS:CURR?    → read current
:MEAS:POW?     → read power
:FUNC CC       → constant current mode
:CURR x.xxxxA  → set current
:INP ON/OFF    → enable/disable input
:VOLT:UPP 45V  → overvoltage protection
:CURR:UPP 10A  → overcurrent protection
*IDN?          → device identification
```

---

## Edge Module — NVIDIA Jetson Nano

| Parameter | Value |
|---|---|
| Model | Jetson Nano 4GB |
| CPU | Quad-core ARM Cortex-A57 @ 1.43 GHz |
| RAM | 4GB LPDDR4 |
| OS | Ubuntu 20.04 LTS (JetPack) |
| Python | 3.6 (system) |
| Power modes | 5W (mode 1) / 10W (mode 0) |
| SSH hostname | `jetson@yahboom` |
| IP (lab network) | 10.42.0.128 |
| BiLSTM inference | ~200ms per forward pass (CPU) |

---

## Charger — Kungber Bench Supply

| Parameter | Value |
|---|---|
| Type | Manual CC-CV bench supply |
| Communication | None (manual knobs only) |
| Charge voltage | Set to 43.2V (3.6V × 12) |
| Charge current 1C | 2.6A |
| Charge current 2C | 5.2A |
| Monitoring | Via BMS + `charge_logger.py` |

---

## Cloud — ThingSpeak

| Parameter | Value |
|---|---|
| Platform | ThingSpeak (MathWorks) |
| Channel ID | 3019066 |
| Channel name | Cell Data from IoT |
| Post interval | 15 seconds (free tier limit) |
| Fields | 8 fields (see README) |

---

## Laptop

| Parameter | Value |
|---|---|
| Model | Dell G16 7620 |
| OS | Ubuntu (dual boot) |
| Python | 3.13 (Miniconda) |
| Connection to Jetson | Ethernet cable |
| Data storage | `~/Desktop/battery_data/` |
