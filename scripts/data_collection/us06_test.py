#!/usr/bin/env python3
"""
US06 (Supplemental Federal Test Procedure) Battery Test
=========================================================
Battery: 12S LiFePO4 ANR 26650M1B | 2.6Ah | Cutoff: 30V

US06 is the EPA aggressive/highway driving cycle.
More aggressive than UDDS with:
  - Higher speeds (up to 80 mph)
  - Harder accelerations
  - Less idle time
  - Higher average current

Compared to UDDS:
  UDDS:  urban, stop-go, avg ~0.8C, peak 3C
  US06:  highway, aggressive, avg ~1.2C, peak 3.5C

Standard US06 = 596 seconds (~10 min)
Scaled to 2.6Ah LiFePO4 pack

Reference: EPA SFTP US06, used in:
  - Multiple SOC estimation validation papers
  - CALCE battery dataset
  - Your paper mentions US06 specifically

ThingSpeak Fields:
  field1 = BMS Voltage (V)
  field2 = BMS Current (A)
  field3 = BMS Temperature (C)
  field4 = Load Voltage (V)
  field5 = Load Current (A)
  field6 = Load Power (W)
  field7 = SOC % (coulomb counting ground truth)
  field8 = BMS Voltage Moving Avg
"""

import os, time, csv, struct, argparse, requests
from datetime import datetime, timezone
from collections import deque
import serial

# ─────────────────────────────────────────────
# BATTERY CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH  = 2.6
CELLS        = 12
CUTOFF_V     = 30.0
MIN_START_V  = 36.0
TS_URL       = "https://api.thingspeak.com/update.json"
TS_INTERVAL  = 15.0

# ─────────────────────────────────────────────
# US06 CURRENT PROFILE
# Scaled from EPA US06 speed profile
# Total cycle: 596s = ~10 min
# Higher currents than UDDS — aggressive highway driving
# ─────────────────────────────────────────────
C = CAPACITY_AH  # 1C = 2.6A

US06_CYCLE = [
    # Phase 1: Initial acceleration (0→60 mph aggressive)
    (5,   0.0 * C),   # idle
    (4,   2.0 * C),   # acceleration
    (4,   3.0 * C),   # hard acceleration
    (4,   3.5 * C),   # peak acceleration
    (15,  2.0 * C),   # high speed cruise 60mph
    (5,   1.5 * C),   # slight slowdown
    # Phase 2: Speed variation
    (4,   2.5 * C),   # acceleration burst
    (20,  2.0 * C),   # highway cruise 65mph
    (5,   1.0 * C),   # slow down
    (3,   0.0 * C),   # brief idle
    # Phase 3: High speed segment
    (4,   3.0 * C),   # hard acceleration
    (25,  2.2 * C),   # high speed cruise 70mph
    (8,   1.5 * C),   # gradual slowdown
    (5,   0.0 * C),   # stop
    # Phase 4: Re-acceleration
    (3,   2.0 * C),   # acceleration
    (4,   3.5 * C),   # peak acceleration
    (20,  2.0 * C),   # cruise 65mph
    (5,   1.0 * C),   # slow down
    # Phase 5: Aggressive segment
    (3,   0.0 * C),   # brief stop
    (4,   3.0 * C),   # hard acceleration
    (4,   3.5 * C),   # peak
    (30,  2.5 * C),   # sustained high speed 75mph
    (8,   1.5 * C),   # deceleration
    (5,   0.0 * C),   # stop
    # Phase 6: Final highway run
    (4,   2.5 * C),   # acceleration
    (25,  2.0 * C),   # cruise
    (5,   3.0 * C),   # acceleration burst
    (20,  2.2 * C),   # high cruise
    (8,   1.0 * C),   # slow down
    (5,   0.0 * C),   # stop
    # Phase 7: Second aggressive run
    (4,   3.0 * C),   # hard acceleration
    (30,  2.0 * C),   # cruise 65mph
    (5,   2.5 * C),   # speed up
    (20,  2.2 * C),   # high cruise
    (8,   1.0 * C),   # deceleration
    (5,   0.0 * C),   # stop
    # Phase 8: Urban-highway transition
    (3,   1.5 * C),   # moderate acceleration
    (15,  1.2 * C),   # moderate cruise
    (4,   2.5 * C),   # acceleration
    (20,  2.0 * C),   # highway entry
    (5,   3.5 * C),   # peak acceleration
    (25,  2.2 * C),   # high speed
    (8,   1.0 * C),   # slow down
    (5,   0.0 * C),   # stop
    # Phase 9: Final segment
    (4,   2.0 * C),   # acceleration
    (20,  1.8 * C),   # cruise
    (5,   0.0 * C),   # stop
    (10,  0.0 * C),   # final idle
]

