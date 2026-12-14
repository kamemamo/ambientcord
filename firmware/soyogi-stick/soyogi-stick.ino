// そよぎ（仮）センサー：M5StickS3 の値と、Grove 端子のユニットの値を USB で送る
//
// 1 行に 1 つの JSON を、1 秒に 20 回送る：
//   {"tilt":-12.5,"shake":4.2,"button":0,"dist":153.2,"lux":320,"temp":22.4,"humid":48,"press":1008.6,"batt":87,"usb":1}
//   tilt   … 傾き（度、-90〜90）。画面を上にして左右に倒す向き
//   shake  … 揺れ（0〜100）。振るとすぐ上がり、ゆっくり下がる
//   button … 正面のボタン（押している 1、離している 0）
//   dist   … 距離（cm）。Unit ToF4M か Unit Ultrasonic-I2C があるときだけ
//   lux    … 照度（lx）。Unit DLight があるときだけ
//   temp   … 温度（°C）、humid … 湿度（%）、press … 気圧（hPa）。Unit ENV-III があるときだけ
//   batt   … 電池の残り（%）、usb … USB から電気が来ていれば 1
//
// ユニットは Grove 端子に 1 つ差すか、Unit PaHub v2.1 につないで同時に使う。
// 差した順や PaHub のどの口かは問わない。あとから差しても、5 秒以内に見つける。
// PaHub と ENV-III を一緒に使うときは、PaHub の DIP スイッチでアドレスを 0x70 以外にする
// （ENV-III の気圧センサーも 0x70 を使うため）。
//
// 必要なもの：Arduino IDE、ボード「M5Stack」（M5StickS3 が選べる版）、
//   ライブラリ「M5Unified」「M5Unit-ENV」、Unit ToF4M を使うときは「VL53L1X」（Pololu）
// ボードの設定で「USB CDC On Boot」を Enabled にする（USB でシリアルを送るため）
//
// 正面のボタン（A）はそよぎ（仮）の「ボタン」。横のボタン（B）で画面を消す・つける（電池を長持ちさせる）。

#include <M5Unified.h>
#include <M5UnitENV.h>
#include <Wire.h>
#include <math.h>
#if __has_include(<VL53L1X.h>)
#include <VL53L1X.h>
#define HAS_TOF_LIB 1
#else
#define HAS_TOF_LIB 0
#endif

static const uint32_t SEND_MS = 50;          // 送る間隔（20 回 / 秒）
static const uint32_t DRAW_MS = 250;         // 画面を描き直す間隔
static const uint32_t SCAN_MS = 5000;        // 見つかっていないユニットを探し直す間隔
static const uint32_t SLOW_MS = 1000;        // 温度・湿度・気圧を読む間隔（ゆっくり変わるもの）
static const uint32_t POWER_MS = 2000;       // 電池と USB を調べる間隔

static const uint8_t ADDR_DLIGHT = 0x23;     // Unit DLight（BH1750）
static const uint8_t ADDR_TOF = 0x29;        // Unit ToF4M（VL53L1X）
static const uint8_t ADDR_SHT = 0x44;        // Unit ENV-III の温度・湿度（SHT30）
static const uint8_t ADDR_QMP = 0x70;        // Unit ENV-III の気圧（QMP6988）
static const uint8_t ADDR_SONIC = 0x57;      // Unit Ultrasonic-I2C（RCWL-9620）
static const uint8_t QMP_CHIP_ID = 0x5C;

// 見つかったユニット
uint8_t hubAddr = 0;          // PaHub のアドレス（0 はなし）
bool hubClash = false;        // PaHub が 0x70 のまま（ENV-III の気圧と重なる）
bool hasDLight = false, hasTof = false, hasSht = false, hasQmp = false, hasSonic = false;
uint8_t failDLight = 0, failTof = 0, failSht = 0, failQmp = 0, failSonic = 0;

SHT3X sht;
QMP6988 qmp;
#if HAS_TOF_LIB
VL53L1X tof;
#endif

// 値（-1 や NAN はまだ取れていない）
float lux = -1, tempC = NAN, humid = NAN, pressHpa = NAN;
float tofCm = -1, sonicCm = -1;
float shake = 0;
int batt = -1;
bool usbPower = true;

// 画面
bool screenOn = true;
uint8_t brightNow = 0;

