"""让 study accounting 触发器函数以定义者身份编译/执行。

背景：broker 角色（``showra_growth_live_shadow_broker``）对 schema public
**没有** USAGE（有意边界，见 0012 的测试断言），其接触的只有三个
SECURITY DEFINER RPC（``growth_live_shadow_broker_v2``）。当 START RPC 的
UPDATE attempt 触发链到达 study 表的 ``growth_validate_market_research_
study_accounting`` 触发器（0007/0019 创建为 SECURITY INVOKER）时，PL/pgSQL
**编译期**解析函数体引用需要 public USAGE → ``42501 insufficient_privilege``
（"permission denied for schema public"），broker 路径 fail。

修复：把该触发器函数改为 SECURITY DEFINER（定义者 showra 对 public 有完整
权限），并固定 ``search_path = pg_catalog, public``（与 0007/0019 一致，
防 search_path 注入）。owner/ledger 路径行为不变（定义者即这些调用者的
共享身份）；broker 角色仍不获得任何 public USAGE。
"""

from django.db import migrations

STUDY_ACCOUNTING_TRIGGER_FN_SECURITY = """
ALTER FUNCTION public.growth_validate_market_research_study_accounting()
    SECURITY DEFINER
    SET search_path = pg_catalog, public;
"""


def _apply_trigger_security_definer(apps, schema_editor) -> None:
    # ``ALTER FUNCTION ... SECURITY DEFINER`` 是 PostgreSQL 语法；sqlite 测试
    # 迁移链共享同一目录，非 postgres 环境（含 broker 边界断言测试的 sqlite
    # 路径）直接跳过。正式 postgres 迁移已在开发库应用，迁移记录已存在。
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(STUDY_ACCOUNTING_TRIGGER_FN_SECURITY)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0022_fresh_authority_region_containment"),
    ]

    operations = [
        migrations.RunPython(
            _apply_trigger_security_definer,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
