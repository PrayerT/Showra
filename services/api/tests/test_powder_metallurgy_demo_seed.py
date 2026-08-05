import pytest
from django.core.management import call_command

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.assets.models import Asset
from domains.pages.models import SharePage, SharePageStatus
from domains.products.models import Evidence, Product, ProductStatus


@pytest.mark.django_db
def test_powder_metallurgy_demo_seed_is_complete_and_idempotent(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"

    call_command("seed_powder_metallurgy_demo", password="test-password")
    call_command("seed_powder_metallurgy_demo", password="test-password")

    organization = Organization.objects.get(slug="sintera-pm-demo")
    products = Product.objects.filter(organization=organization)
    assets = Asset.objects.filter(organization=organization)

    assert organization.name == "SINTERA 精密烧结件有限公司"
    assert products.count() == 4
    assert all(product.status == ProductStatus.ACTIVE for product in products)
    assert all("_demo_data" not in product.commercial_terms for product in products)
    assert all(product.attributes.count() == 5 for product in products)
    assert Evidence.objects.filter(organization=organization).count() == 6

    # Formal-flow fixture products must obtain media through the capture upload API.
    assert assets.count() == 0

    membership = OrganizationMember.objects.get(organization=organization)
    assert membership.role == OrganizationRole.OWNER
    page = SharePage.objects.get(organization=organization)
    assert page.status == SharePageStatus.DRAFT
    assert page.page_products.count() == 4