uint32_t lastSend = 0, lastDraw = 0, lastScan = 0, lastSlow = 0, lastPower = 0, lastLux = 0;
uint32_t sonicStart = 0;
bool sonicBusy = false;

/* ---------- I2C の小さな道具 ---------- */
bool i2cHas(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}
bool i2cReadReg(uint8_t addr, uint8_t reg, uint8_t* out) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(addr, (uint8_t)1) != 1) return false;
  *out = Wire.read();
  return true;
}
// 何回か続けて読めなかったら、外れたと考える（抜いたユニットを探し直せるように）
bool failed(uint8_t& count) { return ++count >= 5; }

/* ---------- PaHub ---------- */
// 0x70〜0x77 で答えるものを探す。0x70 で気圧センサーの ID を返すものは ENV-III なので、PaHub ではない。
// 見つかったら 6 つの口を全部開く。ユニットのアドレスが重ならないので、全部を 1 本の線のように使える。
void findHub() {
  if (hubAddr && i2cHas(hubAddr)) return;
  hubAddr = 0;
  hubClash = false;
  for (uint8_t a = 0x71; a <= 0x77; a++) {
    if (i2cHas(a)) { hubAddr = a; break; }
  }
  if (!hubAddr && i2cHas(0x70)) {
    uint8_t id = 0;
    if (!(i2cReadReg(0x70, 0xD1, &id) && id == QMP_CHIP_ID)) { hubAddr = 0x70; hubClash = true; }
  }
  if (!hubAddr) return;
  Wire.beginTransmission(hubAddr);
  Wire.write(0x3F);  // 口 0〜5 を全部開く
  Wire.endTransmission();
  delay(5);
}

/* ---------- 見つける ---------- */
void scanUnits() {
  findHub();

  if (!hasDLight && i2cHas(ADDR_DLIGHT)) {
    Wire.beginTransmission(ADDR_DLIGHT);
    Wire.write(0x01);  // 電源を入れる
    Wire.endTransmission();
    Wire.beginTransmission(ADDR_DLIGHT);
    Wire.write(0x10);  // 1 lx 刻みで測り続ける（120 ms ごと）
    hasDLight = Wire.endTransmission() == 0;
    failDLight = 0;
    lastLux = millis();
  }

#if HAS_TOF_LIB
  if (!hasTof && i2cHas(ADDR_TOF)) {
    tof.setBus(&Wire);
    tof.setTimeout(100);
    if (tof.init()) {
      tof.setDistanceMode(VL53L1X::Long);       // 4 m まで
      tof.setMeasurementTimingBudget(50000);    // 1 回 50 ms
      tof.startContinuous(50);
      hasTof = true;
      failTof = 0;
    }
  }
#endif

  if (!hasSht && i2cHas(ADDR_SHT)) {
    hasSht = sht.begin(&Wire, ADDR_SHT, M5.Ex_I2C.getSDA(), M5.Ex_I2C.getSCL(), 100000U);
    failSht = 0;
  }

  // PaHub が 0x70 のままだと、気圧センサーと区別できないので使わない
  if (!hasQmp && !hubClash && i2cHas(ADDR_QMP)) {
    uint8_t id = 0;
    if (i2cReadReg(ADDR_QMP, 0xD1, &id) && id == QMP_CHIP_ID) {
      hasQmp = qmp.begin(&Wire, ADDR_QMP, M5.Ex_I2C.getSDA(), M5.Ex_I2C.getSCL(), 100000U);
      failQmp = 0;
    }
  }

  if (!hasSonic && i2cHas(ADDR_SONIC)) { hasSonic = true; failSonic = 0; sonicBusy = false; }
}

/* ---------- 読む ---------- */
void readDLight(uint32_t now) {
  if (!hasDLight || now - lastLux < 200) return;
  lastLux = now;
  if (Wire.requestFrom(ADDR_DLIGHT, (uint8_t)2) == 2) {
    uint16_t raw = ((uint16_t)Wire.read() << 8) | Wire.read();
    lux = raw / 1.2f;
    failDLight = 0;
  } else if (failed(failDLight)) { hasDLight = false; lux = -1; }
}

void readTof() {
#if HAS_TOF_LIB
  if (!hasTof || !tof.dataReady()) return;
  uint16_t mm = tof.read(false);
  if (tof.timeoutOccurred()) { if (failed(failTof)) { hasTof = false; tofCm = -1; } return; }
  failTof = 0;
  if (tof.ranging_data.range_status == VL53L1X::RangeValid && mm >= 20) tofCm = mm / 10.0f;
  else tofCm = 400;  // 何も返ってこない（遠い）
#endif
}

