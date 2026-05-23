#!/usr/bin/env python3
"""
BMS (/dev/ttyUSB0) + MP710259 Load (/dev/ttyACM0)
-> Console (1s) + CSV (1s) + ThingSpeak (>=15s)

ThingSpeak Fields:
  field1 = BMS Voltage (V)
  field2 = BMS Current (A)
  field3 = BMS Temperature (°C)
  field4 = Load Voltage (V)
  field5 = Load Current (A)
  field6 = Load Power (W)
  field7 = BMS Voltage Moving Avg
  field8 = BMS Current Moving Avg

CSV columns:
  ts_local, ts_utc,
  bms_vpack_v, bms_vcell_v, bms_current_a, bms_t_avg_c, bms_t1_c, bms_t2_c, bms_t3_c,
  load_voltage_v, load_current_a, load_power_w,
  bms_volt_mavg, bms_curr_mavg,
  posted, entry_id
"""

import os, time, csv, struct, argparse, threading
from datetime import datetime, timezone
from collections import deque
import serial, requests

# ─────────────────────────────────────────────
# BMS PROTOCOL
# ─────────────────────────────────────────────
REQ       = bytes([0x02, 0x01, 0xF7, 0x9F, 0xF8, 0x03])
HEADER    = b"\x02\x4A\xF7\x00"
FRAME_LEN = 64

def be16(b, off):  return struct.unpack_from(">H", b, off)[0]
def be32(b, off):  return struct.unpack_from(">I", b, off)[0]
def be32s(b, off): return struct.unpack_from(">i", b, off)[0]

def find_frame(buf: bytes):
    i = buf.find(HEADER)
    if i >= 0 and len(buf) >= i + FRAME_LEN:
        return buf[i:i + FRAME_LEN]
    return None

def parse_bms(pkt: bytes):
    if not (pkt and len(pkt) >= FRAME_LEN and pkt.startswith(HEADER)):
        return None
    vpack_mv   = (be32(pkt,  4) >> 8)
    icur_units = (be32s(pkt, 8) >> 8)
    t1_c       =  be16(pkt, 40) / 10.0
    t2_c       =  be16(pkt, 42) / 10.0
    t3_c       =  be16(pkt, 44) / 10.0
    return {
        "vpack_v": vpack_mv / 1000.0,
        "i_A":     icur_units / 1000.0,
        "t1_c": t1_c, "t2_c": t2_c, "t3_c": t3_c
    }

# ─────────────────────────────────────────────
# MP710259 LOAD READER (runs in background thread)
# ─────────────────────────────────────────────
class LoadReader(threading.Thread):
    def __init__(self, port, baud=9600):
        super().__init__(daemon=True)
        self.port = port
        self.baud = baud
        self.voltage = None
        self.current = None
        self.power   = None
        self._lock   = threading.Lock()
        self._stop   = threading.Event()

    def query(self, ser, cmd):
        ser.write((cmd + '\n').encode())
        time.sleep(0.05)
        return ser.readline().decode().strip()

    def parse_val(self, raw):
        """Strip units like V, A, W and return float"""
        try:
            return float(''.join(c for c in raw if c in '0123456789.-'))
        except:
            return None

    def run(self):
        while not self._stop.is_set():
            try:
                with serial.Serial(self.port, self.baud, timeout=1) as ser:
                    time.sleep(0.5)
                    while not self._stop.is_set():
                        try:
                            v = self.parse_val(self.query(ser, 'MEAS:VOLT?'))
                            i = self.parse_val(self.query(ser, 'MEAS:CURR?'))
                            p = self.parse_val(self.query(ser, 'MEAS:POW?'))
                            with self._lock:
                                self.voltage = v
                                self.current = i
                                self.power   = p
                        except Exception as e:
                            print(f"[LOAD] read error: {e}")
                        time.sleep(0.8)
            except Exception as e:
                print(f"[LOAD] serial error: {e} — retrying in 3s")
                time.sleep(3)

    def get(self):
        with self._lock:
            return self.voltage, self.current, self.power

    def stop(self):
        self._stop.set()

