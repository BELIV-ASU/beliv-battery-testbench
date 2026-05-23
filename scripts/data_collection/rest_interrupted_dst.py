#!/usr/bin/env python3
"""
Rest-Interrupted Dynamic Profile
==================================
Battery: 12S LiFePO4 ANR 26650M1B | 2.6Ah | Cutoff: 30V

Purpose: Fix UKF end-of-discharge SOC spike caused by
V_RC2 (slow RC state, τ≈3000s) accumulation.

Protocol:
  1. Run DST profile normally from 100% SOC
  2. At SOC ≈ 20% → INSERT 10 min rest
     - Load OFF
     - Record voltage relaxation every second
     - V_RC2 partially relaxes → UKF resync point
  3. Resume DST until 30V cutoff

What this gives you:
  - V_RC2 relaxation curve at 20% SOC
  - True τ2 identification for your battery
  - UKF reset point at known SOC
  - Before/after spike comparison data
  - Direct fix evidence for paper

ThingSpeak Fields:
  field1 = BMS Voltage (V)
  field2 = BMS Current (A)
  field3 = BMS Temperature (C)
  field4 = Load Voltage (V)
  field5 = Load Current (A)
  field6 = SOC % (coulomb counting)
  field7 = Phase (1=DST, 2=REST, 3=resume)
  field8 = BMS Voltage Moving Avg
"""

import os, time, csv, struct, argparse, requests
from datetime import datetime, timezone
from collections import deque
import serial

# ─────────────────────────────────────────────
# BATTERY CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH   = 2.6
CELLS         = 12
CUTOFF_V      = 30.0
MIN_START_V   = 36.0
REST_SOC      = 0.20       # Insert rest at 20% SOC
REST_DURATION = 600        # 10 min rest (wall clock)
TS_URL        = "https://api.thingspeak.com/update.json"
TS_INTERVAL   = 15.0

# ─────────────────────────────────────────────
# DST PROFILE (same as dst_test.py)
# ─────────────────────────────────────────────
C = CAPACITY_AH

DST_CYCLE = [
    (16,  0.0 * C),
    (28,  1.0 * C),
    (12,  0.0 * C),
    (8,   2.0 * C),
    (16,  0.0 * C),
    (24,  1.0 * C),
    (12,  0.0 * C),
    (8,   2.0 * C),
    (16,  0.0 * C),
    (24,  1.5 * C),
    (12,  0.0 * C),
    (8,   3.0 * C),
    (16,  0.0 * C),
    (24,  1.0 * C),
    (12,  0.0 * C),
    (8,   2.0 * C),
    (16,  0.0 * C),
    (28,  0.5 * C),
    (12,  0.0 * C),
    (8,   2.5 * C),
    (16,  0.0 * C),
    (24,  1.0 * C),
    (12,  0.0 * C),
]

CYCLE_DURATION = sum(d for d, _ in DST_CYCLE)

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

    def get_voltage(self):
        self.ser.timeout = 0.1
        while self.ser.read(256): pass
        self.ser.timeout = 2
        self.ser.write(b':MEAS:VOLT?\n')
        time.sleep(0.5)
        return self.parse_float(self.ser.readline().decode().strip())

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

