// touch_fw.ino - ESP32-S3 2-finger USB HID touchscreen driven by the laptop over UART0.
//
// Arduino IDE: Board "ESP32S3 Dev Module", USB Mode "USB-OTG (TinyUSB)",
//              USB CDC On Boot "Disabled", Upload Mode "UART0 / Hardware CDC".
//
// Serial protocol (115200 baud, one command per line, ending with "\n"):
//   PING                              -> READY
//   VERSION                           -> OK <fw> <protocol>   identity at handshake
//   RES <w> <h>                       -> OK     coordinate space used by TAP/SWIPE.
//                                               "RES 32767 32767" = raw touch units (identity mapping)
//   TAP <x> <y> [hold_ms]             -> DONE | ERR <reason>     (hold default 200, 20..5000)
//   SWIPE <x1> <y1> <x2> <y2> <ms>    -> DONE | ERR <reason>     (ms 16..10000)
//   PATH <x1> <y1> <x2> <y2> <ms> <hold_ms> -> DONE | ERR <reason>
//                                               swipe, hold the end point, lift
//                                               (ms 16..10000, hold 0..5000)
//   PINCH <x> <y> <spread> <ms>       -> DONE | ERR <reason>     (experiment)
//                                               two fingers part horizontally
//                                               (spread 10..1000, ms 16..10000)
//   HB                                -> OK      heartbeat; resets the watchdog
//   STOP                              -> DONE    release every contact now
//                                               (no-op when idle; counted repeats
//                                               stay atomic — see protocol §7)
// Other lines:
//   BOOT <name> reset=<reason>  printed once every restart; the reason comes from
//                               rtc_get_reset_reason(0) so a crash, a brownout and a
//                               deliberate recovery can be told apart. An unexpected
//                               BOOT during a session still means a reset.
//   # ...                       log lines, ignore them

#include "USB.h"
#include "USBHID.h"
#include "USBHIDKeyboard.h"
#include "esp32s3/rom/rtc.h"
#include <string.h>
#include <stdio.h>

#define FW_NAME     "touch-fw-3.4-pinch"
#define PROTO_NAME  "serial_v1"
#define MAX_FINGERS 2
// NOTE: report ID 1 belongs to the standard USBHIDKeyboard device. This
// descriptor must not define its own keyboard collection with that ID.
#define RID_TOUCH   0x02
#define RID_MAXCNT  0x03
#define RID_CONSUMER 0x04
#define COORD_MAX   32767
#define MAX_LINE    96

#define HID_FINGER \
  0x05, 0x0D, 0x09, 0x22, 0xA1, 0x02, \
  0x15, 0x00, 0x25, 0x01, 0x09, 0x42, \
  0x75, 0x01, 0x95, 0x01, 0x81, 0x02, \
  0x75, 0x07, 0x95, 0x01, 0x81, 0x03, \
  0x09, 0x51, 0x25, 0x7F, \
  0x75, 0x08, 0x95, 0x01, 0x81, 0x02, \
  0x05, 0x01, 0x09, 0x30, \
  0x55, 0x0F, 0x65, 0x11, \
  0x35, 0x00, 0x46, 0x2C, 0x01, \
  0x16, 0x00, 0x00, 0x26, 0xFF, 0x7F, \
  0x75, 0x10, 0x95, 0x01, 0x81, 0x02, \
  0x09, 0x31, 0x81, 0x02, \
  0xC0

