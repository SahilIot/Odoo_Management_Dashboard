#!/usr/bin/env bash
# Removes the files of the deleted Purchase sections. Run from the project folder (the git root is the parent of "working").
# Review the list first. "git rm" keeps everything recoverable from git history.
set -euo pipefail
cd "$(dirname "$0")"
git rm -f -- \
  app/api/purchase_intelligence.py \
  app/purchases/attention.py \
  app/purchases/cache.py \
  app/purchases/intelligence.py \
  app/purchases/service.py \
  app/sync/purchase_cache.py \
  desktop/api/attention_models.py \
  desktop/api/intelligence_models.py \
  desktop/api/receipt_models.py \
  desktop/ui/attention_section.py \
  desktop/ui/charts.py \
  desktop/ui/delayed_receipts_section.py \
  desktop/ui/follow_up_section.py \
  desktop/ui/orders_section.py \
  desktop/ui/purchase_detail.py \
  desktop/ui/purchase_intelligence.py \
  desktop/ui/purchase_intelligence_page.py \
  desktop/ui/purchase_page.py \
  desktop/ui/receipt_section.py \
  desktop/ui/supplier_section.py \
  tests/desktop/test_attention_section.py \
  tests/desktop/test_delayed_receipts.py \
  tests/desktop/test_follow_up_section.py \
  tests/desktop/test_intelligence_models_client.py \
  tests/desktop/test_intelligence_ui.py \
  tests/desktop/test_orders_section.py \
  tests/desktop/test_purchase_detail_and_views.py \
  tests/desktop/test_purchase_intelligence_page.py \
  tests/desktop/test_purchase_page.py \
  tests/desktop/test_supplier_section.py \
  tests/test_purchase_age_schedule_filters.py \
  tests/test_purchase_api.py \
  tests/test_purchase_attention.py \
  tests/test_purchase_cache.py \
  tests/test_purchase_follow_up_people.py \
  tests/test_purchase_intelligence.py \
  tests/test_purchase_sorting.py \
  tests/test_purchase_sync_status.py \
  tests/desktop/test_charts.py
echo "Removed. Now run: pytest -q"
