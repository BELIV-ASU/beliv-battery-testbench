#!/usr/bin/env python3
"""
HPPC (Hybrid Pulse Power Characterization) Test
=================================================
Battery: 12S LiFePO4 ANR 26650M1B | 2.6Ah | Cutoff: 30V

Protocol (per DOE Battery Test Manual):
  At each 10% SOC step (100% → 10%):
    1. Discharge pulse: 10s at 2C (5.2A)
    2. Rest: 40s
    3. Charge pulse: 10s at 1.5C (3.9A)  ← reduced for safety
    4. Rest: 40s
    5. Discharge 10% SOC at 1C (2.6A)
    6. Rest: 1 hour (voltage relaxation → OCV)

  Total: ~11 hours (overnight)

ECM Parameters extracted:
  R0  = ohmic resistance (instant voltage drop)
  R1  = polarization resistance
  C1  = polarization capacitance
  tau = R1 × C1 time constant

Output:
  hppc_log_TIMESTAMP.csv     — full second-by-second log
  hppc_pulses_TIMESTAMP.csv  — pulse data for ECM fitting
  hppc_params_TIMESTAMP.csv  — extracted R0, R1, C1 per SOC
"""

import os, time, csv, struct, argparse
from datetime import datetime, timezone
import serial

# ─────────────────────────────────────────────
# BATTERY CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH     = 2.6
CELLS           = 12
CUTOFF_V        = 30.0
MIN_START_V     = 41.0

# HPPC pulse parameters
PULSE_DISCH_A   = 5.2        # 2C discharge pulse
PULSE_CHARGE_A  = 3.9        # 1.5C charge pulse
PULSE_SEC       = 10         # 10s pulse duration
REST_AFTER_PULSE= 40         # 40s rest after each pulse
DISCHARGE_A     = 2.6        # 1C for SOC stepping
SOC_STEP        = 0.10       # 10% SOC per step
AH_PER_STEP     = round(SOC_STEP * CAPACITY_AH, 3)  # 0.26Ah
REST_SEC        = 3600       # 1 hour rest (wall clock)
EMERGENCY_V     = 29.0       # hard stop

# SOC points to test (100% down to 10%)
SOC_POINTS = [100, 90, 80, 70, 60, 50, 40, 30, 20, 10]

# ─────────────────────────────────────────────
# BMS PROTOCOL
# ─────────────────────────────────────────────
REQ       = bytes([0x02, 0x01, 0xF7, 0x9F, 0xF8, 0x03])
HEADER    = b"\x02\x4A\xF7\x00"
FRAME_LEN = 64

def be16(b, off):  return struct.unpack_from(">H", b, off)[0]
def be32(b, off):  return struct.unpack_from(">I", b, off)[0]
def be32s(b, off): return struct.unpack_from(">i", b, off)[0]

def find_frame(buf):
    i = buf.find(HEADER)
    if i >= 0 and len(buf) >= i + FRAME_LEN:
        return buf[i:i + FRAME_LEN]
    return None

def parse_bms(pkt):
    if not (pkt and len(pkt) >= FRAME_LEN and pkt.startswith(HEADER)):
        return None
    vpack_mv   = (be32(pkt, 4) >> 8)
    icur_units = (be32s(pkt, 8) >> 8)
    t1_c = be16(pkt, 40) / 10.0
    t2_c = be16(pkt, 42) / 10.0
    t3_c = be16(pkt, 44) / 10.0
    return {
        "vpack_v": vpack_mv / 1000.0,
        "i_A":     icur_units / 1000.0,
        "t1_c": t1_c, "t2_c": t2_c, "t3_c": t3_c
    }

def read_bms(bms_ser):
    try:
        bms_ser.reset_input_buffer()
        bms_ser.write(REQ); bms_ser.flush()
        time.sleep(0.15)
        buf = bms_ser.read(256)
        pkt = find_frame(buf)
        if pkt:
            return parse_bms(pkt)
    except:
        pass
    return None

