#!/usr/bin/env python3
"""
Single Discharge Multi C-Rate Test
====================================
Battery: 12S LiFePO4 ANR 26650M1B | 2.6Ah | Cutoff: 30V

Discharge profile (one full cycle):
  SOC 100%→85%  @ 0.5C (1.3A)  → 0.39Ah
  SOC  85%→70%  @ 1.0C (2.6A)  → 0.78Ah
  SOC  70%→55%  @ 1.5C (3.9A)  → 1.17Ah
  SOC  55%→40%  @ 2.0C (5.2A)  → 1.56Ah
  SOC  40%→25%  @ 2.5C (6.5A)  → 1.95Ah
  SOC  25%→ 0%  @ 3.0C (7.8A)  → until 30V cutoff

2 minute rest between each C-rate step (input OFF, OCV recorded)

Outputs:
  - CSV: single_discharge_TIMESTAMP.csv  (1s resolution)
  - ThingSpeak: all 8 fields every 15s
  - Console: live table

ThingSpeak Fields:
  field1 = BMS Voltage (V)
  field2 = BMS Current (A)
  field3 = BMS Temperature (C)
  field4 = Load Voltage (V)
  field5 = Load Current (A)
  field6 = Load Power (W)
  field7 = BMS Voltage Moving Avg
  field8 = BMS Current Moving Avg
"""

import os, time, csv, struct, threading, argparse
from datetime import datetime, timezone
from collections import deque
import serial, requests

# ─────────────────────────────────────────────
# BATTERY CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH  = 2.6
CELLS        = 12
CUTOFF_V     = 30.0        # 2.5V × 12
MIN_START_V  = 41.0        # Must start above this (~3.42V/cell = ~90% SOC)
REST_SECONDS = 120         # 2 min rest between C-rate steps

# SOC steps — each 15% = 0.39Ah
# (c_rate, current_A, ah_limit) — switch when cumulative Ah >= ah_limit
DISCHARGE_STEPS = [
    (0.5, round(0.5 * CAPACITY_AH, 2), round(0.15 * CAPACITY_AH, 2)),  # 0→0.39Ah
    (1.0, round(1.0 * CAPACITY_AH, 2), round(0.30 * CAPACITY_AH, 2)),  # 0.39→0.78Ah
    (1.5, round(1.5 * CAPACITY_AH, 2), round(0.45 * CAPACITY_AH, 2)),  # 0.78→1.17Ah
    (2.0, round(2.0 * CAPACITY_AH, 2), round(0.60 * CAPACITY_AH, 2)),  # 1.17→1.56Ah
    (2.5, round(2.5 * CAPACITY_AH, 2), round(0.75 * CAPACITY_AH, 2)),  # 1.56→1.95Ah
    (3.0, round(3.0 * CAPACITY_AH, 2), 9999.0),                        # until cutoff
]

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
    vpack_mv   = (be32(pkt,  4) >> 8)
    icur_units = (be32s(pkt, 8) >> 8)
    t1_c = be16(pkt, 40) / 10.0
    t2_c = be16(pkt, 42) / 10.0
    t3_c = be16(pkt, 44) / 10.0
    return {
        "vpack_v": vpack_mv / 1000.0,
        "i_A":     icur_units / 1000.0,
        "t1_c": t1_c, "t2_c": t2_c, "t3_c": t3_c
    }

