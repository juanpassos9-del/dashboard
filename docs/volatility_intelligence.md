# Volatility Intelligence

## Operation

The Streamlit page `Volatilidade` collects public BTC and ETH option data from Deribit when opened. It uses REST for instrument discovery, chain snapshots, and index prices, then takes a short public WebSocket window for aggregate mark IV/price updates. A 15-second Streamlit cache avoids duplicate requests during normal UI reruns; `Atualizar coleta` forces a new sample.

No VIE worker is started by the dashboard. The page does not keep collecting after navigation/closure. The replay and deformation view only retain up to 40 compact surfaces in the current Streamlit session; closing that session clears them. The optional `execution.volatility_pipeline` CLI is separate from the page and defaults to a 60-second run, not an indefinite worker.

## Data and pricing conventions

- BTC and ETH are currently the only supported underlyings.
- Deribit inverse options have coin-denominated premiums and settlement. Premiums are not treated as USD.
- Deribit WebSocket aggregate `iv` is normalized as decimal volatility; REST `mark_iv` is normalized from volatility points.
- Bid, ask, and mid IV are inverted with Deribit's inverse-option Black-Scholes formula. The page retains provider mark IV as a separate observed input.
- Expiration time uses exact seconds and a 365-day year for annualization.
- The forward used for option moneyness is the contract's `underlying_price` from the Deribit option summary; the spot reference is the Deribit index price.
- Surface interpolation, SVI, SSVI, and deformation are limited to the observed common domain. No missing wings or maturities are extrapolated.
- SVI/SSVI arbitrage checks are numerical checks on sampled observed domains, not a global proof outside those domains.
- Skew RR/BF use model-computed, unadjusted forward delta; they are not Deribit ticker Greeks.
- Expected move is a symmetric IV approximation, not a physical probability or directional signal.

## Storage

The page itself makes no database writes. Session snapshots are in Streamlit session state only. The separate optional pipeline can use local SQLite WAL for the current chain and compact snapshot metadata. A Supabase schema and atomic RPC are supplied in `supabase_volatility_intelligence.sql`; that migration is not automatically applied and the Streamlit page does not depend on it.

Do not archive the full raw chain every minute by default. A BTC+ETH capture measured about 2.3 MB; historical copies would consume multiple GB/day. Persist compact surface grids/parameters with a retention policy if cross-session replay is later required.

## Current limits

- No US ETF/index option provider has passed a free, authorized, quality audit; no such assets are shown as supported.
- SOL and linear options are not enabled.
- PCA, trained regimes, and predictive backtests are not active because there is no persistent history with sufficient sample size.
- WebSocket availability and quote age vary. Every page capture shows its timestamp and has a REST fallback; no paid-data SLA is implied.
- A successful SVI/SSVI fit is per capture and may fail in a later session. The observed interpolation is the fallback.

## Validation

Run focused tests with:

```powershell
python -m pytest tests/test_volatility_math.py tests/test_volatility_page.py tests/test_volatility_pipeline.py tests/test_deribit_options_poc.py -q
```

Run the full project test suite with `python -m pytest tests -q`.
