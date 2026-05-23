#!/usr/bin/env python3
"""
OCV-SOC Characterization Test — C/10 Method
=============================================
Battery: 12S LiFePO4 ANR 26650M1B | 2.6Ah | Cutoff: 30V

Method:
  - Discharge at C/10 = 0.26A continuously
  - Every 30 minutes: pause load, rest 30 min, record OCV
  - Resume discharge
  - Repeat until 30V cutoff

ThingSpeak Fields (posted every 15s):
  field1 = BMS Voltage (V)
  field2 = Load Voltage / OCV (V)
  field3 = Temperature (C)
  field4 = SOC %
  field5 = Cell Voltage (V)
  field6 = Phase (1=discharge, 2=rest)

Output:
  ocv_soc_log_TIMESTAMP.csv   — full second-by-second log
  ocv_soc_table_TIMESTAMP.csv — clean OCV-SOC table for UKF
"""

import os, time, csv, struct, argparse, requests
from datetime import datetime, timezone
import serial

# ─────────────────────────────────────────────
# BATTERY CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH   = 2.6
CELLS         = 12
CUTOFF_V      = 30.0
MIN_START_V   = 40.0
DISCHARGE_A   = 0.26       # C/10
DISCHARGE_SEC = 1800       # 30 min discharge
REST_SEC      = 1800       # 30 min rest
OCV_AVG_SEC   = 60         # avg last 60s of rest for OCV
EMERGENCY_V   = 29.0       # hard stop voltage
TS_URL        = "https://api.thingspeak.com/update.json"
TS_INTERVAL   = 15.0

# ─────────────────────────────────────────────
# THINGSPEAK
# ─────────────────────────────────────────────
def redact(k):
    if not k: return ""
    if len(k) <= 8: return "*" * len(k)
    return k[:4] + "*" * (len(k) - 8) + k[-4:]

