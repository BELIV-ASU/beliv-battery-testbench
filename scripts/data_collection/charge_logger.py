#!/usr/bin/env python3
"""
Battery Charging Logger
========================
Logs BMS data during charging and posts to ThingSpeak.
Auto-stops when battery is fully charged.

ThingSpeak Fields:
  field1 = Pack Voltage (V)
  field2 = Charging Current (A)
  field3 = Temperature (C)
  field4 = SOC % (voltage-based estimate)
  field5 = Cell Voltage (V)
  field6 = Temperature Rise Rate (C/min)
  field7 = Pack Voltage Moving Avg
  field8 = Time to full (min estimate)
"""

import os, time, csv, struct, argparse, requests
from datetime import datetime, timezone
from collections import deque
import serial

# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH  = 2.6
CELLS        = 12
FULL_V       = 43.2        # 3.6V x 12 = fully charged
FULL_TAPER_A = 0.13        # C/20 = charge complete threshold
TS_URL       = "https://api.thingspeak.com/update.json"
TS_INTERVAL  = 15.0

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
# THINGSPEAK
# ─────────────────────────────────────────────
def redact(k):
    if not k: return ""
    if len(k) <= 8: return "*" * len(k)
    return k[:4] + "*" * (len(k) - 8) + k[-4:]

def post_ts(key, vpack, curr, temp, soc, vcell, t_rate, vmavg, ttf, debug=False):
    if not key: return None
    try:
        payload = {
            "api_key": key,
            "field1": f"{vpack:.6f}",
            "field2": f"{curr:.6f}",
            "field3": f"{temp:.6f}",
            "field4": f"{soc:.2f}",
            "field5": f"{vcell:.6f}",
            "field6": f"{t_rate:.6f}",
            "field7": f"{vmavg:.6f}",
            "field8": f"{ttf:.1f}" if ttf else "",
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
# MAIN
# ─────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bms-port", default="/dev/ttyUSB0")
    ap.add_argument("--baud",     type=int, default=115200)
    ap.add_argument("--ts-key",   default=os.environ.get("THINGSPEAK_KEY", ""))
    ap.add_argument("--debug",    action="store_true")
    args = ap.parse_args()

    ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = f"charging_{ts}.csv"

    print("=" * 65)
    print("  BATTERY CHARGING LOGGER")
    print(f"  Full charge target: {FULL_V}V ({FULL_V/CELLS:.3f}V/cell)")
    print(f"  Charge complete when: I < {FULL_TAPER_A}A AND V > {FULL_V}V")
    print(f"  ThingSpeak: {'enabled → '+redact(args.ts_key) if args.ts_key else 'disabled'}")
    print(f"  Log → {log_file}")
    print("=" * 65)
    print("\nMake sure charger is connected and ON")
    print("Logging starts immediately...\n")

    volt_avg  = deque(maxlen=10)
    temp_hist = deque(maxlen=60)  # last 60s for temp rate
    next_post = 0.0

    with open(log_file, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            'ts_local', 'ts_utc', 'elapsed_s',
            'vpack_v', 'vcell_v', 'current_a',
            't1_c', 't2_c', 't3_c', 't_avg_c',
            'soc_pct', 'volt_mavg', 't_rise_rate', 'ah_charged'
        ])
        f.flush()

        try:
            with serial.Serial(args.bms_port, args.baud, timeout=0.3) as ser:
                start_time = time.time()
                ah_charged = 0.0
                last_time  = start_time
                sample     = 0

                while True:
                    loop_s    = time.time()
                    now       = time.time()
                    dt        = now - last_time
                    last_time = now
                    elapsed   = now - start_time

                    bms = read_bms(ser)
                    if not bms:
                        time.sleep(1)
                        continue

                    vpack  = bms["vpack_v"]
                    curr   = bms["i_A"]       # positive = charging
                    t1, t2, t3 = bms["t1_c"], bms["t2_c"], bms["t3_c"]
                    t_avg  = (t1 + t2 + t3) / 3.0
                    vcell  = vpack / CELLS

                    # SOC estimate from voltage
                    soc = min(100, max(0, (vpack - 30.0) / (43.2 - 30.0) * 100))

                    # Moving averages
                    volt_avg.append(vpack)
                    vmavg = sum(volt_avg) / len(volt_avg)

                    # Temperature rise rate (C/min)
                    temp_hist.append(t_avg)
                    if len(temp_hist) >= 2:
                        t_rate = (temp_hist[-1] - temp_hist[0]) / (len(temp_hist)/60)
                    else:
                        t_rate = 0.0

                    # Ah charged (current is negative when charging in BMS)
                    if curr < 0:
                        ah_charged += abs(curr) * dt / 3600.0

                    # Time to full estimate
                    remaining_ah = max(0, CAPACITY_AH - ah_charged)
                    if abs(curr) > 0.05:
                        ttf = remaining_ah / abs(curr) * 60  # minutes
                    else:
                        ttf = 0

                    # Console every 60s
                    if sample % 60 == 0:
                        print(f"{datetime.now().isoformat(timespec='seconds')} | "
                              f"V={vpack:.3f}V | I={curr:.3f}A | "
                              f"T={t_avg:.1f}C | SOC≈{soc:.1f}% | "
                              f"Ah={ah_charged:.3f} | TTF≈{ttf:.0f}min")

                    # CSV
                    writer.writerow([
                        datetime.now().isoformat(timespec='seconds'),
                        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        f"{elapsed:.1f}",
                        f"{vpack:.6f}", f"{vcell:.6f}", f"{curr:.6f}",
                        f"{t1:.2f}", f"{t2:.2f}", f"{t3:.2f}", f"{t_avg:.2f}",
                        f"{soc:.2f}", f"{vmavg:.6f}",
                        f"{t_rate:.4f}", f"{ah_charged:.4f}"
                    ])
                    f.flush()

                    # ThingSpeak
                    if args.ts_key and now >= next_post:
                        next_post = now + TS_INTERVAL + 1.0
                        eid = post_ts(args.ts_key, vpack, curr, t_avg,
                                      soc, vcell, t_rate, vmavg, ttf,
                                      args.debug)
                        if eid:
                            print(f"[TS] ✓ entry_id={eid} | "
                                  f"V={vpack:.3f}V | SOC≈{soc:.1f}%")

                    # Auto stop when fully charged
                    if vpack >= FULL_V and abs(curr) < FULL_TAPER_A:
                        print(f"\n[DONE] Battery fully charged!")
                        print(f"  Final voltage: {vpack:.3f}V")
                        print(f"  Final current: {curr:.3f}A")
                        print(f"  Total Ah charged: {ah_charged:.4f}Ah")
                        print(f"  Time: {elapsed/3600:.2f} hours")
                        break

                    sample += 1
                    dt_loop = time.time() - loop_s
                    if dt_loop < 1.0:
                        time.sleep(1.0 - dt_loop)

        except KeyboardInterrupt:
            print("\n[STOP] Logging stopped")

    print(f"\n[DONE] Charging log saved → {log_file}")

if __name__ == "__main__":
    main()
