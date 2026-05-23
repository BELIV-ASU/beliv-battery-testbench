# BELIV Lab Battery Testbench

> **BELIV Lab · The Polytechnic School · Ira A. Fulton Schools of Engineering · Arizona State University**
>
> Author: Dheeraj Reddy Pasham · Advisor: Prof. Junfeng Zhao

A complete hardware-in-the-loop battery characterization and data collection platform built around a 12S A123 26650 M1B LiFePO4 pack, ENNOID BMS, Multicomp Pro MP710259 programmable electronic load, and NVIDIA Jetson Nano edge module. All data streams to ThingSpeak for real-time cloud monitoring.

This repository contains every script needed to reproduce the datasets used in:

> *Hybrid BiLSTM–UKF Residual Learning Architecture for High-Precision LiFePO4 Battery State-of-Charge Estimation with Edge Deployment and Digital Twin Validation* — Dheeraj Reddy Pasham, BELIV Lab, ASU

---

## Hardware Overview

| Component | Model | Role |
|---|---|---|
| Battery | A123 26650 M1B LiFePO4 12S | Device under test |
| BMS | ENNOID BMS Master + Slave | Cell monitoring, current measurement |
| Electronic Load | Multicomp Pro MP710259 300W | Programmable discharge |
| Edge Module | NVIDIA Jetson Nano 4GB | Data logging, SOC estimation |
| Charger | Kungber bench supply | Manual CC-CV charging |
| Cloud | ThingSpeak | Real-time monitoring |
| Laptop | Dell G16 (Ubuntu) | SSH terminal, data transfer |

---

## Quick Start

### 1. Hardware connections

```
Battery (+) ──→ BMS Slave (+)
Battery (-) ──→ BMS Slave (-)
BMS Master  ──→ Jetson (USB, /dev/ttyUSB0, 115200 baud)
MP710259    ──→ Jetson (USB, /dev/ttyACM0, 9600 baud)
```

### 2. Install dependencies on Jetson

```bash
pip3 install pyserial requests numpy pandas matplotlib scipy
```

### 3. Run a test

```bash
# Example: OCV-SOC characterization
python3 scripts/data_collection/ocv_soc_test.py \
  --bms-port /dev/ttyUSB0 \
  --load-port /dev/ttyACM0 \
  --baud 115200 \
  --ts-key YOUR_THINGSPEAK_KEY \
  --debug
```

---

## Repository Structure

```
beliv-battery-testbench/
├── README.md
├── requirements.txt
├── hardware/
│   ├── setup_guide.md          ← Wiring, connections, photos
│   └── equipment_list.md       ← All devices + specs
├── scripts/
│   ├── data_collection/
│   │   ├── ocv_soc_test.py          ← OCV-SOC characterization (C/10)
│   │   ├── hppc_test.py             ← HPPC ECM parameter identification
│   │   ├── single_discharge_crate.py ← Multi C-rate discharge
│   │   ├── dst_test.py              ← DST dynamic profile
│   │   ├── udds_test.py             ← UDDS urban driving profile
│   │   ├── us06_test.py             ← US06 highway profile
│   │   ├── rest_interrupted_dst.py  ← DST + V_RC2 relaxation rest
│   │   ├── charge_logger.py         ← Charging monitor + ThingSpeak
│   │   └── bms_load_logger.py       ← BMS + Load parallel logger
│   └── analysis/
│       └── (analysis scripts)
└── data/
    └── README.md               ← Data download links
```

---

## Test Scripts

### Foundation Tests (run first, in order)

#### 1. OCV-SOC Characterization
```bash
python3 scripts/data_collection/ocv_soc_test.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --baud 115200 --ts-key YOUR_KEY
```
- **Method:** C/10 discharge (0.26A) with 30 min rest every 30 min
- **Duration:** ~20 hours (overnight)
- **Output:** `ocv_soc_table_TIMESTAMP.csv` — OCV vs SOC at every 5%
- **Used for:** UKF OCV lookup table

