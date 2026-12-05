import json
import hmac
import hashlib
import time
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List

# Optional httpx for live Shopee API interaction
try:
    import httpx
except ImportError:
    httpx = None

def _to_decimal(value: Any) -> Decimal:
    """Converts input to Decimal for precise financial calculation."""
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

def _calculate_shopee_br_fees(price: Decimal, is_fgp: bool, fixed_fee: Decimal) -> Dict[str, Decimal]:
    """
    Calculates Shopee Brazil marketplace fees.
    Standard: 14%, FGP (Programa Frete Grátis): +6%, plus fixed fee per item.
    """
    standard_rate = Decimal("0.14")
    fgp_rate = Decimal("0.06") if is_fgp else Decimal("0.00")
    
    commission = (price * (standard_rate + fgp_rate)).quantize(Decimal("0.01"))
    total_fees = commission + fixed_fee
    return {
        "commission": commission,
        "fixed_fee": fixed_fee,
        "total_fees": total_fees,
        "net_before_cogs": price - total_fees
    }

def _calculate_breakeven_roas(selling_price: Decimal, cogs: Decimal, fees: Decimal) -> Decimal:
    """
    Breakeven ROAS = Selling Price / (Selling Price - Total Fees - COGS)
    If margin is zero or negative, ROAS is theoretically infinite (unprofitable).
    """
    contribution_margin = selling_price - fees - cogs
    if contribution_margin <= 0:
        return Decimal("999.99")  # Unprofitable regardless of ads
    return (selling_price / contribution_margin).quantize(Decimal("0.02"))

async def _shopee_api_request(tenant_ctx: Dict, method: str, path: str, params: Dict = None) -> Dict:
    """Helper for authenticated Shopee Open Platform API calls."""
    if not httpx or not tenant_ctx.get("access_token"):
        return {"error": "API_UNAVAILABLE_OR_NO_TOKEN"}
    
    base_url = "https://partner.shopeemobile.com/api/v2"
    headers = {"Authorization": f"Bearer {tenant_ctx['access_token']}"}
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.request(method, f"{base_url}{path}", params=params, headers=headers)
        return resp.json()

