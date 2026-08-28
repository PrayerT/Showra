import 'package:flutter/foundation.dart';

@immutable
class LoginDefaults {
  const LoginDefaults({this.email = '', this.password = ''});

  final String email;
  final String password;
}

const _testFactoryEmail = String.fromEnvironment('SHOWRA_TEST_FACTORY_EMAIL');
const _testFactoryPassword = String.fromEnvironment(
  'SHOWRA_TEST_FACTORY_PASSWORD',
);

/// Pilot builds can receive fill-only demo credentials explicitly. Web release
/// values are publicly readable, so callers must only inject disposable demo
/// accounts and must never use this mechanism for a real user.
LoginDefaults loginDefaults({
  bool debug = kDebugMode,
  bool release = kReleaseMode,
  String injectedEmail = _testFactoryEmail,
  String injectedPassword = _testFactoryPassword,
}) {
  if (injectedEmail.isNotEmpty && injectedPassword.isNotEmpty) {
    return LoginDefaults(email: injectedEmail, password: injectedPassword);
  }
  var defaults = const LoginDefaults();
  assert(() {
    if (debug && !release) {
      defaults = const LoginDefaults(
        email: 'admin@jiaguang.cn',
        password: 'showra-demo',
      );
    }
    return true;
  }());
  return defaults;
}