static const uint8_t desc[] = {
  0x05, 0x0D, 0x09, 0x04, 0xA1, 0x01,
  0x85, RID_TOUCH,
  HID_FINGER,
  HID_FINGER,
  0x05, 0x0D,
  0x55, 0x00, 0x65, 0x00, 0x35, 0x00, 0x45, 0x00,
  0x15, 0x00, 0x27, 0xFF, 0xFF, 0x00, 0x00,
  0x75, 0x10, 0x95, 0x01, 0x09, 0x56, 0x81, 0x02,
  0x09, 0x54, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x01, 0x81, 0x02,
  0x85, RID_MAXCNT,
  0x09, 0x55, 0x25, MAX_FINGERS, 0x75, 0x08, 0x95, 0x01, 0xB1, 0x02,
  0xC0,

  // NOTE: keyboard lives in the standard USBHIDKeyboard device below, not in
  // this descriptor. A hand-rolled keyboard collection here (tried Dec 2026,
  // with and without the LED OUTPUT block) enumerates and binds a layout on
  // Android but delivers no key events. The proven Arduino class owns report
  // ID 1; this descriptor must not claim it.

  // Consumer control: report ID 4, one 16-bit usage. HOME = 0x223, BACK = 0x224.
  0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01,
  0x85, RID_CONSUMER,
  0x15, 0x00, 0x26, 0xFF, 0x03,
  0x19, 0x01, 0x2A, 0xFF, 0x03,
  0x75, 0x10, 0x95, 0x01, 0x81, 0x00,
  0xC0
};

typedef struct {
  uint8_t  tip, id;
  uint16_t x, y;
} __attribute__((packed)) finger_t;

typedef struct {
  finger_t f[MAX_FINGERS];
  uint16_t scan_time;
  uint8_t  contact_count;
} __attribute__((packed)) touch_report_t;

class TouchDevice : public USBHIDDevice {
public:
  USBHID hid;
  TouchDevice() { hid.addDevice(this, sizeof(desc)); }
  void begin() { hid.begin(); }
  uint16_t _onGetDescriptor(uint8_t* buffer) {
    memcpy(buffer, desc, sizeof(desc));
    return sizeof(desc);
  }
  uint16_t _onGetFeature(uint8_t report_id, uint8_t* buffer, uint16_t len) {
    if (report_id == RID_MAXCNT) { buffer[0] = MAX_FINGERS; return 1; }
    return 0;
  }
  void _onOutput(uint8_t report_id, const uint8_t* buffer, uint16_t len) {
    // Keyboard LED state (Num/Caps/Scroll/Kana/Compose). Nothing to drive on
    // this board; accept and ignore so the host never stalls on SET_REPORT.
    (void)report_id; (void)buffer; (void)len;
  }
  bool send(touch_report_t* r) {
    return hid.SendReport(RID_TOUCH, r, sizeof(*r));
  }
};

TouchDevice touch;
// Declared after `touch` so the shared HID interface keeps protocol NONE
// (composite with report IDs); the keyboard class only adds its descriptor.
USBHIDKeyboard Keyboard;
touch_report_t report;

// --- Keyboard via the proven Arduino USBHIDKeyboard ------------------------
// The class owns report ID 1 and the LED output; one press+release per call.

bool sendKeyChar(char c) {
  size_t n = Keyboard.write((uint8_t)c);
  delay(15);
  return n > 0;
}

bool sendKeySpecial(uint8_t arduinoKey) {
  // press/release return nonzero on success; propagate so a failed send
  // surfaces as ERR instead of DONE (review item #5).
  bool ok = Keyboard.press(arduinoKey) > 0;
  delay(30);
  ok = Keyboard.release(arduinoKey) > 0 && ok;
  delay(15);
  return ok;
}

bool sendConsumer(uint16_t usage) {
  uint8_t down[2] = {(uint8_t)(usage & 0xFF), (uint8_t)(usage >> 8)};
  bool ok = touch.hid.SendReport(RID_CONSUMER, down, sizeof(down));
  delay(20);
  uint8_t up[2] = {0, 0};
  ok = touch.hid.SendReport(RID_CONSUMER, up, sizeof(up)) && ok;
  delay(12);
  return ok;
}

// US-layout ASCII mapped to keyboard HID usage codes. Returns 0 for unsupported.
// Validation-only: the actual typing goes through Keyboard.write(), which owns
// shift handling. No modifier out-param — a stuck modifier must never survive
// a command, so callers releaseAll() instead.
uint8_t asciiKey(char c) {
  if (c >= 'a' && c <= 'z') return 0x04 + (c - 'a');
  if (c >= 'A' && c <= 'Z') return 0x04 + (c - 'A');
  if (c >= '1' && c <= '9') return 0x1E + (c - '1');
  if (c == '0') return 0x27;
  if (c == ' ') return 0x2C;
  if (c == '-') return 0x2D;
  if (c == '=') return 0x2E;
  if (c == ',') return 0x36;
  if (c == '.') return 0x37;
  return 0;
}

