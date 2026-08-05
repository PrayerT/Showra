import 'package:flutter/material.dart';

import 'navigation.dart';
import 'showra_api.dart';
import 'theme.dart';
import 'widgets.dart';

class TaskCenterScreen extends StatefulWidget {
  const TaskCenterScreen({super.key});

  @override
  State<TaskCenterScreen> createState() => _TaskCenterScreenState();
}

class _TaskCenterScreenState extends State<TaskCenterScreen> {
  bool loading = false;
  String error = '';

  @override
  void initState() {
    super.initState();
    if (showraState.jobs.isEmpty) {
      WidgetsBinding.instance.addPostFrameCallback((_) => _refresh());
    }
  }

  Future<void> _refresh() async {
    if (loading) return;
    setState(() {
      loading = true;
      error = '';
    });
    try {
      await showraState.loadWorkspace();
    } catch (exception) {
      error = exception.toString();
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> _openJob(Map<String, dynamic> job) async {
    Map<String, dynamic>? matchedSession;
    for (final session in showraState.sessions) {
      final latestJob = session['latest_job'];
      if (latestJob is Map &&
          latestJob['id']?.toString() == job['id']?.toString()) {
        matchedSession = session;
        break;
      }
    }
    if (matchedSession == null) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('该任务不属于移动采集会话，请在管理后台查看。')));
      }
      return;
    }
    try {
      await showraState.openSession(matchedSession);
      if (!mounted) return;
      final status = showraState.currentSession?['status']?.toString() ?? '';
      Navigator.pushNamed(
        context,
        status == 'PROCESSING' ? AppRoutes.processing : AppRoutes.session,
      );
    } catch (exception) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(exception.toString())));
      }
    }
  }

  Future<void> _openSession(Map<String, dynamic> session) async {
    try {
      await showraState.openSession(session);
      if (mounted) Navigator.pushNamed(context, AppRoutes.session);
    } catch (exception) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(exception.toString())));
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final jobs = showraState.jobs;
    final active = jobs
        .where(
          (job) => const {
            'QUEUED',
            'RUNNING',
            'FAILED_RETRYABLE',
          }.contains(job['status']),
        )
        .length;
    final failed = jobs
        .where((job) => job['status']?.toString() == 'FAILED_FINAL')
        .length;
    final unfinishedSessions = showraState.sessions
        .where(
          (session) => !const {
            'COMPLETED',
            'CANCELED',
          }.contains(session['status']?.toString()),
        )
        .toList();
    return Scaffold(
      extendBody: true,
      appBar: AppBar(
        title: const Brand(),
        actions: [
          IconButton(
            tooltip: '刷新任务',
            onPressed: loading ? null : _refresh,
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      bottomNavigationBar: const MobileBottomNav(current: 1),
      body: SafeArea(
        top: false,
        child: RefreshIndicator(
          onRefresh: _refresh,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(18, 12, 18, 112),
            children: [
              const PageIntro(
                eyebrow: '任务中心',
                title: '会话与后台任务',
                description: '继续未完成采集，并查看图片生成和自动重试的真实状态。',
              ),
              const SizedBox(height: 20),
              Row(
                children: [
                  Expanded(child: _summary('处理中', '$active', emerald)),
                  const SizedBox(width: 10),
                  Expanded(child: _summary('需要处理', '$failed', warning)),
                  const SizedBox(width: 10),
                  Expanded(
                    child: _summary(
                      '待继续会话',
                      '${unfinishedSessions.length}',
                      slate,
                    ),
                  ),
                ],
              ),
              if (error.isNotEmpty) ...[
                const SizedBox(height: 14),
                SurfaceCard(
                  color: const Color(0xFFFFF7ED),
                  borderColor: const Color(0xFFFED7AA),
                  child: Text(error, style: const TextStyle(color: warning)),
                ),
              ],
              const SizedBox(height: 22),
              const SectionTitle('待继续会话'),
              const SizedBox(height: 9),
              if (unfinishedSessions.isEmpty)
                const SurfaceCard(
                  color: Color(0xFFF8FAFC),
                  child: Text('没有待继续的采集会话。', style: TextStyle(color: muted)),
                )
              else
                ...unfinishedSessions.map(
                  (session) => Padding(
                    padding: const EdgeInsets.only(bottom: 9),
                    child: _sessionCard(session),
                  ),
                ),
              const SizedBox(height: 22),
              const SectionTitle('最近任务'),
              const SizedBox(height: 9),
              if (loading && jobs.isEmpty)
                const Padding(
                  padding: EdgeInsets.all(36),
                  child: Center(child: CircularProgressIndicator()),
                )
              else if (jobs.isEmpty)
                const SurfaceCard(
                  color: Color(0xFFF8FAFC),
                  child: Text('暂无处理任务。', style: TextStyle(color: muted)),
                )
              else
                ...jobs.map(
                  (job) => Padding(
                    padding: const EdgeInsets.only(bottom: 9),
                    child: _jobCard(job),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _summary(String label, String value, Color tone) => SurfaceCard(
    padding: const EdgeInsets.all(13),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          value,
          style: TextStyle(
            color: tone,
            fontSize: 22,
            fontWeight: FontWeight.w800,
          ),
        ),
        const SizedBox(height: 3),
        Text(label, style: const TextStyle(color: muted, fontSize: 10)),
      ],
    ),
  );

  Widget _jobCard(Map<String, dynamic> job) {
    final status = (job['status'] ?? 'QUEUED').toString();
    final logicalTask = (job['logical_task'] ?? 'background_task').toString();
    final attempt = job['attempt'] ?? 0;
    final maxAttempts = job['max_attempts'] ?? 0;
    final updatedAt = (job['updated_at'] ?? '').toString();
    final tone = switch (status) {
      'SUCCEEDED' => emerald,
      'FAILED_FINAL' => Colors.red,
      'FAILED_RETRYABLE' => warning,
      _ => Colors.blue,
    };
    return SurfaceCard(
      onTap: () => _openJob(job),
      child: Row(
        children: [
          Container(
            width: 42,
            height: 42,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: tone.withValues(alpha: .1),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Icon(_jobIcon(logicalTask), color: tone, size: 21),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  _jobTitle(logicalTask),
                  style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  '尝试 $attempt / $maxAttempts · ${_dateLabel(updatedAt)}',
                  style: const TextStyle(color: muted, fontSize: 10),
                ),
                if ((job['last_error_code'] ?? '').toString().isNotEmpty) ...[
                  const SizedBox(height: 3),
                  Text(
                    job['last_error_code'].toString(),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: warning, fontSize: 9),
                  ),
                ],
              ],
            ),
          ),
          StatusChip(_statusLabel(status), tone: tone),
          const SizedBox(width: 4),
          const Icon(Icons.chevron_right, color: muted, size: 19),
        ],
      ),
    );
  }

  Widget _sessionCard(Map<String, dynamic> session) {
    final status = (session['status'] ?? 'DRAFT').toString();
    final profile = (session['profile'] ?? 'FAST').toString();
    final media = List.from(session['media'] ?? const []);
    final tone = switch (status) {
      'NEEDS_INPUT' || 'FAILED' => warning,
      'PROCESSING' => Colors.blue,
      'REVIEW_READY' || 'COMPLETED' => emerald,
      _ => slate,
    };
    return SurfaceCard(
      onTap: () => _openSession(session),
      child: Row(
        children: [
          Container(
            width: 42,
            height: 42,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: tone.withValues(alpha: .1),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Icon(Icons.inventory_2_outlined, color: tone, size: 21),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '$profile 会话 ${session['id'].toString().substring(0, 8)}',
                  style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  '${media.length} 个素材 · ${_dateLabel((session['updated_at'] ?? '').toString())}',
                  style: const TextStyle(color: muted, fontSize: 10),
                ),
              ],
            ),
          ),
          StatusChip(status, tone: tone),
          const SizedBox(width: 4),
          const Icon(Icons.chevron_right, color: muted, size: 19),
        ],
      ),
    );
  }

  String _jobTitle(String value) => switch (value) {
    'capture_pipeline' => '产品采集处理',
    'white_background' => '白底图生成',
    'scene_generation' => '场景图生成',
    'copy_generation' => '产品文案生成',
    _ => value.replaceAll('_', ' '),
  };

  IconData _jobIcon(String value) => switch (value) {
    'capture_pipeline' => Icons.fact_check_outlined,
    'white_background' => Icons.photo_outlined,
    'scene_generation' => Icons.landscape_outlined,
    'copy_generation' => Icons.article_outlined,
    _ => Icons.task_alt_outlined,
  };

  String _statusLabel(String value) => switch (value) {
    'QUEUED' => '排队中',
    'RUNNING' => '处理中',
    'SUCCEEDED' => '已完成',
    'FAILED_RETRYABLE' => '自动重试',
    'FAILED_FINAL' => '需要处理',
    'CANCELED' => '已取消',
    _ => value,
  };

  String _dateLabel(String value) {
    if (value.isEmpty) return '时间未知';
    return value.replaceFirst('T', ' ').split('.').first;
  }
}

