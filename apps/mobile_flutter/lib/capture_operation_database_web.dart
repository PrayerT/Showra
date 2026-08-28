import 'package:sembast_web/sembast_web.dart';

Future<Database> openPlatformCaptureOperationDatabase() =>
    databaseFactoryWeb.openDatabase('showra_capture_operations');