#### 2. HPPC Test
```bash
python3 scripts/data_collection/hppc_test.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --baud 115200
```
- **Method:** 2C pulse (10s) + rest at every 10% SOC
- **Duration:** ~9 hours
- **Output:** `hppc_pulses_TIMESTAMP.csv` — R0, R1 at each SOC
- **Used for:** ECM parameter identification (UKF)

#### 3. Multi C-Rate Discharge
```bash
python3 scripts/data_collection/single_discharge_crate.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --ts-key YOUR_KEY
```
- **Method:** SOC-stepped discharge (0.5C→1C→1.5C→2C→2.5C→3C)
- **Duration:** ~1 hour
- **Output:** `single_discharge_TIMESTAMP.csv`
- **Used for:** Rate capability characterization

### Dynamic Validation Profiles

#### 4. DST (Dynamic Stress Test)
```bash
python3 scripts/data_collection/dst_test.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --ts-key YOUR_KEY --debug
```
- **Cycle:** 360s | Peak: 3C | Avg: ~0.7C
- **Duration:** ~90 min (until cutoff)
- **Used for:** BiLSTM+UKF validation profile 1

#### 5. UDDS (Urban Dynamometer Driving Schedule)
```bash
python3 scripts/data_collection/udds_test.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --ts-key YOUR_KEY --debug
```
- **Cycle:** ~23 min | Peak: 3C | Avg: ~0.8C
- **Duration:** ~90 min (until cutoff)
- **Used for:** BiLSTM+UKF validation profile 2

#### 6. US06 (Aggressive Highway)
```bash
python3 scripts/data_collection/us06_test.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --ts-key YOUR_KEY --debug
```
- **Cycle:** ~10 min | Peak: 3.5C | Avg: ~1.2C
- **Duration:** ~60 min (until cutoff)
- **Used for:** BiLSTM+UKF validation profile 3

#### 7. Rest-Interrupted DST (V_RC2 Relaxation)
```bash
python3 scripts/data_collection/rest_interrupted_dst.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --ts-key YOUR_KEY --rest-soc 20 --rest-min 10 --debug
```
- **Method:** DST with 10 min rest inserted at 20% SOC
- **Purpose:** V_RC2 relaxation for UKF end-of-discharge resync
- **Output:** `rest_interrupted_dst_TIMESTAMP.csv` with phase markers
- **Used for:** Fixing SOC spike at end of discharge

### Utility Scripts

#### Charge Logger
```bash
python3 scripts/data_collection/charge_logger.py \
  --bms-port /dev/ttyUSB0 --ts-key YOUR_KEY --debug
```
- Logs BMS data during charging every second
- Auto-stops when V > 43.2V and I < 0.13A
- Posts to ThingSpeak every 15s

#### BMS + Load Parallel Logger
```bash
python3 scripts/data_collection/bms_load_logger.py \
  --bms-port /dev/ttyUSB0 --load-port /dev/ttyACM0 \
  --ts-key YOUR_KEY --cells 12 --interval 15 --debug
```
- Logs BMS and load data simultaneously every second
- Used for BMS sensor validation against calibrated load

---

## Battery Specifications

| Parameter | Value |
|---|---|
| Chemistry | LiFePO4 (Lithium Iron Phosphate) |
| Cell model | A123 Systems 26650 M1B |
| Configuration | 12S (series) |
| Nominal voltage | 38.4V (3.2V/cell) |
| Capacity | 2.6 Ah |
| Max charge voltage | 43.2V (3.6V/cell) |
| Cutoff voltage | 30.0V (2.5V/cell) |
| Max discharge | 10A continuous, 20A pulse |
| Charge method | CC-CV: 43.2V, 1C (2.6A) or 2C (5.2A) |

---

## MP710259 Load — Key Notes

The Multicomp Pro MP710259 uses non-standard serial behavior:

