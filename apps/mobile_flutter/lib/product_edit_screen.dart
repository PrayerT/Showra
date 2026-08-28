import 'package:flutter/material.dart';

import 'navigation.dart';
import 'showra_api.dart';
import 'theme.dart';
import 'widgets.dart';

class ProductEditScreen extends StatefulWidget {
  const ProductEditScreen({super.key, required this.product});

  final Map<String, dynamic> product;

  @override
  State<ProductEditScreen> createState() => _ProductEditScreenState();
}

class _ProductEditScreenState extends State<ProductEditScreen> {
  late final TextEditingController _name;
  late final TextEditingController _modelNumber;
  late final TextEditingController _description;
  late final TextEditingController _sellingPoints;
  late final TextEditingController _price;
  late final TextEditingController _priceMin;
  late final TextEditingController _priceMax;
  late final TextEditingController _moq;
  late final TextEditingController _leadTime;
  late final TextEditingController _tradeTerms;
  late final TextEditingController _certifications;

  String? _categoryId;
  bool _saving = false;
  String _error = '';

  Map<String, dynamic> get product => widget.product;

  String get productId => product['id'].toString();

  @override
  void initState() {
    super.initState();
    final terms = _currentTerms();
    _name = TextEditingController(text: _factText(product['name']));
    _modelNumber = TextEditingController(
      text: _factText(product['model_number']),
    );
    _description = TextEditingController(
      text: _factText(product['description']),
    );
    _sellingPoints = TextEditingController(
      text: _joinList(product['selling_points']),
    );
    _price = TextEditingController(text: _textValue(terms['price']));
    _priceMin = TextEditingController(text: _textValue(terms['price_min']));
    _priceMax = TextEditingController(text: _textValue(terms['price_max']));
    _moq = TextEditingController(text: _textValue(terms['moq']));
    _leadTime = TextEditingController(
      text: _textValue(terms['lead_time_days']),
    );
    _tradeTerms = TextEditingController(text: _textValue(terms['trade_terms']));
    _certifications = TextEditingController(
      text: _joinList(product['certifications']),
    );
    _categoryId = product['category_id']?.toString();
    if (showraState.categories.isEmpty) {
      WidgetsBinding.instance.addPostFrameCallback((_) => _loadCategories());
    }
  }

  @override
  void dispose() {
    _name.dispose();
    _modelNumber.dispose();
    _description.dispose();
    _sellingPoints.dispose();
    _price.dispose();
    _priceMin.dispose();
    _priceMax.dispose();
    _moq.dispose();
    _leadTime.dispose();
    _tradeTerms.dispose();
    _certifications.dispose();
    super.dispose();
  }

  Future<void> _loadCategories() async {
    try {
      await showraState.loadCategories();
      if (mounted) setState(() {});
    } catch (exception) {
      if (mounted) setState(() => _error = exception.toString());
    }
  }

  Map<String, dynamic> _currentTerms() {
    final raw = product['commercial_terms'];
    if (raw is! Map) return <String, dynamic>{};
    return Map<String, dynamic>.from(raw);
  }

