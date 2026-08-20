# Showra Mobile

Flutter 移动采集端，支持 Android、iOS 和 Web。采集工作台使用 `camera` 提供页内实时预览、镜头切换、补光灯、拍照和真实质量反馈；相册导入仅作为补充入口。

## 本地运行

```bash
flutter pub get
flutter run --dart-define=SHOWRA_API_BASE_URL=http://127.0.0.1:8002/api/v1
```

Android 模拟器应将地址改为 `http://10.0.2.2:8002/api/v1`，真机应使用开发电脑的局域网地址。

演示包可以在登录页显示“测试工厂”按钮，并在点击后填入构建时注入的测试账号。下面的构建参数
不会修改仓库文件，也不会在点击按钮后自动登录：

```bash
flutter run \
  --dart-define=SHOWRA_API_BASE_URL=https://example.com/api/v1 \
  --dart-define=SHOWRA_TEST_FACTORY_EMAIL=test@example.com \
  --dart-define=SHOWRA_TEST_FACTORY_PASSWORD=replace-at-build-time
```

## Web 相机限制

浏览器实时相机和麦克风依赖安全上下文。除 `localhost` 外，必须通过 HTTPS 访问 Flutter Web；普通局域网 HTTP 地址只能使用登录、浏览和相册导入等不需要实时设备权限的功能。

## Android 构建

需要 JDK 17、Android SDK 36，最低运行版本为 API 24：

```bash
flutter build apk --debug \
  --dart-define=SHOWRA_API_BASE_URL=http://192.168.1.10:8002/api/v1
```