def post_ts(key, phase, bv, lv, temp, soc, debug=False):
    if not key:
        return None
    try:
        payload = {
            "api_key": key,
            "field1": f"{bv:.6f}"       if bv   else "",
            "field2": f"{lv:.6f}"       if lv   else "",
            "field3": f"{temp:.6f}"     if temp else "",
            "field4": f"{soc:.2f}",
            "field5": f"{lv/CELLS:.6f}" if lv   else "",
            "field6": "1" if phase == "discharge" else "2",
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
        if debug:
            d = dict(payload); d["api_key"] = redact(key)
            print(f"[TS] {d}")
        r = requests.post(TS_URL, data=payload, timeout=8)
        body = (r.text or "").strip()
        if r.status_code == 429:
            time.sleep(2); return None
        if r.status_code == 200 and body != "0":
            try: return int(body)
            except: return 1
    except Exception as e:
        if debug: print(f"[TS] error: {e}")
    return None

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
        self.ser.write(b':CURR:UPP 5A\n');                    time.sleep(0.2)
        print(f"[LOAD] CC mode → {current_a:.3f}A (C/10)")

    def on(self):
        self.ser.write(b':INP ON\n'); time.sleep(0.5)

    def off(self):
        self.ser.write(b':INP OFF\n'); time.sleep(0.5)

# ─────────────────────────────────────────────
# REST PERIOD
# ─────────────────────────────────────────────
def do_rest(load, bms_ser, log_writer, log_file,
            step, total_ah, total_wh, test_start,
            ts_key, next_post, debug):
    print(f"\n[REST] Step {step} — {REST_SEC//60} min rest to record OCV...")
    load.off()
    time.sleep(1)

    ocv_load, ocv_bms, ocv_temp = [], [], []

    for s in range(REST_SEC):
        now       = time.time()
        elapsed   = now - test_start
        remaining = REST_SEC - s

        lv  = load.get_voltage()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        t   = (bms["t1_c"] + bms["t2_c"] + bms["t3_c"]) / 3.0 if bms else None
        soc = max(0, (1 - total_ah / CAPACITY_AH) * 100)

        # Collect last OCV_AVG_SEC readings
        if s >= REST_SEC - OCV_AVG_SEC:
            if lv: ocv_load.append(lv)
            if bv: ocv_bms.append(bv)
            if t:  ocv_temp.append(t)

        # Console every 60s
        if s % 60 == 0:
            print(f"[REST] {remaining//60:02d}:{remaining%60:02d} | "
                  f"LoadV={lv:.4f}V | BMSv={bv:.4f}V | SOC≈{soc:.1f}%"
                  if lv and bv else
                  f"[REST] {remaining//60:02d}:{remaining%60:02d}")

        # Emergency undervoltage check
        if lv is not None and lv < EMERGENCY_V:
            print(f"[EMERGENCY] {lv:.3f}V < {EMERGENCY_V}V — stopping!")
            return None, None, None, next_post

        # Log every second
        log_writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"REST_{step}", f"{elapsed:.1f}", f"{total_ah:.4f}",
            f"{lv:.6f}" if lv else "",
            f"{bv:.6f}" if bv else "",
            f"{bv/CELLS:.6f}" if bv else "",
            f"{t:.2f}" if t else "",
        ])
        log_file.flush()

        # ThingSpeak every 15s during rest
        if ts_key and now >= next_post:
            next_post = now + TS_INTERVAL + 1.0
            eid = post_ts(ts_key, "rest", bv, lv, t, soc, debug)
            if eid:
                print(f"[TS] ✓ entry_id={eid} (REST)")

        time.sleep(1)

    load_ocv = sum(ocv_load) / len(ocv_load) if ocv_load else None
    bms_ocv  = sum(ocv_bms)  / len(ocv_bms)  if ocv_bms  else None
    avg_temp = sum(ocv_temp) / len(ocv_temp)  if ocv_temp else None

    if load_ocv:
        print(f"\n[OCV] Load={load_ocv:.4f}V | BMS={bms_ocv:.4f}V | "
              f"Cell={load_ocv/CELLS:.4f}V | Temp={avg_temp:.1f}C")

    return load_ocv, bms_ocv, avg_temp, next_post

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bms-port",  default="/dev/ttyUSB0")
    ap.add_argument("--load-port", default="/dev/ttyACM0")
    ap.add_argument("--baud",      type=int, default=115200)
    ap.add_argument("--ts-key",    default=os.environ.get("THINGSPEAK_KEY", ""))
    ap.add_argument("--debug",     action="store_true")
    args = ap.parse_args()

    ts         = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file   = f"ocv_soc_log_{ts}.csv"
    table_file = f"ocv_soc_table_{ts}.csv"

    print("=" * 65)
    print("  OCV-SOC CHARACTERIZATION — C/10 METHOD")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah | C/10 = {DISCHARGE_A}A")
    print(f"  {DISCHARGE_SEC//60} min discharge → {REST_SEC//60} min rest (repeat)")
    print(f"  OCV = avg of last {OCV_AVG_SEC}s of each rest period")
    print(f"  Emergency stop at {EMERGENCY_V}V")
    print(f"  ThingSpeak: {'enabled → ' + redact(args.ts_key) if args.ts_key else 'disabled (no key)'}")
    print(f"  Estimated total: ~13 hours")
    print(f"  Log   → {log_file}")
    print(f"  Table → {table_file}")
    print("=" * 65)
    print("\n⚠️  REQUIREMENTS:")
    print("  1. Battery FULLY charged (>40V)")
    print("  2. Load terminals connected")
    print("  3. Safe to run overnight unattended")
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
             open(table_file, 'w', newline='') as tf:

            lw = csv.writer(lf)
            tw = csv.writer(tf)

            lw.writerow(['ts_local', 'ts_utc', 'phase', 'elapsed_s',
                         'total_ah', 'load_v', 'bms_v', 'cell_v', 'temp_c'])
            tw.writerow(['step', 'soc_start_pct', 'soc_end_pct',
                         'ah_discharged', 'wh_discharged',
                         'load_ocv_v', 'bms_ocv_v', 'cell_ocv_v',
                         'temperature_c', 'ts_rest_start', 'ts_ocv'])
            lf.flush(); tf.flush()

            with serial.Serial(args.bms_port, args.baud, timeout=0.3) as bms_ser:
                test_start = time.time()
                total_ah   = 0.0
                total_wh   = 0.0
                step       = 0
                cutoff_hit = False
                next_post  = 0.0

                load.set_cc(DISCHARGE_A)
                print(f"\n[START] C/10 discharge at {DISCHARGE_A}A")
                print(f"[INFO] Safe to leave overnight\n")

                while not cutoff_hit:
                    step += 1
                    soc_start = max(0, (1 - total_ah / CAPACITY_AH) * 100)

                    print(f"\n{'='*65}")
                    print(f"  DISCHARGE {step} | SOC≈{soc_start:.1f}% | "
                          f"Ah={total_ah:.4f}")
                    print(f"{'='*65}")

                    load.on()
                    disch_start = time.time()
                    last_time   = disch_start
                    sample      = 0

                    while time.time() - disch_start < DISCHARGE_SEC:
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

                        soc_now = max(0, (1 - total_ah / CAPACITY_AH) * 100)

                        if sample % 60 == 0:
                            tl = DISCHARGE_SEC - (now - disch_start)
                            print(f"[DISCH] V={lv:.3f}V | "
                                  f"Ah={total_ah:.4f} | "
                                  f"SOC≈{soc_now:.1f}% | "
                                  f"rest in {tl:.0f}s")

                        # Log
                        lw.writerow([
                            datetime.now().isoformat(timespec='seconds'),
                            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                            f"DISCH_{step}", f"{elapsed:.1f}", f"{total_ah:.4f}",
                            f"{lv:.6f}" if lv else "",
                            f"{bv:.6f}" if bv else "",
                            f"{bv/CELLS:.6f}" if bv else "",
                            f"{t:.2f}" if t else "",
                        ])
                        lf.flush()

                        # ThingSpeak
                        if args.ts_key and now >= next_post:
                            next_post = now + TS_INTERVAL + 1.0
                            eid = post_ts(args.ts_key, "discharge",
                                          bv, lv, t, soc_now, args.debug)
                            if eid:
                                print(f"[TS] ✓ entry_id={eid}")

                        sample += 1

                        # Cutoff
                        if lv is not None and lv <= CUTOFF_V:
                            print(f"\n[CUTOFF] {lv:.3f}V ≤ {CUTOFF_V}V")
                            load.off()
                            cutoff_hit = True
                            break

                        dt_loop = time.time() - loop_s
                        if dt_loop < 1.0:
                            time.sleep(1.0 - dt_loop)

                    if cutoff_hit:
                        break

                    soc_end       = max(0, (1 - total_ah / CAPACITY_AH) * 100)
                    rest_start_ts = datetime.now().isoformat(timespec='seconds')

                    load_ocv, bms_ocv, avg_temp, next_post = do_rest(
                        load, bms_ser, lw, lf,
                        step, total_ah, total_wh, test_start,
                        args.ts_key, next_post, args.debug
                    )
                    ocv_ts = datetime.now().isoformat(timespec='seconds')

                    if load_ocv is None:
                        print("[EMERGENCY] Stopping — critical voltage!")
                        break

                    tw.writerow([
                        step, f"{soc_start:.1f}", f"{soc_end:.1f}",
                        f"{total_ah:.4f}", f"{total_wh:.4f}",
                        f"{load_ocv:.6f}", f"{bms_ocv:.6f}" if bms_ocv else "",
                        f"{load_ocv/CELLS:.6f}",
                        f"{avg_temp:.2f}" if avg_temp else "",
                        rest_start_ts, ocv_ts,
                    ])
                    tf.flush()

                    print(f"\n[TABLE] Step {step}: "
                          f"SOC {soc_start:.1f}%→{soc_end:.1f}% | "
                          f"OCV={load_ocv:.4f}V | "
                          f"Cell={load_ocv/CELLS:.4f}V")

                    if total_ah >= CAPACITY_AH * 1.05:
                        print("[DONE] Battery fully depleted"); break

                # Final OCV at 0%
                print("\n[FINAL] Recording final OCV at 0% SOC...")
                rest_start_ts = datetime.now().isoformat(timespec='seconds')
                load_ocv, bms_ocv, avg_temp, next_post = do_rest(
                    load, bms_ser, lw, lf,
                    step+1, total_ah, total_wh, test_start,
                    args.ts_key, next_post, args.debug
                )
                if load_ocv:
                    tw.writerow([
                        step+1, "0.0", "0.0",
                        f"{total_ah:.4f}", f"{total_wh:.4f}",
                        f"{load_ocv:.6f}", f"{bms_ocv:.6f}" if bms_ocv else "",
                        f"{load_ocv/CELLS:.6f}",
                        f"{avg_temp:.2f}" if avg_temp else "",
                        rest_start_ts,
                        datetime.now().isoformat(timespec='seconds'),
                    ])
                    tf.flush()

                hrs = (time.time() - test_start) / 3600
                print(f"\n{'='*65}")
                print(f"  OCV-SOC TEST COMPLETE")
                print(f"  Total time:  {hrs:.2f} hours")
                print(f"  Total Ah:    {total_ah:.4f} Ah")
                print(f"  Steps:       {step+1}")
                print(f"  Table → {table_file}")
                print(f"{'='*65}")

    except KeyboardInterrupt:
        print("\n[STOP] Interrupted")
    finally:
        load.disconnect()

if __name__ == "__main__":
    main()