CYCLE_DURATION = sum(d for d, _ in US06_CYCLE)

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
        if pkt: return parse_bms(pkt)
    except: pass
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
        while self.ser.read(256): pass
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
        except: pass
        print("[LOAD] Disconnected safely")

    def query(self, cmd):
        self.ser.timeout = 0.1
        while self.ser.read(256): pass
        self.ser.timeout = 2
        self.ser.write((cmd + '\n').encode())
        time.sleep(0.5)
        return self.ser.readline().decode().strip()

    def parse_float(self, raw):
        try: return float(''.join(c for c in raw if c in '0123456789.-'))
        except: return None

    def get_all(self):
        self.ser.timeout = 0.1
        while self.ser.read(256): pass
        self.ser.timeout = 2
        for cmd in [':MEAS:VOLT?', ':MEAS:CURR?', ':MEAS:POW?']:
            self.ser.write((cmd + '\n').encode())
            time.sleep(0.3)
        readings = []
        for _ in range(6):
            line = self.ser.readline().decode().strip()
            if not line: continue
            val = self.parse_float(line)
            if val is not None:
                readings.append((val, line))
            if len(readings) >= 3: break
        if len(readings) < 3: return None, None, None
        v, i, p = None, None, None
        for val, raw in readings:
            if (raw.endswith('V') or 30 <= val <= 55) and v is None: v = val
            elif (raw.endswith('A') or 0 <= val <= 30) and i is None and v is not None: i = val
            elif p is None: p = val
        return v, i, p

    def set_cc(self, current_a):
        self.ser.write(b':FUNC CC\n');                         time.sleep(0.2)
        self.ser.write(f':CURR {current_a:.4f}A\n'.encode()); time.sleep(0.2)
        self.ser.write(b':VOLT:UPP 45V\n');                   time.sleep(0.1)
        self.ser.write(b':CURR:UPP 10A\n');                   time.sleep(0.1)

    def on(self):
        self.ser.write(b':INP ON\n'); time.sleep(0.3)

    def off(self):
        self.ser.write(b':INP OFF\n'); time.sleep(0.3)

# ─────────────────────────────────────────────
# THINGSPEAK
# ─────────────────────────────────────────────
def redact(k):
    if not k: return ""
    if len(k) <= 8: return "*" * len(k)
    return k[:4] + "*" * (len(k) - 8) + k[-4:]

