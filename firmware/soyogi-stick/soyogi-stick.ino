// そよぎ（仮）センサー：M5StickS3 の値を USB で送る
//
// 1 行に 1 つの JSON を、1 秒に 20 回送る：
//   {"tilt":-12.5,"shake":4.2,"button":0,"dist":153.2}
//   tilt   … 傾き（度、-90〜90）。画面を上にして左右に倒す向き
//   shake  … 揺れ（0〜100）。振るとすぐ上がり、ゆっくり下がる
//   button … 正面のボタン（押している 1、離している 0）
//   dist   … 距離（cm）。Grove 端子に Unit Ultrasonic-I2C を差したときだけ送る
//
// 必要なもの：Arduino IDE、ボード「M5Stack」（M5StickS3 が選べる版）、ライブラリ「M5Unified」（新しい版）
// ボードの設定で「USB CDC On Boot」を Enabled にする（USB でシリアルを送るため）

#include <M5Unified.h>
#include <Wire.h>
#include <math.h>

static const uint32_t SEND_MS = 50;        // 送る間隔（20 回 / 秒）
static const uint8_t SONIC_ADDR = 0x57;    // Unit Ultrasonic-I2C（RCWL-9620）の I2C アドレス
static const uint32_t SONIC_WAIT_MS = 120; // 測り始めてから読むまで待つ時間

bool hasSonic = false;
uint32_t sonicStart = 0;
bool sonicBusy = false;
float distCm = -1;

float shake = 0;
uint32_t lastSend = 0;

bool i2cHas(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

void setup() {
  auto cfg = M5.config();
  cfg.serial_baudrate = 115200;
  M5.begin(cfg);

  // Grove 端子は、初めは電気を外に出さない設定。距離センサーなどに電気を送るため、
  // I2C を始める前に 5V の出力を入れる
  M5.Power.setExtOutput(true);
  delay(200);

  // Grove 端子（Port A）の I2C。ピンは M5Unified に聞く
  Wire.begin(M5.Ex_I2C.getSDA(), M5.Ex_I2C.getSCL(), 100000);
  hasSonic = i2cHas(SONIC_ADDR);

  M5.Display.setRotation(1);
  M5.Display.setTextSize(2);
  M5.Display.fillScreen(TFT_BLACK);
}

void updateSonic() {
  if (!hasSonic) return;
  uint32_t now = millis();
  if (!sonicBusy) {
    Wire.beginTransmission(SONIC_ADDR);
    Wire.write(0x01);  // 測り始める
    Wire.endTransmission();
    sonicStart = now;
    sonicBusy = true;
  } else if (now - sonicStart >= SONIC_WAIT_MS) {
    if (Wire.requestFrom(SONIC_ADDR, (uint8_t)3) == 3) {
      uint32_t um = ((uint32_t)Wire.read() << 16) | ((uint32_t)Wire.read() << 8) | Wire.read();  // マイクロメートル
      float cm = um / 10000.0f;
      if (cm >= 2 && cm <= 450) distCm = cm;  // 測れる範囲だけ使う
    }
    sonicBusy = false;
  }
}

void draw(float tilt, int button) {
  M5.Display.startWrite();
  M5.Display.setCursor(8, 8);
  M5.Display.setTextColor(TFT_WHITE, TFT_BLACK);
  M5.Display.printf("tilt  %4.0f  \n", tilt);
  M5.Display.setCursor(8, 36);
  M5.Display.printf("shake %4.0f  \n", shake);
  M5.Display.setCursor(8, 64);
  M5.Display.printf("btn   %4d  \n", button);
  M5.Display.setCursor(8, 92);
  if (hasSonic) M5.Display.printf("dist  %4.0f  \n", distCm);
  else M5.Display.printf("dist   --   \n");
  M5.Display.endWrite();
}

void loop() {
  M5.update();
  updateSonic();

  uint32_t now = millis();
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

  if (hasSonic && distCm > 0) {
    Serial.printf("{\"tilt\":%.1f,\"shake\":%.1f,\"button\":%d,\"dist\":%.1f}\n", tilt, shake, button, distCm);
  } else {
    Serial.printf("{\"tilt\":%.1f,\"shake\":%.1f,\"button\":%d}\n", tilt, shake, button);
  }
  draw(tilt, button);
}