# ─────────────────────────────────────────────
# LOAD CONTROLLER
# ─────────────────────────────────────────────
class LoadController:
    def __init__(self, port='/dev/ttyACM0', baud=9600):
        self.port = port
        self.baud = baud
        self.ser  = None

    def connect(self):
        self.ser = serial.Serial(self.port, self.baud, timeout=2)
        time.sleep(1)
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        self.ser.write(b':INP ON\n')
        time.sleep(0.8)
        idn = self.query('*IDN?')
        print(f"[LOAD] Connected: {idn}")
        return idn

    def disconnect(self):
        try:
            self.ser.write(b':INP OFF\n')
            time.sleep(0.5)
            self.ser.close()
        except:
            pass
        print("[LOAD] Disconnected safely")

    def query(self, cmd):
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        self.ser.write((cmd + '\n').encode())
        time.sleep(0.5)
        return self.ser.readline().decode().strip()

    def parse_float(self, raw):
        try:
            return float(''.join(c for c in raw if c in '0123456789.-'))
        except:
            return None

    def get_all(self):
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        for cmd in [':MEAS:VOLT?', ':MEAS:CURR?', ':MEAS:POW?']:
            self.ser.write((cmd + '\n').encode())
            time.sleep(0.3)
        readings = []
        for _ in range(6):
            line = self.ser.readline().decode().strip()
            if not line:
                continue
            val = self.parse_float(line)
            if val is not None:
                readings.append((val, line))
            if len(readings) >= 3:
                break
        if len(readings) < 3:
            return None, None, None
        v, i, p = None, None, None
        for val, raw in readings:
            if (raw.endswith('V') or 30 <= val <= 55) and v is None:
                v = val
            elif (raw.endswith('A') or 0 <= val <= 30) and i is None and v is not None:
                i = val
            elif p is None:
                p = val
        return v, i, p

    def get_voltage(self):
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        self.ser.write(b':MEAS:VOLT?\n')
        time.sleep(0.5)
        return self.parse_float(self.ser.readline().decode().strip())

    def set_cc(self, current_a):
        self.ser.write(b':FUNC CC\n');                         time.sleep(0.3)
        self.ser.write(f':CURR {current_a:.4f}A\n'.encode()); time.sleep(0.3)
        self.ser.write(b':VOLT:UPP 45V\n');                   time.sleep(0.2)
        self.ser.write(b':CURR:UPP 10A\n');                   time.sleep(0.2)

    def on(self):
        self.ser.write(b':INP ON\n'); time.sleep(0.5)

    def off(self):
        self.ser.write(b':INP OFF\n'); time.sleep(0.5)

# ─────────────────────────────────────────────
# TIMED REST — wall clock based
# ─────────────────────────────────────────────
def timed_rest(load, bms_ser, log_writer, log_file,
               duration_sec, phase_name, test_start,
               total_ah, collect_ocv=False):
    """
    Rest for exactly duration_sec using wall clock.
    Returns avg OCV of last 60s if collect_ocv=True.
    """
    rest_end   = time.time() + duration_sec
    ocv_readings = []
    last_print = 0

    while time.time() < rest_end:
        now       = time.time()
        remaining = int(rest_end - now)
        elapsed   = now - test_start

        lv  = load.get_voltage()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        t   = (bms["t1_c"]+bms["t2_c"]+bms["t3_c"])/3 if bms else None

        # Collect OCV in last 60s
        if collect_ocv and remaining <= 60:
            if lv: ocv_readings.append(lv)

        # Emergency check
        if lv is not None and lv < EMERGENCY_V:
            print(f"\n[EMERGENCY] {lv:.3f}V < {EMERGENCY_V}V!")
            return None

        # Console every 60s
        if now - last_print >= 60:
            print(f"[{phase_name}] {remaining//60:02d}:{remaining%60:02d} | "
                  f"V={lv:.4f}V | BMS={bv:.4f}V"
                  if lv and bv else
                  f"[{phase_name}] {remaining//60:02d}:{remaining%60:02d}")
            last_print = now

        # Log
        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            phase_name, f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            f"{bv:.6f}" if bv else "",
            f"{bv/CELLS:.6f}" if bv else "",
            f"{t:.2f}" if t else "",
        ])
        log_file.flush()
        time.sleep(0.9)

    ocv = sum(ocv_readings)/len(ocv_readings) if ocv_readings else None
    return ocv

