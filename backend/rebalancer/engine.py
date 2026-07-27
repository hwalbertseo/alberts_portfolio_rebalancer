from __future__ import annotations

import datetime as dt
import json
import math
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pytz

from tradier_connector.connector import TradierConnector

from .market_calendar import EASTERN, is_first_trading_day, is_market_order_window, is_trading_day, next_trading_day, now_et
from .storage import RebalancerStore


class BrokerOrderSkipped(RuntimeError):
    """Raised when a planned order is safely skipped instead of treated as fatal."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.details = details or {}


class RebalanceEngine:
    """Implements the strategy in rebalancing_bot_spec.md.

    The engine is deliberately rule-based. It treats non-core positions as a
    read-only play sleeve, keeps the cash floor intact, and separates sell-funded
    buys into a pending queue so a cash account never buys with same-day unsettled
    proceeds.
    """

    def __init__(self, store: RebalancerStore, connector: Optional[TradierConnector] = None):
        self.store = store
        self.connector = connector or TradierConnector()

    def snapshot(self) -> Dict[str, Any]:
        config = self.store.get_config()
        positions_payload = self.connector.get_positions()
        balances_payload = self.connector.get_balances()
        positions = self._extract_positions(positions_payload)
        symbols = [p["symbol"] for p in positions]
        quote_map = self._quote_map(symbols)

        cash = self._extract_cash(balances_payload)
        enriched: List[Dict[str, Any]] = []
        for pos in positions:
            symbol = pos["symbol"]
            quote = quote_map.get(symbol, {})
            qty = _to_float(pos.get("quantity"))
            cost_basis = _to_float(pos.get("cost_basis"))
            price = _to_float(
                quote.get("last")
                or quote.get("close")
                or quote.get("bid")
                or quote.get("ask")
                or pos.get("last_price")
                or pos.get("price")
            )
            market_value = _to_float(pos.get("market_value"))
            if not market_value and price and qty:
                market_value = price * qty
            enriched.append(
                {
                    "symbol": symbol,
                    "quantity": qty,
                    "price": price,
                    "market_value": market_value,
                    "cost_basis": cost_basis,
                    "avg_cost": cost_basis / qty if qty else 0.0,
                    "raw": pos,
                }
            )

        target_weights = {str(k).upper(): float(v) for k, v in config["target_weights"].items()}
        core_symbols = set(target_weights)
        core_positions = [p for p in enriched if p["symbol"] in core_symbols]
        play_positions = [p for p in enriched if p["symbol"] not in core_symbols]

        core_by_symbol = {p["symbol"]: p for p in core_positions}
        positions_value = sum(p["market_value"] for p in enriched)
        total_account_value = positions_value + cash["total_cash"]
        total_account_value = max(total_account_value, 0.0)
        floor_dollars = config["cash_floor"] * total_account_value

        core_rows: List[Dict[str, Any]] = []
        for symbol, target in target_weights.items():
            pos = core_by_symbol.get(symbol, {"symbol": symbol, "quantity": 0.0, "price": 0.0, "market_value": 0.0, "cost_basis": 0.0, "avg_cost": 0.0})
            price = pos.get("price") or quote_map.get(symbol, {}).get("last") or quote_map.get(symbol, {}).get("close") or 0.0
            market_value = float(pos.get("market_value") or 0.0)
            cost_basis = float(pos.get("cost_basis") or 0.0)
            weight = (market_value / total_account_value) if total_account_value else 0.0
            lower, upper = self._triggers_for_symbol(symbol, target, config)
            core_rows.append(
                {
                    "symbol": symbol,
                    "quantity": float(pos.get("quantity") or 0.0),
                    "price": float(price or 0.0),
                    "market_value": market_value,
                    "cost_basis": cost_basis,
                    "avg_cost": float(pos.get("avg_cost") or 0.0),
                    "unrealized_pl": market_value - cost_basis if cost_basis else 0.0,
                    "weight": weight,
                    "target_weight": target,
                    "target_dollars": target * total_account_value,
                    "lower_trigger": lower,
                    "upper_trigger": upper,
                    "drift_weight": weight - target,
                    "drift_dollars": market_value - target * total_account_value,
                }
            )

        play_value = sum(p["market_value"] for p in play_positions)
        return {
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            "config": config,
            "balances": cash,
            "total_account_value": total_account_value,
            "positions_value": positions_value,
            "cash_floor_dollars": floor_dollars,
            "cash_above_floor": max(0.0, cash["settled_cash"] - floor_dollars),
            "core_value": sum(row["market_value"] for row in core_rows),
            "play_value": play_value,
            "core": core_rows,
            "play": [
                {
                    "symbol": p["symbol"],
                    "quantity": p["quantity"],
                    "price": p["price"],
                    "market_value": p["market_value"],
                    "cost_basis": p.get("cost_basis", 0.0),
                    "avg_cost": p.get("avg_cost", 0.0),
                    "unrealized_pl": p["market_value"] - p.get("cost_basis", 0.0) if p.get("cost_basis") else 0.0,
                    "weight": p["market_value"] / total_account_value if total_account_value else 0.0,
                }
                for p in play_positions
            ],
            "raw_balances": balances_payload,
        }

    def run(
        self,
        trigger: str = "manual",
        dry_run: Optional[bool] = None,
        force: bool = False,
        allow_live: bool = False,
    ) -> Dict[str, Any]:
        started_at = dt.datetime.now(dt.timezone.utc).isoformat()
        run_id = f"reb-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
        config = self.store.get_config()
        effective_dry_run = config["dry_run"] if dry_run is None else bool(dry_run)
        live_requested = not effective_dry_run
        local_now = now_et()
        today = local_now.date()

        try:
            snapshot = self.snapshot()
            pending_sells = self.store.pending_sells_for_reconciliation()
            due_pending = self.store.due_pending_buys(today.isoformat())
            pending_work_count = self.store.active_workflow_count() if hasattr(self.store, "active_workflow_count") else 0
            pending_work_exists = bool(pending_work_count or pending_sells or self.store.list_pending_buys(include_done=False, limit=1))
            portfolio_change = self._portfolio_change_status(
                snapshot=snapshot,
                config=config,
                suppress=bool(config.get("suppress_change_trigger_while_orders_pending", True) and pending_work_exists),
            )
            due = self._is_due(
                trigger=trigger,
                force=force,
                config=config,
                today=today,
                due_pending=bool(due_pending or pending_sells),
                portfolio_changed=bool(portfolio_change.get("changed")),
            )
            market_open = is_market_order_window(local_now)
            blocked_by_market_window = False

            planned: Dict[str, Any] = {
                "sell_orders": [],
                "buy_orders": [],
                "pending_buy_orders": [],
                "skipped_orders": [],
                "trigger_reasons": [],
                "notes": [],
            }
            reconciliation = {"pending_sells_checked": [], "pending_buys_created": [], "errors": []}

            if portfolio_change.get("initialized"):
                planned["notes"].append("Initialized portfolio-change baseline. Future manual play/cash changes can trigger an evaluation.")
            elif portfolio_change.get("changed"):
                planned["trigger_reasons"].append(str(portfolio_change.get("reason") or "portfolio/play sleeve changed"))
            elif portfolio_change.get("suppressed"):
                planned["notes"].append("Portfolio-change trigger suppressed while settlement/order workflow is pending.")

            if not due:
                self._store_portfolio_fingerprint(snapshot)
                run = self._finish_run(
                    run_id,
                    trigger,
                    effective_dry_run,
                    "skipped",
                    "Not due. Scheduled runs evaluate on first trading day, pending settlement/order reconciliation, or portfolio/play-cash changes.",
                    started_at,
                    snapshot,
                    planned,
                    {"submitted_orders": [], "errors": [], "reconciliation": reconciliation},
                )
                return self.store.record_run(run)

            if live_requested and not config["trading_enabled"]:
                planned["notes"].append("Live orders were requested, but trading_enabled is false. Returned plan only.")
                effective_dry_run = True

            if live_requested and not allow_live:
                planned["notes"].append("Live orders were requested without allow_live=True. Returned plan only.")
                effective_dry_run = True

            if live_requested and not effective_dry_run:
                if config.get("enforce_market_order_window", False) and not market_open:
                    planned["notes"].append("Market order window is closed. Returned plan only. Monthly due flag was NOT consumed, so the scheduler can try again later.")
                    effective_dry_run = True
                    blocked_by_market_window = True
                elif not market_open:
                    planned["notes"].append("Market order window guard is disabled; attempting live submission now. Broker may queue or reject outside regular hours, and the result will be recorded here.")

            # Reconcile already-submitted sell orders before planning settlement buys.
            # This can safely run even in Phase 0 monitor mode because it does not
            # create any new sell decisions; it only releases buys after actual fills.
            if pending_sells:
                reconciliation = self._reconcile_pending_sells(config=config, run_id=run_id, poll=False)
                if reconciliation["pending_sells_checked"]:
                    planned["trigger_reasons"].append("pending_sell_fill_reconciliation")
                planned["notes"].extend(reconciliation.get("notes", []))
                # New pending buys may have been created by reconciliation.
                due_pending = self.store.due_pending_buys(today.isoformat())

            if due_pending:
                pending_result = self._plan_due_pending_buys(snapshot, due_pending, config)
                planned["buy_orders"].extend(pending_result["buy_orders"])
                planned["skipped_orders"].extend(pending_result["skipped_orders"])
                planned["trigger_reasons"].append("settled_pending_buys")

            # When a sell/settlement workflow exists, do NOT start a fresh core
            # rebalance. This prevents overlapping monthly/manual/change-trigger
            # workflows from selling the same overweight ETF twice while the first
            # sell has not finished settling into its destination buy. Existing
            # workflow work above is still allowed: reconcile sell fills and submit
            # already-due pending buys using settled cash.
            new_rebalance_locked = bool(
                pending_work_exists and config.get("block_new_rebalance_while_workflow_pending", True)
            )
            if new_rebalance_locked:
                planned["notes"].append(
                    f"Pending workflow lock active ({pending_work_count} open item(s)): skipped new core rebalance planning; only reconciliation/due buys are allowed."
                )
                status = "planned" if planned.get("buy_orders") else "locked"
                message = "Pending workflow lock: no new rebalance orders planned."
                execution = {"submitted_orders": [], "errors": [], "reconciliation": reconciliation}
                if not effective_dry_run and planned.get("buy_orders"):
                    execution = self._execute_plan(planned, snapshot, config, run_id, today)
                    status = "submitted" if execution["submitted_orders"] and not execution["errors"] else "error" if execution["errors"] else "locked"
                    message = "Executed due pending buys under workflow lock." if execution["submitted_orders"] else message
                monthly_consumed = not blocked_by_market_window
                if not effective_dry_run and status == "error" and not execution.get("submitted_orders"):
                    monthly_consumed = False
                    planned["notes"].append("Live broker submission failed before any order was accepted; monthly due flag was NOT consumed, so the scheduler can retry.")
                self._mark_month_evaluated_if_needed(trigger, today, consumed=monthly_consumed)
                self._store_portfolio_fingerprint(snapshot)
                run = self._finish_run(
                    run_id, trigger, effective_dry_run, status, message, started_at, snapshot, planned, execution
                )
                return self.store.record_run(run)

            # Phase 0 monitor/hold prevents new rebalance orders, but it should not
            # block due pending buys generated by an earlier live sell workflow.
            if config["phase"] == "phase0" and config["phase0_mode"] in {"monitor", "hold"} and not due_pending:
                planned["notes"].append("Phase 0 monitor/hold mode: no new rebalance orders are allowed by design.")
                self._mark_month_evaluated_if_needed(trigger, today, consumed=not blocked_by_market_window)
                self._store_portfolio_fingerprint(snapshot)
                run = self._finish_run(
                    run_id,
                    trigger,
                    True,
                    "monitor",
                    "Snapshot completed in Phase 0 monitor/hold mode. No new orders generated.",
                    started_at,
                    snapshot,
                    planned,
                    {"submitted_orders": [], "errors": [], "reconciliation": reconciliation},
                )
                return self.store.record_run(run)

            if config["phase"] == "phase0" and config["phase0_mode"] == "light_derisk":
                if not self.store.get_state("phase0_light_derisk_done", False):
                    phase0_plan = self._plan_phase0_light_derisk(snapshot, config)
                    self._merge_plan(planned, phase0_plan)
                else:
                    planned["notes"].append("Phase 0 light de-risk was already completed; monitoring only.")
            elif config["phase"] in {"build", "steady"}:
                rebalance_plan = self._plan_steady_rebalance(snapshot, config)
                self._merge_plan(planned, rebalance_plan)

            execution = {"submitted_orders": [], "errors": [], "reconciliation": reconciliation}
            if effective_dry_run:
                status = "planned" if self._has_any_order(planned) else "no_action"
                message = "Dry-run plan generated." if self._has_any_order(planned) else "No rebalance needed."
            else:
                execution = self._execute_plan(planned, snapshot, config, run_id, today)
                if planned["pending_buy_orders"] and execution.get("submitted_orders"):
                    sell_queue_result = self._reconcile_pending_sells(config=config, run_id=run_id, poll=True)
                    execution.setdefault("reconciliation", {}).update(sell_queue_result)
                    planned["notes"].extend(sell_queue_result.get("notes", []))
                status = "submitted" if execution["submitted_orders"] and not execution["errors"] else "error" if execution["errors"] else "no_action"
                message = "Live orders submitted." if execution["submitted_orders"] else "No live orders submitted."
                if config["phase"] == "phase0" and config["phase0_mode"] == "light_derisk" and planned["sell_orders"]:
                    self.store.set_state("phase0_light_derisk_done", True)

            if config["phase"] in {"build", "steady"}:
                monthly_consumed = not blocked_by_market_window
                if not effective_dry_run and status == "error" and not execution.get("submitted_orders"):
                    monthly_consumed = False
                    planned["notes"].append("Live broker submission failed before any order was accepted; monthly due flag was NOT consumed, so the scheduler can retry.")
                self._mark_month_evaluated_if_needed(trigger, today, consumed=monthly_consumed)
            self._store_portfolio_fingerprint(snapshot)

            run = self._finish_run(
                run_id,
                trigger,
                effective_dry_run,
                status,
                message,
                started_at,
                snapshot,
                planned,
                execution,
            )
            return self.store.record_run(run)
        except Exception as exc:
            finished_at = dt.datetime.now(dt.timezone.utc).isoformat()
            run = {
                "run_id": run_id,
                "trigger": trigger,
                "dry_run": effective_dry_run,
                "status": "error",
                "message": f"{type(exc).__name__}: {exc}",
                "started_at": started_at,
                "finished_at": finished_at,
                "snapshot": None,
                "plan": {},
                "execution": {"submitted_orders": [], "errors": [f"{type(exc).__name__}: {exc}"]},
            }
            return self.store.record_run(run)

    def _plan_steady_rebalance(self, snapshot: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
        plan = {"sell_orders": [], "buy_orders": [], "pending_buy_orders": [], "skipped_orders": [], "trigger_reasons": [], "notes": []}
        tav = float(snapshot["total_account_value"])
        if tav <= 0:
            plan["notes"].append("Total account value is zero; cannot rebalance.")
            return plan

        rows = {row["symbol"]: row for row in snapshot["core"]}
        min_order = float(config["min_order_dollars"])
        target_weights = config["target_weights"]

        direct_sell_dollars: Dict[str, float] = {}
        direct_buy_dollars: Dict[str, float] = {}

        for symbol, row in rows.items():
            weight = row["weight"]
            target = row["target_weight"]
            if symbol == "QQQ":
                if weight >= config["qqq_upper_trigger"]:
                    dest_dollars = config["qqq_upper_destination"] * tav
                    sell_dollars = max(0.0, row["market_value"] - dest_dollars)
                    if sell_dollars >= min_order:
                        direct_sell_dollars[symbol] = sell_dollars
                        plan["trigger_reasons"].append(f"QQQ >= {config['qqq_upper_trigger']:.1%}; trim only to {config['qqq_upper_destination']:.1%}")
                elif weight < target - config["abs_band"]:
                    buy_dollars = max(0.0, target * tav - row["market_value"])
                    if buy_dollars >= min_order:
                        direct_buy_dollars[symbol] = buy_dollars
                        plan["trigger_reasons"].append(f"QQQ < {(target - config['abs_band']):.1%}; buy back toward target")
                continue

            lower, upper = self._triggers_for_symbol(symbol, target, config)
            if weight <= lower:
                buy_dollars = max(0.0, target * tav - row["market_value"])
                if buy_dollars >= min_order:
                    direct_buy_dollars[symbol] = buy_dollars
                    plan["trigger_reasons"].append(f"{symbol} below lower band {lower:.2%}")
            elif weight >= upper:
                sell_dollars = max(0.0, row["market_value"] - target * tav)
                if sell_dollars >= min_order:
                    direct_sell_dollars[symbol] = sell_dollars
                    plan["trigger_reasons"].append(f"{symbol} above upper band {upper:.2%}")

        for symbol, dollars in direct_sell_dollars.items():
            order = self._make_order(snapshot, symbol, "sell", dollars, f"rebalance_sell_{symbol}")
            if order:
                plan["sell_orders"].append(order)

        sell_proceeds = sum(o["dollars"] for o in plan["sell_orders"])

        # Immediate buys can use settled cash above floor only. Same-day sell proceeds
        # are never counted as buyable cash in a cash account.
        immediate_buyable = max(
            0.0,
            float(snapshot["balances"]["settled_cash"]) - float(snapshot["cash_floor_dollars"]) - float(config["min_cash_buffer_dollars"]),
        )
        immediate_buy_allocations = self._allocate_buys(direct_buy_dollars, immediate_buyable, rows)
        for symbol, dollars in immediate_buy_allocations.items():
            order = self._make_order(snapshot, symbol, "buy", dollars, f"rebalance_buy_{symbol}_from_settled_cash")
            if order:
                plan["buy_orders"].append(order)

        unfunded_buys = {
            symbol: max(0.0, direct_buy_dollars.get(symbol, 0.0) - immediate_buy_allocations.get(symbol, 0.0))
            for symbol in direct_buy_dollars
        }
        unfunded_buys = {symbol: dollars for symbol, dollars in unfunded_buys.items() if dollars >= min_order}

        # If there are lower-band deficits and not enough spare cash, sell the most
        # overweight core ETF(s), but preserve the QQQ asymmetric rule: QQQ between
        # 27% and 40% is not a funding source for other sleeves.
        if unfunded_buys:
            raise_needed = sum(unfunded_buys.values())
            funding_sells = self._funding_sells(rows, raise_needed, config, existing_sells=direct_sell_dollars)
            for symbol, dollars in funding_sells.items():
                existing = next((o for o in plan["sell_orders"] if o["symbol"] == symbol), None)
                if existing:
                    existing["dollars"] += dollars
                    existing["quantity"] = self._quantity_for_order(symbol, existing["dollars"], snapshot, "sell")
                    existing["reason"] += "+funding_underweight_buys"
                else:
                    order = self._make_order(snapshot, symbol, "sell", dollars, f"fund_underweight_buys_{symbol}")
                    if order:
                        plan["sell_orders"].append(order)
            additional_proceeds = sum(funding_sells.values())
            pending_alloc = self._allocate_buys(unfunded_buys, additional_proceeds, rows)
            for symbol, dollars in pending_alloc.items():
                order = self._make_order(snapshot, symbol, "buy", dollars, f"pending_after_settlement_{symbol}")
                if order:
                    plan["pending_buy_orders"].append(order)

        # Proceeds from direct upper-band sells should be reinvested after settlement
        # into the most-underweight core ETFs, while still not touching play holdings.
        already_planned_buys: Dict[str, float] = {}
        for order in list(plan["buy_orders"]) + list(plan["pending_buy_orders"]):
            already_planned_buys[order["symbol"]] = already_planned_buys.get(order["symbol"], 0.0) + float(order["dollars"])

        spare_sell_proceeds = max(0.0, sell_proceeds - sum(o["dollars"] for o in plan["pending_buy_orders"]))
        if spare_sell_proceeds >= min_order:
            underweights = self._underweight_deficits(rows, exclude=set(direct_sell_dollars))
            underweights = {
                symbol: max(0.0, dollars - already_planned_buys.get(symbol, 0.0))
                for symbol, dollars in underweights.items()
            }
            underweights = {symbol: dollars for symbol, dollars in underweights.items() if dollars >= min_order}
            pending_alloc = self._allocate_buys(underweights, spare_sell_proceeds, rows)
            for symbol, dollars in pending_alloc.items():
                order = self._make_order(snapshot, symbol, "buy", dollars, f"reinvest_upper_band_sell_after_settlement_{symbol}")
                if order:
                    plan["pending_buy_orders"].append(order)

        final_planned_buys: Dict[str, float] = {}
        for order in list(plan["buy_orders"]) + list(plan["pending_buy_orders"]):
            final_planned_buys[order["symbol"]] = final_planned_buys.get(order["symbol"], 0.0) + float(order["dollars"])
        for symbol, dollars in direct_buy_dollars.items():
            remaining = max(0.0, dollars - final_planned_buys.get(symbol, 0.0))
            if remaining >= min_order:
                plan["skipped_orders"].append(
                    {
                        "symbol": symbol,
                        "side": "buy",
                        "dollars": remaining,
                        "reason": "insufficient settled cash and no allowed overweight core funding source",
                    }
                )

        if not self._has_any_order(plan) and not plan["trigger_reasons"]:
            plan["notes"].append("All core ETF weights are inside their bands. Do nothing.")

        return plan

    def _plan_phase0_light_derisk(self, snapshot: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
        plan = {"sell_orders": [], "buy_orders": [], "pending_buy_orders": [], "skipped_orders": [], "trigger_reasons": [], "notes": []}
        rows = {row["symbol"]: row for row in snapshot["core"]}
        qqq = rows.get("QQQ")
        if not qqq or qqq["market_value"] <= 0:
            plan["notes"].append("Phase 0 light de-risk requested, but no QQQ position was found.")
            return plan
        sell_dollars = min(float(config["phase0_derisk_sell_dollars"]), max(0.0, qqq["market_value"] - float(config["min_order_dollars"])))
        if sell_dollars < float(config["min_order_dollars"]):
            plan["notes"].append("Phase 0 light de-risk amount is below min order size.")
            return plan
        sell_order = self._make_order(snapshot, "QQQ", "sell", sell_dollars, "phase0_light_derisk_sell_qqq")
        if sell_order:
            plan["sell_orders"].append(sell_order)
            plan["trigger_reasons"].append("Phase 0 one-time light de-risk option")
        for symbol, share in config["phase0_derisk_split"].items():
            dollars = sell_dollars * float(share)
            order = self._make_order(snapshot, symbol, "buy", dollars, f"phase0_light_derisk_buy_{symbol}_after_settlement")
            if order:
                plan["pending_buy_orders"].append(order)
        return plan

    def _plan_due_pending_buys(self, snapshot: Dict[str, Any], pending: List[Dict[str, Any]], config: Dict[str, Any]) -> Dict[str, Any]:
        plan = {"buy_orders": [], "skipped_orders": []}
        buyable = max(
            0.0,
            float(snapshot["balances"]["settled_cash"]) - float(snapshot["cash_floor_dollars"]) - float(config["min_cash_buffer_dollars"]),
        )
        for item in pending:
            dollars = min(float(item["dollars"]), buyable)
            if dollars < float(config["min_order_dollars"]):
                plan["skipped_orders"].append(
                    {
                        "pending_id": item["id"],
                        "symbol": item["symbol"],
                        "side": "buy",
                        "dollars": float(item["dollars"]),
                        "reason": "pending buy is due, but settled cash above floor is insufficient",
                    }
                )
                continue
            order = self._make_order(snapshot, item["symbol"], "buy", dollars, f"settled_pending_buy_id_{item['id']}")
            if order:
                order["pending_id"] = item["id"]
                plan["buy_orders"].append(order)
                buyable -= dollars
        return plan

    def _sell_workflow_intents(self, plan: Dict[str, Any], run_id: str, today: dt.date, config: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
        sells = list(plan.get("sell_orders") or [])
        pending_buys = list(plan.get("pending_buy_orders") or [])
        if not sells or not pending_buys:
            return {}
        total_sell_dollars = sum(float(o.get("dollars") or 0.0) for o in sells)
        if total_sell_dollars <= 0:
            return {}
        settlement_date = self._next_settlement_date(today, config).isoformat()
        out: Dict[int, Dict[str, Any]] = {}
        for sell in sells:
            sell_dollars = float(sell.get("dollars") or 0.0)
            share = sell_dollars / total_sell_dollars if total_sell_dollars else 0.0
            allocated_buys = []
            for buy in pending_buys:
                dollars = round(float(buy.get("dollars") or 0.0) * share, 2)
                if dollars >= float(config.get("min_order_dollars") or 0.0):
                    allocated_buys.append({"symbol": buy.get("symbol"), "dollars": dollars, "reason": buy.get("reason")})
            if allocated_buys:
                out[id(sell)] = {
                    "symbol": sell.get("symbol"),
                    "dollars": sell_dollars,
                    "quantity": sell.get("quantity"),
                    "reason": sell.get("reason"),
                    "source_run_id": run_id,
                    "settlement_date": settlement_date,
                    "planned_buys": allocated_buys,
                    "payload": sell,
                }
        return out

    @staticmethod
    def _safe_broker_tag(value: Any, max_len: int = 80) -> str:
        """Return a Tradier-safe order tag.

        Tradier rejects tags containing characters such as ':' before it even
        validates the actual order.  Keep the broker-facing tag deliberately
        conservative: ASCII letters and digits only.  The local DB can still
        store richer metadata in the run/order payload, so the broker tag should
        never be allowed to block execution.
        """
        cleaned = "".join(ch for ch in str(value or "") if ch.isascii() and ch.isalnum())
        return cleaned[:max_len]

    def _order_tag(self, config: Dict[str, Any], run_id: str, order: Dict[str, Any]) -> str:
        raw_prefix = config.get("order_tag_prefix") or "stonksrebalancer"
        prefix = self._safe_broker_tag(raw_prefix, max_len=24) or "stonksrebalancer"
        symbol = self._safe_broker_tag(str(order.get("symbol") or "UNK").upper(), max_len=8) or "UNK"
        side = self._safe_broker_tag(str(order.get("side") or "order").lower(), max_len=8) or "order"
        run_part = self._safe_broker_tag(run_id, max_len=28) or dt.datetime.now(dt.timezone.utc).strftime("reb%Y%m%d%H%M%S")
        suffix = uuid.uuid4().hex[:6]
        return self._safe_broker_tag(f"{prefix}{run_part}{side}{symbol}{suffix}", max_len=80)

    def _next_settlement_date(self, today: dt.date, config: Dict[str, Any]) -> dt.date:
        """Return the next open market day using Tradier's calendar when available.

        The local NYSE-style calendar is only a fallback. This matters for
        Friday/holiday sell workflows: settlement-dated buys should not be
        released on a weekend or market holiday.
        """
        if config.get("use_tradier_calendar_for_settlement", True):
            try:
                search_months = [(today.year, today.month)]
                if today.month == 12:
                    search_months.append((today.year + 1, 1))
                else:
                    search_months.append((today.year, today.month + 1))
                open_days: List[dt.date] = []
                for year, month in search_months:
                    payload = self.connector.get_market_calendar(month=month, year=year)
                    open_days.extend(self._extract_open_calendar_days(payload))
                future_open_days = sorted(day for day in open_days if day > today)
                if future_open_days:
                    return future_open_days[0]
            except Exception:
                pass
        return next_trading_day(today)

    @staticmethod
    def _extract_open_calendar_days(payload: Any) -> List[dt.date]:
        out: List[dt.date] = []

        def walk(value: Any) -> None:
            if isinstance(value, list):
                for item in value:
                    walk(item)
                return
            if not isinstance(value, dict):
                return
            raw_date = value.get("date")
            status = str(value.get("status") or "").lower()
            if raw_date and (not status or status == "open"):
                try:
                    out.append(dt.date.fromisoformat(str(raw_date)[:10]))
                except Exception:
                    pass
            for child in value.values():
                if isinstance(child, (list, dict)):
                    walk(child)

        walk(payload)
        return out

    def _execute_plan(self, plan: Dict[str, Any], snapshot: Dict[str, Any], config: Dict[str, Any], run_id: str, today: dt.date) -> Dict[str, Any]:
        submitted: List[Dict[str, Any]] = []
        errors: List[str] = []
        skipped: List[Dict[str, Any]] = []
        cash_floor = float(snapshot["cash_floor_dollars"])
        settled_cash_remaining = float(snapshot["balances"]["settled_cash"])
        sell_workflows = self._sell_workflow_intents(plan, run_id, today, config)
        # Sells are submitted before buys. Buys here are only buys funded by settled cash
        # or already-settled pending work; sell-funded buys remain queued and are not
        # counted as same-day buyable cash.
        for order in list(plan.get("sell_orders") or []) + list(plan.get("buy_orders") or []):
            pending_sell_id = None
            try:
                tag = self._order_tag(config, run_id, order)
                order["workflow_tag"] = tag
                if order["side"] == "sell" and sell_workflows.get(id(order)):
                    intent_payload = {**sell_workflows[id(order)], "workflow_tag": tag}
                    pending_sell_id = self.store.create_pending_sell_intent(intent_payload)
                if order["side"] == "buy":
                    max_buyable = max(0.0, settled_cash_remaining - cash_floor)
                    if order["dollars"] > max_buyable + 0.01 and config.get("settled_cash_only", True):
                        raise ValueError("buy would breach settled-cash-only floor guard")
                submit_result = self._submit_broker_order(
                    order=order,
                    snapshot=snapshot,
                    config=config,
                    tag=tag,
                )
                response = submit_result["response"]
                submitted_order = {**order, **submit_result.get("order_updates", {})}
                order_id = self._extract_order_id(response)
                submitted_payload = {**submitted_order, "tradier_order_id": order_id, "tradier_response": response}
                if pending_sell_id:
                    self.store.update_pending_sell(int(pending_sell_id), {
                        "status": "pending",
                        "tradier_order_id": order_id,
                        "workflow_tag": tag,
                        "submitted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "execution_payload_json": submitted_payload,
                    })
                    submitted_payload["pending_sell_id"] = pending_sell_id
                submitted.append(submitted_payload)
                if order["side"] == "buy":
                    settled_cash_remaining -= float(order["dollars"])
                if order.get("pending_id"):
                    self.store.mark_pending_done(int(order["pending_id"]), run_id, submitted_payload)
            except BrokerOrderSkipped as exc:
                skip_payload = {
                    **order,
                    **exc.details,
                    "skip_reason": str(exc),
                    "run_id": run_id,
                }
                planned_skips = plan.setdefault("skipped_orders", [])
                planned_skips.append(skip_payload)
                skipped.append(skip_payload)
                if order.get("pending_id"):
                    self.store.mark_pending_cancelled(int(order["pending_id"]), skip_payload)
                if pending_sell_id:
                    self.store.update_pending_sell(int(pending_sell_id), {
                        "status": "cancelled",
                        "last_status": "skipped",
                        "execution_payload_json": skip_payload,
                    })
            except Exception as exc:
                if pending_sell_id:
                    self.store.update_pending_sell(int(pending_sell_id), {
                        "status": "cancelled",
                        "last_status": "submit_error",
                        "execution_payload_json": {"error": f"{type(exc).__name__}: {exc}"},
                    })
                errors.append(f"{order.get('side')} {order.get('symbol')}: {type(exc).__name__}: {exc}")
        return {"submitted_orders": submitted, "errors": errors, "skipped_orders": skipped}

    def _config_list(self, config: Dict[str, Any], key: str, default: List[str]) -> List[str]:
        raw = config.get(key, default)
        if isinstance(raw, str):
            values = [part.strip() for part in raw.split(",")]
        else:
            values = list(raw) if isinstance(raw, (list, tuple, set)) else []
        out: List[str] = []
        for value in values:
            value = str(value or "").strip()
            if value and value not in out:
                out.append(value)
        return out or list(default)

    def _whole_share_only_symbols(self, config: Dict[str, Any]) -> set[str]:
        return {s.upper() for s in self._config_list(config, "whole_share_only_symbols", [])}

    def _symbol_is_whole_share_only(self, symbol: str, config: Dict[str, Any]) -> bool:
        return str(symbol or "").upper() in self._whole_share_only_symbols(config)

    def _should_try_dollar_based_order(self, order: Dict[str, Any], config: Dict[str, Any]) -> bool:
        if not config.get("prefer_dollar_based_orders", True):
            return False
        symbol = str(order.get("symbol") or "").upper()
        if self._symbol_is_whole_share_only(symbol, config):
            return False
        side = str(order.get("side") or "").lower()
        sides = {s.lower() for s in self._config_list(config, "dollar_based_order_sides", ["buy", "sell"])}
        return side in sides and float(order.get("dollars") or 0.0) > 0

    @staticmethod
    def _broker_says_quantity_required(exc: Exception) -> bool:
        text = str(exc).lower()
        return "quantity" in text and "required" in text

    @staticmethod
    def _broker_rejects_fractional_quantity(exc: Exception) -> bool:
        text = str(exc).lower()
        return "quantity" in text and "decimal places" in text

    @staticmethod
    def _validate_preview_response(response: Dict[str, Any]) -> None:
        order = response.get("order") if isinstance(response, dict) else None
        order = order if isinstance(order, dict) else (response if isinstance(response, dict) else {})
        status = str(order.get("status") or "").lower()
        result = order.get("result")
        if result is False or status in {"error", "rejected", "reject", "failed", "failure"}:
            raise ValueError(f"preview rejected: {response}")

    def _quantity_attempts_for_order(
        self,
        order: Dict[str, Any],
        snapshot: Dict[str, Any],
        config: Dict[str, Any],
        *,
        force_whole_shares: bool = False,
    ) -> List[Tuple[str, float, float]]:
        """Return (style, quantity, estimated_dollars) attempts for quantity fallback."""
        qty = max(0.0, float(order.get("quantity") or 0.0))
        if qty <= 0:
            return []
        symbol = str(order.get("symbol") or "").upper()
        price = self._price_for_order(symbol, snapshot)
        requested_dollars = float(order.get("dollars") or 0.0)
        attempts: List[Tuple[str, float, float]] = []

        def add(style: str, quantity: float) -> None:
            quantity = max(0.0, float(quantity or 0.0))
            if quantity <= 0:
                return
            if any(abs(quantity - existing[1]) < 1e-9 for existing in attempts):
                return
            estimated = quantity * price if price > 0 else requested_dollars
            attempts.append((style, round(quantity, 6), round(float(estimated or 0.0), 2)))

        whole_qty = math.floor(qty)
        if force_whole_shares or self._symbol_is_whole_share_only(symbol, config):
            add("whole_share_quantity", whole_qty)
            return attempts

        if config.get("allow_fractional_quantities", True):
            add("fractional_quantity", qty)
        add("whole_share_quantity", whole_qty)
        if not attempts:
            add("quantity", qty)
        return attempts

    def _submit_broker_order(self, order: Dict[str, Any], snapshot: Dict[str, Any], config: Dict[str, Any], tag: str) -> Dict[str, Any]:
        """Submit one equity order with safe dollar-based probing.

        Tradier's public API docs still emphasize `quantity`, but Tradier/Pershing
        fractional workflows may accept a dollar/notional amount.  To avoid blind
        live duplicate submissions, we first call the same order endpoint with
        preview=true for each candidate dollar field.  The first payload that
        previews cleanly is submitted once.  If dollar-based payloads are rejected,
        the engine falls back to quantity attempts and records every rejection.
        """
        symbol = str(order.get("symbol") or "").upper()
        side = str(order.get("side") or "").lower()
        dollars = round(float(order.get("dollars") or 0.0), 2)
        duration = str(order.get("duration") or "day").lower()
        order_type = str(order.get("order_type") or "market").lower()
        preview_first = bool(config.get("preview_orders_before_submit", True))
        attempt_errors: List[str] = []
        requires_whole_share_quantity = self._symbol_is_whole_share_only(symbol, config)
        fractional_quantity_rejected = False

        if self._should_try_dollar_based_order(order, config):
            fields = self._config_list(
                config,
                "dollar_order_amount_fields",
                ["amount", "dollar_amount", "notional", "cash_amount", "value"],
            )
            # If previewing is disabled, do not blindly cycle through multiple
            # live candidate field names; submit only the first configured field.
            if not preview_first:
                fields = fields[:1]
            for field in fields:
                try:
                    preview_response = None
                    if preview_first:
                        preview_response = self.connector.place_equity_order(
                            symbol=symbol,
                            side=side,
                            dollar_amount=dollars,
                            dollar_field=field,
                            order_type=order_type,
                            duration=duration,
                            tag=tag,
                            preview=True,
                        )
                        self._validate_preview_response(preview_response)
                    response = self.connector.place_equity_order(
                        symbol=symbol,
                        side=side,
                        dollar_amount=dollars,
                        dollar_field=field,
                        order_type=order_type,
                        duration=duration,
                        tag=tag,
                    )
                    return {
                        "response": response,
                        "order_updates": {
                            "requested_dollars": dollars,
                            "submitted_dollars": dollars,
                            "order_sizing_mode": "dollar_based",
                            "dollar_order_field": field,
                            "broker_payload_style": f"{field}=<dollars>",
                            "preview_response": preview_response,
                        },
                    }
                except Exception as exc:
                    if self._broker_says_quantity_required(exc):
                        requires_whole_share_quantity = True
                    attempt_errors.append(f"dollar field {field}: {type(exc).__name__}: {exc}")

        quantity_attempts = self._quantity_attempts_for_order(
            order,
            snapshot,
            config,
            force_whole_shares=requires_whole_share_quantity,
        )
        if not quantity_attempts and requires_whole_share_quantity:
            requested_qty = max(0.0, float(order.get("quantity") or 0.0))
            price = self._price_for_order(symbol, snapshot)
            raise BrokerOrderSkipped(
                f"broker requires whole-share quantity for {symbol}, but planned {side} is below 1 share",
                {
                    "symbol": symbol,
                    "side": side,
                    "requested_dollars": dollars,
                    "requested_quantity": round(requested_qty, 6),
                    "whole_share_quantity": 0,
                    "price": round(float(price or 0.0), 4),
                    "reason": "broker_requires_whole_shares_but_order_is_below_one_share",
                    "broker_attempt_errors": attempt_errors,
                },
            )

        for style, quantity, estimated_dollars in quantity_attempts:
            try:
                preview_response = None
                if preview_first:
                    preview_response = self.connector.place_equity_order(
                        symbol=symbol,
                        side=side,
                        quantity=quantity,
                        order_type=order_type,
                        duration=duration,
                        tag=tag,
                        preview=True,
                    )
                    self._validate_preview_response(preview_response)
                response = self.connector.place_equity_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    order_type=order_type,
                    duration=duration,
                    tag=tag,
                )
                return {
                    "response": response,
                    "order_updates": {
                        "requested_dollars": dollars,
                        "dollars": estimated_dollars,
                        "submitted_dollars": estimated_dollars,
                        "quantity": quantity,
                        "order_sizing_mode": style,
                        "broker_payload_style": "quantity=<shares>",
                        "preview_response": preview_response,
                    },
                }
            except Exception as exc:
                if self._broker_rejects_fractional_quantity(exc):
                    fractional_quantity_rejected = True
                attempt_errors.append(f"{style} qty {quantity}: {type(exc).__name__}: {exc}")

        requested_qty = max(0.0, float(order.get("quantity") or 0.0))
        if fractional_quantity_rejected and math.floor(requested_qty) <= 0:
            price = self._price_for_order(symbol, snapshot)
            raise BrokerOrderSkipped(
                f"broker rejected fractional quantity for {symbol}, and planned {side} is below 1 whole share",
                {
                    "symbol": symbol,
                    "side": side,
                    "requested_dollars": dollars,
                    "requested_quantity": round(requested_qty, 6),
                    "whole_share_quantity": 0,
                    "price": round(float(price or 0.0), 4),
                    "reason": "fractional_quantity_rejected_and_order_is_below_one_share",
                    "broker_attempt_errors": attempt_errors,
                },
            )

        raise RuntimeError("No broker order payload was accepted. Attempts: " + " | ".join(attempt_errors))

    def _is_due(self, trigger: str, force: bool, config: Dict[str, Any], today: dt.date, due_pending: bool, portfolio_changed: bool = False) -> bool:
        if force or trigger == "manual":
            return True
        if due_pending:
            return True
        if portfolio_changed and config.get("portfolio_change_triggers_rebalance", True):
            return True
        if not config.get("bot_enabled", True):
            return False
        if config.get("rebalance_cadence") == "monthly":
            if config.get("scheduled_only_first_trading_day", True) and not is_first_trading_day(today):
                return False
            key = f"{today.year:04d}-{today.month:02d}"
            return self.store.get_state("last_monthly_evaluation") != key
        return False

    def _mark_month_evaluated_if_needed(self, trigger: str, today: dt.date, consumed: bool = True) -> None:
        if consumed and trigger == "scheduled" and is_trading_day(today):
            self.store.set_state("last_monthly_evaluation", f"{today.year:04d}-{today.month:02d}")


    def _portfolio_change_status(self, snapshot: Dict[str, Any], config: Dict[str, Any], suppress: bool = False) -> Dict[str, Any]:
        if not config.get("portfolio_change_triggers_rebalance", True):
            self._store_portfolio_fingerprint(snapshot)
            return {"changed": False, "reason": "portfolio-change trigger disabled"}
        current = self._portfolio_fingerprint(snapshot)
        previous = self.store.get_state("last_portfolio_fingerprint")
        if previous is None:
            self.store.set_state("last_portfolio_fingerprint", current)
            return {"changed": False, "initialized": True, "current": current}
        if suppress:
            return {"changed": False, "suppressed": True, "current": current, "previous": previous}

        delta = self._portfolio_fingerprint_delta(previous, current, snapshot)
        threshold = max(
            float(config.get("portfolio_change_min_dollars") or 0.0),
            float(config.get("portfolio_change_min_pct") or 0.0) * float(snapshot.get("total_account_value") or 0.0),
        )
        changed = bool(delta["estimated_manual_change_dollars"] >= threshold)
        reason = None
        if changed:
            reason = (
                f"portfolio/play-cash changed by about ${delta['estimated_manual_change_dollars']:.2f} "
                f"since last baseline; evaluating bands now"
            )
        return {"changed": changed, "reason": reason, "delta": delta, "current": current, "previous": previous}

    def _store_portfolio_fingerprint(self, snapshot: Dict[str, Any]) -> None:
        self.store.set_state("last_portfolio_fingerprint", self._portfolio_fingerprint(snapshot))

    @staticmethod
    def _portfolio_fingerprint(snapshot: Dict[str, Any]) -> Dict[str, Any]:
        positions: Dict[str, Dict[str, float]] = {}
        for sleeve in ["core", "play"]:
            for row in snapshot.get(sleeve) or []:
                symbol = str(row.get("symbol") or "").upper().strip()
                if not symbol:
                    continue
                positions[symbol] = {
                    "quantity": round(float(row.get("quantity") or 0.0), 6),
                    "market_value": round(float(row.get("market_value") or 0.0), 2),
                    "price": round(float(row.get("price") or 0.0), 4),
                    "sleeve": 0.0 if sleeve == "core" else 1.0,
                }
        balances = snapshot.get("balances") or {}
        return {
            "positions": positions,
            "total_cash": round(float(balances.get("total_cash") or 0.0), 2),
            "settled_cash": round(float(balances.get("settled_cash") or 0.0), 2),
        }

    @staticmethod
    def _portfolio_fingerprint_delta(previous: Dict[str, Any], current: Dict[str, Any], snapshot: Dict[str, Any]) -> Dict[str, Any]:
        prev_positions = previous.get("positions") or {}
        cur_positions = current.get("positions") or {}
        prices: Dict[str, float] = {}
        for sleeve in ["core", "play"]:
            for row in snapshot.get(sleeve) or []:
                prices[str(row.get("symbol") or "").upper()] = float(row.get("price") or 0.0)
        qty_change_dollars = 0.0
        symbols_changed: List[str] = []
        for symbol in sorted(set(prev_positions) | set(cur_positions)):
            old_qty = float((prev_positions.get(symbol) or {}).get("quantity") or 0.0)
            new_qty = float((cur_positions.get(symbol) or {}).get("quantity") or 0.0)
            qty_delta = abs(new_qty - old_qty)
            if qty_delta > 0.00001:
                symbols_changed.append(symbol)
                price = prices.get(symbol) or float((cur_positions.get(symbol) or {}).get("price") or 0.0) or float((prev_positions.get(symbol) or {}).get("price") or 0.0)
                value = qty_delta * max(price, 0.0)
                if value <= 0:
                    value = abs(float((cur_positions.get(symbol) or {}).get("market_value") or 0.0) - float((prev_positions.get(symbol) or {}).get("market_value") or 0.0))
                qty_change_dollars += value
        cash_change = abs(float(current.get("total_cash") or 0.0) - float(previous.get("total_cash") or 0.0))
        settled_cash_change = abs(float(current.get("settled_cash") or 0.0) - float(previous.get("settled_cash") or 0.0))
        # Use max cash change instead of summing total+settled to avoid double-counting
        # one cash movement that appears in both fields.
        estimated = qty_change_dollars + max(cash_change, settled_cash_change)
        return {
            "symbols_changed": symbols_changed,
            "quantity_change_dollars": round(qty_change_dollars, 2),
            "cash_change_dollars": round(max(cash_change, settled_cash_change), 2),
            "estimated_manual_change_dollars": round(estimated, 2),
        }

    def _queue_sell_reconciliation_from_execution(
        self,
        plan: Dict[str, Any],
        execution: Dict[str, Any],
        run_id: str,
        today: dt.date,
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        submitted_sells = [o for o in execution.get("submitted_orders", []) if str(o.get("side") or "").lower() == "sell"]
        pending_buys = list(plan.get("pending_buy_orders") or [])
        result: Dict[str, Any] = {"pending_sells_created": [], "pending_buys_created": [], "notes": [], "errors": []}
        if not submitted_sells or not pending_buys:
            if pending_buys and not submitted_sells:
                result["notes"].append("Pending buys were planned, but no sell order was submitted; nothing was queued for settlement.")
            return result

        total_sell_dollars = sum(float(o.get("dollars") or 0.0) for o in submitted_sells)
        if total_sell_dollars <= 0:
            result["notes"].append("Submitted sell amount was zero; no settlement workflow queued.")
            return result

        pending_sells: List[Dict[str, Any]] = []
        settlement_date = self._next_settlement_date(today, config).isoformat()
        for sell in submitted_sells:
            sell_dollars = float(sell.get("dollars") or 0.0)
            share = sell_dollars / total_sell_dollars if total_sell_dollars else 0.0
            allocated_buys = []
            for buy in pending_buys:
                dollars = round(float(buy.get("dollars") or 0.0) * share, 2)
                if dollars >= float(config.get("min_order_dollars") or 0.0):
                    allocated_buys.append({
                        "symbol": buy.get("symbol"),
                        "dollars": dollars,
                        "reason": buy.get("reason"),
                    })
            if not allocated_buys:
                continue
            order_id = self._extract_order_id(sell.get("tradier_response"))
            pending_sells.append({
                "symbol": sell.get("symbol"),
                "dollars": sell_dollars,
                "quantity": sell.get("quantity"),
                "reason": sell.get("reason"),
                "source_run_id": run_id,
                "tradier_order_id": order_id,
                "settlement_date": settlement_date,
                "planned_buys": allocated_buys,
                "payload": sell,
            })
        self.store.create_pending_sells(pending_sells)
        result["pending_sells_created"] = pending_sells
        if pending_sells:
            result["notes"].append(
                f"Sell-funded buys are waiting on actual sell fills; buys will be released no earlier than settlement date {settlement_date}."
            )
            reconcile = self._reconcile_pending_sells(config=config, run_id=run_id, poll=True)
            result["pending_buys_created"] = reconcile.get("pending_buys_created", [])
            result["pending_sells_checked"] = reconcile.get("pending_sells_checked", [])
            result["errors"].extend(reconcile.get("errors", []))
            result["notes"].extend(reconcile.get("notes", []))
        return result

    def _reconcile_pending_sells(self, config: Dict[str, Any], run_id: str, poll: bool = False) -> Dict[str, Any]:
        result: Dict[str, Any] = {"pending_sells_checked": [], "pending_buys_created": [], "errors": [], "notes": []}
        pending_sells = self.store.pending_sells_for_reconciliation()
        if not pending_sells:
            return result
        deadline = time.monotonic() + (float(config.get("sell_fill_poll_seconds") or 0.0) if poll else 0.0)
        interval = float(config.get("sell_fill_poll_interval_seconds") or 2.0)

        for sell in pending_sells:
            try:
                status_payload = None
                order_id = sell.get("tradier_order_id")
                if order_id:
                    while True:
                        status_payload = self.connector.get_order(order_id, include_tags=True)
                        info = self._extract_order_fill_info(status_payload, sell)
                        if info["terminal"] or not poll or time.monotonic() >= deadline:
                            break
                        time.sleep(interval)
                else:
                    info = {
                        "status": "unknown_no_order_id",
                        "filled_quantity": 0.0,
                        "filled_dollars": 0.0,
                        "terminal": False,
                        "payload": {},
                    }
                info = self._extract_order_fill_info(status_payload, sell) if status_payload is not None else info
                timeout_minutes = float(config.get("pending_sell_timeout_minutes") or 0.0)
                if order_id and timeout_minutes > 0 and not info.get("terminal"):
                    submitted_at_raw = sell.get("submitted_at") or sell.get("created_at")
                    try:
                        submitted_at = dt.datetime.fromisoformat(str(submitted_at_raw).replace("Z", "+00:00"))
                        if submitted_at.tzinfo is None:
                            submitted_at = submitted_at.replace(tzinfo=dt.timezone.utc)
                        age_minutes = (dt.datetime.now(dt.timezone.utc) - submitted_at.astimezone(dt.timezone.utc)).total_seconds() / 60.0
                    except Exception:
                        age_minutes = 0.0
                    if age_minutes >= timeout_minutes and not sell.get("cancel_attempted_at"):
                        try:
                            cancel_payload = self.connector.cancel_order(order_id)
                            info["status"] = "cancel_requested_timeout"
                            info["payload"] = {"latest_order_status": info.get("payload"), "cancel_response": cancel_payload}
                            self.store.update_pending_sell(int(sell["id"]), {"cancel_attempted_at": dt.datetime.now(dt.timezone.utc).isoformat()})
                            result["notes"].append(f"Requested cancel for stale sell order {order_id} after {age_minutes:.1f} minutes.")
                        except Exception as cancel_exc:
                            result["errors"].append(f"pending sell {sell.get('id')} cancel timeout: {type(cancel_exc).__name__}: {cancel_exc}")
                checked = {"pending_sell_id": sell["id"], "symbol": sell["symbol"], **info}
                result["pending_sells_checked"].append(checked)

                previous_qty = float(sell.get("recorded_filled_quantity") or 0.0)
                previous_dollars = float(sell.get("recorded_filled_dollars") or 0.0)
                filled_qty = max(previous_qty, float(info.get("filled_quantity") or 0.0))
                filled_dollars = max(previous_dollars, float(info.get("filled_dollars") or 0.0))
                delta_dollars = max(0.0, filled_dollars - previous_dollars)
                created_buys: List[Dict[str, Any]] = []
                if delta_dollars >= float(config.get("min_order_dollars") or 0.0):
                    created_buys = self._pending_buys_from_filled_sell(sell, delta_dollars, config)
                    if created_buys:
                        self.store.create_pending_buys(created_buys, sell["source_run_id"], sell["settlement_date"])
                        result["pending_buys_created"].extend(created_buys)

                patch: Dict[str, Any] = {
                    "last_status": info.get("status"),
                    "recorded_filled_quantity": filled_qty,
                    "recorded_filled_dollars": filled_dollars,
                    "execution_payload_json": {"latest_order_status": info.get("payload"), "created_buys": created_buys},
                }
                if info.get("terminal"):
                    patch["status"] = "done" if filled_dollars > 0 else "cancelled"
                    patch["executed_run_id"] = run_id
                self.store.update_pending_sell(int(sell["id"]), patch)
            except Exception as exc:
                result["errors"].append(f"pending sell {sell.get('id')}: {type(exc).__name__}: {exc}")
        if result["pending_buys_created"]:
            result["notes"].append("Created T+1 pending buys from actual reconciled sell fills.")
        return result

    def _pending_buys_from_filled_sell(self, sell: Dict[str, Any], filled_dollars_delta: float, config: Dict[str, Any]) -> List[Dict[str, Any]]:
        planned_buys = sell.get("planned_buys") or []
        planned_total = sum(float(buy.get("dollars") or 0.0) for buy in planned_buys)
        if planned_total <= 0:
            return []
        remaining_capacity = max(0.0, planned_total - float(sell.get("recorded_filled_dollars") or 0.0))
        allocatable = min(float(filled_dollars_delta), remaining_capacity)
        out: List[Dict[str, Any]] = []
        for buy in planned_buys:
            share = float(buy.get("dollars") or 0.0) / planned_total
            dollars = round(allocatable * share, 2)
            if dollars >= float(config.get("min_order_dollars") or 0.0):
                out.append({
                    "symbol": str(buy.get("symbol") or "").upper(),
                    "dollars": dollars,
                    "reason": f"actual_sell_fill_after_settlement:{buy.get('reason') or ''}",
                    "source_sell_id": sell.get("id"),
                    "source_sell_order_id": sell.get("tradier_order_id"),
                })
        return out

    @staticmethod
    def _extract_order_id(payload: Any) -> Optional[str]:
        if not isinstance(payload, dict):
            return None
        candidates = []
        if isinstance(payload.get("order"), dict):
            candidates.extend([payload["order"].get("id"), payload["order"].get("order_id")])
        candidates.extend([payload.get("id"), payload.get("order_id")])
        for value in candidates:
            if value is not None and str(value).strip():
                return str(value).strip()
        return None

    def _extract_order_fill_info(self, payload: Any, planned_sell: Dict[str, Any]) -> Dict[str, Any]:
        order = payload.get("order") if isinstance(payload, dict) else None
        if isinstance(order, list):
            order = order[0] if order else {}
        if not isinstance(order, dict):
            order = payload if isinstance(payload, dict) else {}
        flat = _flatten_numbers(order)
        status = str(order.get("status") or order.get("last_status") or "unknown").lower()
        filled_qty = _first_number(flat, ["filled_quantity", "filled_qty", "exec_quantity", "quantity_executed", "filled", "quantity_filled"], 0.0)
        avg_price = _first_number(flat, ["avg_fill_price", "average_fill_price", "avg_price", "price", "last_fill_price"], 0.0)
        filled_dollars = _first_number(flat, ["filled_value", "filled_amount", "executed_value", "exec_value"], 0.0)
        if filled_dollars <= 0 and filled_qty > 0 and avg_price > 0:
            filled_dollars = filled_qty * avg_price
        if filled_dollars <= 0 and status in {"filled", "complete", "completed", "executed"}:
            planned_qty = float(planned_sell.get("quantity") or 0.0)
            planned_dollars = float(planned_sell.get("dollars") or 0.0)
            if filled_qty > 0 and planned_qty > 0:
                filled_dollars = planned_dollars * min(1.0, filled_qty / planned_qty)
            else:
                filled_qty = planned_qty
                filled_dollars = planned_dollars
        terminal = status in {"filled", "complete", "completed", "executed", "cancelled", "canceled", "rejected", "expired"}
        return {
            "status": status,
            "filled_quantity": round(float(filled_qty or 0.0), 6),
            "filled_dollars": round(float(filled_dollars or 0.0), 2),
            "terminal": terminal,
            "payload": payload or {},
        }

    def reconcile_broker_orders_on_startup(self) -> Dict[str, Any]:
        """Best-effort restart recovery for Tradier orders.

        Recovery order of operations is deliberate:
        1. Reconcile locally persisted pending sells by stored Tradier order ID.
           This works even if the bot was down for days and the account-order
           list no longer includes the order.
        2. Only then scan the broker order list by user-defined tag as a
           backstop for the tiny crash window where the order reached Tradier
           but the process died before the order ID was stored locally.
        """
        config = self.store.get_config()
        result: Dict[str, Any] = {
            "id_reconciliation": {},
            "tag_scan_checked": 0,
            "attached": [],
            "orphaned": [],
            "errors": [],
        }
        if not config.get("reconcile_broker_orders_on_startup", True):
            return result

        # Primary recovery path: stored order IDs are independent of the account
        # order-list lookback window. This is the important multi-day recovery
        # path after the bot restarts across settlement.
        try:
            id_result = self._reconcile_pending_sells(config=config, run_id="startup-id-recovery", poll=False)
            result["id_reconciliation"] = id_result
            result["errors"].extend(id_result.get("errors", []))
        except Exception as exc:
            result["errors"].append(f"startup direct order-id reconciliation failed: {type(exc).__name__}: {exc}")

        # Backstop recovery path: match tagged broker orders to local intent rows
        # with no stored order ID, or record a conservative orphan workflow.
        prefix = self._safe_broker_tag(str(config.get("order_tag_prefix") or "stonksrebalancer"), max_len=24) or "stonksrebalancer"
        try:
            payload = self.connector.get_account_orders(limit=1000, include_tags=True)
            raw = payload.get("orders", {}).get("order") if isinstance(payload, dict) else None
            orders = [o for o in _as_list(raw) if isinstance(o, dict)]
        except Exception as exc:
            result["errors"].append(f"startup broker tag scan failed: {type(exc).__name__}: {exc}")
            self.store.set_state("last_startup_broker_reconciliation", result)
            return result

        for order in orders:
            tag = self._extract_order_tag(order)
            if not tag or not tag.startswith(prefix):
                continue
            result["tag_scan_checked"] += 1
            order_id = str(order.get("id") or order.get("order_id") or "").strip()
            # Full workflow tags are generated with run_id/side/symbol/random
            # suffix, so matching by exact tag is intended to be one-order-one-row.
            existing = self.store.find_pending_sell(order_id=order_id or None, workflow_tag=tag)
            if existing:
                patch = {
                    "status": "pending" if existing.get("status") == "intent" else existing.get("status", "pending"),
                    "tradier_order_id": order_id or existing.get("tradier_order_id"),
                    "workflow_tag": tag,
                    "execution_payload_json": {"startup_order_tag_scan": order},
                }
                if not existing.get("submitted_at"):
                    patch["submitted_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                self.store.update_pending_sell(int(existing["id"]), patch)
                result["attached"].append({"pending_sell_id": existing["id"], "order_id": order_id, "tag": tag})
                continue
            side = str(order.get("side") or "").lower()
            if side != "sell":
                continue
            qty = _to_float(order.get("quantity") or order.get("exec_quantity") or order.get("filled_quantity"))
            avg = _to_float(order.get("avg_fill_price") or order.get("price") or order.get("last_fill_price"))
            dollars = max(qty * avg, _to_float(order.get("cost") or order.get("order_cost")), 1.0)
            intent_id = self.store.create_pending_sell_intent({
                "symbol": str(order.get("symbol") or "").upper(),
                "dollars": dollars,
                "quantity": max(qty, 0.000001),
                "reason": "startup_recovered_tagged_orphan_sell",
                "source_run_id": "startup_orphan",
                "settlement_date": self._next_settlement_date(now_et().date(), config).isoformat(),
                "planned_buys": [],
                "workflow_tag": tag,
                "payload": {"startup_order_tag_scan": order},
            })
            if intent_id:
                self.store.update_pending_sell(int(intent_id), {
                    "status": "pending",
                    "tradier_order_id": order_id,
                    "workflow_tag": tag,
                    "submitted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                })
                result["orphaned"].append({"pending_sell_id": intent_id, "order_id": order_id, "tag": tag})
        if result["attached"] or result["orphaned"]:
            followup = self._reconcile_pending_sells(config=config, run_id="startup-tag-recovery", poll=False)
            result["tag_followup_reconciliation"] = followup
            result["errors"].extend(followup.get("errors", []))
        self.store.set_state("last_startup_broker_reconciliation", result)
        return result

    @staticmethod
    def _extract_order_tag(order: Dict[str, Any]) -> Optional[str]:
        for key in ("tag", "tags", "order_tag"):
            value = order.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, list) and value:
                first = value[0]
                if isinstance(first, str):
                    return first.strip()
                if isinstance(first, dict):
                    tag = first.get("tag") or first.get("name") or first.get("value")
                    if tag:
                        return str(tag).strip()
            if isinstance(value, dict):
                tag = value.get("tag") or value.get("name") or value.get("value")
                if tag:
                    return str(tag).strip()
        return None

    def _finish_run(
        self,
        run_id: str,
        trigger: str,
        dry_run: bool,
        status: str,
        message: str,
        started_at: str,
        snapshot: Optional[Dict[str, Any]],
        plan: Dict[str, Any],
        execution: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self._annotate_loss_warnings(plan)
        if snapshot:
            try:
                self.store.record_equity_snapshot(snapshot, run_id)
            except Exception:
                # P&L logging must never block planning or order recovery.
                pass
        return {
            "run_id": run_id,
            "trigger": trigger,
            "dry_run": dry_run,
            "status": status,
            "message": message,
            "started_at": started_at,
            "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "snapshot": snapshot,
            "plan": plan,
            "execution": execution or {"submitted_orders": [], "errors": []},
        }

    @staticmethod
    def _annotate_loss_warnings(plan: Dict[str, Any]) -> None:
        warnings = [o.get("loss_warning") for o in plan.get("sell_orders", []) if o.get("loss_warning")]
        if not warnings:
            return
        plan["loss_warnings"] = warnings
        notes = plan.setdefault("notes", [])
        for warning in warnings:
            notes.append(
                f"Disposition-effect check: planned sell of {warning.get('symbol')} is below avg cost "
                f"(${warning.get('price')} vs ${warning.get('avg_cost')}); estimated realized loss if filled: "
                f"${warning.get('estimated_loss_dollars')}. This is informational only and does not block the rebalance."
            )

    @staticmethod
    def _merge_plan(base: Dict[str, Any], extra: Dict[str, Any]) -> None:
        for key in ["sell_orders", "buy_orders", "pending_buy_orders", "skipped_orders", "trigger_reasons", "notes"]:
            base.setdefault(key, [])
            base[key].extend(extra.get(key, []))

    @staticmethod
    def _has_any_order(plan: Dict[str, Any]) -> bool:
        return bool(plan.get("sell_orders") or plan.get("buy_orders") or plan.get("pending_buy_orders"))

    def _triggers_for_symbol(self, symbol: str, target: float, config: Dict[str, Any]) -> Tuple[float, float]:
        if symbol == "QQQ":
            return max(0.0, target - float(config["abs_band"])), float(config["qqq_upper_trigger"])
        lower = max(target - float(config["abs_band"]), target * (1.0 - float(config["rel_band"])))
        upper = min(target + float(config["abs_band"]), target * (1.0 + float(config["rel_band"])))
        return max(0.0, lower), min(1.0, upper)

    @staticmethod
    def _allocate_buys(needs: Dict[str, float], available: float, rows: Dict[str, Dict[str, Any]]) -> Dict[str, float]:
        allocations: Dict[str, float] = {}
        remaining = max(0.0, float(available))
        ordered = sorted(
            ((symbol, dollars) for symbol, dollars in needs.items() if dollars > 0),
            key=lambda item: ((rows.get(item[0], {}).get("target_weight", 0.0) - rows.get(item[0], {}).get("weight", 0.0)) / max(rows.get(item[0], {}).get("target_weight", 1e-9), 1e-9)),
            reverse=True,
        )
        for symbol, need in ordered:
            if remaining <= 0:
                break
            amount = min(float(need), remaining)
            if amount > 0:
                allocations[symbol] = amount
                remaining -= amount
        return allocations

    @staticmethod
    def _underweight_deficits(rows: Dict[str, Dict[str, Any]], exclude: Optional[set[str]] = None) -> Dict[str, float]:
        exclude = exclude or set()
        out: Dict[str, float] = {}
        for symbol, row in rows.items():
            if symbol in exclude:
                continue
            deficit = max(0.0, float(row["target_dollars"]) - float(row["market_value"]))
            if deficit > 0:
                out[symbol] = deficit
        return out

    def _funding_sells(
        self,
        rows: Dict[str, Dict[str, Any]],
        raise_needed: float,
        config: Dict[str, Any],
        existing_sells: Optional[Dict[str, float]] = None,
    ) -> Dict[str, float]:
        existing_sells = existing_sells or {}
        remaining = float(raise_needed)
        out: Dict[str, float] = {}
        candidates: List[Tuple[str, float, float]] = []
        tav = 0.0
        for row in rows.values():
            target_weight = max(float(row.get("target_weight") or 0.0), 1e-9)
            tav = max(tav, float(row.get("target_dollars") or 0.0) / target_weight)

        for symbol, row in rows.items():
            current = max(0.0, float(row["market_value"]) - float(existing_sells.get(symbol, 0.0)))
            target_dollars = float(row["target_dollars"])
            if symbol == "QQQ":
                if float(row["weight"]) < float(config["qqq_upper_trigger"]):
                    continue
                destination = float(config["qqq_upper_destination"]) * tav
                available = max(0.0, current - destination)
            else:
                available = max(0.0, current - target_dollars)
            if available > 0:
                rel_overweight = (current - target_dollars) / max(target_dollars, 1e-9)
                candidates.append((symbol, available, rel_overweight))
        candidates.sort(key=lambda item: item[2], reverse=True)
        for symbol, available, _ in candidates:
            if remaining <= 0:
                break
            amount = min(available, remaining)
            if amount > 0:
                out[symbol] = amount
                remaining -= amount
        return out

    def _make_order(self, snapshot: Dict[str, Any], symbol: str, side: str, dollars: float, reason: str) -> Optional[Dict[str, Any]]:
        dollars = float(dollars)
        config = snapshot["config"]
        if dollars < float(config["min_order_dollars"]):
            return None
        estimated_cost = dollars * float(config.get("trade_cost_bps") or 0.0) / 10000.0
        gamma = max(0.0, float(config.get("gamma") or 0.0))
        required_net_benefit = max(
            float(config.get("min_net_trade_benefit_dollars") or 0.0),
            gamma * estimated_cost,
        )
        # This deliberately ignores cost basis; it is only a net-of-friction gate
        # so tiny rebalance trades do not fire when the estimated trade cost would
        # dominate the correction. Gamma is the visible strategy knob here:
        # higher gamma requires the correction dollars to clear more estimated
        # trading cost before an order is allowed.
        if dollars - estimated_cost < required_net_benefit:
            return None
        quantity = self._quantity_for_order(symbol, dollars, snapshot, side)
        price = self._price_for_order(symbol, snapshot)
        if quantity <= 0 or price <= 0:
            return None
        effective_dollars = round(float(quantity) * float(price), 2)
        if effective_dollars < float(config["min_order_dollars"]):
            return None
        order = {
            "symbol": symbol.upper(),
            "side": side,
            "dollars": effective_dollars,
            "quantity": quantity,
            "order_type": "market",
            "duration": "day",
            "reason": reason,
            "estimated_trade_cost": round(estimated_cost, 4),
            "required_net_benefit": round(required_net_benefit, 4),
        }
        if side.lower() == "sell" and config.get("warn_on_loss_sells", True):
            warning = self._sell_loss_warning(snapshot, symbol, quantity, dollars)
            if warning:
                threshold = float(config.get("loss_warning_threshold_dollars") or 0.0)
                if abs(float(warning.get("estimated_loss_dollars") or 0.0)) >= threshold:
                    order["loss_warning"] = warning
        return order

    def _sell_loss_warning(self, snapshot: Dict[str, Any], symbol: str, quantity: float, dollars: float) -> Optional[Dict[str, Any]]:
        symbol = symbol.upper()
        row = next((r for r in snapshot.get("core", []) + snapshot.get("play", []) if r.get("symbol") == symbol), None)
        if not row:
            return None
        avg_cost = float(row.get("avg_cost") or 0.0)
        price = float(row.get("price") or 0.0)
        if avg_cost <= 0 or price <= 0 or price >= avg_cost:
            return None
        estimated_loss = max(0.0, avg_cost - price) * max(0.0, float(quantity or 0.0))
        loss_pct = (price / avg_cost) - 1.0 if avg_cost else 0.0
        return {
            "symbol": symbol,
            "avg_cost": round(avg_cost, 4),
            "price": round(price, 4),
            "quantity": round(float(quantity or 0.0), 6),
            "sell_dollars": round(float(dollars or 0.0), 2),
            "estimated_loss_dollars": round(estimated_loss, 2),
            "unrealized_loss_pct": round(loss_pct, 6),
            "message": "Informational only: sell appears below average cost; bot is intentionally ignoring cost basis to avoid disposition-effect anchoring.",
        }

    def _price_for_order(self, symbol: str, snapshot: Dict[str, Any]) -> float:
        symbol = symbol.upper()
        row = next((r for r in snapshot.get("core", []) if r.get("symbol") == symbol), None)
        price = float(row.get("price") or 0.0) if row else 0.0
        if price <= 0:
            quote = self._quote_map([symbol]).get(symbol, {})
            price = _to_float(quote.get("last") or quote.get("close") or quote.get("bid") or quote.get("ask"))
        return price

    def _quantity_for_order(self, symbol: str, dollars: float, snapshot: Dict[str, Any], side: str) -> float:
        symbol = symbol.upper()
        row = next((r for r in snapshot.get("core", []) if r.get("symbol") == symbol), None)
        price = self._price_for_order(symbol, snapshot)
        if price <= 0:
            return 0.0
        qty = dollars / price
        if side == "sell" and row:
            qty = min(qty, float(row.get("quantity") or 0.0))
        if snapshot["config"].get("allow_fractional_quantities", False):
            return round(max(0.0, qty), 6)
        return float(math.floor(max(0.0, qty)))

    def _extract_positions(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        raw = None
        if isinstance(payload, dict):
            raw = payload.get("positions", {}).get("position")
        positions = _as_list(raw)
        out = []
        for item in positions:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").upper().strip()
            if not symbol:
                continue
            out.append({**item, "symbol": symbol})
        return out

    def _quote_map(self, symbols: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        clean = sorted({str(s).upper().strip() for s in symbols if str(s).strip()})
        if not clean:
            return {}
        try:
            payload = self.connector.get_quotes(clean)
            raw = payload.get("quotes", {}).get("quote") if isinstance(payload, dict) else None
            quotes = [q for q in _as_list(raw) if isinstance(q, dict)]
            return {str(q.get("symbol") or "").upper(): q for q in quotes if q.get("symbol")}
        except Exception:
            return {}

    def _extract_cash(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        values = _flatten_numbers(payload)
        warnings: List[str] = []

        total_cash, total_key = _first_number_with_key(
            values,
            [
                "balances.total_cash",
                "total_cash",
                "cash.total_cash",
                "balances.cash.cash_balance",
                "cash.cash_balance",
                "cash_balance",
            ],
            default=0.0,
        )
        settled_cash, settled_key = _first_number_with_key(
            values,
            [
                # Tradier cash-account settled/available field. Prefer this over
                # generic buying-power/fallback fields.
                "balances.cash.cash_available",
                "cash.cash_available",
                "balances.cash_available",
                "cash_available",
            ],
            default=None,
        )
        unsettled_funds, unsettled_key = _first_number_with_key(
            values,
            [
                "balances.cash.unsettled_funds",
                "cash.unsettled_funds",
                "unsettled_funds",
                "balances.uncleared_funds",
                "uncleared_funds",
                "balances.pending_cash",
                "pending_cash",
            ],
            default=0.0,
        )

        if settled_cash is None:
            if total_cash > 0 and unsettled_funds > 0:
                settled_cash = max(0.0, total_cash - unsettled_funds)
                settled_key = f"{total_key or 'total_cash'} - {unsettled_key or 'unsettled_funds'}"
                warnings.append("cash.cash_available was not found; settled_cash was inferred from total cash minus unsettled/uncleared funds.")
            else:
                settled_cash = total_cash
                settled_key = total_key or "fallback_total_cash"
                warnings.append("cash.cash_available was not found; settled_cash fell back to total_cash. Verify the raw Tradier balances payload before live trading.")

        if total_cash <= 0 and settled_cash > 0:
            total_cash = settled_cash + max(0.0, unsettled_funds)
            total_key = f"{settled_key} + {unsettled_key or 'unsettled_funds'}"
            warnings.append("total_cash was missing or zero; total_cash was inferred from settled/unsettled cash fields.")

        if settled_cash > total_cash + 0.01 and total_cash > 0:
            warnings.append(
                f"settled_cash source {settled_key} exceeded total_cash source {total_key}; capped settled_cash to total_cash for cash-account safety."
            )
            settled_cash = total_cash

        return {
            "total_cash": float(total_cash or 0.0),
            "settled_cash": float(settled_cash or 0.0),
            "unsettled_or_unavailable_cash": max(0.0, float(total_cash or 0.0) - float(settled_cash or 0.0)),
            "unsettled_funds_reported": max(0.0, float(unsettled_funds or 0.0)),
            "source_fields": {
                "total_cash": total_key,
                "settled_cash": settled_key,
                "unsettled_funds": unsettled_key,
            },
            "warnings": warnings,
        }


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except Exception:
        return default


def _flatten_numbers(value: Any, prefix: str = "") -> Dict[str, float]:
    out: Dict[str, float] = {}
    if isinstance(value, dict):
        for key, sub in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.update(_flatten_numbers(sub, path))
    elif isinstance(value, list):
        for idx, sub in enumerate(value):
            path = f"{prefix}.{idx}" if prefix else str(idx)
            out.update(_flatten_numbers(sub, path))
    else:
        try:
            out[prefix] = float(value)
        except Exception:
            pass
    return out


def _first_number_with_key(values: Dict[str, float], candidates: List[str], default: Any = 0.0) -> Tuple[Any, Optional[str]]:
    lowered = {k.lower(): (k, v) for k, v in values.items()}
    for key in candidates:
        if key.lower() in lowered:
            original, value = lowered[key.lower()]
            return value, original
    for key in candidates:
        suffix = key.lower().split(".")[-1]
        matches = [(original, value) for lowered_key, (original, value) in lowered.items() if lowered_key.endswith(suffix)]
        if matches:
            original, value = matches[0]
            return value, original
    return default, None


def _first_number(values: Dict[str, float], candidates: List[str], default: float = 0.0) -> float:
    value, _ = _first_number_with_key(values, candidates, default)
    return float(value or 0.0)
