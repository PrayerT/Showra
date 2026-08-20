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

/// Release builds expose test-factory credentials only when both values are
/// injected explicitly. The local debug fallback lives inside an assert, so it
/// is removed from profile/release builds.
LoginDefaults loginDefaults({bool debug = kDebugMode}) {
  if (_testFactoryEmail.isNotEmpty && _testFactoryPassword.isNotEmpty) {
    return const LoginDefaults(
      email: _testFactoryEmail,
      password: _testFactoryPassword,
    );
  }
  var defaults = const LoginDefaults();
  assert(() {
    if (debug) {
      defaults = const LoginDefaults(
        email: 'admin@jiaguang.cn',
        password: 'showra-demo',
      );
    }
    return true;
  }());
  return defaults;
}