// Send the current report. A send can fail when the USB endpoint is busy, so retry
// a few times. Returns true if the report went out.
bool sendReport(int tries = 5) {
  report.scan_time = (uint16_t)(millis() * 10);
  bool ok = false;
  for (int i = 0; i < tries && !ok; i++) {
    ok = touch.send(&report);
    if (!ok) delay(2);
  }
  delay(8);
  return ok;
}

// The watchdog can only trust the tip bits: contact_count is derived here,
// never stored, so an idle board always reports zero contacts.
void setContactCountFromTips() {
  report.contact_count = (report.f[0].tip ? 1 : 0) + (report.f[1].tip ? 1 : 0);
}

// True while a finger is really down.
bool contactsDown() {
  return report.f[0].tip || report.f[1].tip;
}

// Set when the last lift-off was not confirmed on the wire. Cleared by the
// next confirmed lift, a STOP, or a boot-time release.
bool liftUnconfirmed = false;

// Lift with confirmation. Returns false when even the hard lift retries fail;
// only then does the watchdog treat the contact as possibly stuck.
bool liftWithRetry(int tries = 25) {
  report.f[0].tip = 0;
  report.f[1].tip = 0;
  bool ok = sendReport(tries);
  setContactCountFromTips();
  return ok;
}

// Release everything now. Returns false when the release itself could not be
// confirmed on the wire.
bool releaseAllContacts() {
  memset(&report, 0, sizeof(report));
  bool ok = sendReport(5);
  Keyboard.releaseAll();
  if (ok) liftUnconfirmed = false;
  return ok;
}

void setFinger(uint8_t slot, bool down, uint16_t x, uint16_t y) {
  report.f[slot].tip = down;
  report.f[slot].id  = slot + 1;
  report.f[slot].x   = x;
  report.f[slot].y   = y;
  // contact_count must follow the tips exactly, or the watchdog reads a
  // stuck finger that is not there.
  setContactCountFromTips();
}

// Touch and hold at a point. Returns false if the touch-down could not be sent.
// The lift-off is always attempted (hard) so a finger is never left down.
bool press(const char* name, uint16_t x, uint16_t y, int holdMs) {
  Serial0.printf("# %s x=%u y=%u\n", name, x, y);
  memset(&report, 0, sizeof(report));
  // setFinger derives contact_count from the tips; never store it directly.
  setFinger(0, true, x, y);
  bool ok = true;
  for (int t = 0; t < holdMs; t += 20) {
    if (!sendReport()) { ok = false; break; }
    delay(12);
  }
  // Lift at the last position; only an unconfirmed lift arms the watchdog.
  if (!liftWithRetry(25)) { ok = false; liftUnconfirmed = true; }
  return ok;
}

// Straight-line swipe. Returns false if a report could not be sent.
// The lift-off is always attempted (hard) so a finger is never left down.
bool swipe(const char* name, uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2, int ms) {
  Serial0.printf("# %s\n", name);
  int steps = ms / 8;
  if (steps < 1) steps = 1;                // ms < 8 used to divide by zero (= chip reset)
  memset(&report, 0, sizeof(report));
  // setFinger derives contact_count from the tips; never store it directly.
  bool ok = true;
  for (int i = 0; i <= steps; i++) {
    setFinger(0, true,
              x1 + (int32_t)(x2 - x1) * i / steps,
              y1 + (int32_t)(y2 - y1) * i / steps);
    if (!sendReport()) { ok = false; break; }
  }
  // Lift at the last position; only an unconfirmed lift arms the watchdog.
  if (!liftWithRetry(25)) { ok = false; liftUnconfirmed = true; }
  return ok;
}