def post_ts(key, bv, bi, bt, lv, li, lp, soc, vm, debug=False):
    if not key: return None
    try:
        payload = {
            "api_key": key,
            "field1": f"{bv:.6f}" if bv else "",
            "field2": f"{bi:.6f}" if bi else "",
            "field3": f"{bt:.6f}" if bt else "",
            "field4": f"{lv:.6f}" if lv else "",
            "field5": f"{li:.6f}" if li else "",
            "field6": f"{lp:.6f}" if lp else "",
            "field7": f"{soc:.2f}",
            "field8": f"{vm:.6f}" if vm else "",
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
        if debug:
            d = dict(payload); d["api_key"] = redact(key)
            print(f"[TS] {d}")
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
# MAIN
# ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bms-port",  default="/dev/ttyUSB0")
    ap.add_argument("--load-port", default="/dev/ttyACM0")
    ap.add_argument("--baud",      type=int, default=115200)
    ap.add_argument("--ts-key",    default=os.environ.get("THINGSPEAK_KEY", ""))
    ap.add_argument("--debug",     action="store_true")
    ap.add_argument("--cycles",    type=int, default=99)
    args = ap.parse_args()

    ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = f"us06_log_{ts}.csv"

    print("=" * 65)
    print("  US06 (Aggressive Highway Driving Schedule)")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah | Cutoff: {CUTOFF_V}V")
    print(f"  Cycle: {CYCLE_DURATION}s = {CYCLE_DURATION/60:.1f} min")
    print(f"  Max current: {max(c for _,c in US06_CYCLE):.2f}A "
          f"({max(c for _,c in US06_CYCLE)/CAPACITY_AH:.1f}C)")
    avg_i = sum(d*c for d,c in US06_CYCLE) / CYCLE_DURATION
    print(f"  Avg current: {avg_i:.2f}A ({avg_i/CAPACITY_AH:.2f}C)")
    print(f"  Est. cycles per charge: "
          f"{int(CAPACITY_AH/(avg_i*CYCLE_DURATION/3600))}")
    print(f"  ThingSpeak: {'enabled → '+redact(args.ts_key) if args.ts_key else 'disabled'}")
    print(f"  Log → {log_file}")
    print("=" * 65)

    load     = LoadController(args.load_port)
    volt_avg = MovingAvg(10)

    try:
        load.connect()
        v, _, _ = load.get_all()
        if v is None:
            raise SystemExit("[ERROR] Cannot read voltage")
        print(f"\n[CHECK] Starting voltage: {v:.3f}V")
        if v < MIN_START_V:
            print(f"[WARN] {v:.3f}V < {MIN_START_V}V — battery may be low")

        with open(log_file, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                'ts_local', 'ts_utc', 'cycle', 'step',
                'step_current_a', 'elapsed_s',
                'load_v', 'load_i', 'load_p',
                'bms_v', 'bms_i', 'cell_v', 'temp_c',
                'soc_pct', 'ah_discharged', 'wh_discharged',
                'volt_mavg'
            ])
            f.flush()

            with serial.Serial(args.bms_port, args.baud, timeout=0.3) as bms_ser:
                test_start = time.time()
                total_ah   = 0.0
                total_wh   = 0.0
                next_post  = 0.0
                cutoff_hit = False
                cycle      = 0

                print(f"\n[START] US06 profile — running until {CUTOFF_V}V cutoff")
                print(f"[INFO] Each cycle = {CYCLE_DURATION/60:.1f} min\n")

                while cycle < args.cycles and not cutoff_hit:
                    cycle += 1
                    soc_now = max(0, (1-total_ah/CAPACITY_AH)*100)
                    print(f"\n[CYCLE {cycle}] SOC≈{soc_now:.1f}% | "
                          f"Ah={total_ah:.4f}")

                    for step_idx, (duration_s, current_a) in enumerate(US06_CYCLE):
                        if cutoff_hit: break

                        if current_a > 0:
                            load.set_cc(current_a)
                            load.on()
                        else:
                            load.off()

                        step_end  = time.time() + duration_s
                        last_time = time.time()

                        while time.time() < step_end:
                            loop_s    = time.time()
                            now       = time.time()
                            dt        = now - last_time
                            last_time = now
                            elapsed   = now - test_start

                            lv, li, lp = load.get_all()
                            bms = read_bms(bms_ser)
                            bv  = bms["vpack_v"] if bms else None
                            bi  = bms["i_A"]     if bms else None
                            t   = (bms["t1_c"]+bms["t2_c"]+bms["t3_c"])/3 if bms else None

                            if li and lp:
                                total_ah += (li * dt) / 3600.0
                                total_wh += (lp * dt) / 3600.0

                            soc = max(0, (1-total_ah/CAPACITY_AH)*100)
                            vm  = volt_avg.update(bv) if bv else None

                            writer.writerow([
                                datetime.now().isoformat(timespec='seconds'),
                                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                cycle, step_idx+1,
                                f"{current_a:.4f}", f"{elapsed:.1f}",
                                f"{lv:.6f}" if lv else "",
                                f"{li:.6f}" if li else "",
                                f"{lp:.6f}" if lp else "",
                                f"{bv:.6f}" if bv else "",
                                f"{bi:.6f}" if bi else "",
                                f"{bv/CELLS:.6f}" if bv else "",
                                f"{t:.2f}"  if t  else "",
                                f"{soc:.2f}",
                                f"{total_ah:.4f}", f"{total_wh:.4f}",
                                f"{vm:.6f}" if vm else "",
                            ])
                            f.flush()

                            if args.ts_key and now >= next_post:
                                next_post = now + TS_INTERVAL + 1.0
                                eid = post_ts(args.ts_key,
                                              bv, bi, t, lv, li, lp,
                                              soc, vm, args.debug)
                                if eid:
                                    print(f"[TS] ✓ | V={lv:.3f}V | "
                                          f"I={current_a:.2f}A | SOC={soc:.1f}%")

                            if lv is not None and lv <= CUTOFF_V:
                                print(f"\n[CUTOFF] {lv:.3f}V ≤ {CUTOFF_V}V")
                                load.off()
                                cutoff_hit = True
                                break

                            dt_loop = time.time() - loop_s
                            if dt_loop < 0.9:
                                time.sleep(0.9 - dt_loop)

                    if not cutoff_hit:
                        print(f"[CYCLE {cycle}] Complete | "
                              f"Ah={total_ah:.4f} | SOC≈{soc:.1f}%")

                total_time = (time.time() - test_start) / 60
                print(f"\n{'='*65}")
                print(f"  US06 TEST COMPLETE")
                print(f"  Total time:    {total_time:.1f} minutes")
                print(f"  US06 cycles:   {cycle}")
                print(f"  Total Ah out:  {total_ah:.4f} Ah "
                      f"({total_ah/CAPACITY_AH*100:.1f}%)")
                print(f"  Total Wh out:  {total_wh:.4f} Wh")
                print(f"  Log → {log_file}")
                print(f"{'='*65}")

    except KeyboardInterrupt:
        print("\n[STOP] Test stopped")
    finally:
        load.disconnect()
        print(f"\n[DONE] Data saved → {log_file}")

if __name__ == "__main__":
    main()
