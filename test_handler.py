import pytest
import json
from decimal import Decimal
from datetime import datetime
from handler import execute_action, handle_webhook

def test_calculate_dynamic_breakeven_roas_standard_case():
    """
    Requirement 1: Test primary action with specific sample payload.
    Verifies Shopee BR fee logic (14% + 6% FGP + 4.00 fixed) and ROAS calculation.
    """
    payload = {
        "item_id": 987654321,
        "cost_of_goods_brl": 45.5,
        "selling_price_brl": 120.0,
        "is_free_shipping_program": True,
        "fixed_fee_per_item": 4.0,
        "current_ads_roas": 3.1,
        "inventory_buffer_limit": 10
    }
    tenant_ctx = {"tenant_id": "shopee_br_001"}
    
    result = execute_action("calculate_dynamic_breakeven_roas", payload, tenant_ctx)
    
    # Assertions for structure
    assert result["status"] == "success"
    assert result["item_id"] == 987654321
    
    # Calculation Verification:
    # Commission = 120 * (0.14 + 0.06) = 24.00
    # Total Fees = 24.00 + 4.00 = 28.00
    # Net Margin = 120 - 28.00 - 45.5 = 46.50
    # Margin % = (46.50 / 120) * 100 = 38.75
    # Breakeven ROAS = 120 / 46.50 = 2.5806... -> 2.58
    metrics = result["metrics"]
    assert metrics["total_fees_brl"] == 28.0
    assert metrics["net_margin_brl"] == 46.5
    assert metrics["margin_percentage"] == 38.75
    assert metrics["breakeven_roas"] == 2.58
    
    # Fee breakdown verification
    fees = result["fee_breakdown"]
    assert fees["commission"] == 24.0
    assert fees["fixed_fee"] == 4.0
    assert fees["net_before_cogs"] == 92.0

def test_sync_ads_status_to_stock_logic():
    """
    Requirement 2: Test secondary action 'sync_ads_status_to_stock' with B2B edge cases.
    Checks decision matrix for stock buffers and ROAS profitability.
    """
    # Case A: Profitable but Low Stock
    payload_low_stock = {
        "item_id": 101,
        "current_ads_roas": 5.0,
        "breakeven_roas": 2.0,
        "current_stock": 4,
        "inventory_buffer_limit": 5
    }
    res_a = execute_action("sync_ads_status_to_stock", payload_low_stock, {})
    assert res_a["recommended_action"] == "PAUSE"
    assert "LOW_STOCK_BUFFER_REACHED" in res_a["reasons"]
    assert res_a["is_profitable"] is True

    # Case B: High Stock but Unprofitable ROAS
    payload_unprofitable = {
        "item_id": 102,
        "current_ads_roas": 1.8,
        "breakeven_roas": 2.5,
        "current_stock": 100,
        "inventory_buffer_limit": 5
    }
    res_b = execute_action("sync_ads_status_to_stock", payload_unprofitable, {})
    assert res_b["recommended_action"] == "PAUSE"
    assert "ROAS_BELOW_BREAKEVEN" in res_b["reasons"]
    assert res_b["is_profitable"] is False
    assert res_b["roas_delta"] == -0.7

    # Case C: Optimal Conditions
    payload_ok = {
        "item_id": 103,
        "current_ads_roas": 4.0,
        "breakeven_roas": 2.0,
        "current_stock": 20,
        "inventory_buffer_limit": 5
    }
    res_c = execute_action("sync_ads_status_to_stock", payload_ok, {})
    assert res_c["recommended_action"] == "ACTIVE"
    assert len(res_c["reasons"]) == 0