# ─────────────────────────────────────────────
# THINGSPEAK
# ─────────────────────────────────────────────
TS_URL = "https://api.thingspeak.com/update.json"

def iso_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def redact(key):
    if not key: return ""
    if len(key) <= 8: return "*" * len(key)
    return key[:4] + "*" * (len(key) - 8) + key[-4:]

def post_thingspeak(write_key, bms_volt, bms_curr, bms_temp,
                    load_volt, load_curr, load_pow,
                    volt_mavg, curr_mavg,
                    include_created_at=True, timeout=8.0, debug=False):
    payload = {
        "api_key": write_key,
        "field1": f"{bms_volt:.6f}",
        "field2": f"{bms_curr:.6f}",
        "field3": f"{bms_temp:.6f}",
        "field4": f"{load_volt:.6f}"  if load_volt is not None else "",
        "field5": f"{load_curr:.6f}"  if load_curr is not None else "",
        "field6": f"{load_pow:.6f}"   if load_pow  is not None else "",
        "field7": f"{volt_mavg:.6f}",
        "field8": f"{curr_mavg:.6f}",
    }
    if include_created_at:
        payload["created_at"] = iso_utc()

    if debug:
        dbg = dict(payload); dbg["api_key"] = redact(write_key)
        print(f"[POST] {dbg}")

    try:
        r = requests.post(TS_URL, data=payload, timeout=timeout)
        body = (r.text or "").strip()
        if r.status_code == 429:
            if debug: print("[TS] 429 rate limited")
            time.sleep(2.0)
            return None
        if r.status_code == 200 and body != "0":
            try: return int(body)
            except: return 1
        if debug: print(f"[TS] HTTP {r.status_code} body='{body}'")
        return None
    except Exception as e:
        if debug: print(f"[TS] exception: {e}")
        return None