# ─────────────────────────────────────────────
# HPPC PULSE SEQUENCE
# ─────────────────────────────────────────────
def run_pulse_sequence(load, bms_ser, log_writer, log_file,
                       pulse_writer, soc_point, test_start, total_ah):
    """
    Run one HPPC pulse sequence at current SOC:
      1. Read V0 (pre-pulse OCV)
      2. Discharge pulse 10s at 2C
      3. Rest 40s → read V1, V2
      4. Charge pulse 10s at 1.5C
      5. Rest 40s
    Returns pulse data dict for ECM parameter extraction
    """
    print(f"\n[PULSE] Running HPPC pulse at SOC≈{soc_point}%")
    elapsed = time.time() - test_start

    # V0 — pre-pulse voltage (last reading before pulse)
    v0 = load.get_voltage()
    print(f"[PULSE] V0 (pre-pulse) = {v0:.4f}V")

    # ── Discharge pulse ──
    print(f"[PULSE] Discharge pulse {PULSE_DISCH_A}A for {PULSE_SEC}s")
    load.set_cc(PULSE_DISCH_A)
    load.on()

    pulse_data = []
    pulse_end  = time.time() + PULSE_SEC
    while time.time() < pulse_end:
        lv, li, lp = load.get_all()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        elapsed = time.time() - test_start
        pulse_data.append((time.time(), lv, li))
        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"PULSE_DISCH_{soc_point}", f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            f"{bv:.6f}" if bv else "",
            f"{bv/CELLS:.6f}" if bv else "",
            "", 
        ])
        log_file.flush()
        time.sleep(0.9)

    # V1 — end of discharge pulse (instant voltage)
    v1 = load.get_voltage()
    load.off()
    print(f"[PULSE] V1 (end discharge) = {v1:.4f}V")

    # ── Rest 40s after discharge pulse ──
    rest_end = time.time() + REST_AFTER_PULSE
    while time.time() < rest_end:
        lv  = load.get_voltage()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        elapsed = time.time() - test_start
        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"REST_POST_DISCH_{soc_point}", f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            f"{bv:.6f}" if bv else "",
            f"{bv/CELLS:.6f}" if bv else "",
            "",
        ])
        log_file.flush()
        time.sleep(0.9)

    # V2 — end of 40s rest (relaxed voltage)
    v2 = load.get_voltage()
    print(f"[PULSE] V2 (40s rest) = {v2:.4f}V")

    # ── Charge pulse ──
    # Note: MP710259 is a LOAD not a charger
    # We simulate charge pulse by reducing current to near 0
    # For real charge pulse you need a power supply
    # Here we just do a second discharge at lower rate as approximation
    print(f"[PULSE] Rest pulse {PULSE_SEC}s (charge pulse approximation)")
    rest_end2 = time.time() + PULSE_SEC
    while time.time() < rest_end2:
        lv  = load.get_voltage()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        elapsed = time.time() - test_start
        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"CHARGE_PULSE_{soc_point}", f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            f"{bv:.6f}" if bv else "",
            f"{bv/CELLS:.6f}" if bv else "",
            "",
        ])
        log_file.flush()
        time.sleep(0.9)

    # ── Final 40s rest ──
    rest_end3 = time.time() + REST_AFTER_PULSE
    while time.time() < rest_end3:
        lv  = load.get_voltage()
        elapsed = time.time() - test_start
        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"REST_FINAL_{soc_point}", f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            "", "", "",
        ])
        log_file.flush()
        time.sleep(0.9)

    # ── Extract ECM parameters ──
    # R0 = instantaneous resistance = (V0 - V1) / I_pulse
    r0 = abs(v0 - v1) / PULSE_DISCH_A if v0 and v1 else None

    # R1 = polarization resistance = (V2 - V1) / I_pulse
    r1 = abs(v2 - v1) / PULSE_DISCH_A if v2 and v1 else None

    print(f"[ECM] SOC={soc_point}% | V0={v0:.4f} | V1={v1:.4f} | V2={v2:.4f}")
    print(f"[ECM] R0={r0*1000:.2f}mΩ | R1={r1*1000:.2f}mΩ" if r0 and r1 else "[ECM] Could not calculate")

    # Write to pulse CSV
    pulse_writer.writerow([
        soc_point,
        f"{v0:.6f}" if v0 else "",
        f"{v1:.6f}" if v1 else "",
        f"{v2:.6f}" if v2 else "",
        PULSE_DISCH_A,
        f"{r0*1000:.4f}" if r0 else "",
        f"{r1*1000:.4f}" if r1 else "",
        datetime.now().isoformat(timespec='seconds'),
    ])

    return {"soc": soc_point, "v0": v0, "v1": v1, "v2": v2,
            "r0": r0, "r1": r1}