  Future<void> _save() async {
    if (_saving) return;
    setState(() {
      _saving = true;
      _error = '';
    });
    try {
      final currentTerms = _currentTerms();
      final terms = <String, dynamic>{
        for (final entry in currentTerms.entries)
          if (!entry.key.startsWith('_')) entry.key: entry.value,
      };
      terms['price'] = _parseNumber(_price.text);
      terms['price_min'] = _parseNumber(_priceMin.text);
      terms['price_max'] = _parseNumber(_priceMax.text);
      terms['moq'] = _parseNumber(_moq.text);
      terms['lead_time_days'] = _parseNumber(_leadTime.text);
      terms['trade_terms'] = _tradeTerms.text.trim().isEmpty
          ? null
          : _tradeTerms.text.trim();
      final data = <String, dynamic>{
        'name': _factUpdate(product['name'], _name.text),
        'model_number': _factUpdate(product['model_number'], _modelNumber.text),
        'description': _factUpdate(product['description'], _description.text),
        'selling_points': _splitList(_sellingPoints.text),
        'commercial_terms': terms,
        'certifications': _splitList(_certifications.text),
      };
      if (_categoryId != null && _categoryId!.isNotEmpty) {
        data['category_id'] = _categoryId;
      }
      await showraState.updateProduct(productId, data);
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('商品信息已保存')));
        Navigator.pop(context);
      }
    } catch (exception) {
      if (mounted) setState(() => _error = exception.toString());
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _transition(String action) async {
    if (_saving) return;
    setState(() {
      _saving = true;
      _error = '';
    });
    try {
      await showraState.transitionProduct(productId, action);
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('已执行：$action')));
        Navigator.pop(context);
      }
    } catch (exception) {
      if (mounted) setState(() => _error = exception.toString());
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _delete() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('删除商品？'),
        content: const Text('删除后无法恢复，相关图片和资料也会一并删除。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: danger),
            onPressed: () => Navigator.pop(context, true),
            child: const Text('删除'),
          ),
        ],
      ),
    );
    if (confirmed != true || _saving) return;
    setState(() {
      _saving = true;
      _error = '';
    });
    try {
      await showraState.deleteProduct(productId);
      if (mounted) {
        switchPrimaryDestination(context, AppRoutes.products);
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('商品已删除')));
      }
    } catch (exception) {
      if (mounted) setState(() => _error = exception.toString());
      setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final status = product['status']?.toString() ?? 'DRAFT';
    return Scaffold(
      appBar: AppBar(
        leading: IconButton(
          onPressed: () => Navigator.pop(context),
          icon: const Icon(Icons.arrow_back),
        ),
        title: const Text('编辑商品'),
        actions: [
          IconButton(
            tooltip: '保存',
            onPressed: _saving ? null : _save,
            icon: const Icon(Icons.check),
          ),
        ],
      ),
      body: SafeArea(
        top: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(18, 8, 18, 32),
          children: [
            const PageIntro(
              eyebrow: '商品资料',
              title: '编辑基础信息',
              description: '修改后保存即可，商业字段会进入人工确认流程。',
            ),
            const SizedBox(height: 18),
            TextField(
              controller: _name,
              decoration: const InputDecoration(labelText: '商品名称'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _modelNumber,
              decoration: const InputDecoration(labelText: '产品型号'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _description,
              maxLines: 4,
              decoration: const InputDecoration(labelText: '产品描述'),
            ),
            const SizedBox(height: 12),
            DropdownButtonFormField<String?>(
              initialValue: _categoryId,
              decoration: const InputDecoration(labelText: '分类'),
              items: [
                const DropdownMenuItem<String?>(
                  value: null,
                  child: Text('未分类'),
                ),
                ...showraState.categories.map(
                  (category) => DropdownMenuItem<String?>(
                    value: category['id']?.toString(),
                    child: Text(
                      category['display_name']?.toString() ?? '未命名分类',
                    ),
                  ),
                ),
              ],
              onChanged: (value) => setState(() => _categoryId = value),
            ),
            const SizedBox(height: 22),
            const SectionTitle('商业字段'),
            const SizedBox(height: 10),
            TextField(
              controller: _price,
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              decoration: const InputDecoration(labelText: '参考价格'),
            ),
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _priceMin,
                    keyboardType: const TextInputType.numberWithOptions(
                      decimal: true,
                    ),
                    decoration: const InputDecoration(labelText: '最低价'),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: TextField(
                    controller: _priceMax,
                    keyboardType: const TextInputType.numberWithOptions(
                      decimal: true,
                    ),
                    decoration: const InputDecoration(labelText: '最高价'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _moq,
                    keyboardType: TextInputType.number,
                    decoration: const InputDecoration(labelText: '起订量'),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: TextField(
                    controller: _leadTime,
                    keyboardType: TextInputType.number,
                    decoration: const InputDecoration(labelText: '交期（天）'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _tradeTerms,
              decoration: const InputDecoration(labelText: '贸易条款（如 FOB）'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _sellingPoints,
              maxLines: 3,
              decoration: const InputDecoration(labelText: '销售卖点（每行一条）'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _certifications,
              maxLines: 3,
              decoration: const InputDecoration(labelText: '认证信息（每行一条）'),
            ),
            if (_error.isNotEmpty) ...[
              const SizedBox(height: 14),
              Text(_error, style: const TextStyle(color: danger)),
            ],
            const SizedBox(height: 24),
            const SectionTitle('状态操作'),
            const SizedBox(height: 10),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                if (status != 'ACTIVE')
                  FilledButton(
                    onPressed: _saving ? null : () => _transition('publish'),
                    child: const Text('发布'),
                  )
                else ...[
                  OutlinedButton(
                    onPressed: _saving ? null : () => _transition('pause'),
                    child: const Text('暂停'),
                  ),
                  OutlinedButton(
                    onPressed: _saving ? null : () => _transition('archive'),
                    child: const Text('归档'),
                  ),
                ],
                OutlinedButton(
                  onPressed: _saving
                      ? null
                      : () => _transition('request-input'),
                  child: const Text('请求补充'),
                ),
              ],
            ),
            const SizedBox(height: 24),
            OutlinedButton.icon(
              onPressed: _saving ? null : _delete,
              style: OutlinedButton.styleFrom(foregroundColor: danger),
              icon: const Icon(Icons.delete_outline),
              label: const Text('删除商品'),
            ),
          ],
        ),
      ),
    );
  }

  static String _factText(dynamic value) {
    if (value is Map) {
      final raw = value['value'];
      return raw?.toString().trim() ?? '';
    }
    return value?.toString().trim() ?? '';
  }

  static String _textValue(dynamic value) =>
      value == null ? '' : value.toString().trim();

  static String _joinList(dynamic value) {
    if (value is! List) return '';
    return value.map((item) => item.toString()).join('\n');
  }

  static List<String> _splitList(String value) => value
      .split('\n')
      .map((item) => item.trim())
      .where((item) => item.isNotEmpty)
      .toList();

  static dynamic _parseNumber(String value) {
    final text = value.trim();
    if (text.isEmpty) return null;
    final parsed = double.tryParse(text);
    if (parsed == null) return text;
    return parsed == parsed.roundToDouble() ? parsed.round() : parsed;
  }

  static Map<String, dynamic> _factUpdate(dynamic fact, String value) {
    final base = fact is Map
        ? Map<String, dynamic>.from(fact)
        : <String, dynamic>{};
    base['value'] = value.trim();
    base['confirmation_status'] = 'confirmed';
    base['source_type'] = 'confirmed';
    base['confidence'] = 1;
    return base;
  }
}
