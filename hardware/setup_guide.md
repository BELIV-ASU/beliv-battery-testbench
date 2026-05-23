# Hardware Setup Guide

## Physical Connections

### Overview
```
[Battery Pack]
     |
     ├──(+/-)──→ [ENNOID BMS Slave] ──→ [ENNOID BMS Master]
     |                                          |
     |                                    (USB CDC-ACM)
     |                                          |
     |                                   [Jetson Nano]
     |                                          |
     └──(+/-)──→ [MP710259 Load] ──(USB)──────┘
                                          |
                                    [ThingSpeak Cloud]
```

### Step-by-Step Wiring

**1. Battery to BMS Slave:**
- Battery pack positive (+) → BMS Slave B+ terminal
- Battery pack negative (-) → BMS Slave B- terminal
- BMS Slave measures individual cell voltages and temperatures

**2. BMS Slave to BMS Master:**
- Connect ribbon cable between Slave and Master boards
- Master aggregates all measurements
- Master calculates pack current via shunt resistor (±0.1A)

**3. BMS Master to Jetson:**
- USB cable: BMS Master USB port → Jetson USB port
- Port appears as `/dev/ttyUSB0`
- Baud rate: 115200
- Protocol: CDC-ACM (USB serial)

**4. MP710259 to Battery:**
- Battery positive (+) → Load red terminal (right side, large knob)
- Battery negative (-) → Load black terminal (right side, large knob)
- Tighten knobs firmly — loose connections cause voltage drop errors

**5. MP710259 to Jetson:**
- USB-A to USB-B cable: Load USB-B port (rear) → Jetson USB port
- Port appears as `/dev/ttyACM0`
- Baud rate: 9600

**6. Jetson to Network:**
- Ethernet cable: Jetson → Router/Switch
- Or WiFi: connect Jetson to lab network
- SSH from laptop: `ssh jetson@<jetson-ip>`

---

## Port Verification

After connecting everything, verify ports on Jetson:

```bash
ls /dev/ttyUSB* /dev/ttyACM*
# Expected output:
# /dev/ttyACM0   ← MP710259 load
# /dev/ttyUSB0   ← ENNOID BMS
```

Give permissions:
```bash
sudo chmod 666 /dev/ttyUSB0 /dev/ttyACM0
```

Test BMS connection:
```bash
python3 -c "
import serial, struct, time
REQ = bytes([0x02,0x01,0xF7,0x9F,0xF8,0x03])
s = serial.Serial('/dev/ttyUSB0', 115200, timeout=0.3)
s.write(REQ); s.flush(); time.sleep(0.2)
buf = s.read(256)
print('BMS frame received:', len(buf), 'bytes')
print('Header match:', buf[buf.find(b\"\x02\x4A\xF7\x00\"):buf.find(b\"\x02\x4A\xF7\x00\")+4].hex())
s.close()
"
```

Test load connection:
```bash
python3 -c "
import serial, time
s = serial.Serial('/dev/ttyACM0', 9600, timeout=2)
time.sleep(1)
s.timeout = 0.1
while s.read(256): pass
s.timeout = 2
s.write(b'*IDN?\n')
time.sleep(0.5)
print('Load IDN:', s.readline().decode().strip())
s.close()
"
```

---

## Charging Setup

**Charger:** Kungber bench power supply (manual CC-CV)

Settings:
- **Voltage limit:** 43.2V (3.6V × 12 cells)
- **Current (1C):** 2.6A
- **Current (2C):** 5.2A
- Connect charger positive → Battery positive
- Connect charger negative → Battery negative
- Monitor charging with `charge_logger.py`

**Charge complete when:**
- Voltage reaches 43.2V AND
- Current drops below 0.13A (C/20 taper)

---

## Safety Checklist

Before every test:
```
□ Check all terminal connections are tight
□ Verify battery voltage is in safe range (>30V)
□ Confirm load current limit set correctly
□ Confirm load voltage limit set to 45V
□ Ensure adequate ventilation around battery
□ Never leave high-rate discharge unattended
□ Keep cutoff voltage set to 30V (2.5V/cell)
```

Emergency stop:
```bash
# Kill load immediately via serial
python3 -c "
import serial
s = serial.Serial('/dev/ttyACM0', 9600, timeout=1)
s.write(b':INP OFF\n')
print('Load OFF')
s.close()
"
```

---

## Jetson Setup

**OS:** Ubuntu 20.04 LTS (JetPack)
**Python:** 3.6 (system) or 3.8+ via conda

```bash
# Install dependencies
pip3 install pyserial requests numpy pandas matplotlib scipy

# Check Jetson stats
jtop   # install with: sudo pip3 install jetson-stats

# Recommended power mode for tests (10W)
sudo nvpmodel -m 0
```

**Auto-start on boot (optional):**
```bash
# Add to crontab for auto-logging
crontab -e
# Add: @reboot python3 /home/jetson/bms_load_logger.py --ts-key YOUR_KEY
```