# ─────────────────────────────────────────────
# LOAD CONTROLLER
# ─────────────────────────────────────────────
class LoadController:
    def __init__(self, port='/dev/ttyACM0', baud=9600):
        self.port  = port
        self.baud  = baud
        self.ser   = None
        self._lock = threading.Lock()

    def connect(self):
        self.ser = serial.Serial(self.port, self.baud, timeout=2)
        time.sleep(1)
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        # Turn on to stop streaming so queries work
        self.ser.write(b':INP ON\n')
        time.sleep(0.8)
        idn = self._raw_query('*IDN?')
        print(f"[LOAD] Connected: {idn}")
        return idn

    def disconnect(self):
        try:
            with self._lock:
                self.ser.write(b':INP OFF\n')
                time.sleep(0.5)
                self.ser.close()
        except:
            pass
        print("[LOAD] Disconnected safely")

    def _raw_query(self, cmd):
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
        with self._lock:
            # drain then query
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

    def set_cc(self, current_a):
        with self._lock:
            self.ser.write(b':FUNC CC\n');                        time.sleep(0.3)
            self.ser.write(f':CURR {current_a:.4f}A\n'.encode()); time.sleep(0.3)
            self.ser.write(b':VOLT:UPP 45V\n');                   time.sleep(0.2)
            self.ser.write(b':CURR:UPP 10A\n');                   time.sleep(0.2)
        print(f"[LOAD] CC → {current_a:.2f}A")

    def on(self):
        with self._lock:
            self.ser.write(b':INP ON\n')
            time.sleep(0.5)
        print("[LOAD] ON ✓")

    def off(self):
        with self._lock:
            self.ser.write(b':INP OFF\n')
            time.sleep(0.5)
        print("[LOAD] OFF ✓")

# ─────────────────────────────────────────────
# THINGSPEAK
# ─────────────────────────────────────────────
TS_URL = "https://api.thingspeak.com/update.json"

def redact(k):
    if not k: return ""
    if len(k) <= 8: return "*" * len(k)
    return k[:4] + "*" * (len(k) - 8) + k[-4:]

def post_ts(key, bv, bi, bt, lv, li, lp, vm, cm, debug=False):
    payload = {
        "api_key": key,
        "field1": f"{bv:.6f}",
        "field2": f"{bi:.6f}",
        "field3": f"{bt:.6f}",
        "field4": f"{lv:.6f}" if lv else "",
        "field5": f"{li:.6f}" if li else "",
        "field6": f"{lp:.6f}" if lp else "",
        "field7": f"{vm:.6f}",
        "field8": f"{cm:.6f}",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }
    if debug:
        d = dict(payload); d["api_key"] = redact(key)
        print(f"[POST] {d}")
    try:
        r = requests.post(TS_URL, data=payload, timeout=8)
        body = (r.text or "").strip()
        if r.status_code == 429: time.sleep(2); return None
        if r.status_code == 200 and body != "0":
            try: return int(body)
            except: return 1
    except Exception as e:
        if debug: print(f"[TS] error: {e}")
    return None

# ─────────────────────────────────────────────
# MOVING AVERAGE
# ─────────────────────────────────────────────
class MovingAvg:
    def __init__(self, n=10):
        self.q = deque(maxlen=n)
    def update(self, v):
        self.q.append(v)
        return sum(self.q) / len(self.q)

