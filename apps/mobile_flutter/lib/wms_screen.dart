import 'package:flutter/material.dart';

import 'showra_api.dart';
import 'theme.dart';
import 'widgets.dart';

class WmsScreen extends StatefulWidget {
  const WmsScreen({super.key});

  @override
  State<WmsScreen> createState() => _WmsScreenState();
}

class _WmsScreenState extends State<WmsScreen> {
  Map<String, dynamic> _status = const {};
  List<Map<String, dynamic>> _warehouses = [];
  List<Map<String, dynamic>> _snapshots = [];
  String _query = '';
  bool _loading = false;
  bool _busy = false;
  String _error = '';

  bool get _enabled => _status['enabled'] == true;

  String? get _connectionId => _status['connection_id']?.toString();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  Future<void> _load() async {
    if (_loading) return;
    setState(() {
      _loading = true;
      _error = '';
    });
    try {
      _status = await showraState.managedInventoryStatus();
      _warehouses = [];
      _snapshots = [];
      final connectionId = _connectionId;
      if (_enabled && connectionId != null) {
        final results = await Future.wait([
          showraState.wmsWarehouses(connectionId),
          showraState.wmsInventorySnapshots(connectionId),
        ]);
        _warehouses = results[0].cast<Map<String, dynamic>>();
        _snapshots = results[1].cast<Map<String, dynamic>>();
      }
    } catch (exception) {
      _error = exception.toString();
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _enable() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = '';
    });
    try {
      _status = await showraState.enableManagedInventory();
      await _load();
    } catch (exception) {
      setState(() => _error = exception.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _sync() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = '';
    });
    try {
      await showraState.syncManagedInventory();
      await _load();
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('库存同步任务已提交')));
      }
    } catch (exception) {
      setState(() => _error = exception.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final filteredSnapshots = _query.isEmpty
        ? _snapshots
        : _snapshots.where((snapshot) {
            final haystack = [
              snapshot['external_sku_id'],
              snapshot['warehouse_name'],
              snapshot['location_name'],
              snapshot['location_id'],
            ].map((value) => value?.toString() ?? '').join(' ').toLowerCase();
            return haystack.contains(_query.trim().toLowerCase());
          }).toList();
    return Scaffold(
      appBar: AppBar(
        title: const Text('仓库 / WMS'),
        actions: [
          IconButton(
            tooltip: '刷新',
            onPressed: _loading || _busy ? null : _load,
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      body: SafeArea(
        top: false,
        child: RefreshIndicator(
          onRefresh: _load,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(18, 8, 18, 32),
            children: [
              const PageIntro(
                eyebrow: 'WMS',
                title: '库存与库位',
                description: '查看 Showra 托管仓库的库存快照、仓库和库位信息。',
              ),
              const SizedBox(height: 18),
              SurfaceCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        StatusChip(
                          _statusLabel(
                            _status['status']?.toString() ?? 'NOT_ENABLED',
                          ),
                          tone: _enabled ? emerald : muted,
                        ),
                        const Spacer(),
                        Text(
                          '${_status['snapshot_count'] ?? 0} 条库存快照',
                          style: const TextStyle(color: muted, fontSize: 10),
                        ),
                      ],
                    ),
                    const SizedBox(height: 10),
                    Text(
                      _enabled
                          ? '已映射 SKU：${_status['mapped_sku_count'] ?? 0} · 未映射：${_status['unmapped_sku_count'] ?? 0}'
                          : '还没有启用 Showra 托管仓库。',
                      style: const TextStyle(color: slate, fontSize: 11),
                    ),
                    const SizedBox(height: 6),
                    Text(
                      '上次同步：${_status['last_success_at'] ?? '暂无'}',
                      style: const TextStyle(color: muted, fontSize: 10),
                    ),
                    const SizedBox(height: 14),
                    SizedBox(
                      width: double.infinity,
                      child: _enabled
                          ? FilledButton.icon(
                              onPressed: _busy ? null : _sync,
                              icon: const Icon(Icons.sync),
                              label: Text(_busy ? '同步中…' : '同步库存'),
                            )
                          : FilledButton.icon(
                              onPressed: _busy ? null : _enable,
                              icon: const Icon(Icons.warehouse_outlined),
                              label: Text(_busy ? '启用中…' : '启用托管仓库'),
                            ),
                    ),
                  ],
                ),
              ),
              if (_error.isNotEmpty) ...[
                const SizedBox(height: 14),
                SurfaceCard(
                  color: const Color(0xFFFFF7ED),
                  borderColor: const Color(0xFFFED7AA),
                  child: Text(_error, style: const TextStyle(color: warning)),
                ),
              ],
              if (_loading) ...[
                const SizedBox(height: 28),
                const Center(child: CircularProgressIndicator()),
              ] else ...[
                const SizedBox(height: 22),
                const SectionTitle('仓库与库位'),
                const SizedBox(height: 9),
                if (_warehouses.isEmpty)
                  const SurfaceCard(
                    color: Color(0xFFF8FAFC),
                    child: Text('暂无仓库数据。', style: TextStyle(color: muted)),
                  )
                else
                  ..._warehouses.map((warehouse) {
                    final locations = warehouse['locations'];
                    final locationList = locations is List
                        ? locations
                        : const [];
                    return Padding(
                      padding: const EdgeInsets.only(bottom: 10),
                      child: SurfaceCard(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              warehouse['warehouse_name']?.toString() ??
                                  '未命名仓库',
                              style: const TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              '${locationList.length} 个库位',
                              style: const TextStyle(
                                color: muted,
                                fontSize: 10,
                              ),
                            ),
                            const SizedBox(height: 8),
                            Wrap(
                              spacing: 6,
                              runSpacing: 6,
                              children: [
                                for (final location
                                    in locationList
                                        .cast<Map<String, dynamic>>())
                                  _locationChip(location),
                              ],
                            ),
                          ],
                        ),
                      ),
                    );
                  }),
                const SizedBox(height: 22),
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const SectionTitle('库存快照'),
                    if (_snapshots.length > 100)
                      Text(
                        '仅显示前 100 条',
                        style: const TextStyle(color: muted, fontSize: 10),
                      ),
                  ],
                ),
                const SizedBox(height: 9),
                TextField(
                  decoration: InputDecoration(
                    hintText: '搜索 SKU / 仓库 / 库位',
                    prefixIcon: const Icon(Icons.search),
                    suffixIcon: _query.isEmpty
                        ? null
                        : IconButton(
                            tooltip: '清空',
                            onPressed: () => setState(() => _query = ''),
                            icon: const Icon(Icons.close),
                          ),
                  ),
                  onChanged: (value) => setState(() => _query = value),
                ),
                const SizedBox(height: 10),
                if (filteredSnapshots.isEmpty)
                  const SurfaceCard(
                    color: Color(0xFFF8FAFC),
                    child: Text('没有匹配的库存快照。', style: TextStyle(color: muted)),
                  )
                else
                  ...filteredSnapshots
                      .take(100)
                      .map(
                        (snapshot) => Padding(
                          padding: const EdgeInsets.only(bottom: 8),
                          child: _snapshotCard(snapshot),
                        ),
                      ),
              ],
            ],
          ),
        ),
      ),
    );
  }

  Widget _locationChip(Map<String, dynamic> location) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
    decoration: BoxDecoration(
      color: const Color(0xFFF1F5F9),
      borderRadius: BorderRadius.circular(8),
    ),
    child: Text(
      '${location['location_name'] ?? location['location_id'] ?? '库位'}',
      style: const TextStyle(fontSize: 10, color: slate),
    ),
  );

  Widget _snapshotCard(Map<String, dynamic> snapshot) => SurfaceCard(
    child: Row(
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                snapshot['external_sku_id']?.toString() ?? '未知 SKU',
                style: const TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                '${snapshot['warehouse_name'] ?? ''} · ${snapshot['location_name'] ?? snapshot['location_id'] ?? '未定位'}',
                style: const TextStyle(color: muted, fontSize: 10),
              ),
              const SizedBox(height: 5),
              Text(
                '在手 ${snapshot['on_hand_quantity'] ?? 0} · 可用 ${snapshot['available_quantity'] ?? 0} · 锁定 ${snapshot['reserved_quantity'] ?? 0}',
                style: const TextStyle(color: slate, fontSize: 10),
              ),
            ],
          ),
        ),
        StatusChip(
          _inventoryLabel(
            snapshot['inventory_status']?.toString() ?? 'UNKNOWN',
          ),
          tone: _inventoryColor(
            snapshot['inventory_status']?.toString() ?? 'UNKNOWN',
          ),
        ),
      ],
    ),
  );

  static String _statusLabel(String status) => switch (status) {
    'READY' => '托管仓库已就绪',
    'NOT_ENABLED' => '未启用',
    'NEEDS_ATTENTION' => '需要关注',
    _ => status,
  };

  static String _inventoryLabel(String status) => switch (status) {
    'IN_STOCK' => '有货',
    'LOW_STOCK' => '低库存',
    'OUT_OF_STOCK' => '无货',
    'BACKORDER' => '预售',
    _ => '未知',
  };

  static Color _inventoryColor(String status) => switch (status) {
    'IN_STOCK' => emerald,
    'LOW_STOCK' => warning,
    'OUT_OF_STOCK' => danger,
    'BACKORDER' => const Color(0xFF2563EB),
    _ => muted,
  };
}