def post_ts(key, bv, bi, bt, lv, li, soc, phase, vm, debug=False):
    if not key: return None
    try:
        payload = {
            "api_key": key,
            "field1": f"{bv:.6f}" if bv else "",
            "field2": f"{bi:.6f}" if bi else "",
            "field3": f"{bt:.6f}" if bt else "",
            "field4": f"{lv:.6f}" if lv else "",
            "field5": f"{li:.6f}" if li else "",
            "field6": f"{soc:.2f}",
            "field7": str(phase),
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
# RELAXATION REST — key function
# Records V_RC2 relaxation curve
# ─────────────────────────────────────────────
def do_relaxation_rest(load, bms_ser, writer, f,
                       test_start, total_ah, total_wh,
                       ts_key, next_post, volt_avg, debug):
    """
    Insert 10 min rest at ~20% SOC.
    Records voltage relaxation every second.
    This is the key dataset for V_RC2 identification.
    """
    print(f"\n{'='*65}")
    print(f"  ⭐ RELAXATION REST INSERTED AT ~20% SOC")
    print(f"  Duration: {REST_DURATION//60} minutes")
    print(f"  Purpose: V_RC2 relaxation for UKF resync")
    print(f"{'='*65}")

    load.off()
    v_before = load.get_voltage()
    rest_start_time = time.time()
    print(f"[REST] Voltage at rest start: {v_before:.4f}V")
    print(f"[REST] Recording relaxation curve...")

    rest_end = time.time() + REST_DURATION
    relaxation_data = []
    s = 0

    while time.time() < rest_end:
        loop_s    = time.time()
        now       = time.time()
        elapsed   = now - test_start
        rest_elapsed = now - rest_start_time
        remaining = int(rest_end - now)

        lv  = load.get_voltage()
        bms = read_bms(bms_ser)
        bv  = bms["vpack_v"] if bms else None
        bi  = bms["i_A"]     if bms else None
        t   = (bms["t1_c"]+bms["t2_c"]+bms["t3_c"])/3 if bms else None
        soc = max(0, (1 - total_ah / CAPACITY_AH) * 100)
        vm  = volt_avg.update(bv) if bv else None

        # Store relaxation point
        relaxation_data.append({
            'rest_s': rest_elapsed,
            'load_v': lv,
            'bms_v': bv
        })

        # Console every 30s
        if s % 30 == 0:
            delta_v = (lv - v_before) if lv and v_before else 0
            print(f"[REST] {remaining:3d}s | "
                  f"V={lv:.4f}V | ΔV=+{delta_v:.4f}V | "
                  f"BMS={bv:.4f}V" if lv and bv else
                  f"[REST] {remaining:3d}s remaining")

        # Log — phase=2 means REST
        writer.writerow([
            datetime.now().isoformat(timespec='seconds'),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            0, 0,   # cycle=0, step=0 during rest
            "0.0000",
            f"{elapsed:.1f}",
            f"{lv:.6f}" if lv else "",
            "0.000000",   # current = 0 during rest
            "0.000000",   # power = 0 during rest
            f"{bv:.6f}" if bv else "",
            f"{bi:.6f}" if bi else "",
            f"{bv/CELLS:.6f}" if bv else "",
            f"{t:.2f}"  if t  else "",
            f"{soc:.2f}",
            f"{total_ah:.4f}",
            f"{total_wh:.4f}",
            f"{vm:.6f}" if vm else "",
            "2",   # phase marker: 2 = relaxation rest
            f"{rest_elapsed:.1f}",
        ])
        f.flush()

        # ThingSpeak — phase=2
        if ts_key and now >= next_post:
            next_post = now + TS_INTERVAL + 1.0
            eid = post_ts(ts_key, bv, 0.0, t, lv, 0.0,
                          soc, 2, vm, debug)
            if eid:
                print(f"[TS] ✓ REST | V={lv:.4f}V | SOC={soc:.1f}%")

        s += 1
        dt_loop = time.time() - loop_s
        if dt_loop < 0.9:
            time.sleep(0.9 - dt_loop)

    # Relaxation summary
    v_after = relaxation_data[-1]['load_v'] if relaxation_data else None
    delta_total = (v_after - v_before) if v_after and v_before else 0
    print(f"\n[REST] Complete!")
    print(f"[REST] V before rest: {v_before:.4f}V")
    print(f"[REST] V after rest:  {v_after:.4f}V")
    print(f"[REST] ΔV recovered:  +{delta_total:.4f}V")
    print(f"[REST] This ΔV = V_RC2 partial recovery")
    print(f"[REST] Use this to identify true τ2\n")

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
    ap.add_argument("--debug",     action="store_true")
    ap.add_argument("--rest-soc",  type=float, default=20.0,
                    help="SOC% at which to insert rest (default: 20)")
    ap.add_argument("--rest-min",  type=float, default=10.0,
                    help="Rest duration in minutes (default: 10)")
    args = ap.parse_args()

    # Update from args
    global REST_SOC, REST_DURATION
    REST_SOC      = args.rest_soc / 100.0
    REST_DURATION = int(args.rest_min * 60)

    ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = f"rest_interrupted_dst_{ts}.csv"

    print("=" * 65)
    print("  REST-INTERRUPTED DST PROFILE")
    print(f"  12S LiFePO4 | {CAPACITY_AH}Ah | Cutoff: {CUTOFF_V}V")
    print(f"  Rest inserted at: SOC ≈ {args.rest_soc:.0f}%")
    print(f"  Rest duration:    {args.rest_min:.0f} min")
    print(f"  Purpose: V_RC2 relaxation for UKF resync")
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
                'volt_mavg',
                'phase',          # 1=DST pre-rest, 2=rest, 3=DST post-rest
                'rest_elapsed_s', # seconds into rest period (0 outside rest)
            ])
            f.flush()

            with serial.Serial(args.bms_port, args.baud, timeout=0.3) as bms_ser:
                test_start  = time.time()
                total_ah    = 0.0
                total_wh    = 0.0
                next_post   = 0.0
                cutoff_hit  = False
                rest_done   = False
                cycle       = 0
                phase       = 1  # 1=pre-rest DST, 2=rest, 3=post-rest DST

                print(f"\n[START] DST profile with rest at {args.rest_soc:.0f}% SOC")
                print(f"[INFO] Phase 1 → DST until {args.rest_soc:.0f}% SOC")
                print(f"[INFO] Phase 2 → {args.rest_min:.0f} min rest (V_RC2 relaxation)")
                print(f"[INFO] Phase 3 → DST resume until cutoff\n")

                while not cutoff_hit:
                    cycle += 1
                    soc_now = max(0, (1-total_ah/CAPACITY_AH)*100)
                    print(f"\n[CYCLE {cycle}] Phase={phase} | "
                          f"SOC≈{soc_now:.1f}% | Ah={total_ah:.4f}")

                    for step_idx, (duration_s, current_a) in enumerate(DST_CYCLE):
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

                            # Log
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
                                str(phase), "0",
                            ])
                            f.flush()

                            # ThingSpeak
                            if args.ts_key and now >= next_post:
                                next_post = now + TS_INTERVAL + 1.0
                                eid = post_ts(args.ts_key,
                                              bv, bi, t, lv, li,
                                              soc, phase, vm, args.debug)
                                if eid:
                                    print(f"[TS] ✓ Phase={phase} | "
                                          f"V={lv:.3f}V | I={current_a:.2f}A | "
                                          f"SOC={soc:.1f}%")

                            # ── Check if rest should be inserted ──
                            if not rest_done and soc <= args.rest_soc:
                                print(f"\n[TRIGGER] SOC={soc:.1f}% ≤ "
                                      f"{args.rest_soc:.0f}% → inserting rest!")
                                load.off()
                                phase = 2

                                next_post = do_relaxation_rest(
                                    load, bms_ser, writer, f,
                                    test_start, total_ah, total_wh,
                                    args.ts_key, next_post,
                                    volt_avg, args.debug
                                )

                                rest_done = True
                                phase     = 3
                                print(f"[RESUME] Resuming DST in phase 3...")

                                # Restart current step
                                if current_a > 0:
                                    load.set_cc(current_a)
                                    load.on()

                            # Cutoff check
                            if lv is not None and lv <= CUTOFF_V:
                                print(f"\n[CUTOFF] {lv:.3f}V ≤ {CUTOFF_V}V")
                                load.off()
                                cutoff_hit = True
                                break

                            dt_loop = time.time() - loop_s
                            if dt_loop < 0.9:
                                time.sleep(0.9 - dt_loop)

                # Summary
                total_time = (time.time() - test_start) / 60
                print(f"\n{'='*65}")
                print(f"  REST-INTERRUPTED DST COMPLETE")
                print(f"  Total time:    {total_time:.1f} minutes")
                print(f"  DST cycles:    {cycle}")
                print(f"  Rest inserted: {'Yes ✅' if rest_done else 'No ❌ (cutoff before 20%)'}")
                print(f"  Total Ah out:  {total_ah:.4f} Ah")
                print(f"\n  Key columns for analysis:")
                print(f"  phase=1 → DST before rest")
                print(f"  phase=2 → relaxation rest (V_RC2 recovery)")
                print(f"  phase=3 → DST after rest (UKF resynced)")
                print(f"\n  Log → {log_file}")
                print(f"{'='*65}")

    except KeyboardInterrupt:
        print("\n[STOP] Test stopped")
    finally:
        load.disconnect()
        print(f"\n[DONE] Data saved → {log_file}")

if __name__ == "__main__":
    main()
