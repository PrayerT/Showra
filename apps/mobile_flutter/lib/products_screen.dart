import 'package:flutter/material.dart';

import 'navigation.dart';
import 'showra_api.dart';
import 'theme.dart';
import 'widgets.dart';
import 'wms_screen.dart';

class ProductManagementScreen extends StatefulWidget {
  const ProductManagementScreen({super.key});

  @override
  State<ProductManagementScreen> createState() =>
      _ProductManagementScreenState();
}

class _ProductManagementScreenState extends State<ProductManagementScreen> {
  final TextEditingController _search = TextEditingController();
  String _statusFilter = 'ALL';
  bool _loading = false;
  String _error = '';

  static const _statusOptions = <String>[
    'ALL',
    'DRAFT',
    'PROCESSING',
    'NEEDS_INPUT',
    'NEEDS_REVIEW',
    'ACTIVE',
    'PAUSED',
    'ARCHIVED',
  ];

  @override
  void initState() {
    super.initState();
    showraState.addListener(_onShowraChanged);
    if (showraState.products.isEmpty) {
      WidgetsBinding.instance.addPostFrameCallback((_) => _refresh());
    }
  }

  @override
  void dispose() {
    showraState.removeListener(_onShowraChanged);
    _search.dispose();
    super.dispose();
  }

  void _onShowraChanged() {
    if (mounted) setState(() {});
  }