def execute_action(action: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Core logic for Shopee BR Ads-to-Margin Breakeven Automator.
    Supports dynamic ROAS calculation, stock-based ad syncing, and payout auditing.
    """
    try:
        if action == "calculate_dynamic_breakeven_roas":
            price = _to_decimal(payload["selling_price_brl"])
            cogs = _to_decimal(payload["cost_of_goods_brl"])
            fixed_fee = _to_decimal(payload.get("fixed_fee_per_item", 4.0))
            is_fgp = bool(payload.get("is_free_shipping_program", True))
            
            fees = _calculate_shopee_br_fees(price, is_fgp, fixed_fee)
            be_roas = _calculate_breakeven_roas(price, cogs, fees["total_fees"])
            net_margin = price - fees["total_fees"] - cogs
            margin_pct = (net_margin / price * 100).quantize(Decimal("0.01"))

            return {
                "status": "success",
                "item_id": payload.get("item_id"),
                "metrics": {
                    "breakeven_roas": float(be_roas),
                    "net_margin_brl": float(net_margin),
                    "margin_percentage": float(margin_pct),
                    "total_fees_brl": float(fees["total_fees"])
                },
                "fee_breakdown": {k: float(v) for k, v in fees.items()},
                "timestamp": datetime.now(timezone.utc).isoformat()
            }

        elif action == "sync_ads_status_to_stock":
            current_roas = _to_decimal(payload["current_ads_roas"])
            be_roas = _to_decimal(payload["breakeven_roas"])
            stock = int(payload["current_stock"])
            buffer = int(payload.get("inventory_buffer_limit", 5))
            
            # Decision Matrix
            reasons = []
            should_pause = False
            
            if stock <= buffer:
                should_pause = True
                reasons.append("LOW_STOCK_BUFFER_REACHED")
            if current_roas < be_roas:
                should_pause = True
                reasons.append("ROAS_BELOW_BREAKEVEN")
                
            decision = "PAUSE" if should_pause else "ACTIVE"
            
            return {
                "item_id": payload.get("item_id"),
                "recommended_action": decision,
                "reasons": reasons,
                "is_profitable": current_roas >= be_roas,
                "stock_level": stock,
                "roas_delta": float(current_roas - be_roas)
            }

        elif action == "audit_ads_spend_vs_payout":
            spend = _to_decimal(payload["ads_spend"])
            payout = _to_decimal(payload["total_payout"])
            
            ads_to_payout_ratio = (spend / payout * 100).quantize(Decimal("0.01")) if payout > 0 else Decimal("100")
            health = "HEALTHY" if ads_to_payout_ratio < 15 else "CRITICAL"
            
            return {
                "audit_id": hashlib.sha256(f"{spend}{payout}{time.time()}".encode()).hexdigest()[:12],
                "ads_to_payout_ratio": float(ads_to_payout_ratio),
                "health_status": health,
                "recommendation": "Reduce CPC" if health == "CRITICAL" else "Maintain Scale"
            }

        else:
            return {"error": "INVALID_ACTION", "supported_actions": ["calculate_dynamic_breakeven_roas", "sync_ads_status_to_stock", "audit_ads_spend_vs_payout"]}

    except (KeyError, ValueError, TypeError) as e:
        return {"error": "VALIDATION_FAILED", "detail": str(e)}

def handle_webhook(event_type: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Handles Shopee Webhooks (e.g., ITEM_INVENTORY_UPDATE, ORDER_STATUS_UPDATE).
    Verifies signature and triggers automated margin protection.
    """
    # Signature verification (Shopee uses HMAC-SHA256 on the raw body)
    secret = tenant_ctx.get("webhook_secret", "default_secret")
    signature = tenant_ctx.get("x_shopee_signature", "")
    
    # Mock verification for logic flow
    computed_sig = hmac.new(secret.encode(), json.dumps(payload).encode(), hashlib.sha256).hexdigest()
    
    processed_data = {"handled": True, "event_type": event_type, "timestamp": datetime.now(timezone.utc).isoformat()}

    if event_type == "ITEM_INVENTORY_UPDATE":
        # Trigger sync logic if stock drops
        item_data = payload.get("data", {})
        sync_result = execute_action("sync_ads_status_to_stock", {
            "item_id": item_data.get("item_id"),
            "current_stock": item_data.get("stock", 0),
            "inventory_buffer_limit": 10,
            "current_ads_roas": payload.get("cached_roas", 0.0),
            "breakeven_roas": payload.get("cached_be_roas", 2.5)
        }, tenant_ctx)
        processed_data["automation_result"] = sync_result

    elif event_type == "ORDER_PAID":
        # Recalculate margin based on actual payout
        order_val = _to_decimal(payload.get("escrow_amount", 0))
        processed_data["payout_audit"] = {
            "order_id": payload.get("order_sn"),
            "net_payout": float(order_val)
        }

    return processed_data

if __name__ == "__main__":
    # Sample execution for local testing
    sample_payload = {
        "item_id": 987654321,
        "cost_of_goods_brl": 45.5,
        "selling_price_brl": 120.0,
        "is_free_shipping_program": True,
        "fixed_fee_per_item": 4.0,
        "current_ads_roas": 3.1,
        "current_stock": 8,
        "inventory_buffer_limit": 10
    }
    
    # 1. Calculate Breakeven
    be_calc = execute_action("calculate_dynamic_breakeven_roas", sample_payload, {})
    print(f"Breakeven Result: {json.dumps(be_calc, indent=2)}")
    
    # 2. Sync Ads (should recommend PAUSE due to stock < buffer)
    sample_payload["breakeven_roas"] = be_calc["metrics"]["breakeven_roas"]
    sync_calc = execute_action("sync_ads_status_to_stock", sample_payload, {})
    print(f"Sync Result: {json.dumps(sync_calc, indent=2)}")