class ProfileScreen extends StatefulWidget {
  const ProfileScreen({super.key});

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  bool busy = false;
  String error = '';

  Map<String, dynamic>? get currentOrganization {
    for (final organization in showraState.organizations) {
      if (organization['id']?.toString() == showraState.organizationId) {
        return organization;
      }
    }
    return null;
  }

  Future<void> _switchOrganization(Map<String, dynamic> organization) async {
    if (organization['id']?.toString() == showraState.organizationId || busy) {
      return;
    }
    setState(() {
      busy = true;
      error = '';
    });
    try {
      await showraState.selectOrganization(organization['id'].toString());
      if (mounted) switchPrimaryDestination(context, AppRoutes.home);
    } catch (exception) {
      if (mounted) setState(() => error = exception.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _logout() async {
    if (busy) return;
    setState(() => busy = true);
    await showraState.logout();
    if (mounted) switchPrimaryDestination(context, AppRoutes.login);
  }

  @override
  Widget build(BuildContext context) {
    final organization = currentOrganization;
    return Scaffold(
      extendBody: true,
      appBar: AppBar(title: const Brand()),
      bottomNavigationBar: const MobileBottomNav(current: 2),
      body: SafeArea(
        top: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(18, 12, 18, 112),
          children: [
            const PageIntro(
              eyebrow: '我的',
              title: '账号与工作空间',
              description: '管理当前登录账号，并在已有企业工作空间之间切换。',
            ),
            const SizedBox(height: 20),
            SurfaceCard(
              borderColor: emerald,
              child: Row(
                children: [
                  const CircleAvatar(
                    radius: 25,
                    backgroundColor: Color(0xFFD1FAE5),
                    child: Icon(Icons.person_outline, color: emeraldDark),
                  ),
                  const SizedBox(width: 13),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          showraState.userEmail.isEmpty
                              ? 'Showra 用户'
                              : showraState.userEmail,
                          style: const TextStyle(fontWeight: FontWeight.w700),
                        ),
                        const SizedBox(height: 4),
                        Text(
                          '${organization?['name'] ?? '未选择工作空间'} · ${organization?['role'] ?? '成员'}',
                          style: const TextStyle(color: muted, fontSize: 10),
                        ),
                      ],
                    ),
                  ),
                  const StatusChip('已登录'),
                ],
              ),
            ),
            const SizedBox(height: 22),
            const SectionTitle('工作空间'),
            const SizedBox(height: 9),
            ...showraState.organizations.map((item) {
              final selected =
                  item['id']?.toString() == showraState.organizationId;
              return Padding(
                padding: const EdgeInsets.only(bottom: 9),
                child: SurfaceCard(
                  onTap: busy ? null : () => _switchOrganization(item),
                  color: selected ? const Color(0xFFF0FDF4) : Colors.white,
                  borderColor: selected ? emerald : border,
                  child: Row(
                    children: [
                      Icon(
                        Icons.business_outlined,
                        color: selected ? emerald : slate,
                      ),
                      const SizedBox(width: 11),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              (item['name'] ?? '未命名企业').toString(),
                              style: const TextStyle(
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                            Text(
                              (item['role'] ?? '成员').toString(),
                              style: const TextStyle(
                                color: muted,
                                fontSize: 10,
                              ),
                            ),
                          ],
                        ),
                      ),
                      if (selected)
                        const StatusChip('当前')
                      else
                        const Icon(Icons.chevron_right, color: muted),
                    ],
                  ),
                ),
              );
            }),
            if (error.isNotEmpty) ...[
              const SizedBox(height: 4),
              Text(error, style: const TextStyle(color: Colors.red)),
            ],
            const SizedBox(height: 14),
            OutlinedButton.icon(
              onPressed: busy ? null : _logout,
              icon: const Icon(Icons.logout),
              label: Text(busy ? '正在处理…' : '退出登录'),
            ),
          ],
        ),
      ),
    );
  }
}
