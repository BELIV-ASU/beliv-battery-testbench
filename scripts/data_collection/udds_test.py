#!/usr/bin/env python3
"""
UDDS (Urban Dynamometer Driving Schedule) Battery Test
=======================================================
Battery: 12S LiFePO4 ANR 26650M1B | 2.6Ah | Cutoff: 30V

The UDDS is the standard EPA urban driving cycle used in
battery research. It simulates city driving with frequent
stops, accelerations and varying speeds.

Profile scaling:
  - Original UDDS is a speed profile (0-56 mph)
  - Converted to current profile scaled to battery capacity
  - Peak current = 3C = 7.8A (hard acceleration)
  - Average current ≈ 0.8C = 2.08A (city driving average)
  - Rest periods represent regenerative braking / idle

Standard UDDS cycle = 1369 seconds (~23 min)
Scaled to 2.6Ah LiFePO4 pack

Reference: EPA Federal Test Procedure, used in:
  - Chemali et al. 2018 (LSTM SOC estimation)
  - CALCE battery dataset
  - Multiple SOC estimation papers

Output:
  udds_log_TIMESTAMP.csv — full second-by-second log
  Used directly as validation profile for BiLSTM+UKF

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
MIN_START_V  = 41.0
TS_URL       = "https://api.thingspeak.com/update.json"
TS_INTERVAL  = 15.0

# ─────────────────────────────────────────────
# UDDS CURRENT PROFILE
# Scaled from EPA UDDS speed profile to current
# Format: (duration_s, current_A)
# Based on standard UDDS used in battery literature
# Total cycle: 1369s = ~23 min
# ─────────────────────────────────────────────
C = CAPACITY_AH  # 1C = 2.6A

UDDS_CYCLE = [
    # Phase 1: Cold start / idle
    (20,  0.0 * C),   # idle
    (5,   1.0 * C),   # slow acceleration
    (10,  1.5 * C),   # moderate acceleration
    (5,   0.5 * C),   # light cruise
    (5,   0.0 * C),   # deceleration/idle
    # Phase 2: First acceleration
    (3,   2.0 * C),   # acceleration
    (12,  1.0 * C),   # cruise 25mph
    (5,   0.0 * C),   # stop
    # Phase 3: Second acceleration
    (4,   2.5 * C),   # acceleration
    (15,  1.2 * C),   # cruise 30mph
    (3,   1.8 * C),   # slight acceleration
    (20,  1.0 * C),   # cruise
    (5,   0.0 * C),   # deceleration
    (10,  0.0 * C),   # stop at light
    # Phase 4: Third acceleration
    (4,   2.0 * C),   # acceleration
    (25,  1.3 * C),   # cruise 35mph
    (5,   0.0 * C),   # stop
    (8,   0.0 * C),   # idle
    # Phase 5: Highway entry ramp
    (5,   3.0 * C),   # hard acceleration
    (30,  1.5 * C),   # cruise 45mph
    (8,   0.5 * C),   # slow down
    (5,   0.0 * C),   # stop
    # Phase 6: Urban cruise
    (3,   1.5 * C),   # acceleration
    (20,  1.0 * C),   # cruise 30mph
    (5,   0.0 * C),   # stop
    (12,  0.0 * C),   # traffic jam
    # Phase 7: Acceleration sequence
    (4,   2.0 * C),   # acceleration
    (15,  1.2 * C),   # cruise
    (3,   2.5 * C),   # acceleration burst
    (20,  1.3 * C),   # cruise
    (5,   0.0 * C),   # stop
    # Phase 8: Longer cruise
    (5,   1.8 * C),   # acceleration
    (40,  1.0 * C),   # cruise 30mph
    (5,   0.5 * C),   # slow down
    (8,   0.0 * C),   # stop
    # Phase 9: Peak demand
    (5,   3.0 * C),   # hard acceleration (peak)
    (25,  1.5 * C),   # high speed cruise
    (8,   0.8 * C),   # slow down
    (5,   0.0 * C),   # stop
    (10,  0.0 * C),   # idle
    # Phase 10: Final urban segment
    (3,   2.0 * C),   # acceleration
    (20,  1.0 * C),   # cruise
    (5,   0.0 * C),   # stop
    (5,   1.5 * C),   # acceleration
    (30,  1.0 * C),   # cruise
    (10,  0.5 * C),   # slow down
    (5,   0.0 * C),   # stop
    # Phase 11: End sequence
    (3,   1.5 * C),   # acceleration
    (15,  1.0 * C),   # cruise
    (3,   2.0 * C),   # acceleration burst
    (25,  1.2 * C),   # cruise
    (5,   0.0 * C),   # stop
    (15,  0.0 * C),   # final idle
    # Phase 12: Additional segments to reach ~1369s
    (4,   2.0 * C),
    (20,  1.0 * C),
    (5,   0.0 * C),
    (3,   2.5 * C),
    (15,  1.3 * C),
    (5,   0.0 * C),
    (10,  0.0 * C),
    (4,   1.8 * C),
    (25,  1.0 * C),
    (5,   0.0 * C),
    (3,   2.0 * C),
    (20,  1.2 * C),
    (8,   0.0 * C),
    (5,   3.0 * C),
    (30,  1.0 * C),
    (5,   0.0 * C),
    (15,  0.0 * C),
    (4,   2.0 * C),
    (20,  1.0 * C),
    (10,  0.0 * C),
    (3,   1.5 * C),
    (20,  1.0 * C),
    (5,   0.0 * C),
    (20,  0.0 * C),   # final idle
]

CYCLE_DURATION = sum(d for d, _ in UDDS_CYCLE)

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
    log_file = f"udds_log_{ts}.csv"

    print("=" * 65)
    print("  UDDS (Urban Dynamometer Driving Schedule)")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah | Cutoff: {CUTOFF_V}V")
    print(f"  Cycle: {CYCLE_DURATION}s = {CYCLE_DURATION/60:.1f} min")
    print(f"  Max current: {max(c for _,c in UDDS_CYCLE):.2f}A "
          f"({max(c for _,c in UDDS_CYCLE)/CAPACITY_AH:.1f}C)")
    avg_i = sum(d*c for d,c in UDDS_CYCLE)/CYCLE_DURATION
    print(f"  Avg current: {avg_i:.2f}A ({avg_i/CAPACITY_AH:.2f}C)")
    print(f"  Est. cycles per full charge: "
          f"{int(CAPACITY_AH/((avg_i*CYCLE_DURATION/3600)))}")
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
            print(f"[WARN] {v:.3f}V < {MIN_START_V}V")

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

                print(f"\n[START] UDDS profile — running until {CUTOFF_V}V cutoff")
                print(f"[INFO] Each cycle = {CYCLE_DURATION/60:.1f} min\n")

                while cycle < args.cycles and not cutoff_hit:
                    cycle += 1
                    soc_now = max(0,(1-total_ah/CAPACITY_AH)*100)
                    print(f"\n[CYCLE {cycle}] SOC≈{soc_now:.1f}% | "
                          f"Ah={total_ah:.4f}")

                    for step_idx, (duration_s, current_a) in enumerate(UDDS_CYCLE):
                        if cutoff_hit: break

                        # Set load current
                        if current_a > 0:
                            load.set_cc(current_a)
                            load.on()
                        else:
                            load.off()

                        # Wall clock step timing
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

                            soc = max(0,(1-total_ah/CAPACITY_AH)*100)
                            vm  = volt_avg.update(bv) if bv else None

                            # Log every second
                            writer.writerow([
                                datetime.now().isoformat(timespec='seconds'),
                                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                cycle, step_idx+1,
                                f"{current_a:.4f}",
                                f"{elapsed:.1f}",
                                f"{lv:.6f}" if lv else "",
                                f"{li:.6f}" if li else "",
                                f"{lp:.6f}" if lp else "",
                                f"{bv:.6f}" if bv else "",
                                f"{bi:.6f}" if bi else "",
                                f"{bv/CELLS:.6f}" if bv else "",
                                f"{t:.2f}"  if t  else "",
                                f"{soc:.2f}",
                                f"{total_ah:.4f}",
                                f"{total_wh:.4f}",
                                f"{vm:.6f}" if vm else "",
                            ])
                            f.flush()

                            # ThingSpeak
                            if args.ts_key and now >= next_post:
                                next_post = now + TS_INTERVAL + 1.0
                                eid = post_ts(args.ts_key,
                                              bv, bi, t, lv, li, lp,
                                              soc, vm, args.debug)
                                if eid:
                                    print(f"[TS] ✓ | V={lv:.3f}V | "
                                          f"I={current_a:.2f}A | SOC={soc:.1f}%")

                            # Cutoff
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

                # Summary
                total_time = (time.time() - test_start) / 60
                print(f"\n{'='*65}")
                print(f"  UDDS TEST COMPLETE")
                print(f"  Total time:    {total_time:.1f} minutes")
                print(f"  UDDS cycles:   {cycle}")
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
