"""Small production-shaped fixtures for the SINTERA golden scenario."""

from .contracts import PortfolioProduct, SupervisorRunInput, TeamRunInput


def sintera_products() -> list[PortfolioProduct]:
    return [
        PortfolioProduct(
            product_id="pm-gear-001",
            snapshot_version=7,
            product_name="粉末冶金行星齿轮",
            approved_claims=["适用于批量生产的小型粉末冶金齿轮"],
            applications=["电动工具传动", "小型减速箱"],
        ),
        PortfolioProduct(
            product_id="pm-bushing-001",
            snapshot_version=4,
            product_name="含油轴套",
            approved_claims=["烧结含油轴套，可按图纸验证尺寸"],
            applications=["电机", "家电"],
        ),
        PortfolioProduct(
            product_id="iron-powder-001",
            snapshot_version=3,
            product_name="工业铁粉",
            approved_claims=["供粉末冶金压制应用验证"],
            applications=["粉末冶金零部件"],
        ),
    ]


def sintera_team_input(
    *,
    organization_id: str = "org-sintera-sandbox",
    scenario_id: str = "sintera-pm-v1",
    followup_delay_seconds: float = 72 * 60 * 60,
    duplicate_initial_delivery_attempt: bool = False,
    fail_initial_delivery_after_commit_once: bool = False,
) -> TeamRunInput:
    return TeamRunInput(
        organization_id=organization_id,
        scenario_id=scenario_id,
        target_region="江苏",
        followup_delay_seconds=followup_delay_seconds,
        duplicate_initial_delivery_attempt=duplicate_initial_delivery_attempt,
        fail_initial_delivery_after_commit_once=fail_initial_delivery_after_commit_once,
        products=sintera_products(),
    )


def sintera_supervisor_input(
    *,
    organization_id: str = "org-sintera-supervisor-sandbox",
    supervisor_id: str = "sintera-company-team-v1",
    child_followup_delay_seconds: float = 72 * 60 * 60,
    scan_interval_seconds: float = 24 * 60 * 60,
    continue_as_new_every: int = 2,
    maximum_cycles: int | None = 3,
) -> SupervisorRunInput:
    return SupervisorRunInput(
        organization_id=organization_id,
        supervisor_id=supervisor_id,
        target_region="江苏",
        products=sintera_products(),
        child_followup_delay_seconds=child_followup_delay_seconds,
        scan_interval_seconds=scan_interval_seconds,
        continue_as_new_every=continue_as_new_every,
        maximum_cycles=maximum_cycles,
    )