// Swipe, then hold the end point before lifting (recents-style gestures).
// The lift-off is always attempted (hard) so a finger is never left down.
bool swipeHold(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2, int ms, int holdMs) {
  Serial0.printf("# PATH x1=%u y1=%u x2=%u y2=%u ms=%d hold=%d\n", x1, y1, x2, y2, ms, holdMs);
  int steps = ms / 8;
  if (steps < 1) steps = 1;
  memset(&report, 0, sizeof(report));
  report.contact_count = 1;
  bool ok = true;
  for (int i = 0; i <= steps; i++) {
    setFinger(0, true,
              x1 + (int32_t)(x2 - x1) * i / steps,
              y1 + (int32_t)(y2 - y1) * i / steps);
    if (!sendReport()) { ok = false; break; }
  }
  for (int t = 0; ok && t < holdMs; t += 20) {
    setFinger(0, true, x2, y2);
    if (!sendReport()) { ok = false; break; }
    delay(12);
  }
  // Lift at the last position; only an unconfirmed lift arms the watchdog.
  if (!liftWithRetry(25)) { ok = false; liftUnconfirmed = true; }
  return ok;
}

// Pinch-zoom out: two fingers start together at the center and move apart
// horizontally by <spread> each side over <ms>, then lift together.
// The lift-off is always attempted (hard) so no finger is ever left down.
bool pinch(const char* name, uint16_t x, uint16_t y, uint16_t spread, int ms) {
  Serial0.printf("# %s x=%u y=%u spread=%u\n", name, x, y, spread);
  int steps = ms / 8;
  if (steps < 1) steps = 1;
  memset(&report, 0, sizeof(report));
  bool ok = true;
  for (int i = 0; i <= steps; i++) {
    int32_t d = (int32_t)spread * i / steps;
    // Finger IDs stay constant through the gesture (slot+1), or the host
    // sees two taps instead of one pinch.
    setFinger(0, true, x - d, y);
    setFinger(1, true, x + d, y);
    if (!sendReport()) { ok = false; break; }
  }
  // Lift at the last positions; only an unconfirmed lift arms the watchdog.
  if (!liftWithRetry(25)) { ok = false; liftUnconfirmed = true; }
  return ok;
}

// ---------- Screen mapping & command handling ----------
uint16_t screenW = 720;    // defaults for a 720x1480 phone; overridden by RES from the laptop
uint16_t screenH = 1480;
String cmdBuffer = "";
bool cmdOverflow = false;

static uint16_t clampCoord(int64_t v) {
  return v < 0 ? 0 : (v > COORD_MAX ? COORD_MAX : (uint16_t)v);
}
uint16_t mapX(int x) { return clampCoord((int64_t)x * COORD_MAX / screenW); }
uint16_t mapY(int y) { return clampCoord((int64_t)y * COORD_MAX / screenH); }

bool inRange(int x, int y) {
  return x >= 0 && y >= 0 && x <= (int)screenW && y <= (int)screenH;
}

// Compact tokens for rtc_get_reset_reason(0); the full list is in the vendor
// example libraries/ESP32/examples/ResetReason. Keeping them short makes the
// BOOT line easy to parse in host logs.
static const char* resetReasonToken(int reason) {
  switch (reason) {
    case 1:  return "POWERON";        // Vbat power-on reset
    case 3:  return "SW";             // software reset, digital core
    case 4:  return "OWDT";           // legacy watchdog
    case 5:  return "DEEPSLEEP";
    case 6:  return "SDIO";
    case 7:  return "TG0WDT";
    case 8:  return "TG1WDT";
    case 9:  return "RTCWDT";
    case 10: return "INTRUSION";
    case 11: return "TGWDT_CPU";
    case 12: return "SW_CPU";         // software reset, CPU core (upload/recovery)
    case 13: return "RTCWDT_CPU";
    case 14: return "EXT_CPU";
    case 15: return "BROWNOUT";       // VDD unstable
    case 16: return "RTCWDT_RTC";
    default: return "UNKNOWN";
  }
}

// Watchdog: last serial line seen (any command). If the link goes quiet
// while a contact is still down (dead host mid-gesture, missed lift), the
// board releases everything itself instead of leaving a stuck finger.
unsigned long lastCmdMs = 0;
const unsigned long WATCHDOG_SILENCE_MS = 1500;

