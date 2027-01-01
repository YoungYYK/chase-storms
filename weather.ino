#include <Wire.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_BMP3XX.h>
#include <Adafruit_SHT31.h>
#include <WiFi.h>
#include <HTTPClient.h>

// ========== WiFi 和服务器设置 ==========
const char* ssid = "你的WiFi名称";                  // 你的 WiFi 名称
const char* password = "你的WiFi密码";              // 你的 WiFi 密码
const char* serverUrl = "http://192.168.1.114:4000/data";  // 你的服务器地址

// ========== LED 引脚定义 ==========
const int redPin = 15;    // 红灯 GPIO15
const int whitePin = 5;   // 白灯 GPIO5

Adafruit_BMP3XX bmp;
Adafruit_SHT31 sht31;

int failCount = 0;   // 连续失败计数器

// ---------- LED 控制函数 ----------
void flashWhite(int duration = 200) {
  // 白灯闪一下，期间红灯熄灭
  digitalWrite(redPin, LOW);    // 灭红灯
  digitalWrite(whitePin, HIGH); // 亮白灯
  delay(duration);
  digitalWrite(whitePin, LOW);  // 灭白灯
  digitalWrite(redPin, HIGH);   // 恢复红灯常亮
}

void setup() {
  Serial.begin(115200);
  
  // ----- 初始化 LED -----
  pinMode(redPin, OUTPUT);
  pinMode(whitePin, OUTPUT);
  digitalWrite(redPin, HIGH);   // 红灯常亮（表示系统运行）
  digitalWrite(whitePin, LOW);  // 白灯熄灭

  // ----- 初始化传感器 -----
  if (!bmp.begin_I2C(0x77)) {
    Serial.println("BMP388 初始化失败！");
    while (1) delay(10);
  }
  if (!sht31.begin(0x44)) {
    Serial.println("SHT3x 初始化失败！");
    while (1) delay(10);
  }

  // ----- 连接 WiFi -----
  WiFi.begin(ssid, password);
  Serial.print("正在连接 WiFi");
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.println("\nWiFi 已连接！");
  Serial.print("ESP32 IP 地址: ");
  Serial.println(WiFi.localIP());
  
  failCount = 0;
}

void loop() {
  // ----- 读取传感器数据 -----
  if (!bmp.performReading()) {
    Serial.println("BMP388 读取失败");
    delay(5000);
    return;
  }
  float temp_bmp = bmp.temperature;
  float pressure = bmp.pressure / 100.0;  // hPa
  
  float temp_sht = sht31.readTemperature();
  float humidity = sht31.readHumidity();

  if (!isfinite(temp_bmp) || !isfinite(pressure) || !isfinite(temp_sht) || !isfinite(humidity)) {
    Serial.println("传感器读数异常，跳过本次发送");
    delay(5000);
    return;
  }

  // 构造 JSON
  String jsonData = "{";
  jsonData += "\"temp_bmp\":" + String(temp_bmp) + ",";
  jsonData += "\"pressure\":" + String(pressure) + ",";
  jsonData += "\"temp_sht\":" + String(temp_sht) + ",";
  jsonData += "\"humidity\":" + String(humidity);
  jsonData += "}";

  // ----- 发送数据（带失败计数和自动重启）-----
  if (WiFi.status() == WL_CONNECTED) {
    HTTPClient http;
    http.begin(serverUrl);
    http.addHeader("Content-Type", "application/json");
    
    int httpResponseCode = http.POST(jsonData);
    
    if (httpResponseCode >= 200 && httpResponseCode < 300) {
      Serial.print("数据发送成功，响应码: ");
      Serial.println(httpResponseCode);
      Serial.println("发送的数据: " + jsonData);
      failCount = 0;   // 成功则清零

      // ===== 发送成功后闪烁白灯 =====
      flashWhite(250);   // 白灯亮200ms，期间红灯熄灭

    } else {
      Serial.print("数据发送失败，错误码: ");
      Serial.println(httpResponseCode);
      failCount++;
      Serial.print("连续失败次数: ");
      Serial.println(failCount);
      // 失败时不闪白灯，红灯保持常亮（已常亮）
    }
    http.end();
  } else {
    Serial.println("WiFi 已断开，强制重新连接...");
    WiFi.disconnect();
    WiFi.begin(ssid, password);
    failCount++;
    Serial.print("连续失败次数: ");
    Serial.println(failCount);
  }

  // ----- 连续失败达到 3 次 → 自动重启 -----
  if (failCount >= 3) {
    Serial.println("⚠️ 连续失败 3 次，执行自动重启...");
    delay(1000);
    ESP.restart();
  }

  delay(5000);  // 5 秒间隔
}