  Future<void> _refresh() async {
    if (_loading) return;
    setState(() {
      _loading = true;
      _error = '';
    });
    try {
      await showraState.loadProducts(
        query: _search.text,
        status: _statusFilter == 'ALL' ? null : _statusFilter,
      );
    } catch (exception) {
      _error = exception.toString();
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _openProduct(Map<String, dynamic> product) async {
    try {
      await showraState.openProduct(product);
      if (mounted) Navigator.pushNamed(context, AppRoutes.session);
    } catch (exception) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('打开商品失败：$exception')));
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final products = showraState.products;
    return Scaffold(
      extendBody: true,
      appBar: AppBar(
        title: const Brand(),
        actions: [
          IconButton(
            tooltip: '仓库 / WMS',
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute<void>(builder: (_) => const WmsScreen()),
            ),
            icon: const Icon(Icons.warehouse_outlined),
          ),
          IconButton(
            tooltip: '刷新商品',
            onPressed: _loading ? null : _refresh,
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      bottomNavigationBar: const MobileBottomNav(current: 2),
      body: SafeArea(
        top: false,
        child: RefreshIndicator(
          onRefresh: _refresh,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(18, 12, 18, 112),
            children: [
              const PageIntro(
                eyebrow: '商品中心',
                title: '管理商品',
                description: '查看已入库的商品，进入详情后可继续采集或检查图片与资料。',
              ),
              const SizedBox(height: 18),
              TextField(
                controller: _search,
                textInputAction: TextInputAction.search,
                decoration: InputDecoration(
                  hintText: '搜索商品名称或型号',
                  prefixIcon: const Icon(Icons.search),
                  suffixIcon: _search.text.isEmpty
                      ? null
                      : IconButton(
                          tooltip: '清空搜索',
                          onPressed: () {
                            _search.clear();
                            _refresh();
                          },
                          icon: const Icon(Icons.close),
                        ),
                ),
                onChanged: (_) => setState(() {}),
                onSubmitted: (_) => _refresh(),
              ),
              const SizedBox(height: 12),
              SizedBox(
                height: 40,
                child: ListView.separated(
                  scrollDirection: Axis.horizontal,
                  itemCount: _statusOptions.length,
                  separatorBuilder: (_, __) => const SizedBox(width: 8),
                  itemBuilder: (_, index) {
                    final status = _statusOptions[index];
                    return ChoiceChip(
                      label: Text(_statusLabel(status)),
                      selected: _statusFilter == status,
                      onSelected: (_) {
                        setState(() => _statusFilter = status);
                        _refresh();
                      },
                    );
                  },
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
              const SizedBox(height: 16),
              const SectionTitle('全部商品'),
              const SizedBox(height: 9),
              if (_loading && products.isEmpty)
                const Padding(
                  padding: EdgeInsets.symmetric(vertical: 40),
                  child: Center(child: CircularProgressIndicator()),
                )
              else if (products.isEmpty)
                const SurfaceCard(
                  color: Color(0xFFF8FAFC),
                  child: Text(
                    '没有找到商品。换一个关键词或状态试试。',
                    style: TextStyle(color: muted),
                  ),
                )
              else
                ...products.map(
                  (product) => Padding(
                    padding: const EdgeInsets.only(bottom: 10),
                    child: _productCard(product),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _productCard(Map<String, dynamic> product) {
    final name = _factValue(product['name'], '未命名商品');
    final status = product['status']?.toString() ?? 'DRAFT';
    final category = product['category'];
    final categoryName = category is Map
        ? category['display_name']?.toString()
        : null;
    final attributeCount = product['attributes'] is List
        ? (product['attributes'] as List).length
        : 0;
    final updatedAt = (product['updated_at'] ?? '').toString();
    return SurfaceCard(
      onTap: () => _openProduct(product),
      child: Row(
        children: [
          _productThumbnail(product),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  name,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 5),
                Row(
                  children: [
                    StatusChip(
                      _statusLabel(status),
                      tone: _statusColor(status),
                    ),
                    if (categoryName != null && categoryName.isNotEmpty) ...[
                      const SizedBox(width: 6),
                      Flexible(
                        child: Text(
                          categoryName,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(color: muted, fontSize: 10),
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 6),
                Text(
                  '$attributeCount 项属性 · $updatedAt',
                  style: const TextStyle(color: muted, fontSize: 10),
                ),
              ],
            ),
          ),
          const Icon(Icons.chevron_right, color: muted),
        ],
      ),
    );
  }

  Widget _productThumbnail(Map<String, dynamic> product) {
    final assets = product['assets'];
    Map<String, dynamic>? image;
    if (assets is List) {
      for (final asset in assets.cast<Map<String, dynamic>?>()) {
        if (asset == null) continue;
        final type = asset['type']?.toString() ?? '';
        final qaStatus = asset['qa_status']?.toString() ?? '';
        if (type == 'ORIGINAL_IMAGE' && qaStatus != 'FAILED') {
          image = asset;
          break;
        }
      }
    }
    if (image == null) return const ProductSketch(compact: true);
    return ClipRRect(
      borderRadius: BorderRadius.circular(9),
      child: Image.network(
        showraState.assetUrl(image['id'].toString()),
        headers: showraState.mediaHeaders,
        width: 56,
        height: 56,
        fit: BoxFit.cover,
        errorBuilder: (_, __, ___) => const ProductSketch(compact: true),
      ),
    );
  }

  static String _factValue(dynamic value, String fallback) {
    if (value is Map) {
      final raw = value['value'];
      if (raw == null) return fallback;
      final text = raw.toString().trim();
      return text.isEmpty ? fallback : text;
    }
    final text = value?.toString().trim() ?? '';
    return text.isEmpty ? fallback : text;
  }

  static String _statusLabel(String status) => switch (status) {
    'ALL' => '全部',
    'DRAFT' => '草稿',
    'PROCESSING' => '完善中',
    'NEEDS_INPUT' => '待补充',
    'NEEDS_REVIEW' => '待审核',
    'ACTIVE' => '已上架',
    'PAUSED' => '已暂停',
    'ARCHIVED' => '已归档',
    _ => status,
  };

  static Color _statusColor(String status) => switch (status) {
    'ACTIVE' => emerald,
    'PROCESSING' => const Color(0xFF2563EB),
    'NEEDS_REVIEW' || 'NEEDS_INPUT' => warning,
    'PAUSED' || 'ARCHIVED' => slate,
    _ => muted,
  };
}
