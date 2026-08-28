import 'package:flutter_test/flutter_test.dart';
import 'package:showra_mobile/registration_flow.dart';

void main() {
  test('registration source distinguishes web and native return paths', () {
    expect(
      unifiedRegistrationUri(isWeb: true).queryParameters['return_to'],
      'capture',
    );
    expect(
      unifiedRegistrationUri(isWeb: false).queryParameters['return_to'],
      'mobile',
    );
  });

  test('registration return accepts only the known completion shapes', () {
    expect(
      registrationEmailFromUri(
        Uri.parse('showra://auth/registered?email=owner%40example.com'),
      ),
      'owner@example.com',
    );
    expect(
      registrationEmailFromUri(
        Uri.parse('https://capture.test/login?registered=1&email=web%40example.com'),
      ),
      'web@example.com',
    );
    expect(
      registrationEmailFromUri(Uri.parse('showra://other/path?email=x@example.com')),
      isNull,
    );
  });
}
