import 'package:sembast/sembast.dart';

import 'capture_operation_database_io.dart'
    if (dart.library.js_interop) 'capture_operation_database_web.dart';

Future<Database> openCaptureOperationDatabase() =>
    openPlatformCaptureOperationDatabase();