# ─────────────────────────────────────────────
# MOVING AVERAGE HELPER
# ─────────────────────────────────────────────
class MovingAvg:
    def __init__(self, window=10):
        self.q = deque(maxlen=window)
    def update(self, val):
        self.q.append(val)
        return sum(self.q) / len(self.q)

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="BMS + Load merged logger")
    ap.add_argument("--bms-port",  default="/dev/ttyUSB0",  help="BMS serial port")
    ap.add_argument("--load-port", default="/dev/ttyACM0",  help="MP710259 serial port")
    ap.add_argument("--baud",      type=int, default=115200, help="BMS baud rate")
    ap.add_argument("--period",    type=float, default=1.0,  help="Poll period (s)")
    ap.add_argument("--cells",     type=int, default=12,     help="Series cells for per-cell voltage")
    ap.add_argument("--invert-current", action="store_true", help="Flip BMS current sign")
    ap.add_argument("--ts-key",    default=os.environ.get("THINGSPEAK_KEY", ""),
                    help="ThingSpeak WRITE key")
    ap.add_argument("--interval",  type=float, default=15.0, help="ThingSpeak post interval (s)")
    ap.add_argument("--margin",    type=float, default=1.0,  help="Extra seconds to avoid 429")
    ap.add_argument("--csv",       default="bms_load_log.csv", help="Output CSV file")
    ap.add_argument("--mavg-window", type=int, default=10,   help="Moving average window size")
    ap.add_argument("--debug",     action="store_true",      help="Verbose output")
    ap.add_argument("--no-created-at", action="store_true",  help="Skip created_at in TS post")
    args = ap.parse_args()

    if not args.ts_key:
        raise SystemExit("Set --ts-key YOUR_KEY or export THINGSPEAK_KEY=YOUR_KEY")

    # CSV setup
    new_file = not os.path.exists(args.csv)
    f = open(args.csv, "a", newline="")
    w = csv.writer(f)
    if new_file:
        w.writerow([
            "ts_local", "ts_utc",
            "bms_vpack_v", "bms_vcell_v", "bms_current_a",
            "bms_t_avg_c", "bms_t1_c", "bms_t2_c", "bms_t3_c",
            "load_voltage_v", "load_current_a", "load_power_w",
            "bms_volt_mavg", "bms_curr_mavg",
            "posted", "entry_id"
        ])
        f.flush()

    # Start load reader thread
    load = LoadReader(args.load_port)
    load.start()
    print(f"[LOAD] Reader started on {args.load_port}")

    # Moving averages
    volt_mavg = MovingAvg(args.mavg_window)
    curr_mavg = MovingAvg(args.mavg_window)

    next_post_time = 0.0

    print(f"[RUN] BMS={args.bms_port}@{args.baud} | Load={args.load_port} | "
          f"poll={args.period}s | post every {args.interval}+{args.margin}s | "
          f"key={redact(args.ts_key)}")
    print("-" * 70)

    try:
        with serial.Serial(args.bms_port, args.baud, timeout=0.3) as ser:
            while True:
                loop_start = time.time()

                # ── Read BMS ──
                try:
                    ser.reset_input_buffer()
                    ser.write(REQ); ser.flush()
                    time.sleep(0.15)
                    buf = ser.read(256)
                except Exception as e:
                    print(f"[BMS] serial error: {e}")
                    time.sleep(args.period)
                    continue

                pkt = find_frame(buf)
                if not pkt:
                    print("[BMS] no valid frame")
                    time.sleep(args.period)
                    continue

                d = parse_bms(pkt)
                if not d:
                    print("[BMS] parse error")
                    time.sleep(args.period)
                    continue

                # BMS computed values
                vcell  = d["vpack_v"] / max(1, args.cells)
                i_used = -d["i_A"] if args.invert_current else d["i_A"]
                t_avg  = (d["t1_c"] + d["t2_c"] + d["t3_c"]) / 3.0
                v_mavg = volt_mavg.update(d["vpack_v"])
                c_mavg = curr_mavg.update(i_used)

                # ── Read Load ──
                lv, li, lp = load.get()
                load_str = (f"LoadV={lv:.4f}V  LoadI={li:.4f}A  LoadP={lp:.4f}W"
                            if lv is not None else "Load=waiting...")

                # ── Console ──
                now = time.time()
                countdown = max(0, int(next_post_time - now))
                print(f"{datetime.now().isoformat(timespec='seconds')} | "
                      f"BMS: Vpack={d['vpack_v']:.3f}V  Vcell={vcell:.3f}V  "
                      f"I={i_used:.3f}A  Tavg={t_avg:.2f}C | "
                      f"{load_str} | (post in {countdown}s)")

                # ── ThingSpeak post ──
                posted   = 0
                entry_id = ""
                if now >= next_post_time:
                    next_post_time = now + args.interval + args.margin
                    eid = post_thingspeak(
                        args.ts_key,
                        d["vpack_v"], i_used, t_avg,
                        lv, li, lp,
                        v_mavg, c_mavg,
                        include_created_at=(not args.no_created_at),
                        debug=args.debug
                    )
                    if eid:
                        posted   = 1
                        entry_id = eid
                        print(f"[TS] ✓ entry_id={eid}")
                    else:
                        print("[TS] ✗ post failed")

                # ── CSV row ──
                w.writerow([
                    datetime.now().isoformat(timespec="seconds"),
                    datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                    f"{d['vpack_v']:.6f}",
                    f"{vcell:.6f}",
                    f"{i_used:.6f}",
                    f"{t_avg:.6f}",
                    f"{d['t1_c']:.3f}",
                    f"{d['t2_c']:.3f}",
                    f"{d['t3_c']:.3f}",
                    f"{lv:.6f}" if lv is not None else "",
                    f"{li:.6f}" if li is not None else "",
                    f"{lp:.6f}" if lp is not None else "",
                    f"{v_mavg:.6f}",
                    f"{c_mavg:.6f}",
                    posted,
                    entry_id
                ])
                f.flush()

                # ── Keep cadence ──
                dt = time.time() - loop_start
                if dt < args.period:
                    time.sleep(args.period - dt)

    except KeyboardInterrupt:
        print("\n[STOP] Stopping...")
    finally:
        load.stop()
        try: f.close()
        except: pass
        print("[STOP] Done. CSV saved.")

if __name__ == "__main__":
    main()
