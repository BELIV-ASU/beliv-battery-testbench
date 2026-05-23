#!/usr/bin/env python3
"""
Full Battery Test Suite
=======================
BMS (/dev/ttyUSB0) + MP710259 (/dev/ttyACM0)

- Logs BMS + Load data every second to CSV
- Posts to ThingSpeak every 15s (all 8 fields)
- Automatically runs multi C-rate discharge test
- Stops at cutoff voltage, prompts recharge, continues

ThingSpeak Fields:
  field1 = BMS Voltage (V)
  field2 = BMS Current (A)
  field3 = BMS Temperature (C)
  field4 = Load Voltage (V)
  field5 = Load Current (A)
  field6 = Load Power (W)
  field7 = BMS Voltage Moving Avg
  field8 = BMS Current Moving Avg

CSV columns:
  ts_local, ts_utc, c_rate, set_current_a,
  bms_vpack_v, bms_vcell_v, bms_current_a, bms_t_avg_c,
  bms_t1_c, bms_t2_c, bms_t3_c,
  load_voltage_v, load_current_a, load_power_w,
  bms_volt_mavg, bms_curr_mavg,
  elapsed_s, ah_discharged, wh_discharged,
  posted, entry_id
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
CUTOFF_V     = 30.0       # 2.5V x 12
MIN_START_V  = 36.0       # 3.0V x 12
REST_MINUTES = 30

C_RATES = {
    0.5: round(0.5 * CAPACITY_AH, 2),  # 1.3A
    1.0: round(1.0 * CAPACITY_AH, 2),  # 2.6A
    1.5: round(1.5 * CAPACITY_AH, 2),  # 3.9A
    2.0: round(2.0 * CAPACITY_AH, 2),  # 5.2A
    2.5: round(2.5 * CAPACITY_AH, 2),  # 6.5A
    3.0: round(3.0 * CAPACITY_AH, 2),  # 7.8A
}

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
# MP710259 LOAD CONTROLLER
# ─────────────────────────────────────────────
class LoadController:
    def __init__(self, port='/dev/ttyACM0', baud=9600):
        self.port = port
        self.baud = baud
        self.ser  = None
        self._lock = threading.Lock()

    def connect(self):
        self.ser = serial.Serial(self.port, self.baud, timeout=2)
        time.sleep(1)
        # drain startup stream
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        idn = self.query('*IDN?')
        print(f"[LOAD] Connected: {idn}")
        return idn

    def disconnect(self):
        try:
            self.send(':INP OFF')
            if self.ser:
                self.ser.close()
        except:
            pass
        print("[LOAD] Disconnected safely")

    def send(self, cmd):
        with self._lock:
            self.ser.write((cmd + '\n').encode())
            time.sleep(0.1)

    def query(self, cmd):
        with self._lock:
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
        """Read V, I, P using range-based assignment to handle stream shifts"""
        with self._lock:
            self.ser.timeout = 1.5
            readings = []
            attempts = 0
            while len(readings) < 3 and attempts < 12:
                line = self.ser.readline().decode().strip()
                attempts += 1
                if not line:
                    continue
                val = self.parse_float(line)
                if val is not None:
                    readings.append((val, line))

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

    def set_cc_mode(self, current_a):
        with self._lock:
            self.ser.write(b':FUNC CC\n'); time.sleep(0.3)
            self.ser.write(f':CURR {current_a:.4f}A\n'.encode()); time.sleep(0.3)
            self.ser.write(b':VOLT:UPP 45V\n'); time.sleep(0.2)
            self.ser.write(b':CURR:UPP 10A\n'); time.sleep(0.2)
        print(f"[LOAD] CC mode → {current_a:.2f}A")

    def input_on(self):
        with self._lock:
            self.ser.write(b':INP ON\n')
            time.sleep(0.5)
        print("[LOAD] Input ON ✓")

    def input_off(self):
        with self._lock:
            self.ser.write(b':INP OFF\n')
            time.sleep(0.5)
        print("[LOAD] Input OFF ✓")

# ─────────────────────────────────────────────
# THINGSPEAK
# ─────────────────────────────────────────────
TS_URL = "https://api.thingspeak.com/update.json"

def redact(key):
    if not key: return ""
    if len(key) <= 8: return "*" * len(key)
    return key[:4] + "*" * (len(key) - 8) + key[-4:]

def post_thingspeak(key, bv, bi, bt, lv, li, lp, vm, cm, debug=False):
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
        dbg = dict(payload); dbg["api_key"] = redact(key)
        print(f"[POST] {dbg}")
    try:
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
# MOVING AVERAGE
# ─────────────────────────────────────────────
class MovingAvg:
    def __init__(self, window=10):
        self.q = deque(maxlen=window)
    def update(self, val):
        self.q.append(val)
        return sum(self.q) / len(self.q)

# ─────────────────────────────────────────────
# REST HELPER
# ─────────────────────────────────────────────
def rest(minutes):
    total = minutes * 60
    print(f"\n[REST] Resting {minutes} min...")
    for rem in range(total, 0, -30):
        print(f"[REST] {rem//60:02d}:{rem%60:02d} remaining...", end='\r')
        time.sleep(30)
    print(f"[REST] Done!{' '*30}")

# ─────────────────────────────────────────────
# SINGLE C-RATE DISCHARGE
# ─────────────────────────────────────────────
def run_discharge(load, bms_ser, writer, csvfile,
                  c_rate, current_a, ts_key,
                  volt_mavg, curr_mavg,
                  next_post_time, ts_interval, debug):

    print(f"\n{'='*60}")
    print(f"  C-RATE: {c_rate}C  |  CURRENT: {current_a}A")
    print(f"{'='*60}")

    # Check voltage
    v, _, _ = load.get_all()
    if v is None:
        print("[ERROR] Cannot read voltage, skipping")
        return False, next_post_time

    print(f"[CHECK] Pack voltage: {v:.3f}V")
    if v < MIN_START_V:
        print(f"[WARN] {v:.3f}V below minimum {MIN_START_V}V")
        ans = input("Continue anyway? (yes/no): ").strip().lower()
        if ans != 'yes':
            return False, next_post_time

    load.set_cc_mode(current_a)
    for i in range(5, 0, -1):
        print(f"Starting in {i}s...", end='\r')
        time.sleep(1)
    print()
    load.input_on()

    start_time    = time.time()
    ah_discharged = 0.0
    wh_discharged = 0.0
    last_time     = start_time
    sample        = 0

    print(f"\n{'Time':>8} | {'LoadV':>8} | {'LoadI':>8} | {'LoadP':>8} | "
          f"{'BMSv':>8} | {'BMSi':>8} | {'Ah':>8}")
    print("-" * 75)

    try:
        while True:
            loop_start = time.time()
            now        = time.time()
            elapsed    = now - start_time
            dt         = now - last_time
            last_time  = now

            # ── Read BMS ──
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

            # ── Read Load ──
            lv, li, lp = load.get_all()

            # ── Coulomb counting ──
            if li is not None and lp is not None:
                ah_discharged += (li * dt) / 3600.0
                wh_discharged += (lp * dt) / 3600.0

            # ── BMS values ──
            if bms_data:
                vcell  = bms_data["vpack_v"] / max(1, CELLS)
                i_used = bms_data["i_A"]
                t_avg  = (bms_data["t1_c"] + bms_data["t2_c"] + bms_data["t3_c"]) / 3.0
                vm     = volt_mavg.update(bms_data["vpack_v"])
                cm     = curr_mavg.update(i_used)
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
                      f"{i_used:>7.3f}A | "
                      f"{ah_discharged:>7.4f}Ah")

            # ── ThingSpeak ──
            posted = 0; entry_id = ""
            if now >= next_post_time and bms_data:
                next_post_time = now + ts_interval + 1.0
                eid = post_thingspeak(
                    ts_key,
                    bms_data["vpack_v"], i_used, t_avg,
                    lv, li, lp, vm, cm, debug
                )
                if eid:
                    posted = 1; entry_id = eid
                    print(f"[TS] ✓ entry_id={eid}")
                else:
                    print("[TS] ✗ failed")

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
                f"{ah_discharged:.4f}",
                f"{wh_discharged:.4f}",
                posted, entry_id
            ])
            csvfile.flush()
            sample += 1

            # ── Cutoff check ──
            if lv is not None and lv <= CUTOFF_V:
                print(f"\n[CUTOFF] {lv:.3f}V ≤ {CUTOFF_V}V — stopping")
                break

            # ── Cadence ──
            dt_loop = time.time() - loop_start
            if dt_loop < 1.0:
                time.sleep(1.0 - dt_loop)

    except KeyboardInterrupt:
        print("\n[STOP] Interrupted")
    finally:
        load.input_off()

    dur = (time.time() - start_time) / 60
    print(f"\n[RESULT] {c_rate}C complete:")
    print(f"  Duration:   {dur:.1f} min")
    print(f"  Ah out:     {ah_discharged:.4f} Ah ({ah_discharged/CAPACITY_AH*100:.1f}% of rated)")
    print(f"  Wh out:     {wh_discharged:.4f} Wh")

    return True, next_post_time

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

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_file = args.csv or f"battery_test_{ts}.csv"

    print("=" * 60)
    print("  FULL BATTERY TEST SUITE")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah | Cutoff: {CUTOFF_V}V")
    print(f"  C-rates: {list(C_RATES.keys())}")
    print(f"  CSV: {csv_file}")
    print("=" * 60)
    print("\n⚠️  SAFETY CHECK:")
    print("  1. Battery fully charged")
    print("  2. Load terminals connected")
    print("  3. Load powered ON")
    ans = input("\nReady? (yes/no): ").strip().lower()
    if ans != 'yes':
        print("Aborted."); return

    load      = LoadController(args.load_port)
    volt_mavg = MovingAvg(10)
    curr_mavg = MovingAvg(10)

    try:
        load.connect()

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
                next_post = 0.0

                for idx, (c_rate, current_a) in enumerate(C_RATES.items()):
                    print(f"\n[PLAN] Test {idx+1}/{len(C_RATES)}: {c_rate}C = {current_a}A")

                    ok, next_post = run_discharge(
                        load, bms_ser, writer, f,
                        c_rate, current_a,
                        args.ts_key,
                        volt_mavg, curr_mavg,
                        next_post, args.interval,
                        args.debug
                    )

                    if not ok:
                        print(f"[SKIP] {c_rate}C skipped")
                        continue

                    if idx < len(C_RATES) - 1:
                        print(f"\n[INFO] Please RECHARGE battery now!")
                        rest(REST_MINUTES)
                        ans = input("Recharged and ready? (yes/no): ").strip().lower()
                        if ans != 'yes':
                            print("[STOP] Stopped by user"); break

    except KeyboardInterrupt:
        print("\n[STOP] Stopped")
    finally:
        load.disconnect()
        print(f"\n[DONE] Data saved → {csv_file}")

if __name__ == "__main__":
    main()