```python
# CORRECT — requires leading colon
':MEAS:VOLT?'   # returns voltage
':MEAS:CURR?'   # returns current
':MEAS:POW?'    # returns power

# WRONG — no leading colon returns garbage
'MEAS:VOLT?'

# Always drain buffer before querying
ser.timeout = 0.1
while ser.read(256): pass
ser.timeout = 2
```

When load input is **OFF** → device streams V/A/W continuously
When load input is **ON** → device responds to queries only

---

## BMS Protocol

ENNOID BMS sends 64-byte frames at 1Hz on `/dev/ttyUSB0` at 115200 baud:

```python
REQ    = bytes([0x02, 0x01, 0xF7, 0x9F, 0xF8, 0x03])  # poll request
HEADER = b"\x02\x4A\xF7\x00"                            # frame header

# Key offsets in 64-byte frame:
# bytes 4-7:  pack voltage (big-endian uint32 >> 8, in mV)
# bytes 8-11: current (big-endian int32 >> 8, in mA, negative=discharge)
# bytes 40-41: T1 (big-endian uint16 / 10, in °C)
# bytes 42-43: T2
# bytes 44-45: T3
```

---

## ThingSpeak Channel Structure

**Channel ID:** 3019066

| Field | Data | Source |
|---|---|---|
| field1 | BMS Voltage (V) | ENNOID BMS |
| field2 | BMS Current (A) | ENNOID BMS |
| field3 | BMS Temperature (°C) | ENNOID BMS |
| field4 | Load Voltage (V) | MP710259 |
| field5 | Load Current (A) | MP710259 |
| field6 | Load Power (W) | MP710259 |
| field7 | BMS Voltage Moving Avg | Computed |
| field8 | BMS Current Moving Avg | Computed |

Post interval: 15 seconds (ThingSpeak free tier limit)

---

## Data Transfer (Jetson → Laptop)

```bash
# On laptop terminal
scp jetson@10.42.0.128:~/*.csv ~/Desktop/battery_data/

# Or specific files
scp jetson@10.42.0.128:~/ocv_soc_table_*.csv \
    jetson@10.42.0.128:~/hppc_pulses_*.csv \
    ~/Desktop/battery_data/
```

---

## Known Issues & Fixes

### 1. MP710259 buffer shift
**Problem:** Responses shift by one position, voltage reads as power etc.
**Fix:** Always drain serial buffer before each query, use leading colon in commands.

### 2. Rest period timing drift
**Problem:** Using `for s in range(1800)` for rest timing causes drift (1800 iterations × 1.7s = 51 min instead of 30 min) due to serial read delays.
**Fix:** Always use wall clock: `rest_end = time.time() + REST_SEC; while time.time() < rest_end:`

### 3. UKF end-of-discharge SOC spike
**Problem:** V_RC2 (τ≈3000s) accumulates over test duration, causing SOC spike below 20% SOC.
**Fix:** Use `rest_interrupted_dst.py` to insert 10 min rest at 20% SOC for UKF resynchronization, and increase Q_RC2 process noise at low SOC.

---

## Citation

If you use this testbench or data in your research, please cite:

```bibtex
@article{pasham2026bilstm,
  title={Hybrid BiLSTM--UKF Residual Learning Architecture for 
         High-Precision LiFePO4 Battery State-of-Charge Estimation 
         with Edge Deployment and Digital Twin Validation},
  author={Pasham, Dheeraj Reddy},
  year={2026},
  institution={BELIV Lab, Arizona State University}
}
```

---

## License

MIT License — Copyright (c) 2026 Dheeraj Reddy Pasham, BELIV Lab, ASU

See [LICENSE](LICENSE) for full text.

---

## Contact

**Dheeraj Reddy Pasham** · dpasham1@asu.edu
**BELIV Lab** · The Polytechnic School · Arizona State University
**Advisor:** Prof. Junfeng Zhao
