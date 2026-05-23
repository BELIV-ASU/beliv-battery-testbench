#!/usr/bin/env python3
"""
Multi C-Rate Discharge Test
Battery: 12S LiFePO4 ANR 26650M1B
Capacity: 2.6Ah | Cutoff: 30V (2.5V/cell)

C-rates tested: 0.5C, 1C, 1.5C, 2C, 2.5C, 3C

For each C-rate:
  1. Check battery is charged (voltage > 43V)
  2. Set current on MP710259
  3. Turn load ON
  4. Log data every second until cutoff voltage
  5. Turn load OFF
  6. Rest 30 minutes
  7. Move to next C-rate

CSV output: crate_test_TIMESTAMP.csv
  ts_local, c_rate, current_a, load_voltage_v, load_current_a,
  load_power_w, elapsed_s, ah_discharged, wh_discharged
"""

import serial
import time
import csv
import os
from datetime import datetime

# ─────────────────────────────────────────────
# BATTERY CONFIG
# ─────────────────────────────────────────────
CAPACITY_AH    = 2.6        # Ah
CELLS          = 12
CUTOFF_V       = 30.0       # 2.5V x 12 cells
MIN_START_V    = 43.0       # Must be above this to start (3.58V/cell)
REST_MINUTES   = 30         # Rest between C-rates

# C-rates and their currents
C_RATES = {
    0.5: round(0.5 * CAPACITY_AH, 2),   # 1.3A
    1.0: round(1.0 * CAPACITY_AH, 2),   # 2.6A
    1.5: round(1.5 * CAPACITY_AH, 2),   # 3.9A
    2.0: round(2.0 * CAPACITY_AH, 2),   # 5.2A
    2.5: round(2.5 * CAPACITY_AH, 2),   # 6.5A
    3.0: round(3.0 * CAPACITY_AH, 2),   # 7.8A
}

# ─────────────────────────────────────────────
# LOAD CONTROL
# ─────────────────────────────────────────────
class LoadController:
    def __init__(self, port='/dev/ttyACM0', baud=9600):
        self.port = port
        self.baud = baud
        self.ser  = None

    def connect(self):
        self.ser = serial.Serial(self.port, self.baud, timeout=2)
        time.sleep(1)
        idn = self.query('*IDN?')
        print(f"[LOAD] Connected: {idn}")
        return idn

    def disconnect(self):
        self.send(':INP OFF')
        if self.ser:
            self.ser.close()
        print("[LOAD] Disconnected")

    def send(self, cmd):
        self.ser.write((cmd + '\n').encode())
        time.sleep(0.1)

    def query(self, cmd):
        # drain buffer first
        self.ser.timeout = 0.1
        while self.ser.read(256):
            pass
        self.ser.timeout = 2
        self.ser.write((cmd + '\n').encode())
        time.sleep(0.3)
        return self.ser.readline().decode().strip()

    def parse_float(self, raw):
        try:
            return float(''.join(c for c in raw if c in '0123456789.-'))
        except:
            return None

    def get_voltage(self):
        return self.parse_float(self.query(':MEAS:VOLT?'))

    def get_current(self):
        return self.parse_float(self.query(':MEAS:CURR?'))

    def get_power(self):
        return self.parse_float(self.query(':MEAS:POW?'))

    def get_all(self):
        v = self.get_voltage()
        i = self.get_current()
        p = self.get_power()
        return v, i, p

    def set_cc_mode(self, current_a):
        self.send(':FUNC CC')
        time.sleep(0.2)
        self.send(f':CURR {current_a:.4f}A')
        time.sleep(0.2)
        # Safety limits
        self.send(f':VOLT:UPP 45V')
        self.send(f':CURR:UPP 10A')
        print(f"[LOAD] CC mode set to {current_a:.2f}A")

    def input_on(self):
        self.send(':INP ON')
        time.sleep(0.5)
        print("[LOAD] Input ON")

    def input_off(self):
        self.send(':INP OFF')
        time.sleep(0.5)
        print("[LOAD] Input OFF")

# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def rest(minutes, reason=""):
    total_s = minutes * 60
    print(f"\n[REST] {reason} Resting for {minutes} minutes...")
    for remaining in range(total_s, 0, -30):
        mins = remaining // 60
        secs = remaining % 60
        print(f"[REST] {mins:02d}:{secs:02d} remaining...", end='\r')
        time.sleep(30)
    print(f"[REST] Done!{' ' * 30}")

def countdown(seconds, msg):
    for i in range(seconds, 0, -1):
        print(f"{msg} in {i}s...", end='\r')
        time.sleep(1)
    print()