void readSlow(uint32_t now) {
  if (now - lastSlow < SLOW_MS) return;
  lastSlow = now;
  if (hasSht) {
    if (sht.update()) { tempC = sht.cTemp; humid = sht.humidity; failSht = 0; }
    else if (failed(failSht)) { hasSht = false; tempC = humid = NAN; }
  }
  if (hasQmp) {
    if (i2cHas(ADDR_QMP)) {
      qmp.update();
      float p = qmp.pressure / 100.0f;   // Pa → hPa
      if (p > 800 && p < 1100) pressHpa = p;
      failQmp = 0;
    } else if (failed(failQmp)) { hasQmp = false; pressHpa = NAN; }
  }
}

void readSonic(uint32_t now) {
  if (!hasSonic) return;
  if (!sonicBusy) {
    Wire.beginTransmission(ADDR_SONIC);
    Wire.write(0x01);  // 測り始める
    if (Wire.endTransmission() != 0) { if (failed(failSonic)) { hasSonic = false; sonicCm = -1; } return; }
    sonicStart = now;
    sonicBusy = true;
  } else if (now - sonicStart >= 120) {
    if (Wire.requestFrom(ADDR_SONIC, (uint8_t)3) == 3) {
      uint32_t um = ((uint32_t)Wire.read() << 16) | ((uint32_t)Wire.read() << 8) | Wire.read();  // マイクロメートル
      float cm = um / 10000.0f;
      if (cm >= 2 && cm <= 450) sonicCm = cm;
      failSonic = 0;
    } else if (failed(failSonic)) { hasSonic = false; sonicCm = -1; }
    sonicBusy = false;
  }
}

/* ---------- 電源 ---------- */
// USB から電気が来ているときは明るく、電池だけのときは暗くする。横のボタンで画面を消せる。
void setBright() {
  uint8_t b = !screenOn ? 0 : (usbPower ? 96 : 40);
  if (b == brightNow) return;
  brightNow = b;
  if (b == 0) M5.Display.sleep(); else { M5.Display.wakeup(); M5.Display.setBrightness(b); }
}

void readPower(uint32_t now) {
  if (lastPower && now - lastPower < POWER_MS) return;
  lastPower = now;
  int32_t level = M5.Power.getBatteryLevel();
  batt = (level >= 0 && level <= 100) ? (int)level : -1;
  int16_t vbus = M5.Power.getVBUSVoltage();   // 測れないときは負の値
  if (vbus >= 0) usbPower = vbus > 4000;
  else usbPower = M5.Power.isCharging() == m5::Power_Class::is_charging;
  // Grove 端子の 5V が切れていたら入れ直す（ユニットに電気を送るため）
  if (!M5.Power.getExtOutput()) M5.Power.setExtOutput(true);
  setBright();
}

/* ---------- 画面 ---------- */
void line(int y, const char* fmt, ...) {
  char buf[48];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  M5.Display.setCursor(4, y);
  M5.Display.printf("%-28s", buf);
}

void draw(float tilt, int button) {
  if (!screenOn) return;
  float dist = hasTof ? tofCm : (hasSonic ? sonicCm : -1);
  M5.Display.startWrite();
  M5.Display.setTextColor(TFT_WHITE, TFT_BLACK);
  line(2, "tilt %4.0f  shake %3.0f  btn %d", tilt, shake, button);
  if (dist > 0) line(20, "dist  %5.0f cm %s", dist, hasTof ? "(ToF)" : "(sonic)");
#if !HAS_TOF_LIB
  else if (i2cHas(ADDR_TOF)) line(20, "dist   -- (ToF: VL53L1X lib)");
#endif
  else line(20, "dist   --");
  if (hasDLight && lux >= 0) line(38, "lux   %5.0f lx", lux);
  else line(38, "lux    --");
  if (hasSht && !isnan(tempC)) line(56, "temp  %4.1f C  hum %3.0f %%", tempC, humid);
  else line(56, "temp   --");
  if (hasQmp && !isnan(pressHpa)) line(74, "press %6.1f hPa", pressHpa);
  else line(74, hubClash ? "press  -- (PaHub 0x70)" : "press  --");
  M5.Display.setTextColor(hubClash ? TFT_ORANGE : TFT_DARKGREY, TFT_BLACK);
  if (hubAddr) line(96, "PaHub 0x%02X%s", hubAddr, hubClash ? " -> DIP!" : "");
  else line(96, "PaHub --");
  M5.Display.setTextColor(batt >= 0 && batt < 15 && !usbPower ? TFT_RED : TFT_DARKGREY, TFT_BLACK);
  if (batt >= 0) line(114, "batt %3d %%  %s", batt, usbPower ? "USB" : "battery");
  else line(114, "batt --  %s", usbPower ? "USB" : "battery");
  M5.Display.endWrite();
}

