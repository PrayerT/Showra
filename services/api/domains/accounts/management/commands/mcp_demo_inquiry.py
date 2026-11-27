"""Print the English accelerator demo inquiry the MCP server would answer."""

from django.core.management.base import BaseCommand, CommandError

from domains.accounts.models import Organization
from domains.mcp_surface.services import (
    answer_buyer_spec,
    get_buyer_showroom_url,
    get_inventory_snapshot,
)


class Command(BaseCommand):
    help = "Run the LumenFilm 90-second spec inquiry against verified Showra facts."

    def handle(self, *args, **options):
        organization = Organization.objects.filter(slug="lumenfilm").first()
        if organization is None:
            raise CommandError("Seed the demo first: python manage.py seed_accelerator_demo")
        answer = answer_buyer_spec(
            organization,
            model_number="LF-ARC-70",
            requested_specs=[
                "visible light transmission",
                "SHGC",
                "fire rating",
                "price",
            ],
            buyer_question=("Please quote VLT, SHGC, fire rating, and unit price for facade film."),
            buyer_label="Northwind Facades",
            idempotency_key="demo-arc70-inquiry",
            agent_id="demo-script",
        )
        inventory = get_inventory_snapshot(organization, model_number="LF-ARC-70")
        showroom = get_buyer_showroom_url(
            organization,
            model_number="LF-ARC-70",
            buyer_label="Northwind Facades",
            idempotency_key="demo-arc70-showroom",
        )
        self.stdout.write("Buyer: What is the VLT, SHGC, fire rating, and unit price?")
        for item in answer["answers"]:
            if item["answer_policy"] == "QUOTE_VERIFIED":
                unit = item["unit"]
                shown = f"{item['value']}{unit}" if unit in {"%", ""} else f"{item['value']} {unit}"
                self.stdout.write(
                    f"Showra: {item['display_name']} is {shown}. "
                    f"Source {item['source_type']}, confidence {item['confidence']}, "
                    f"confirmation {item['confirmation_status']}, "
                    f"evidence {', '.join(item['evidence_ids'])}."
                )
            else:
                request = item.get("capture_request") or {}
                request_note = ""
                if request.get("capture_request_id"):
                    request_note = f" Warehouse request {request['capture_request_id']}."
                self.stdout.write(
                    f"Showra: {item['requested_spec']} is not verified "
                    f"({item['gap_reason'] or item['answer_policy']}). Value omitted."
                    f"{request_note}"
                )
        snapshot = inventory["snapshots"][0]
        self.stdout.write(
            "Showra: Available quantity "
            f"{snapshot['available_quantity']} from {snapshot['source']} "
            f"at {snapshot['source_updated_at']}. This is a read-only snapshot."
        )
        self.stdout.write(f"Showra: Buyer page {showroom['share_url']}")