void processCommand(const char* c) {
  Serial0.printf("# RECV: %s\n", c);
  lastCmdMs = millis();

  // Heartbeat: the host proves it is alive; also resets the watchdog.
  if (strcmp(c, "HB") == 0) {
    Serial0.println("OK");
    return;
  }

  // STOP: release every contact now, then answer. Idle-safe (no-op when
  // nothing is down). Counted KEY/TEXT repeats stay atomic by design: the
  // lockstep host cannot have a second command in flight, so there is no
  // mid-gesture preemption in v1 — see protocol §7.
  if (strcmp(c, "STOP") == 0) {
    releaseAllContacts();
    Serial0.println("DONE");
    return;
  }

  // Handshake: laptop sends PING, we answer READY
  if (strcmp(c, "PING") == 0) {
    Serial0.println("READY");
    return;
  }

  if (strcmp(c, "VERSION") == 0) {
    Serial0.printf("OK %s %s\n", FW_NAME, PROTO_NAME);
    return;
  }

  // KEY <NAME> [count]: count defaults to 1, valid 1..32. One line, one
  // reply; the repeats execute atomically on the board. A non-integer second
  // field fails the %d conversion, and anything past the parsed command fails
  // the end check, so trailing garbage cannot smuggle a count.
  char keyName[16];
  int keyCount = 1, keyEnd = -1;
  int keyFields = (strncmp(c, "KEY ", 4) == 0)
      ? sscanf(c + 4, "%15s %d %n", keyName, &keyCount, &keyEnd)
      : -1;
  bool keyExact = keyFields == 2   ? c[4 + keyEnd] == '\0'
                : keyFields == 1   ? c[4 + strlen(keyName)] == '\0'
                                   : false;
  if (keyExact) {
    bool hasCount = (keyFields == 2);
    if (hasCount && (keyCount < 1 || keyCount > 32)) {
      Serial0.println("ERR out of range");
      return;
    }
    bool ok = true;
    if (strcmp(keyName, "HOME") == 0) {
      for (int i = 0; i < keyCount && ok; i++) ok = sendConsumer(0x223);
    } else if (strcmp(keyName, "BACK") == 0) {
      for (int i = 0; i < keyCount && ok; i++) ok = sendConsumer(0x224);
    } else if (strcmp(keyName, "ENTER") == 0) {
      for (int i = 0; i < keyCount && ok; i++) ok = sendKeySpecial(KEY_RETURN);
    } else if (strcmp(keyName, "DEL") == 0) {
      for (int i = 0; i < keyCount && ok; i++) ok = sendKeySpecial(KEY_BACKSPACE);
    } else { Serial0.println("ERR unknown key"); return; }
    // Never leave a modifier or key stuck if a repeat failed mid-loop.
    Keyboard.releaseAll();
    Serial0.println(ok ? "DONE" : "ERR usb send failed");
    return;
  }

  // Parse the rest of the line, not %s: the payload may contain spaces.
  // MAX_LINE bounds the line to 96 chars, so c + 5 holds at most 91 payload
  // chars — no extra buffer is needed. asciiKey already maps ' ' to 0x2C.
  if (strncmp(c, "TEXT ", 5) == 0) {
    const char* p = c + 5;
    if (*p == '\0') { Serial0.println("ERR bad text"); return; }
    // Validate against the host contract charset first; Keyboard.write would
    // silently drop unmapped chars. asciiKey is the shared table.
    for (const char* q = p; *q; q++) {
      if (asciiKey((unsigned char)*q) == 0) {
        Serial0.println("ERR bad text");
        return;
      }
    }
    bool ok = true;
    for (; *p; p++) {
      if (!sendKeyChar(*p)) ok = false;
    }
    // Never leave a modifier stuck if a character failed mid-string.
    Keyboard.releaseAll();
    Serial0.println(ok ? "DONE" : "ERR usb send failed");
    return;
  }

  int w, h, x1, y1, x2, y2, ms, hold, end = -1;

  // Strict shapes: trailing garbage falls through to ERR unknown command.
  if (sscanf(c, "RES %d %d %n", &w, &h, &end) == 2 && c[end] == '\0') {
    if (w < 1 || h < 1 || w > 65535 || h > 65535) {
      Serial0.println("ERR bad resolution");
      return;
    }
    screenW = w;
    screenH = h;
    Serial0.println("OK");
    return;
  }

  if (sscanf(c, "SWIPE %d %d %d %d %d %n", &x1, &y1, &x2, &y2, &ms, &end) == 5 && c[end] == '\0') {
    if (!inRange(x1, y1) || !inRange(x2, y2) || ms < 16 || ms > 10000) {
      Serial0.println("ERR out of range");
      return;
    }
    bool ok = swipe("LAPTOP SWIPE", mapX(x1), mapY(y1), mapX(x2), mapY(y2), ms);
    Serial0.println(ok ? "DONE" : "ERR usb send failed");
    return;
  }

  int holdMs;
  if (sscanf(c, "PATH %d %d %d %d %d %d %n", &x1, &y1, &x2, &y2, &ms, &holdMs, &end) == 6 && c[end] == '\0') {
    if (!inRange(x1, y1) || !inRange(x2, y2) || ms < 16 || ms > 10000 || holdMs < 0 || holdMs > 5000) {
      Serial0.println("ERR out of range");
      return;
    }
    bool ok = swipeHold(mapX(x1), mapY(y1), mapX(x2), mapY(y2), ms, holdMs);
    Serial0.println(ok ? "DONE" : "ERR usb send failed");
    return;
  }

  int spread;
  if (sscanf(c, "PINCH %d %d %d %d %n", &x1, &y1, &spread, &ms, &end) == 4 && c[end] == '\0') {
    if (!inRange(x1, y1) || spread < 10 || spread > 1000 || ms < 16 || ms > 10000) {
      Serial0.println("ERR out of range");
      return;
    }
    // Endpoints must stay on screen too, or a finger walks off the digitizer.
    if (!inRange(x1 - spread, y1) || !inRange(x1 + spread, y1)) {
      Serial0.println("ERR out of range");
      return;
    }
    bool ok = pinch("LAPTOP PINCH", mapX(x1), mapY(y1), mapX(spread), ms);
    Serial0.println(ok ? "DONE" : "ERR usb send failed");
    return;
  }

  // TAP takes 2 or 3 ints; each shape is end-anchored separately since the
  // trailing %n only runs when its preceding conversion succeeds.
  int e1 = -1, e2 = -1;
  int n = sscanf(c, "TAP %d %d%n %d %n", &x1, &y1, &e1, &hold, &e2);
  if ((n == 3 && c[e2] == '\0') || (n == 2 && c[e1] == '\0')) {
    if (n < 3) hold = 200;
    if (!inRange(x1, y1) || hold < 20 || hold > 5000) {
      Serial0.println("ERR out of range");
      return;
    }
    bool ok = press("LAPTOP TAP", mapX(x1), mapY(y1), hold);
    Serial0.println(ok ? "DONE" : "ERR usb send failed");
    return;
  }

  Serial0.println("ERR unknown command");
}