/* ---------- 起動 ---------- */
void setup() {
  auto cfg = M5.config();
  cfg.serial_baudrate = 115200;
  M5.begin(cfg);

  // Grove 端子は、初めは電気を外に出さない設定。ユニットに電気を送るため、5V の出力を入れる。
  // ユニットが起き上がるまで少し待ってから探す。
  M5.Power.setExtOutput(true);
  delay(300);

  // Grove 端子（Port A）の I2C。ピンは M5Unified に聞く
  Wire.begin(M5.Ex_I2C.getSDA(), M5.Ex_I2C.getSCL(), 100000);

  M5.Display.setRotation(1);
  M5.Display.setFont(&fonts::Font2);
  M5.Display.fillScreen(TFT_BLACK);

  readPower(millis());
  scanUnits();
  lastScan = millis();
}

void loop() {
  M5.update();
  uint32_t now = millis();

  if (M5.BtnB.wasPressed()) {   // 横のボタン：画面を消す・つける
    screenOn = !screenOn;
    if (screenOn) M5.Display.fillScreen(TFT_BLACK);
    setBright();
  }

  if (now - lastScan >= SCAN_MS) {   // 抜き差しに追いつく
    lastScan = now;
    scanUnits();
  }
  readPower(now);
  readDLight(now);
  readTof();
  readSonic(now);
  readSlow(now);

  if (now - lastSend < SEND_MS) { delay(2); return; }
  lastSend = now;

  // 傾き：重力の向きから、左右に倒した角度を求める
  // 画面を上にして文字が読める向きで、右の端を下げるとプラス（実機で確かめた向き）
  float ax = 0, ay = 0, az = 0, gx = 0, gy = 0, gz = 0;
  if (M5.Imu.update()) {
    auto d = M5.Imu.getImuData();
    ax = d.accel.x; ay = d.accel.y; az = d.accel.z;
    gx = d.gyro.x; gy = d.gyro.y; gz = d.gyro.z;
  }
  float tilt = -atan2f(ax, sqrtf(ay * ay + az * az)) * 180.0f / (float)M_PI;

  // 揺れ：回る速さ（度/秒）の大きさ。振るとすぐ上がり、止めるとゆっくり下がる
  float g = sqrtf(gx * gx + gy * gy + gz * gz);
  float target = fminf(100.0f, g / 4.0f);
  shake += (target - shake) * (target > shake ? 0.6f : 0.08f);

  int button = M5.BtnA.isPressed() ? 1 : 0;

  // 取れている値だけを送る
  char buf[200];
  int n = snprintf(buf, sizeof(buf), "{\"tilt\":%.1f,\"shake\":%.1f,\"button\":%d", tilt, shake, button);
  float dist = hasTof ? tofCm : (hasSonic ? sonicCm : -1);
  if (dist > 0) n += snprintf(buf + n, sizeof(buf) - n, ",\"dist\":%.1f", dist);
  if (hasDLight && lux >= 0) n += snprintf(buf + n, sizeof(buf) - n, ",\"lux\":%.0f", lux);
  if (hasSht && !isnan(tempC)) n += snprintf(buf + n, sizeof(buf) - n, ",\"temp\":%.1f,\"humid\":%.0f", tempC, humid);
  if (hasQmp && !isnan(pressHpa)) n += snprintf(buf + n, sizeof(buf) - n, ",\"press\":%.1f", pressHpa);
  if (batt >= 0) n += snprintf(buf + n, sizeof(buf) - n, ",\"batt\":%d", batt);
  snprintf(buf + n, sizeof(buf) - n, ",\"usb\":%d}", usbPower ? 1 : 0);
  Serial.println(buf);

  if (now - lastDraw >= DRAW_MS) {
    lastDraw = now;
    draw(tilt, button);
  }
}
