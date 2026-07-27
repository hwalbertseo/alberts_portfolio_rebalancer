# Albert's Stock Helper

A personal full-stack portfolio dashboard and automated ETF rebalancing system.

The application connects to a brokerage account, monitors portfolio allocations, detects when rebalancing is required, and manages the full sell, settlement, and buy workflow.

> **Important:** This project can submit real brokerage orders when live trading is enabled. Review all configuration values and test in dry-run mode before enabling live execution.

## Features

* Portfolio holdings and account-value dashboard
* Profit and loss tracking from the time the bot is initialized
* Automated portfolio rebalancing
* Configurable target allocations and drift bands
* Cash reserve management
* Settlement-aware sell-to-buy workflow
* Pending-order detection
* Monthly and allocation-based rebalance triggers
* Dry-run and live-trading modes
* Background scheduler
* Bot enable and disable controls
* Emergency portfolio liquidation control
* Tradier brokerage integration
* React frontend
* FastAPI backend

## Default Portfolio Strategy

The default strategy allocates the portfolio as follows:

| Asset        | Target allocation |
| ------------ | ----------------: |
| QQQ          |               32% |
| VXUS         |               16% |
| GOVT         |               14% |
| GLDM         |               13% |
| Play sleeve  |               15% |
| Cash reserve |               10% |

The four core ETFs account for 75% of total account value.

### Rebalancing Rules

The strategy uses Bernstein-style 5/25 rebalancing bands:

* Absolute drift threshold: 5 percentage points
* Relative drift threshold: 25% of the target allocation
* QQQ upper trigger: 40%
* QQQ trim destination: 35%
* Minimum cash reserve: 10%

QQQ is handled asymmetrically. It may grow above its normal target without being sold to fund other portfolio sleeves. Once it reaches its upper trigger, it is trimmed back to the configured destination weight.

### Settlement-Aware Execution

Rebalancing is not treated as an instantaneous transaction.

The backend:

1. Determines which positions must be sold.
2. Submits the sell orders.
3. Waits for the orders to fill.
4. Tracks the proceeds until they become settled cash.
5. Submits the required buy orders using available settled funds.
6. Preserves the configured cash reserve.

A workflow lock prevents a new rebalance from beginning while orders or settlement-dependent purchases from an existing rebalance are still pending.

## Project Structure

```text
.
├── backend/
│   ├── app/
│   ├── requirements.txt
│   └── ...
├── frontend/
│   ├── src/
│   ├── package.json
│   └── ...
└── README.md
```

The exact backend module structure may differ depending on the deployed version.

## Technology Stack

### Frontend

* React
* JavaScript or TypeScript
* REST API communication
* Responsive portfolio dashboard

### Backend

* Python
* FastAPI
* Uvicorn
* Background scheduling
* Tradier brokerage API
* Persistent rebalance workflow state

### Deployment

* Google Cloud Compute Engine
* Ubuntu

## Local Development

### 1. Clone the repository

```bash
git clone https://github.com/hwalbertseo/portfolio_rebalancer.git
cd portfolio_rebalancer
```

### 2. Configure the backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create a local environment file:

```bash
cp .env.example .env
```

Add the required configuration values to `.env`.

Example:

```env
TRADIER_ACCESS_TOKEN=replace_me
TRADIER_ACCOUNT_ID=replace_me
TRADIER_BASE_URL=https://api.tradier.com/v1

ALLOW_LIVE_TRADING=false
DRY_RUN=true
BACKGROUND_BOT_ENABLED=false
```

Do not commit `.env` or brokerage credentials.

Start the backend:

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Depending on the backend package structure, the application import path may instead be something such as:

```bash
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

### 3. Configure the frontend

Open another terminal:

```bash
cd frontend
npm install
npm run dev
```

For a production build:

```bash
npm run build
```

## Environment Variables

The application may require variables for:

* Tradier API access
* Brokerage account identification
* Authentication
* Database configuration
* Allowed frontend origins
* Live-trading permissions
* Dry-run behavior
* Scheduler behavior
* Portfolio targets
* Rebalancing thresholds

Use `.env.example` to document required variables without exposing their real values.

## Safe Testing

Before enabling live execution:

1. Set `DRY_RUN=true`.
2. Set `ALLOW_LIVE_TRADING=false`.
3. Confirm the detected positions and account balances.
4. Review the generated rebalance plan.
5. Test behavior with pending and partially filled orders.
6. Test behavior while the market is closed.
7. Confirm that the system uses settled cash rather than expected sale proceeds.
8. Confirm that the configured cash floor is preserved.
9. Verify that restarting the backend does not duplicate orders.
10. Enable live trading only after the previewed orders are correct.

## Background Scheduler

The production backend periodically checks:

* Whether the bot is enabled
* Whether a rebalance is due
* Whether the market is open
* Whether brokerage orders are pending
* Whether settlement-dependent buys remain
* Whether sufficient settled cash is available
* Whether the portfolio is already inside its allowed bands

The scheduler may continue checking while the market is closed, but orders should only be submitted when permitted by the brokerage and execution logic.

## Production Service

The backend can be managed through systemd.

Example commands:

```bash
sudo systemctl status stonks
sudo systemctl restart stonks
sudo systemctl stop stonks
sudo systemctl start stonks
```

View recent logs:

```bash
sudo journalctl -u stonks -n 200 --no-pager
```

Follow logs in real time:

```bash
sudo journalctl -u stonks -f
```

## API

FastAPI documentation is normally available at:

```text
http://127.0.0.1:8000/docs
```

Example API areas may include:

* Authentication
* Account balances
* Portfolio positions
* Strategy configuration
* Rebalancer status
* Rebalance history
* Manual rebalance requests
* Bot controls
* Portfolio liquidation

Protected endpoints require authentication.

## Security

Never commit:

* Brokerage access tokens
* Account numbers
* Database passwords
* Production environment files
* Private keys

If a credential is accidentally committed, removing the file from the latest commit is not sufficient. Revoke or rotate the credential immediately because it may still exist in Git history.

## Disclaimer

This software is a personal portfolio-management and automation project. It is not financial advice and does not guarantee investment returns.

Automated trading involves financial and operational risk, including:

* Software errors
* Incorrect account data
* Delayed market data
* Failed or partial order execution
* Settlement delays
* Brokerage API outages
* Unexpected market movements
* Configuration mistakes

The operator is responsible for reviewing the strategy, configuration, generated orders, and live account activity.

## License

This project is currently intended for personal use. 