void setup() {
  Serial0.begin(115200);
  Serial0.printf("BOOT %s reset=%s\n", FW_NAME, resetReasonToken(rtc_get_reset_reason(0)));
  touch.begin();
  Keyboard.begin();
  USB.productName("Test Touch");
  USB.begin();
  delay(3000);             // give the phone time to enumerate the HID device
  // Never boot with a stuck finger: a reset mid-gesture orphans the contact.
  releaseAllContacts();
}

void loop() {
  // Watchdog: silence plus a down contact (or an unconfirmed lift) means the
  // other end may be gone. A confirmed lift clears liftUnconfirmed, so an
  // idle board never logs here — a line always means something was released.
  if (millis() - lastCmdMs > WATCHDOG_SILENCE_MS &&
      (contactsDown() || liftUnconfirmed)) {
    bool ok = releaseAllContacts();
    Serial0.println(ok ? "# WDOG release" : "# WDOG release failed");
    lastCmdMs = millis();
  }
  while (Serial0.available()) {
    char c = Serial0.read();
    if (c == '\n') {
      if (cmdOverflow) {
        Serial0.println("ERR line too long");
      } else if (cmdBuffer.length() > 0) {
        processCommand(cmdBuffer.c_str());
      }
      cmdBuffer = "";
      cmdOverflow = false;
    } else if (c != '\r') {
      if (cmdBuffer.length() < MAX_LINE) cmdBuffer += c;
      else cmdOverflow = true;
    }
  }
}
