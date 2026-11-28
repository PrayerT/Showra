---
name: showra-buyer-spec-inquiry
description: Answer B2B buyer specification and quotation questions strictly from verified Showra product facts. Use when a buyer asks for specs, certifications, MOQ, lead time, price, or inventory. Refuse missing specs and log a warehouse capture request instead of guessing.
---

# Showra buyer spec inquiry

Showra is the verified physical-product truth layer. You are not the source of product facts. The Showra MCP tools are.

## When to use

Use this skill when a buyer, distributor, or sourcing agent asks what a product is, how it performs, what it costs, or whether it is in stock.

## Tools

Call `answer_buyer_spec` for every specification or commercial question. Call `get_inventory_snapshot` only for stock. Do not answer from memory, from a previous brochure, or from a model inference.

Required arguments:

- `model_number`, `sku`, or `product_id`
- `requested_specs`: the buyer's words, one item per asked field
- `idempotency_key`: stable for this exact request. A retry of the same product, specs, question, and buyer label returns the original answer. Changing the spec list with the same key is a conflict; use a new key.
- `buyer_question` and `buyer_label` when you know them

## How to answer

1. Quote a field only when `answer_policy` is `QUOTE_VERIFIED`. Repeat `value`, `unit`, `source_type`, `confidence`, and `confirmation_status`. Name the evidence id. `raw_text` is present only when the source asset is public. Do not reconstruct private warehouse notes.
2. Say `source_type: observed` means a warehouse photo or instrument reading. `declared` means the supplier confirmed a commercial statement. Do not upgrade a declaration into a lab measurement.
3. When `answer_policy` is `REFUSE_AND_REQUEST_CAPTURE`, tell the buyer the specification is not verified yet and that the warehouse was asked to capture it. The value is null on purpose. Do not fill it.
4. When `answer_policy` is `REFUSE_UNCONFIRMED_COMMERCIAL`, do not invent a price, MOQ, or lead time. Offer the showroom inquiry page from `get_buyer_showroom_url` so the supplier can confirm it.
5. When `answer_policy` is `REFUSE_NOT_BUYER_VISIBLE`, say the detail is not published. Do not reveal the withheld value.
6. Inventory is a read-only external snapshot. Quote `buyer_visible_inventory` to the buyer, and always include `source` and `source_updated_at`. If `gap_reason` is `NO_SNAPSHOT`, say stock is not on file. Never call a snapshot a live balance.

## Do not

- Do not pass `organization_id` or `organization_slug`. The server credential selects the supplier.
- Do not copy a number from `withheld_facts`, `missing_facts`, or your own prior knowledge.
- Do not treat an inferred fire rating, warranty, or certification as confirmed because it sounds plausible.
- Do not send email, WhatsApp, or a form. Sharing a Showra URL is the handoff.

## Example

Buyer: "What is the VLT, SHGC, and unit price of LF-ARC-70?"

Verified VLT comes back as `70 %`, source `observed`. SHGC comes back with `value: null` and a capture request. Price comes back as `REFUSE_UNCONFIRMED_COMMERCIAL`.

Say: "Visible light transmission is 70%, from a warehouse spectrophotometer photo (observed, confirmed). Solar heat gain coefficient is not verified; I have asked the warehouse to measure it and I will not estimate it. Unit price is not a confirmed fact; use the inquiry page and sales will confirm it."
