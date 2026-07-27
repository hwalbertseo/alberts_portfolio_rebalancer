from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backtester.config import BACKTEST_DB_PATH, TRADIER_SANDBOX, public_config
from backtester.engine import BacktestEngine, BacktestRequest, CostModel, ValidationProtocol
from backtester.openai_reviewer import comment_on_run
from backtester.auth import (
    auth_enabled,
    create_access_token,
    extract_bearer_token,
    public_auth_config,
    verify_access_token,
    verify_password,
)
from backtester.storage import ResearchBacktestDB
from backtester.strategies import list_strategies
from storage import get_app_settings, init_db, save_app_settings
from tradier_connector.connector import TradierConnector
from rebalancer.engine import RebalanceEngine
from rebalancer.scheduler import RebalancerService
from rebalancer.storage import RebalancerStore

app = FastAPI(title="Stonks Research Backtester", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


REBALANCER_STORE = RebalancerStore()
REBALANCER_SERVICE: RebalancerService | None = None


class CostModelPayload(BaseModel):
    commission_per_order: float = Field(0.0, ge=0)
    slippage_bps: float = Field(2.0, ge=0)
    spread_bps: float = Field(1.0, ge=0)


class ValidationPayload(BaseModel):
    train_start: Optional[str] = None
    train_end: Optional[str] = None
    test_start: Optional[str] = None
    test_end: Optional[str] = None
    holdout_locked: bool = True


class RunBacktestPayload(BaseModel):
    symbols: List[str] = Field(default_factory=lambda: ["SPY", "QQQ", "IWM"])
    strategy_name: str = "momentum_top_n"
    strategy_params: Dict[str, Any] = Field(default_factory=dict)
    start_date: str = "2018-01-01"
    end_date: Optional[str] = None
    benchmark_symbol: str = "SPY"
    initial_capital: float = Field(100000, gt=0)
    rebalance_frequency: str = "monthly"
    data_source: str = "fmp"
    calls_per_minute: int = Field(120, ge=1, le=300)
    max_gross_exposure: float = Field(1.0, ge=0, le=5)
    warmup_days: Optional[int] = Field(None, ge=0, le=3000)
    cost_model: CostModelPayload = Field(default_factory=CostModelPayload)
    validation: ValidationPayload = Field(default_factory=ValidationPayload)
    notes: str = ""

    def to_engine_request(self) -> BacktestRequest:
        import datetime as dt

        return BacktestRequest(
            symbols=self.symbols,
            strategy_name=self.strategy_name,
            strategy_params=self.strategy_params,
            start_date=self.start_date,
            end_date=self.end_date or dt.date.today().isoformat(),
            benchmark_symbol=self.benchmark_symbol,
            initial_capital=self.initial_capital,
            rebalance_frequency=self.rebalance_frequency,
            data_source=self.data_source,
            calls_per_minute=self.calls_per_minute,
            max_gross_exposure=self.max_gross_exposure,
            warmup_days=self.warmup_days,
            cost_model=CostModel(
                commission_per_order=self.cost_model.commission_per_order,
                slippage_bps=self.cost_model.slippage_bps,
                spread_bps=self.cost_model.spread_bps,
            ),
            validation=ValidationProtocol(
                train_start=self.validation.train_start,
                train_end=self.validation.train_end,
                test_start=self.validation.test_start,
                test_end=self.validation.test_end,
                holdout_locked=self.validation.holdout_locked,
            ),
            notes=self.notes,
        )


class AiReviewPayload(BaseModel):
    question: Optional[str] = None


class LoginPayload(BaseModel):
    username: str
    password: str


class RebalancerRunPayload(BaseModel):
    dry_run: bool = True
    force: bool = True
    allow_live: bool = False




PUBLIC_AUTH_PATH_PREFIXES = (
    "/auth",
    "/api/auth",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
)

PUBLIC_AUTH_EXACT_PATHS = {
    "/",
    "/api/backtester/health",
    "/backtester/health",
}


@app.middleware("http")
async def require_login(request: Request, call_next):
    if request.method == "OPTIONS" or not auth_enabled():
        return await call_next(request)

    path = request.url.path
    if path in PUBLIC_AUTH_EXACT_PATHS or any(path.startswith(prefix) for prefix in PUBLIC_AUTH_PATH_PREFIXES):
        return await call_next(request)

    token = extract_bearer_token(request.headers.get("Authorization"))
    if not verify_access_token(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "Login required"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    return await call_next(request)


@app.post("/api/auth/login")
@app.post("/auth/login")
def login(payload: LoginPayload) -> Dict[str, Any]:
    if not auth_enabled():
        return {"access_token": "auth-disabled", "token_type": "bearer", "auth": public_auth_config()}

    if not verify_password(payload.username, payload.password):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    return {
        "access_token": create_access_token(payload.username),
        "token_type": "bearer",
        "auth": public_auth_config(),
    }


@app.get("/api/auth/me")
@app.get("/auth/me")
def auth_me(request: Request) -> Dict[str, Any]:
    if not auth_enabled():
        return {"authenticated": True, "auth": public_auth_config()}

    token = extract_bearer_token(request.headers.get("Authorization"))
    payload = verify_access_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Login required")

    return {"authenticated": True, "username": payload.get("sub"), "auth": public_auth_config()}


@app.on_event("startup")
async def startup() -> None:
    global REBALANCER_SERVICE
    init_db()
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    db.close()
    REBALANCER_SERVICE = RebalancerService(REBALANCER_STORE, _tradier())
    REBALANCER_SERVICE.start()


@app.on_event("shutdown")
async def shutdown() -> None:
    if REBALANCER_SERVICE is not None:
        await REBALANCER_SERVICE.stop()


@app.get("/api/backtester/health")
@app.get("/backtester/health")
def health() -> Dict[str, Any]:
    return {
        "ok": True,
        "config": public_config(),
        "message": "Backtester backend is running. Scanner is no longer part of this app path.",
    }


@app.get("/api/backtester/config")
@app.get("/backtester/config")
def read_public_backtester_config() -> Dict[str, Any]:
    return public_config()


@app.get("/api/backtester/strategies")
@app.get("/backtester/strategies")
def strategies() -> Dict[str, Any]:
    return {"strategies": list_strategies()}


def _run_backtester_worker(payload: RunBacktestPayload) -> Dict[str, Any]:
    # Create/use/close SQLite on the same worker thread.  The previous route
    # created the DB connection on the FastAPI request thread and then passed it
    # into asyncio.to_thread(), which caused:
    # "SQLite objects created in a thread can only be used in that same thread."
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        engine = BacktestEngine(db)
        return engine.run(payload.to_engine_request())
    finally:
        db.close()


@app.post("/api/backtester/run")
@app.post("/backtester/run")
async def run_backtester(payload: RunBacktestPayload) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(_run_backtester_worker, payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {str(exc)}")


@app.get("/api/backtester/runs")
@app.get("/backtester/runs")
def list_runs(limit: int = Query(30, ge=1, le=200)) -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        return {"runs": db.list_runs(limit=limit)}
    finally:
        db.close()


@app.get("/api/backtester/runs/latest")
@app.get("/backtester/runs/latest")
def latest_run() -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        run = db.latest_run()
        if not run:
            return {"run": None}
        return {"run": run}
    finally:
        db.close()


@app.post("/api/backtester/runs/latest/analyze")
@app.post("/backtester/runs/latest/analyze")
async def analyze_latest_run(payload: AiReviewPayload = AiReviewPayload()) -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        run = db.latest_run()
        if not run:
            raise HTTPException(status_code=404, detail="No saved run found.")
        return await asyncio.to_thread(comment_on_run, run, payload.question)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {str(exc)}")
    finally:
        db.close()


@app.get("/api/backtester/runs/{run_id}")
@app.get("/backtester/runs/{run_id}")
def get_run(run_id: str) -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        run = db.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"run": run}
    finally:
        db.close()


@app.post("/api/backtester/runs/{run_id}/analyze")
@app.post("/backtester/runs/{run_id}/analyze")
async def analyze_run(run_id: str, payload: AiReviewPayload = AiReviewPayload()) -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        run = db.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        return await asyncio.to_thread(comment_on_run, run, payload.question)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {str(exc)}")
    finally:
        db.close()


@app.delete("/api/backtester/runs")
@app.delete("/backtester/runs")
def clear_runs() -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        deleted = db.clear_runs()
        return {"ok": True, "deletedRuns": deleted}
    finally:
        db.close()


@app.get("/api/settings")
@app.get("/settings")
def read_settings() -> Dict[str, Any]:
    return get_app_settings()


@app.post("/api/settings")
@app.post("/settings")
def write_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    return save_app_settings(patch)


# -----------------------------------------------------------------------------
# Rebalancing bot endpoints.
# -----------------------------------------------------------------------------

def _rebalancer_service() -> RebalancerService:
    global REBALANCER_SERVICE
    if REBALANCER_SERVICE is None:
        REBALANCER_SERVICE = RebalancerService(REBALANCER_STORE, _tradier())
        REBALANCER_SERVICE.start()
    return REBALANCER_SERVICE


@app.get("/api/rebalancer/config")
@app.get("/rebalancer/config")
def read_rebalancer_config() -> Dict[str, Any]:
    return REBALANCER_STORE.get_config()


@app.post("/api/rebalancer/config")
@app.post("/rebalancer/config")
def write_rebalancer_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    return REBALANCER_STORE.save_config(patch)


@app.get("/api/rebalancer/status")
@app.get("/rebalancer/status")
async def rebalancer_status() -> Dict[str, Any]:
    service = _rebalancer_service()
    status = service.status()
    try:
        status["snapshot"] = service.engine.snapshot()
    except Exception as exc:
        status["snapshot_error"] = f"{type(exc).__name__}: {exc}"
    return status


@app.post("/api/rebalancer/run")
@app.post("/rebalancer/run")
async def run_rebalancer(payload: RebalancerRunPayload = RebalancerRunPayload()) -> Dict[str, Any]:
    service = _rebalancer_service()
    return await asyncio.to_thread(
        service.engine.run,
        "manual",
        payload.dry_run,
        payload.force,
        payload.allow_live,
    )


@app.get("/api/rebalancer/runs")
@app.get("/rebalancer/runs")
def list_rebalancer_runs(limit: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
    return {"runs": REBALANCER_STORE.list_runs(limit=limit)}


@app.post("/api/rebalancer/reset-monthly-due")
@app.post("/rebalancer/reset-monthly-due")
def reset_rebalancer_monthly_due() -> Dict[str, Any]:
    """Clear the once-per-month scheduled evaluation marker.

    This is intentionally narrow: it does not delete run history, pending sell
    workflows, pending buys, or the P&L baseline.  It only lets the background
    scheduler consider this month due again after a pre-market dry/blocked run
    or an operator mistake.
    """
    REBALANCER_STORE.delete_state("last_monthly_evaluation")
    return {"ok": True, "state": REBALANCER_STORE.state_snapshot()}


@app.get("/api/rebalancer/pending-buys")
@app.get("/rebalancer/pending-buys")
def list_rebalancer_pending_buys(include_done: bool = Query(False), limit: int = Query(100, ge=1, le=500)) -> Dict[str, Any]:
    return {"pending_buys": REBALANCER_STORE.list_pending_buys(include_done=include_done, limit=limit)}


@app.get("/api/rebalancer/pending-sells")
@app.get("/rebalancer/pending-sells")
def list_rebalancer_pending_sells(include_done: bool = Query(False), limit: int = Query(100, ge=1, le=500)) -> Dict[str, Any]:
    return {"pending_sells": REBALANCER_STORE.list_pending_sells(include_done=include_done, limit=limit)}


@app.post("/api/rebalancer/service/start")
@app.post("/rebalancer/service/start")
async def start_rebalancer_service() -> Dict[str, Any]:
    service = _rebalancer_service()
    service.start()
    return service.status()


@app.post("/api/rebalancer/service/stop")
@app.post("/rebalancer/service/stop")
async def stop_rebalancer_service() -> Dict[str, Any]:
    service = _rebalancer_service()
    await service.stop()
    return service.status()


# -----------------------------------------------------------------------------
# Portfolio compatibility endpoints.
# These replace the routes the old PortfolioPage expects.  They are deliberately
# thin Tradier wrappers and do not depend on the removed scanner.
# -----------------------------------------------------------------------------

def _tradier() -> TradierConnector:
    return TradierConnector(sandbox=TRADIER_SANDBOX)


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


def _extract_positions(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = payload.get("positions", {}).get("position") if isinstance(payload, dict) else None
    return [x for x in _as_list(raw) if isinstance(x, dict)]


def _extract_quotes(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    raw = payload.get("quotes", {}).get("quote") if isinstance(payload, dict) else None
    quotes = [x for x in _as_list(raw) if isinstance(x, dict)]
    return {str(q.get("symbol") or "").upper(): q for q in quotes if q.get("symbol")}


def _enriched_positions() -> List[Dict[str, Any]]:
    tc = _tradier()
    positions_payload = tc.get_positions()
    positions = _extract_positions(positions_payload)
    symbols = [str(p.get("symbol") or "").upper() for p in positions if p.get("symbol")]
    quote_map: Dict[str, Dict[str, Any]] = {}
    if symbols:
        quote_map = _extract_quotes(tc.get_quotes(symbols))

    out: List[Dict[str, Any]] = []
    for pos in positions:
        symbol = str(pos.get("symbol") or "").upper().strip()
        if not symbol:
            continue
        quote = quote_map.get(symbol, {})
        qty = _to_float(pos.get("quantity"))
        cost_basis = _to_float(pos.get("cost_basis"))
        current_price = _to_float(quote.get("last") or quote.get("close") or pos.get("last_price"))
        market_value = current_price * qty if current_price else _to_float(pos.get("market_value"))
        avg_cost = cost_basis / qty if qty else _to_float(pos.get("avg_cost"))
        out.append(
            {
                "symbol": symbol,
                "quantity": qty,
                "cost_basis": cost_basis,
                "avg_cost": avg_cost,
                "current_price": current_price,
                "market_value": market_value,
                "unrealized_pl": market_value - cost_basis,
                "date_acquired": pos.get("date_acquired"),
                "review": None,
            }
        )
    return out


@app.get("/api/profile")
@app.get("/profile")
def profile() -> Dict[str, Any]:
    payload = _tradier().get_profile()
    return {"profile": payload.get("profile", payload) if isinstance(payload, dict) else payload}


@app.get("/api/balances")
@app.get("/balances")
def balances() -> Dict[str, Any]:
    return _tradier().get_balances()


@app.get("/api/positions/enriched")
@app.get("/positions/enriched")
def positions_enriched() -> Dict[str, Any]:
    return {"positions": _enriched_positions()}


@app.post("/api/portfolio/reviews/run")
@app.post("/portfolio/reviews/run")
def portfolio_reviews_run(force: bool = Query(False)) -> Dict[str, Any]:
    # Scanner/portfolio AI review was removed with the scanner.  Return enriched
    # positions so the existing button still refreshes prices without 404s.
    return {
        "ok": True,
        "scannerReviewRemoved": True,
        "message": "Portfolio scanner reviews were removed. This endpoint now refreshes Tradier positions only.",
        "positions": _enriched_positions(),
    }


# Compatibility stubs for old frontend/backend routes while you migrate.
@app.get("/api/scan/detail")
@app.get("/scan/detail")
def scan_removed() -> Dict[str, Any]:
    return {
        "strategy": "removed",
        "regime": "N/A",
        "stocks": [],
        "biotech_stocks": [],
        "updated_at": None,
        "scan_meta": {"message": "Scanner was intentionally removed. Use /api/backtester/* endpoints."},
    }


@app.get("/api/backtest/latest")
@app.get("/backtest/latest")
def old_latest_backtest() -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        run = db.latest_run()
        if not run or not run.get("result"):
            return {"meta": None, "detail": [], "errors": []}
        result = run["result"]
        return {
            "meta": result.get("metrics"),
            "detail": result.get("orders", []),
            "errors": [] if run.get("status") == "done" else [{"error": run.get("error")}],
        }
    finally:
        db.close()


@app.get("/api/backtest/status")
@app.get("/backtest/status")
def old_status() -> Dict[str, Any]:
    return {"job": {"status": "idle", "error": None}, "biotechAutoJob": {"status": "removed"}}
