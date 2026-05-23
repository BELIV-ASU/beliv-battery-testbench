# Dataset Documentation

## Download

Datasets are too large for GitHub. Download from:

> **Google Drive / Zenodo:** *(link to be added)*

---

## Dataset Overview

| File | Size | Description |
|---|---|---|
| `ocv_soc_table.csv` | ~2KB | OCV-SOC lookup table (19 points) |
| `ocv_soc_log.csv` | ~5.4MB | Full OCV-SOC test log (1Hz, 20 hours) |
| `hppc_pulses.csv` | ~1KB | ECM parameters R0, R1 at each SOC |
| `hppc_log.csv` | ~1.7MB | Full HPPC test log |
| `single_discharge.csv` | ~400KB | Multi C-rate discharge (0.5C→3C) |
| `dst_log.csv` | ~480KB | DST dynamic profile (14 cycles) |
| `udds_log.csv` | ~267KB | UDDS urban profile |
| `us06_log.csv` | ~202KB | US06 highway profile |
| `rest_interrupted_dst.csv` | ~587KB | DST + V_RC2 relaxation rest |
| `charging_*.csv` | ~130-771KB | Charging cycle logs |
| `bms_load_log.csv` | ~314KB | BMS vs Load parallel validation |

---

## File Formats

### ocv_soc_table.csv
```
step, soc_start_pct, soc_end_pct, ah_discharged, wh_discharged,
load_ocv_v, bms_ocv_v, cell_ocv_v, temperature_c,
ts_rest_start, ts_ocv
```
- 19 rows (100% → 0% SOC in 5% steps)
- `load_ocv_v` = ground truth OCV from calibrated load
- `cell_ocv_v` = load_ocv_v / 12

### hppc_pulses.csv
```
soc_pct, v0_ocv, v1_pulse_end, v2_relaxed,
pulse_current_a, r0_mohm, r1_mohm, timestamp
```
- 9 rows (100% → 20% SOC in 10% steps)
- `r0_mohm` = ohmic resistance (mΩ) = (V0-V1)/I
- `r1_mohm` = polarization resistance (mΩ) = (V2-V1)/I

### Dynamic Profile Logs (dst, udds, us06, rest_interrupted_dst)
```
ts_local, ts_utc, cycle, step, step_current_a, elapsed_s,
load_v, load_i, load_p,
bms_v, bms_i, cell_v, temp_c,
soc_pct, ah_discharged, wh_discharged, volt_mavg
```
- 1Hz sampling
- `soc_pct` = coulomb counting ground truth from calibrated load
- `step_current_a` = programmed current for that DST/UDDS/US06 step

### rest_interrupted_dst.csv (additional columns)
```
... (same as above) ..., phase, rest_elapsed_s
```
- `phase=1` → DST before rest
- `phase=2` → 10 min relaxation rest at ~20% SOC
- `phase=3` → DST after rest (UKF resynced)
- `rest_elapsed_s` → seconds into rest period (0 outside rest)

### ocv_soc_log.csv / hppc_log.csv
```
ts_local, ts_utc, phase, elapsed_s, total_ah,
load_v, bms_v, cell_v, temp_c
```
- Full second-by-second log of entire test
- `phase` = DISCH_N or REST_N

---

## Test Conditions

| Parameter | Value |
|---|---|
| Temperature | ~21-23°C (lab ambient) |
| Charge voltage | 43.2V (3.6V/cell) |
| Charge current | 2.6A (1C) or 5.2A (2C) |
| Cutoff voltage | 30.0V (2.5V/cell) |
| Battery age | Fresh pack, few break-in cycles |

---

## OCV-SOC Curve Summary

| SOC% | Cell OCV (V) | Pack OCV (V) |
|---|---|---|
| 100 | 3.3310 | 39.972 |
| 95 | 3.3302 | 39.963 |
| 90 | 3.3296 | 39.955 |
| 85 | 3.3285 | 39.942 |
| 80 | 3.3133 | 39.760 |
| 75 | 3.2944 | 39.533 |
| 70 | 3.2905 | 39.486 |
| 65 | 3.2886 | 39.463 |
| 60 | 3.2876 | 39.452 |
| 55 | 3.2868 | 39.442 |
| 50 | 3.2860 | 39.432 |
| 45 | 3.2762 | 39.314 |
| 40 | 3.2593 | 39.111 |
| 35 | 3.2462 | 38.954 |
| 30 | 3.2258 | 38.709 |
| 25 | 3.2024 | 38.429 |
| 20 | 3.1890 | 38.268 |
| 15 | 3.0170 | 36.204 |
| 0  | 2.6388 | 31.666 |

**Note:** The flat plateau from 80%→20% SOC (only 0.124V drop) 
is characteristic of LiFePO4 and the primary challenge for 
voltage-based SOC estimation.

---

## HPPC ECM Parameters

| SOC% | R0 (mΩ) | R1 (mΩ) |
|---|---|---|
| 100 | 448.65 | 228.08 |
| 90 | 306.92 | 277.31 |
| 80 | 306.15 | 269.62 |
| 70 | 299.62 | 266.73 |
| 60 | 309.42 | 279.42 |
| 50 | 321.73 | 287.88 |
| 40 | 339.23 | 299.81 |
| 30 | 368.85 | 325.38 |
| 20 | 434.04 | 388.08 |

**Note:** U-shaped resistance curve — minimum at 70% SOC, 
rising at both high and low SOC. Characteristic of LiFePO4.