# ─────────────────────────────────────────────
# REST WITH BMS LOGGING
# ─────────────────────────────────────────────
def rest_and_log(seconds, load, bms_ser, writer, csvfile,
                 c_rate, volt_mavg, curr_mavg,
                 ts_key, next_post, ts_interval,
                 total_ah, total_wh, test_start, debug):
    """Rest for N seconds while still logging BMS + OCV data"""
    print(f"\n[REST] {seconds//60} min rest — logging OCV...")
    rest_start = time.time()

    while time.time() - rest_start < seconds:
        loop_start = time.time()

        # BMS read
        bms_data = None
        try:
            bms_ser.reset_input_buffer()
            bms_ser.write(REQ); bms_ser.flush()
            time.sleep(0.15)
            buf = bms_ser.read(256)
            pkt = find_frame(buf)
            if pkt:
                bms_data = parse_bms(pkt)
        except:
            pass

        # Load reads OCV (input is OFF)
        lv, li, lp = load.get_all()
        li = 0.0  # input is off, current = 0
        lp = 0.0

        remaining = int(seconds - (time.time() - rest_start))
        print(f"[REST] {remaining:3d}s remaining | OCV={lv:.3f}V" if lv else
              f"[REST] {remaining:3d}s remaining", end='\r')

        if bms_data:
            vcell  = bms_data["vpack_v"] / CELLS
            i_used = bms_data["i_A"]
            t_avg  = (bms_data["t1_c"] + bms_data["t2_c"] + bms_data["t3_c"]) / 3.0
            vm     = volt_mavg.update(bms_data["vpack_v"])
            cm     = curr_mavg.update(i_used)
        else:
            vcell = i_used = t_avg = vm = cm = 0.0
            bms_data = {"vpack_v": 0, "i_A": 0,
                        "t1_c": 0, "t2_c": 0, "t3_c": 0}

        elapsed = time.time() - test_start
        now = time.time()

        # ThingSpeak
        posted = 0; entry_id = ""
        if now >= next_post:
            next_post = now + ts_interval + 1.0
            eid = post_ts(ts_key,
                          bms_data["vpack_v"], i_used, t_avg,
                          lv, 0.0, 0.0, vm, cm, debug)
            if eid:
                posted = 1; entry_id = eid

        # CSV
        writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            f"{c_rate}_REST", 0.0,
            f"{bms_data['vpack_v']:.6f}", f"{vcell:.6f}",
            f"{i_used:.6f}", f"{t_avg:.6f}",
            f"{bms_data['t1_c']:.3f}", f"{bms_data['t2_c']:.3f}", f"{bms_data['t3_c']:.3f}",
            f"{lv:.6f}" if lv else "", "0.000000", "0.000000",
            f"{vm:.6f}", f"{cm:.6f}",
            f"{elapsed:.1f}", f"{total_ah:.4f}", f"{total_wh:.4f}",
            posted, entry_id
        ])
        csvfile.flush()

        dt = time.time() - loop_start
        if dt < 1.0:
            time.sleep(1.0 - dt)

    print(f"\n[REST] Done!{' '*40}")
    return next_post

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bms-port",  default="/dev/ttyUSB0")
    ap.add_argument("--load-port", default="/dev/ttyACM0")
    ap.add_argument("--baud",      type=int, default=115200)
    ap.add_argument("--ts-key",    default=os.environ.get("THINGSPEAK_KEY", ""))
    ap.add_argument("--interval",  type=float, default=15.0)
    ap.add_argument("--csv",       default="")
    ap.add_argument("--debug",     action="store_true")
    args = ap.parse_args()

    if not args.ts_key:
        raise SystemExit("Set --ts-key YOUR_KEY")

    ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_file = args.csv or f"single_discharge_{ts}.csv"

    print("=" * 65)
    print("  SINGLE DISCHARGE MULTI C-RATE TEST")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah | Cutoff: {CUTOFF_V}V")
    print(f"  Steps: {[(s[0], s[1]) for s in DISCHARGE_STEPS]}")
    print(f"  Rest between steps: {REST_SECONDS//60} min")
    print(f"  CSV → {csv_file}")
    print("=" * 65)
    print("\n⚠️  SAFETY CHECK:")
    print("  1. Battery FULLY charged (>41V)")
    print("  2. Load terminals connected (+ red, - black)")
    print("  3. Load powered ON")
    print("  4. BMS connected to Jetson (/dev/ttyUSB0)")
    ans = input("\nReady? (yes/no): ").strip().lower()
    if ans != 'yes':
        print("Aborted."); return

    load      = LoadController(args.load_port)
    volt_mavg = MovingAvg(10)
    curr_mavg = MovingAvg(10)

    try:
        load.connect()

        # Verify starting voltage
        v, _, _ = load.get_all()
        if v is None:
            raise SystemExit("[ERROR] Cannot read voltage from load")
        print(f"\n[CHECK] Starting voltage: {v:.3f}V")
        if v < MIN_START_V:
            print(f"[WARN] {v:.3f}V < {MIN_START_V}V minimum")
            ans = input("Continue anyway? (yes/no): ").strip().lower()
            if ans != 'yes':
                load.disconnect(); return

        with open(csv_file, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                'ts_local', 'ts_utc', 'c_rate', 'set_current_a',
                'bms_vpack_v', 'bms_vcell_v', 'bms_current_a', 'bms_t_avg_c',
                'bms_t1_c', 'bms_t2_c', 'bms_t3_c',
                'load_voltage_v', 'load_current_a', 'load_power_w',
                'bms_volt_mavg', 'bms_curr_mavg',
                'elapsed_s', 'ah_discharged', 'wh_discharged',
                'posted', 'entry_id'
            ])
            f.flush()

            with serial.Serial(args.bms_port, args.baud, timeout=0.3) as bms_ser:
                test_start    = time.time()
                total_ah      = 0.0
                total_wh      = 0.0
                next_post     = 0.0
                last_time     = test_start
                cutoff_hit    = False

                for step_idx, (c_rate, current_a, ah_limit) in enumerate(DISCHARGE_STEPS):
                    step_ah   = 0.0
                    sample    = 0

                    print(f"\n{'='*65}")
                    print(f"  STEP {step_idx+1}/6 | {c_rate}C = {current_a}A "
                          f"| Until {ah_limit:.2f}Ah cumulative")
                    print(f"  Total so far: {total_ah:.4f}Ah | "
                          f"SOC remaining: {(1-total_ah/CAPACITY_AH)*100:.1f}%")
                    print(f"{'='*65}")

                    load.set_cc(current_a)
                    for i in range(5, 0, -1):
                        print(f"  Starting in {i}s...", end='\r')
                        time.sleep(1)
                    print()
                    load.on()
                    last_time = time.time()

                    print(f"\n{'Time':>8} | {'LoadV':>8} | {'LoadI':>8} | "
                          f"{'LoadP':>8} | {'BMSv':>8} | {'StepAh':>8} | "
                          f"{'TotalAh':>9} | {'SOC%':>6}")
                    print("-" * 82)

                    try:
                        while True:
                            loop_start = time.time()
                            now        = time.time()
                            elapsed    = now - test_start
                            dt         = now - last_time
                            last_time  = now

                            # ── BMS ──
                            bms_data = None
                            try:
                                bms_ser.reset_input_buffer()
                                bms_ser.write(REQ); bms_ser.flush()
                                time.sleep(0.15)
                                buf = bms_ser.read(256)
                                pkt = find_frame(buf)
                                if pkt:
                                    bms_data = parse_bms(pkt)
                            except Exception as e:
                                print(f"[BMS] error: {e}")

                            # ── Load ──
                            lv, li, lp = load.get_all()

                            # ── Coulomb counting ──
                            if li is not None and lp is not None:
                                dah = (li * dt) / 3600.0
                                dwh = (lp * dt) / 3600.0
                                step_ah  += dah
                                total_ah += dah
                                total_wh += dwh

                            soc_pct = max(0, (1 - total_ah / CAPACITY_AH) * 100)

                            # ── BMS values ──
                            if bms_data:
                                vcell  = bms_data["vpack_v"] / CELLS
                                i_used = bms_data["i_A"]
                                t_avg  = (bms_data["t1_c"] +
                                          bms_data["t2_c"] +
                                          bms_data["t3_c"]) / 3.0
                                vm = volt_mavg.update(bms_data["vpack_v"])
                                cm = curr_mavg.update(i_used)
                            else:
                                vcell = i_used = t_avg = vm = cm = 0.0
                                bms_data = {"vpack_v": 0, "i_A": 0,
                                            "t1_c": 0, "t2_c": 0, "t3_c": 0}

                            # ── Console every 10s ──
                            if sample % 10 == 0:
                                print(f"{elapsed:>7.0f}s | "
                                      f"{lv if lv else 0:>7.3f}V | "
                                      f"{li if li else 0:>7.3f}A | "
                                      f"{lp if lp else 0:>7.2f}W | "
                                      f"{bms_data['vpack_v']:>7.3f}V | "
                                      f"{step_ah:>7.4f}Ah | "
                                      f"{total_ah:>8.4f}Ah | "
                                      f"{soc_pct:>5.1f}%")

                            # ── ThingSpeak ──
                            posted = 0; entry_id = ""
                            if now >= next_post:
                                next_post = now + args.interval + 1.0
                                eid = post_ts(
                                    args.ts_key,
                                    bms_data["vpack_v"], i_used, t_avg,
                                    lv, li, lp, vm, cm, args.debug
                                )
                                if eid:
                                    posted = 1; entry_id = eid
                                    print(f"[TS] ✓ entry_id={eid}")

                            # ── CSV ──
                            writer.writerow([
                                datetime.now().isoformat(timespec='seconds'),
                                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                c_rate, current_a,
                                f"{bms_data['vpack_v']:.6f}",
                                f"{vcell:.6f}",
                                f"{i_used:.6f}",
                                f"{t_avg:.6f}",
                                f"{bms_data['t1_c']:.3f}",
                                f"{bms_data['t2_c']:.3f}",
                                f"{bms_data['t3_c']:.3f}",
                                f"{lv:.6f}" if lv else "",
                                f"{li:.6f}" if li else "",
                                f"{lp:.6f}" if lp else "",
                                f"{vm:.6f}",
                                f"{cm:.6f}",
                                f"{elapsed:.1f}",
                                f"{total_ah:.4f}",
                                f"{total_wh:.4f}",
                                posted, entry_id
                            ])
                            f.flush()
                            sample += 1

                            # ── Cutoff check ──
                            if lv is not None and lv <= CUTOFF_V:
                                print(f"\n[CUTOFF] {lv:.3f}V ≤ {CUTOFF_V}V")
                                load.off()
                                cutoff_hit = True
                                break

                            # ── SOC step check ──
                            if total_ah >= ah_limit:
                                print(f"\n[STEP] {total_ah:.4f}Ah reached "
                                      f"— moving to next C-rate")
                                break

                            dt_loop = time.time() - loop_start
                            if dt_loop < 1.0:
                                time.sleep(1.0 - dt_loop)

                    except KeyboardInterrupt:
                        print("\n[STOP] Interrupted by user")
                        load.off()
                        cutoff_hit = True

                    if not cutoff_hit:
                        load.off()

                    # Step summary
                    print(f"\n[STEP {step_idx+1} DONE] "
                          f"C-rate={c_rate}C | "
                          f"Step Ah={step_ah:.4f} | "
                          f"Total Ah={total_ah:.4f} | "
                          f"SOC≈{soc_pct:.1f}%")

                    if cutoff_hit:
                        break

                    # Rest between steps (still logging)
                    if step_idx < len(DISCHARGE_STEPS) - 1:
                        next_post = rest_and_log(
                            REST_SECONDS, load, bms_ser, writer, f,
                            c_rate, volt_mavg, curr_mavg,
                            args.ts_key, next_post, args.interval,
                            total_ah, total_wh, test_start, args.debug
                        )
                        load.on()

                # Final summary
                total_time = (time.time() - test_start) / 60
                print(f"\n{'='*65}")
                print(f"  TEST COMPLETE")
                print(f"  Total time:     {total_time:.1f} minutes")
                print(f"  Total Ah out:   {total_ah:.4f} Ah "
                      f"({total_ah/CAPACITY_AH*100:.1f}% of rated)")
                print(f"  Total Wh out:   {total_wh:.4f} Wh")
                print(f"  CSV saved:      {csv_file}")
                print(f"{'='*65}")

    except KeyboardInterrupt:
        print("\n[STOP] Test stopped")
    finally:
        load.disconnect()
        print(f"\n[DONE] Data saved → {csv_file}")

if __name__ == "__main__":
    main()
