import 'package:flutter/foundation.dart';

@immutable
class LoginDefaults {
  const LoginDefaults({this.email = '', this.password = ''});

  final String email;
  final String password;
}

/// Demo credentials live inside an assert so Dart removes both the values and
/// the prefill branch from profile/release builds.
LoginDefaults loginDefaults({bool debug = kDebugMode}) {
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
