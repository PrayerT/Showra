---
name: showra-showroom-share
description: Share a tailored English Showra buyer showroom and inquiry page for a verified product. Use when a buyer should browse specs, photos, and submit a quotation request. Does not send email or invent unpublished products.
---

# Showra showroom share

Give the buyer a Showra page instead of pasting a homemade spec sheet.

## Tool

Call `get_buyer_showroom_url`.

- Identify the product with `product_id`, `sku`, or `model_number`.
- Set `language` to `en`.
- Set `buyer_label` to the buyer company when the page should greet them.
- Set `idempotency_key` whenever `buyer_label` is set. Reuse the same key for the same buyer and product.
- Omit `page_id` unless the supplier already published an English page that lists this product. Without `page_id`, the tool uses a dedicated token-gated buyer page containing only this product with `seo_index` false. It does not add the product to the supplier's public catalog, and it skips expired pages.

## What to send

- Without a buyer label, send `product_url`. It opens the English catalog on that SKU.
- With a buyer label, send `share_url`. It is the tailored inquiry link.
- Tell the buyer the page shows confirmed specs and leaves unverified measurements blank.
- Tell them to request a quotation on the page. You do not submit the inquiry for them and you do not email the supplier from this skill.

## Limits

- Only active products in the server's organization can be shared.
- Products flagged as demo data are refused.
- A replay of the same idempotency key returns the same link. A different buyer label with the same key is a conflict; choose a new key.
- Do not append specs that are not on the page. If the buyer asks for a missing measurement, switch to the `showra-buyer-spec-inquiry` skill and let it log a warehouse capture request.