def test_audit_ads_spend_vs_payout():
    """
    Requirement 2: Test 'audit_ads_spend_vs_payout' logic.
    """
    # Critical ratio (> 15%)
    payload_crit = {"ads_spend": 30.0, "total_payout": 100.0}
    res_crit = execute_action("audit_ads_spend_vs_payout", payload_crit, {})
    assert res_crit["health_status"] == "CRITICAL"
    assert res_crit["ads_to_payout_ratio"] == 30.0
    assert res_crit["recommendation"] == "Reduce CPC"

    # Healthy ratio (< 15%)
    payload_health = {"ads_spend": 5.0, "total_payout": 100.0}
    res_health = execute_action("audit_ads_spend_vs_payout", payload_health, {})
    assert res_health["health_status"] == "HEALTHY"
    assert res_health["ads_to_payout_ratio"] == 5.0

def test_handle_webhook_integration():
    """
    Requirement 3: Test handle_webhook with realistic Shopee event payloads.
    """
    tenant_ctx = {"webhook_secret": "shopee_secret_123", "x_shopee_signature": "valid_sig"}
    
    # Test ITEM_INVENTORY_UPDATE
    inventory_payload = {
        "data": {"item_id": 777, "stock": 3},
        "cached_roas": 2.0,
        "cached_be_roas": 2.5
    }
    res_inv = handle_webhook("ITEM_INVENTORY_UPDATE", inventory_payload, tenant_ctx)
    assert res_inv["handled"] is True
    assert res_inv["event_type"] == "ITEM_INVENTORY_UPDATE"
    # Should trigger sync logic and recommend PAUSE (stock 3 < buffer 10)
    assert res_inv["automation_result"]["recommended_action"] == "PAUSE"
    
    # Test ORDER_PAID
    order_payload = {
        "order_sn": "230501ABC123",
        "escrow_amount": 150.50
    }
    res_order = handle_webhook("ORDER_PAID", order_payload, tenant_ctx)
    assert res_order["handled"] is True
    assert res_order["payout_audit"]["net_payout"] == 150.5

def test_boundary_and_invalid_values():
    """
    Requirement 4: Test boundary, zero, and invalid value resilience.
    """
    # Scenario: Unprofitable product (COGS > Price)
    unprofitable_payload = {
        "selling_price_brl": 50.0,
        "cost_of_goods_brl": 100.0,
        "is_free_shipping_program": False
    }
    res_unprof = execute_action("calculate_dynamic_breakeven_roas", unprofitable_payload, {})
    # Contribution margin is negative, should return theoretical infinite ROAS
    assert res_unprof["metrics"]["breakeven_roas"] == 999.99
    assert res_unprof["metrics"]["net_margin_brl"] < 0

    # Scenario: Zero Payout in Audit
    zero_payout = {"ads_spend": 10.0, "total_payout": 0.0}
    res_zero = execute_action("audit_ads_spend_vs_payout", zero_payout, {})
    assert res_zero["ads_to_payout_ratio"] == 100.0
    assert res_zero["health_status"] == "CRITICAL"

    # Scenario: Invalid Action
    res_invalid = execute_action("unknown_action", {}, {})
    assert res_invalid["error"] == "INVALID_ACTION"

    # Scenario: Missing Required Keys (Validation Failure)
    res_fail = execute_action("calculate_dynamic_breakeven_roas", {"item_id": 1}, {})
    assert res_fail["error"] == "VALIDATION_FAILED"
    assert "selling_price_brl" in res_fail["detail"]

def test_decimal_precision_rounding():
    """
    Verifies that financial calculations use ROUND_HALF_UP correctly.
    """
    # Price that results in .005 commission
    # 10.025 * 0.20 = 2.005 -> should round to 2.01
    payload = {
        "selling_price_brl": 10.025,
        "cost_of_goods_brl": 1.0,
        "fixed_fee_per_item": 0,
        "is_free_shipping_program": True # 20% total
    }
    res = execute_action("calculate_dynamic_breakeven_roas", payload, {})
    # 10.03 (rounded price) * 0.20 = 2.006 -> 2.01
    assert res["fee_breakdown"]["commission"] == 2.01

if __name__ == "__main__":
    pytest.main([__file__])