# ─────────────────────────────────────────────
# SINGLE C-RATE DISCHARGE
# ─────────────────────────────────────────────
def run_discharge(load, writer, c_rate, current_a, csvfile):
    print(f"\n{'='*60}")
    print(f"  C-RATE: {c_rate}C  |  CURRENT: {current_a}A")
    print(f"{'='*60}")

    # Check voltage before starting
    v = load.get_voltage()
    if v is None:
        print("[ERROR] Could not read voltage — skipping this C-rate")
        return False

    print(f"[CHECK] Pack voltage before discharge: {v:.3f}V")
    if v < MIN_START_V:
        print(f"[WARN] Voltage {v:.3f}V is below minimum start voltage {MIN_START_V}V")
        print("[WARN] Please charge battery before continuing!")
        ans = input("Continue anyway? (yes/no): ").strip().lower()
        if ans != 'yes':
            return False

    # Set current and turn on
    load.set_cc_mode(current_a)
    countdown(5, f"Starting {c_rate}C discharge")
    load.input_on()

    # Log discharge
    start_time    = time.time()
    ah_discharged = 0.0
    wh_discharged = 0.0
    last_time     = start_time
    sample        = 0

    print(f"\n{'Time':>8} | {'Voltage':>10} | {'Current':>10} | {'Power':>10} | {'Ah':>8} | {'Wh':>8}")
    print("-" * 70)

    try:
        while True:
            now = time.time()
            elapsed = now - start_time
            dt = now - last_time
            last_time = now

            v, i, p = load.get_all()

            if v is None or i is None:
                print("[WARN] Bad reading, retrying...")
                time.sleep(0.5)
                continue

            # Coulomb counting
            ah_discharged += (i * dt) / 3600.0
            wh_discharged += (p * dt) / 3600.0

            # Log to CSV
            writer.writerow([
                datetime.now().isoformat(timespec='seconds'),
                c_rate,
                current_a,
                f"{v:.4f}",
                f"{i:.4f}",
                f"{p:.4f}",
                f"{elapsed:.1f}",
                f"{ah_discharged:.4f}",
                f"{wh_discharged:.4f}",
            ])
            csvfile.flush()

            # Console every 10 samples
            if sample % 10 == 0:
                print(f"{elapsed:>7.0f}s | {v:>9.3f}V | {i:>9.3f}A | "
                      f"{p:>9.2f}W | {ah_discharged:>7.4f}Ah | {wh_discharged:>7.4f}Wh")

            sample += 1

            # Check cutoff
            if v <= CUTOFF_V:
                print(f"\n[CUTOFF] Voltage {v:.3f}V reached cutoff {CUTOFF_V}V")
                break

            time.sleep(1)

    except KeyboardInterrupt:
        print("\n[STOP] Discharge interrupted by user")

    finally:
        load.input_off()

    # Summary
    duration_min = (time.time() - start_time) / 60
    print(f"\n[RESULT] {c_rate}C discharge complete:")
    print(f"  Duration:      {duration_min:.1f} minutes")
    print(f"  Ah discharged: {ah_discharged:.4f} Ah")
    print(f"  Wh discharged: {wh_discharged:.4f} Wh")
    print(f"  Capacity used: {(ah_discharged/CAPACITY_AH)*100:.1f}% of rated")

    return True

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    print("=" * 60)
    print("  MULTI C-RATE DISCHARGE TEST")
    print(f"  Battery: 12S LiFePO4 | {CAPACITY_AH}Ah | Cutoff: {CUTOFF_V}V")
    print(f"  C-rates: {list(C_RATES.keys())}")
    print(f"  Rest between runs: {REST_MINUTES} min")
    print("=" * 60)

    # Safety confirmation
    print("\n⚠️  SAFETY CHECK:")
    print("  1. Battery is fully charged")
    print("  2. Load terminals are connected (+ and -)")
    print("  3. Load is powered ON")
    print("  4. Cutoff voltage set to 30V")
    ans = input("\nReady to start? (yes/no): ").strip().lower()
    if ans != 'yes':
        print("Aborted.")
        return

    # CSV setup
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_file = f"crate_test_{ts}.csv"
    print(f"\n[LOG] Saving to: {csv_file}")

    load = LoadController('/dev/ttyACM0')

    try:
        load.connect()

        with open(csv_file, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                'ts_local', 'c_rate', 'set_current_a',
                'voltage_v', 'current_a', 'power_w',
                'elapsed_s', 'ah_discharged', 'wh_discharged'
            ])
            f.flush()

            for idx, (c_rate, current_a) in enumerate(C_RATES.items()):
                print(f"\n[PLAN] Test {idx+1}/{len(C_RATES)}: {c_rate}C = {current_a}A")

                success = run_discharge(load, writer, c_rate, current_a, f)

                if not success:
                    print(f"[SKIP] Skipped {c_rate}C")
                    continue

                # Rest between runs (skip after last)
                if idx < len(C_RATES) - 1:
                    print(f"\n[INFO] Please RECHARGE the battery now!")
                    print(f"[INFO] Script will wait {REST_MINUTES} min then prompt to continue")
                    rest(REST_MINUTES, "Recovery")
                    ans = input("Battery recharged and ready? (yes/no): ").strip().lower()
                    if ans != 'yes':
                        print("[STOP] Test sequence stopped by user")
                        break

    except KeyboardInterrupt:
        print("\n[STOP] Test stopped by user")
    finally:
        load.disconnect()
        print(f"\n[DONE] Data saved to: {csv_file}")
        print(f"[DONE] Run this to analyze: python3 analyze_crate.py {csv_file}")

if __name__ == "__main__":
    main()