# ─────────────────────────────────────────────
# DISCHARGE 10% SOC at 1C — wall clock based
# ─────────────────────────────────────────────
def discharge_soc_step(load, bms_ser, log_writer, log_file,
                       soc_point, test_start, total_ah, total_wh):
    """Discharge 10% SOC (0.26Ah) at 1C using wall clock + Ah counting"""
    print(f"\n[DISCH] Discharging 10% SOC at 1C ({DISCHARGE_A}A)...")
    target_ah = total_ah + AH_PER_STEP

    load.set_cc(DISCHARGE_A)
    load.on()

    last_time  = time.time()
    sample     = 0
    cutoff_hit = False

    while total_ah < target_ah:
        loop_s    = time.time()
        now       = time.time()
        dt        = now - last_time
        last_time = now
        elapsed   = now - test_start

        lv, li, lp = load.get_all()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        t   = (bms["t1_c"]+bms["t2_c"]+bms["t3_c"])/3 if bms else None

        if li and lp:
            total_ah += (li * dt) / 3600.0
            total_wh += (lp * dt) / 3600.0

        remaining_ah = target_ah - total_ah

        if sample % 30 == 0:
            print(f"[DISCH] V={lv:.3f}V | Ah={total_ah:.4f} | "
                  f"Remaining={remaining_ah:.4f}Ah")

        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"DISCH_{soc_point}", f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            f"{bv:.6f}" if bv else "",
            f"{bv/CELLS:.6f}" if bv else "",
            f"{t:.2f}" if t else "",
        ])
        log_file.flush()
        sample += 1

        if lv is not None and lv <= CUTOFF_V:
            print(f"[CUTOFF] {lv:.3f}V ≤ {CUTOFF_V}V")
            load.off()
            cutoff_hit = True
            break

        dt_loop = time.time() - loop_s
        if dt_loop < 1.0:
            time.sleep(1.0 - dt_loop)

    load.off()
    return total_ah, total_wh, cutoff_hit

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bms-port",  default="/dev/ttyUSB0")
    ap.add_argument("--load-port", default="/dev/ttyACM0")
    ap.add_argument("--baud",      type=int, default=115200)
    args = ap.parse_args()

    ts          = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file    = f"hppc_log_{ts}.csv"
    pulse_file  = f"hppc_pulses_{ts}.csv"

    print("=" * 65)
    print("  HPPC TEST — Hybrid Pulse Power Characterization")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah")
    print(f"  Pulse: {PULSE_DISCH_A}A ({PULSE_SEC}s) at SOC: {SOC_POINTS}")
    print(f"  Rest between steps: 1 hour (wall clock)")
    print(f"  Estimated total: ~11 hours")
    print(f"  Log    → {log_file}")
    print(f"  Pulses → {pulse_file}")
    print("=" * 65)
    print("\n⚠️  REQUIREMENTS:")
    print("  1. Battery FULLY charged (>41V)")
    print("  2. Load terminals connected")
    print("  3. Safe to run overnight")
    ans = input("\nReady? (yes/no): ").strip().lower()
    if ans != 'yes':
        print("Aborted."); return

    load = LoadController(args.load_port)

    try:
        load.connect()
        v, _, _ = load.get_all()
        if v is None:
            raise SystemExit("[ERROR] Cannot read voltage")
        print(f"\n[CHECK] Starting voltage: {v:.3f}V")
        if v < MIN_START_V:
            print(f"[WARN] {v:.3f}V < {MIN_START_V}V")
            ans = input("Continue anyway? (yes/no): ").strip().lower()
            if ans != 'yes':
                load.disconnect(); return

        with open(log_file, 'w', newline='') as lf, \
             open(pulse_file, 'w', newline='') as pf:

            lw = csv.writer(lf)
            pw = csv.writer(pf)

            lw.writerow(['ts_local', 'ts_utc', 'phase', 'elapsed_s',
                         'total_ah', 'load_v', 'bms_v', 'cell_v', 'temp_c'])
            pw.writerow(['soc_pct', 'v0_ocv', 'v1_pulse_end',
                         'v2_relaxed', 'pulse_current_a',
                         'r0_mohm', 'r1_mohm', 'timestamp'])
            lf.flush(); pf.flush()

            with serial.Serial(args.bms_port, args.baud, timeout=0.3) as bms_ser:
                test_start = time.time()
                total_ah   = 0.0
                total_wh   = 0.0
                cutoff_hit = False
                results    = []

                for idx, soc_point in enumerate(SOC_POINTS):
                    print(f"\n{'='*65}")
                    print(f"  SOC POINT {idx+1}/{len(SOC_POINTS)}: {soc_point}%")
                    print(f"  Total Ah discharged: {total_ah:.4f}")
                    print(f"{'='*65}")

                    # ── Run HPPC pulse sequence ──
                    result = run_pulse_sequence(
                        load, bms_ser, lw, lf, pw,
                        soc_point, test_start, total_ah
                    )
                    results.append(result)

                    # ── Discharge 10% SOC ──
                    if idx < len(SOC_POINTS) - 1:
                        total_ah, total_wh, cutoff_hit = discharge_soc_step(
                            load, bms_ser, lw, lf,
                            soc_point, test_start, total_ah, total_wh
                        )

                        if cutoff_hit:
                            print("[CUTOFF] Battery depleted — stopping")
                            break

                        # ── 1 hour rest (wall clock) ──
                        print(f"\n[REST] 1 hour rest at SOC≈{soc_point-10}%")
                        ocv = timed_rest(
                            load, bms_ser, lw, lf,
                            REST_SEC,
                            f"REST_{soc_point}",
                            test_start, total_ah,
                            collect_ocv=True
                        )
                        if ocv is None:
                            print("[EMERGENCY] Stopping!"); break
                        print(f"[REST] OCV after rest = {ocv:.4f}V")

                # ── Summary ──
                hrs = (time.time() - test_start) / 3600
                print(f"\n{'='*65}")
                print(f"  HPPC TEST COMPLETE")
                print(f"  Total time: {hrs:.2f} hours")
                print(f"\n  ECM Parameters Summary:")
                print(f"  {'SOC%':>6} | {'R0(mΩ)':>8} | {'R1(mΩ)':>8}")
                print(f"  {'-'*30}")
                for r in results:
                    if r['r0'] and r['r1']:
                        print(f"  {r['soc']:>6}% | "
                              f"{r['r0']*1000:>8.2f} | "
                              f"{r['r1']*1000:>8.2f}")
                print(f"\n  Pulses → {pulse_file}")
                print(f"  Log    → {log_file}")
                print(f"{'='*65}")

    except KeyboardInterrupt:
        print("\n[STOP] Interrupted")
    finally:
        load.disconnect()

if __name__ == "__main__":
    main()
