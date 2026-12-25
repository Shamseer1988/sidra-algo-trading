import { test, expect, type Page, type Route } from "@playwright/test";

const MOCK_ADMIN_USER = {
  email: "admin@sentinel.internal",
  role: "ADMIN",
  is_active: true,
};

const MOCK_VIEWER_USER = {
  email: "viewer@sentinel.internal",
  role: "VIEWER",
  is_active: true,
};

const MOCK_OVERVIEW = {
  mode: "PAPER",
  live_trading_enabled: false,
  api: { status: "healthy", detail: "FastAPI service active", checked_at: new Date().toISOString() },
  database: { status: "healthy", detail: "PostgreSQL connected", checked_at: new Date().toISOString() },
  redis: { status: "healthy", detail: "Redis connected", checked_at: new Date().toISOString() },
  scanner: { status: "running", detail: "Active scanner", checked_at: new Date().toISOString() },
  market_data: { status: "live", detail: "Upstox paper feed", checked_at: new Date().toISOString() },
  firstock: { status: "not_configured", detail: "Using Upstox", checked_at: new Date().toISOString() },
  telegram: { status: "configured", detail: "Bot ready", checked_at: new Date().toISOString() },
};

const MOCK_SAFETY = {
  paper_tracking_enabled: true,
  application_mode: "PAPER",
  live_trading_enabled: false,
  live_execution_available: false,
  emergency_stop_active: false,
  emergency_stop_reason: null,
  emergency_stop_source: null,
  emergency_stop_at: null,
};

const MOCK_TELEGRAM = {
  configured: true,
  webhook_configured: true,
  inbound_enabled: true,
  detail: "Telegram bot configured",
};

const MOCK_MARKET_SESSION = {
  phase: "regular",
  trading_day: true,
  reason: "Regular NSE market session",
  local_timestamp: new Date().toISOString(),
  session_date: "2026-08-31",
  regular_open: "09:15",
  regular_close: "15:30",
  is_special_session: false,
};

const MOCK_DATA_QUALITY = [{
  instrument_token: "NSE:RELIANCE",
  state: "GOOD",
  reason: "Completed-candle feed is current",
  session_date: "2026-08-31",
  expected_bars: 60,
  received_bars: 60,
  missing_buckets: [],
  received_ticks: 1300,
  duplicate_ticks: 0,
  out_of_order_ticks: 0,
  invalid_ticks: 0,
  average_latency_ms: 42,
  max_latency_ms: 96,
  last_exchange_timestamp: new Date().toISOString(),
  last_received_timestamp: new Date().toISOString(),
  observed_at: new Date().toISOString(),
  allows_signals: true,
}];

const MOCK_EVALUATIONS = [{
  id: "eval-001",
  instrument_token: "NSE:RELIANCE",
  session_date: "2026-08-31",
  candle_opened_at: new Date().toISOString(),
  strategy_id: "orb-default",
  strategy_name: "ORB Retest — Default",
  strategy_version: 1,
  status: "ACCEPTED",
  decision_state: "SIGNALLED",
  side: "LONG",
  reason: "Paper signal confirmed",
  failed_conditions: [],
  data_quality_state: "GOOD",
  candle_close: 2850.5,
  candle_volume: 1500,
  score: 95,
  score_breakdown: { breakout_retest: 20, vwap_alignment: 20, ema_alignment: 20, volume_confirmation: 20, market_confirmation: 15 },
  indicator_snapshot: { vwap: 2848.2, ema_fast: 2850.1, ema_slow: 2844.3, volume: { relative_volume: 1.6 }, relative_strength: { relative_strength_percent: 0.4 }, nifty_regime: { regime: "BULLISH" } },
  entry_price: 2850.5,
  stop_price: 2835,
  target_price: 2880,
  quantity: 32,
  risk_amount: 500,
  created_at: new Date().toISOString(),
}, {
  id: "eval-002",
  instrument_token: "NSE:INFY",
  session_date: "2026-08-31",
  candle_opened_at: new Date().toISOString(),
  strategy_id: "orb-default",
  strategy_name: "ORB Retest — Default",
  strategy_version: 1,
  status: "REJECTED",
  decision_state: "AWAITING_BREAKOUT",
  side: null,
  reason: "EMA spread indicates choppy market",
  failed_conditions: ["EMA spread indicates choppy market"],
  data_quality_state: "DEGRADED",
  candle_close: 1820,
  candle_volume: 900,
  score: 0,
  score_breakdown: {},
  indicator_snapshot: { vwap: 1822, ema_fast: 1820.01, ema_slow: 1820, volume: { relative_volume: 0.9 }, relative_strength: { relative_strength_percent: -0.1 }, nifty_regime: { regime: "NEUTRAL" } },
  entry_price: null,
  stop_price: null,
  target_price: null,
  quantity: null,
  risk_amount: null,
  created_at: new Date().toISOString(),
}];

const MOCK_CONTROLS = {
  account_capital: 100000,
  risk_per_trade_percent: 0.5,
  maximum_daily_risk_percent: 1.0,
  maximum_open_positions: 3,
  maximum_open_exposure_percent: 100,
  maximum_daily_trades: 2,
  minimum_score: 90,
  minimum_rr: 1.5,
  volume_multiplier: 1.3,
  retest_tolerance_percent: 0.15,
  minimum_ema_spread_percent: 0.05,
  trade_start_time: "09:24",
  trade_cutoff_time: "14:45",
};

// Shaped from a real /settings/trading/catalog response. The settings screen
// renders entirely from this, so a mock that drifted from the API would test a
// form nobody ships. Trimmed to one control of each kind.
const MOCK_CATALOG = {
  group_order: ["ACCOUNT_AND_BROKER", "DAILY_RISK", "TRADING_SESSION"],
  group_labels: {
    ACCOUNT_AND_BROKER: "Account and broker",
    DAILY_RISK: "Daily risk",
    TRADING_SESSION: "Trading session",
  },
  settings: [
    {
      key: "intraday_leverage_enabled",
      group: "ACCOUNT_AND_BROKER",
      group_label: "Account and broker",
      label: "Use intraday leverage",
      help: "When off, exposure is capped at the capital above. When on, the exposure ceiling is multiplied.",
      unit: "BOOLEAN",
      kind: "boolean",
      choices: [],
      is_ceiling: false,
      effect: "NEXT_SIGNAL",
      effect_label: "Applies to the next signal evaluated; signals already taken keep the old value.",
      value: true,
      minimum: null,
      maximum: null,
      exclusive_minimum: null,
      exclusive_maximum: null,
      last_changed_at: null,
    },
    {
      key: "live_broker",
      group: "ACCOUNT_AND_BROKER",
      group_label: "Account and broker",
      label: "Live broker",
      help: "Where a live order would be sent. NONE sends nothing and is a refusal, not a fallback.",
      unit: "CHOICE",
      kind: "choice",
      choices: ["NONE", "UPSTOX", "FIRSTOCK"],
      is_ceiling: false,
      effect: "IMMEDIATE",
      effect_label: "Applies at once, including to the session already running.",
      value: "NONE",
      minimum: null,
      maximum: null,
      exclusive_minimum: null,
      exclusive_maximum: null,
      last_changed_at: null,
    },
    {
      key: "entry_slippage_cap_percent",
      group: "ACCOUNT_AND_BROKER",
      group_label: "Account and broker",
      label: "Entry slippage cap",
      help: "How far past the signal's entry price a LIMIT entry may fill, as a percent. The order is priced at that worst price and sized from it, so a fill anywhere inside the cap risks no more than the trade was budgeted.",
      unit: "PERCENT",
      kind: "decimal",
      choices: [],
      is_ceiling: true,
      effect: "NEXT_SIGNAL",
      effect_label: "Applies to the next signal evaluated; signals already taken keep the old value.",
      value: 0.25,
      minimum: 0,
      maximum: 5,
      exclusive_minimum: null,
      exclusive_maximum: null,
      last_changed_at: null,
    },
    {
      key: "maximum_daily_trades",
      group: "DAILY_RISK",
      group_label: "Daily risk",
      label: "Maximum trades per day",
      help: "Account-wide filled entries, across every strategy and both brokers, counted on first fill.",
      unit: "COUNT",
      kind: "integer",
      choices: [],
      is_ceiling: true,
      effect: "IMMEDIATE",
      effect_label: "Applies at once, including to the session already running.",
      value: 4,
      minimum: 1,
      maximum: 20,
      exclusive_minimum: null,
      exclusive_maximum: null,
      last_changed_at: "2026-09-24T04:00:00+00:00",
    },
    {
      key: "daily_loss_limit",
      group: "DAILY_RISK",
      group_label: "Daily risk",
      label: "Daily loss stop",
      help: "In rupees, not a percent. Reaching it closes the day and exits open positions.",
      unit: "INR",
      kind: "number",
      choices: [],
      is_ceiling: true,
      effect: "IMMEDIATE",
      effect_label: "Applies at once, including to the session already running.",
      value: 400,
      minimum: 0,
      maximum: 10000000,
      exclusive_minimum: null,
      exclusive_maximum: null,
      last_changed_at: null,
    },
    {
      key: "trade_start_time",
      group: "TRADING_SESSION",
      group_label: "Trading session",
      label: "Trade start time",
      help: "IST. No entry is taken before this, so set it after the opening range completes.",
      unit: "TIME_IST",
      kind: "time",
      choices: [],
      is_ceiling: false,
      effect: "NEXT_SESSION",
      effect_label: "Applies from the next trading session.",
      value: "09:24",
      minimum: null,
      maximum: null,
      exclusive_minimum: null,
      exclusive_maximum: null,
      last_changed_at: null,
    },
  ],
  effective: {
    capital: "10000",
    planned_risk_per_trade: "100.00",
    daily_risk_budget: "200.00",
    trades_the_budget_allows: 2,
    configured_trade_ceiling: 4,
    effective_trade_ceiling: 2,
    binding_control: "maximum_daily_risk_percent",
    maximum_open_positions: 1,
    exposure_ceiling: "50000.00",
    leverage_multiplier: "5.0",
    daily_loss_limit: "400.0",
    daily_loss_percent: "4.00",
    daily_profit_target: "2000.0",
    daily_profit_percent: "20.00",
    warnings: [
      "The daily risk budget of ₹200.00 funds 2 trade(s) at ₹100.00 of planned risk each, so only 2 of the 4 configured trades can be taken.",
    ],
  },
};

const MOCK_PRESETS = [
  {
    key: "CAUTIOUS_PAPER_START",
    label: "Cautious paper start",
    description: "₹100 planned risk a trade, ₹400 daily loss stop. Where to begin.",
    controls: {},
    effective: { ...MOCK_CATALOG.effective, planned_risk_per_trade: "100.00", daily_loss_limit: "400.0", effective_trade_ceiling: 4 },
  },
];

const MOCK_STRATEGIES = [{
  id: "orb-default",
  name: "ORB Retest — Default",
  enabled: true,
  live_orders: false,
  strategy_type: "orb-retest-v1",
  version: 1,
  universe: ["NSE:RELIANCE", "NSE:INFY"],
  allowed_sides: ["LONG", "SHORT"],
  allowed_sessions: ["REGULAR"],
  max_trades_per_day: 2,
  cooldown_minutes: 5,
  risk_per_trade_percent: 0.5,
  minimum_score: 90,
  minimum_rr: 1.5,
  volume_multiplier: 1.3,
  retest_tolerance_percent: 0.15,
  minimum_ema_spread_percent: 0.05,
  rs_threshold_percent: null,
  max_trades_per_side: null,
  exit_rules: {
    stop_rule: "WIDEST_OF_STRUCTURE_ATR_PERCENT",
    stop_atr_multiple: null,
    min_stop_distance_percent: null,
    target_rule: "RR_MULTIPLE",
    target_rr: null,
    target_atr_multiple: 2.0,
    trailing_rule: "NONE",
    trailing_trigger_r: 1.0,
    trailing_atr_multiple: 2.0,
    time_exit_minutes: null,
    square_off_time: null,
  },
}];

const MOCK_STRATEGY_DETAIL = {
  configuration: MOCK_STRATEGIES[0],
  strategy_name: "Opening Range Breakout Retest",
  prerequisites: ["completed candle", "opening range", "VWAP"],
  purpose: "Trades the first genuine break of the opening range, but only after price comes back.",
  regime: "Wants a directional morning with real volume.",
  entry: "Price breaks the opening range, returns to the broken level, and closes back in the direction.",
  does_not: "It does not predict the direction of the day.",
  required_inputs: ["atr", "ema", "rvol"],
  exit_plan: [
    "Stop: the widest of the structural level, 1.5× ATR (the account's multiple), and 0.4% of the entry price (the account's floor).",
    "Target: 1.5× the risk taken (the strategy's minimum reward:risk).",
    "Trailing: none. The stop stays where it was placed.",
    "Time exit: none. The position is held until the stop or target is hit, or the day's limit flattens it. Nothing closes it because the session is ending.",
  ],
  limits: {
    max_trades_per_day: 2,
    max_trades_per_side: null,
    cooldown_minutes: 5,
    allowed_sides: ["LONG", "SHORT"],
    allowed_sessions: ["REGULAR"],
    universe_size: 2,
    minimum_score: 90,
    minimum_rr: 1.5,
  },
  signals_last_30_days: 4,
  last_signal_on: "2026-09-22",
  backtest: {
    source: "BACKTEST",
    trades: 12,
    wins: 5,
    losses: 7,
    win_rate_percent: "41.67",
    net_pnl: "-320.00",
    gross_pnl: "-100.00",
    charges: "220.00",
    average_r: "-0.21",
    from_date: "2026-08-01",
    to_date: "2026-08-31",
    out_of_sample: false,
    sufficient: false,
    shortfall: 18,
  },
  forward: {
    source: "PAPER_FORWARD",
    trades: 6,
    wins: 2,
    losses: 4,
    win_rate_percent: "33.33",
    net_pnl: "-180.00",
    gross_pnl: "-40.00",
    charges: "140.00",
    average_r: null,
    from_date: "2026-09-10",
    to_date: "2026-09-22",
    out_of_sample: true,
    sufficient: false,
    shortfall: 24,
  },
  verdict: "NEGATIVE",
  verdict_label: "Losing money",
  verdict_headline: "Losing money forward: ₹-180.00 net over 6 trades.",
  verdict_caveats: [
    "The backtest evidence is in-sample: the parameters were chosen knowing how this period turned out.",
    "Backtest needs 18 more resolved trades to reach 30.",
    "Paper-forward needs 24 more resolved trades to reach 30.",
  ],
  version_history: [
    { at: "2026-09-20T05:00:00Z", version: 2, changed_keys: ["minimum_score"], risk_increased: [] },
  ],
  recent_signals: [
    {
      id: "sig-detail-1",
      session_date: "2026-09-22",
      instrument_token: "NSE:RELIANCE",
      side: "LONG",
      status: "PAPER_RECORDED",
      score: 92,
      entry_price: "2850.0000",
      stop_price: "2835.0000",
      target_price: "2880.0000",
      created_at: "2026-09-22T04:30:00Z",
    },
  ],
};

const MOCK_STRATEGY_METRICS = [{
  strategy_id: "orb-default",
  strategy_name: "ORB Retest — Default",
  strategy_version: 1,
  evaluations: 12,
  accepted: 3,
  rejected: 7,
  watching: 2,
  acceptance_rate: 25,
}];

const MOCK_PAPER_SUMMARY = { orders: 3, pending_orders: 1, fills: 2, open_positions: 1, realized_pnl: 0, unrealized_pnl: 125.5, total_pnl: 110.25, fees_total: 15.25 };
const MOCK_PAPER_ORDERS = [{ id: "paper-order-1", paper_signal_id: "sig-001", client_order_id: "paper:sig-001:entry", instrument_token: "NSE:RELIANCE", session_date: "2026-08-31", side: "BUY", order_type: "MARKET", order_role: "ENTRY", status: "FILLED", quantity: 32, filled_quantity: 32, average_fill_price: 2851, limit_price: null, stop_price: null, fee_total: 8.2, eligible_after: new Date().toISOString(), rejection_reason: null, created_at: new Date().toISOString() }];
const MOCK_PAPER_POSITIONS = [{ id: "paper-position-1", paper_signal_id: "sig-001", instrument_token: "NSE:RELIANCE", session_date: "2026-08-31", strategy_version: "orb-retest-v1@1", side: "LONG", status: "OPEN", initial_quantity: 32, open_quantity: 32, average_entry_price: 2851, average_exit_price: null, current_price: 2855, stop_price: 2835, target_price: 2880, realized_pnl: 0, unrealized_pnl: 128, fees_total: 15.25, total_pnl: 112.75, opened_at: new Date().toISOString(), closed_at: null }];
const MOCK_PAPER_DAY = {
  session_date: "2026-08-31",
  totals: { trades: 1, open_positions: 1, wins: 0, losses: 0, scratches: 0, gross_pnl: 125.5, charges: 15.25, net_pnl: 110.25 },
  pending_orders: 1,
  live_copies: 0,
  strategies: [
    { strategy: "orb-retest-v1", trades: 1, open_positions: 1, wins: 0, losses: 0, scratches: 0, gross_pnl: 125.5, charges: 15.25, net_pnl: 110.25 },
    { strategy: "cpr-breakout-v1", trades: 1, open_positions: 0, wins: 1, losses: 0, scratches: 0, gross_pnl: 550.39, charges: 52.8, net_pnl: 497.59 },
  ],
  positions: MOCK_PAPER_POSITIONS.map((row) => ({ ...row, script_name: "RELIANCE", strategy: "orb-retest-v1", live_copy: false })),
  orders: MOCK_PAPER_ORDERS.map((row) => ({ ...row, script_name: "RELIANCE", strategy: "orb-retest-v1", live_copy: false })),
};
const MOCK_STRATEGY_RESULTS = [
  { strategy: "rs-pullback-v1", execution_mode: "LIVE", trades: 3, open_trades: 0, wins: 2, losses: 1, scratches: 0, win_rate_percent: "66.67", gross_pnl: "578.54", charges: "97.62", net_pnl: "480.92", average_r: "0.64", best_trade: "434.00", worst_trade: "-245.00" },
  { strategy: "cpr-breakout-v1", execution_mode: "PAPER", trades: 2, open_trades: 0, wins: 2, losses: 0, scratches: 0, win_rate_percent: "100.00", gross_pnl: "982.53", charges: "105.36", net_pnl: "877.17", average_r: "1.75", best_trade: "497.59", worst_trade: "379.59" },
];
const MOCK_RISK_SUMMARY = { session_date: "2026-08-31", daily_risk_limit: 1000, daily_risk_allocated: 500, daily_risk_available: 500, maximum_open_positions: 3, active_reservations: 1, open_positions: 1, exposure_limit: 100000, current_exposure: 91232, exposure_available: 8768, rejected_reservations: 0 };
const MOCK_BACKTESTS = [{ id: "backtest-1", status: "COMPLETED", start_date: "2026-08-24", end_date: "2026-08-31", timeframe_seconds: 60, instrument_tokens: ["NSE:RELIANCE"], source_candle_count: 1875, data_fingerprint: "a1b2c3d4e5f67890", initial_capital: 100000, final_equity: 101250, net_pnl: 1250, max_drawdown: 420, failure_detail: null, created_at: new Date().toISOString(), summary: { trades: 4, winners: 3, losers: 1, win_rate: 75, net_pnl: 1250, profit_factor: 2.5, initial_capital: 100000, final_equity: 101250, return_percent: 1.25, max_drawdown: 420, equity_curve: [{ at: null, equity: 100000, drawdown: 0 }, { at: new Date().toISOString(), equity: 101250, drawdown: 0 }], strategy_comparison: [{ strategy_id: "orb-default", strategy_name: "ORB Retest — Default", strategy_version: 1, trades: 4, winners: 3, losers: 1, win_rate: 75, net_pnl: 1250, profit_factor: 2.5 }] } }];

const MOCK_SCANNER_DAY = {
  session_date: "2026-08-31",
  sessions: ["2026-08-31", "2026-08-28"],
  totals: { checks: 51186, outside_hours: 29028, blocked_by_data: 201, scored: 454, accepted: 1, shares: 33, last_candle: new Date().toISOString() },
  strategies: [{ strategy_id: "orb-default", strategy_name: "ORB Retest — Default", checks: 10197, outside_hours: 5800, scored: 120, accepted: 1, best_score: 95 }],
  reasons: [{ reason: "Awaiting a pullback to VWAP", count: 1495 }, { reason: "EMA spread indicates choppy market", count: 40 }],
  signals: [{ id: "eval-001", instrument_token: "NSE:RELIANCE", script_name: "RELIANCE", at: "2026-08-31T04:16:00Z", strategy_name: "ORB Retest — Default", side: "LONG", score: 95, reason: "Paper signal confirmed" }],
  near: [{ id: "eval-002", instrument_token: "NSE:INFY", script_name: "INFY", at: "2026-08-31T04:30:00Z", strategy_name: "ORB Retest — Default", side: null, score: 70, reason: "EMA spread indicates choppy market" }],
  shares: Array.from({ length: 33 }, (_, index) => ({
    instrument_token: `NSE:${index}`, script_name: `SHARE${String(index + 1).padStart(2, "0")}`, last_close: 100 + index, accepted: index === 0 ? 1 : 0, scored: 3, blocked: 0,
    best: { id: "eval-002", instrument_token: `NSE:${index}`, script_name: `SHARE${index + 1}`, at: "2026-08-31T04:30:00Z", strategy_name: "ORB Retest — Default", side: null, score: 70 - index, reason: "Retest failed score threshold" },
  })),
};

const MOCK_SIGNALS = [
  {
    id: "sig-001",
    instrument_token: "NSE:RELIANCE",
    session_date: "2026-08-31",
    candle_opened_at: new Date().toISOString(),
    side: "LONG",
    status: "PAPER_SIGNALLED",
    entry_price: 2850.5,
    stop_price: 2835.0,
    target_price: 2880.0,
    quantity: 32,
    score: 95,
    score_breakdown: { breakout: 20, vwap: 20, volume: 18, relative_strength: 19, ema_trend: 18 },
    created_at: new Date().toISOString(),
  },
  {
    id: "sig-002",
    instrument_token: "NSE:INFY",
    session_date: "2026-08-31",
    candle_opened_at: new Date().toISOString(),
    side: "SHORT",
    status: "PAPER_ALERTED",
    entry_price: 1820.0,
    stop_price: 1835.0,
    target_price: 1790.0,
    quantity: 65,
    score: 92,
    score_breakdown: { breakout: 18, vwap: 20, volume: 18, relative_strength: 18, ema_trend: 18 },
    created_at: new Date().toISOString(),
  },
];

const MOCK_CANDLES = [
  { opened_at: new Date().toISOString(), closed_at: new Date().toISOString(), open: 2840, high: 2855, low: 2838, close: 2851, volume: 1500 },
  { opened_at: new Date().toISOString(), closed_at: new Date().toISOString(), open: 2851, high: 2862, low: 2848, close: 2859, volume: 2100 },
];

const MOCK_SESSIONS = [
  { id: "sess-1", created_at: new Date().toISOString(), expires_at: new Date(Date.now() + 86400000).toISOString(), ip_address: "127.0.0.1", user_agent: "Chrome on Windows" },
  { id: "sess-2", created_at: new Date().toISOString(), expires_at: new Date(Date.now() + 86400000).toISOString(), ip_address: "192.168.1.5", user_agent: "Firefox on macOS" },
];

const MOCK_AUDIT = [
  { id: "aud-1", event_type: "auth.login_success", created_at: new Date().toISOString(), user_id: "u-1", ip_address: "127.0.0.1", message: "Admin sign-in", metadata_json: { method: "password" } },
  { id: "aud-2", event_type: "live.activation_requested", created_at: new Date().toISOString(), user_id: "u-1", ip_address: "192.168.150.1", message: "Live session preflight checked", metadata_json: { broker: "UPSTOX", gate_count: 14 } },
];
const MOCK_SCHEDULER = {
  running: true,
  timezone: "Asia/Kolkata",
  jobs: [
    {
      id: "live_exit_sweep",
      name: "Live exit sweep (every minute, 09:00-15:59 IST)",
      trigger: "cron[hour='9-15', minute='*']",
      next_run_at: new Date().toISOString(),
      misfire_grace_time: 30,
    },
  ],
};
const MOCK_EXECUTION_PARITY = {
  generated_at: new Date().toISOString(),
  live_trading_enabled: false,
  application_mode: "PAPER",
  portfolio_streamer: {
    enabled: false,
    status: "idle",
    detail: "Portfolio feed is disabled while server is in PAPER mode.",
    last_heartbeat: null,
    metrics: { persisted: 0, duplicates_dropped: 0, out_of_order_dropped: 0 },
    recent_events: [],
  },
  live_spreads: { available: true, instruments: 18, median_spread_bps: 4.2, widest: [] },
  microstructure_gates: { max_cost_to_risk_percent: 25, max_entry_spread_bps: 20, min_orderbook_depth_multiple: 3 },
  adaptive_chase_policy: { initial_offset_bps: 2, step_bps: 2, max_reprices: 3, reprice_interval_seconds: 1, max_chase_seconds: 5, max_drift_bps: 12, max_drift_r: 0.15, allow_market_fallback: false },
  protective_invariants: { sl_order_type: "SL-M", upstox_market_protection_percent: 3.0, paper_stop_limit_band_percent: 0.5, cancel_before_exit: true, flatten_if_unprotected: true, exit_sweep_interval_seconds: 60, submission_recovery_interval_seconds: 60, reconciliation_interval_seconds: 120, market_order_fallback_on_limit_miss: false },
  parity_summary: { matched_entries: 1, partial_fills: 0, avg_live_shortfall_bps: 2.4, avg_paper_shortfall_bps: 1.8, avg_live_minus_paper_bps: 0.6 },
  recent_matched: [
    { signal_id: "sig-001", session_date: "2026-12-07", script_name: "RELIANCE", strategy_version: "gap_fade_v2", side: "LONG", requested_quantity: 10, live_filled_quantity: 10, signal_price: 2850.0, paper_entry_price: 2850.5, live_entry_price: 2850.7, paper_shortfall_bps: 1.8, live_shortfall_bps: 2.4, live_minus_paper_bps: 0.6 },
  ],
};
const MOCK_LIVE_READINESS = {
  status: "HARD_LOCKED",
  overall_ready: false,
  live_execution_available: false,
  checked_at: new Date().toISOString(),
  gates: [
    { key: "runtime_lock", label: "Runtime hard lock", passed: true, detail: "PAPER configuration is asserted." },
    { key: "broker_adapter", label: "Broker execution adapter", passed: false, detail: "No broker submission adapter is implemented." },
  ],
};
const MOCK_OMS_RECONCILIATIONS = [{ id: "recon-001", mode: "PAPER", status: "CLEAN", internal_orders: 3, external_orders: 0, unknown_orders: 0, detail: "Paper OMS has no external broker side; internal links are consistent.", created_at: new Date().toISOString() }];

const swingSpec = (key: string, group: string, label: string, unit: string, kind: string, value: number, minimum: number, maximum: number) => ({
  key,
  group,
  group_label: group,
  label,
  help: `${label} help`,
  unit,
  kind,
  choices: [],
  is_ceiling: false,
  effect: "NEXT_SESSION",
  effect_label: "Applies from the next evening run; positions already open keep their size and stop.",
  value,
  minimum,
  maximum,
  exclusive_minimum: null,
  exclusive_maximum: null,
  last_changed_at: null,
});

export const MOCK_SWING_SETTINGS = {
  settings: [
    swingSpec("capital", "SWING_CAPITAL", "Swing capital", "INR", "number", 100000, 10000, 10000000),
    swingSpec("risk_per_trade_percent", "SWING_CAPITAL", "Risk a trade", "PERCENT", "number", 0.75, 0, 3),
    swingSpec("heat_cap_percent", "SWING_CAPITAL", "Open-risk cap", "PERCENT", "number", 4, 0, 25),
    swingSpec("max_open_positions", "SWING_POSITIONS", "Open positions", "COUNT", "integer", 5, 1, 20),
  ],
  group_order: ["SWING_CAPITAL", "SWING_POSITIONS"],
  group_labels: { SWING_CAPITAL: "Capital and risk", SWING_POSITIONS: "Positions" },
  effective: { risk_per_trade: 750, heat_cap: 4000, largest_position: 35000, trades_the_cap_allows: 5 },
  schedule: {
    quiet_hours: "9:00 AM - 3:40 PM IST on weekdays",
    plan_after: "6:00 PM IST, once the candles are final",
    entry: "At the next session open",
    results_avoid_days: 5,
    results_exit_days: 3,
  },
  saved: false,
};

/** Settings > Desks & Trading as the server sends it: one paper strategy, nothing live. */
export const MOCK_DESKS = {
  market_data_account: "1",
  accounts: [
    { account: "1", label: "Account 1", logged_in_until: "2026-12-25T22:00:00Z", auto_login_ready: true },
    { account: "2", label: "Account 2", logged_in_until: null, auto_login_ready: false },
  ],
  change_blocked: null as string | null,
  intraday: { mode: "BOTH", broker: "UPSTOX", account: "1", live_strategies: [] as string[], paper_strategies: ["Gap-Up Fade 5-minute low"], needs_login: true },
  swing: { mode: "OFF", broker: "UPSTOX", account: "2", live_strategies: [] as string[], paper_strategies: ["Trend Pullback"], needs_login: false },
  approval_mode: "AUTOMATIC",
  swing_live_on: false,
};

export async function setupMockRoutes(page: Page, userRole: "ADMIN" | "VIEWER" = "ADMIN") {
  const user = userRole === "ADMIN" ? MOCK_ADMIN_USER : MOCK_VIEWER_USER;
  let currentScanner = { status: "STOPPED", last_heartbeat: new Date().toISOString(), detail: "Scanner is paused" };

  await page.route("**/api/v1/auth/me", async (route: Route) => {
    await route.fulfill({ json: user });
  });

  await page.route("**/api/v1/settings/desks", async (route: Route) => {
    await route.fulfill({ json: MOCK_DESKS });
  });

  // A finished setup by default, so the setup banner stays out of every other test.
  await page.route("**/api/v1/setup/checklist", async (route: Route) => {
    await route.fulfill({ json: [] });
  });

  await page.route("**/api/v1/system/overview", async (route: Route) => {
    await route.fulfill({ json: MOCK_OVERVIEW });
  });

  await page.route("**/api/v1/system/market-session*", async (route: Route) => {
    await route.fulfill({ json: MOCK_MARKET_SESSION });
  });

  await page.route("**/api/v1/scanner/status", async (route: Route) => {
    await route.fulfill({ json: currentScanner });
  });

  await page.route("**/api/v1/scanner/start", async (route: Route) => {
    currentScanner = { status: "RUNNING", last_heartbeat: new Date().toISOString(), detail: "Scanner active" };
    await route.fulfill({ json: currentScanner });
  });

  await page.route("**/api/v1/scanner/stop", async (route: Route) => {
    currentScanner = { status: "STOPPED", last_heartbeat: new Date().toISOString(), detail: "Scanner is paused" };
    await route.fulfill({ json: currentScanner });
  });

  await page.route("**/api/v1/scanner/signals", async (route: Route) => {
    await route.fulfill({ json: MOCK_SIGNALS });
  });

  await page.route("**/api/v1/scanner/data-quality", async (route: Route) => {
    await route.fulfill({ json: MOCK_DATA_QUALITY });
  });

  await page.route("**/api/v1/scanner/evaluations*", async (route: Route) => {
    await route.fulfill({ json: MOCK_EVALUATIONS });
  });
  await page.route("**/api/v1/scanner/evaluations/**", async (route: Route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/page")) {
      const status = url.searchParams.get("status");
      const items = MOCK_EVALUATIONS.filter((row) => !status || row.status === status);
      await route.fulfill({ json: { total: status ? items.length : 51186, items } });
    } else {
      await route.fulfill({ json: MOCK_EVALUATIONS.find((row) => url.pathname.endsWith(row.id)) });
    }
  });
  await page.route("**/api/v1/scanner/day*", async (route: Route) => {
    await route.fulfill({ json: MOCK_SCANNER_DAY });
  });

  await page.route("**/api/v1/safety/status", async (route: Route) => {
    await route.fulfill({ json: MOCK_SAFETY });
  });

  await page.route("**/api/v1/telegram/status", async (route: Route) => {
    await route.fulfill({ json: MOCK_TELEGRAM });
  });

  await page.route("**/api/v1/settings/trading/catalog", async (route: Route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(MOCK_CATALOG) });
  });

  await page.route("**/api/v1/settings/trading/presets", async (route: Route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(MOCK_PRESETS) });
  });

  await page.route("**/api/v1/settings/swing", async (route: Route) => {
    await route.fulfill({ json: MOCK_SWING_SETTINGS });
  });

  await page.route("**/api/v1/live-shadow/activation", async (route: Route) => {
    const method = route.request().method();
    if (method === "POST") {
      const body = route.request().postDataJSON();
      await route.fulfill({
        json: {
          id: "act-1",
          armed: true,
          reason: body.reason,
          expires_at: new Date(Date.now() + 8 * 3600_000).toISOString(),
          revoked_at: null,
          revoked_reason: null,
          blocking_gates: [],
        },
      });
    } else if (method === "DELETE") {
      await route.fulfill({
        json: {
          id: "act-1",
          armed: false,
          reason: "",
          expires_at: null,
          revoked_at: new Date().toISOString(),
          revoked_reason: "Revoked",
          blocking_gates: [],
        },
      });
    } else {
      await route.fulfill({
        json: {
          id: null,
          armed: false,
          reason: "",
          expires_at: null,
          revoked_at: null,
          revoked_reason: null,
          blocking_gates: ["external_reconciliation"],
        },
      });
    }
  });

  await page.route("**/api/v1/live-shadow/reconcile", async (route: Route) => {
    await route.fulfill({
      json: {
        id: "rec-1",
        status: "CLEAN",
        safe_to_trade: true,
        internal_orders: 0,
        external_orders: 0,
        unknown_orders: 0,
        detail: "Broker and local state agree.",
        findings: [],
        created_at: new Date().toISOString(),
      },
    });
  });

  await page.route("**/api/v1/settings/trading", async (route: Route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      await route.fulfill({ json: body });
    } else {
      await route.fulfill({ json: MOCK_CONTROLS });
    }
  });

  await page.route("**/api/v1/settings/strategies/*/detail", async (route: Route) => {
    await route.fulfill({ json: MOCK_STRATEGY_DETAIL });
  });
  await page.route("**/api/v1/settings/strategies/metrics", async (route: Route) => {
    await route.fulfill({ json: MOCK_STRATEGY_METRICS });
  });

  await page.route("**/api/v1/settings/strategies", async (route: Route) => {
    if (route.request().method() === "PUT") {
      await route.fulfill({ json: route.request().postDataJSON() });
    } else {
      await route.fulfill({ json: MOCK_STRATEGIES });
    }
  });

  await page.route("**/api/v1/paper/day*", async (route: Route) => { await route.fulfill({ json: MOCK_PAPER_DAY }); });
  await page.route("**/api/v1/history/strategies*", async (route: Route) => { await route.fulfill({ json: MOCK_STRATEGY_RESULTS }); });
  await page.route("**/api/v1/paper/summary", async (route: Route) => { await route.fulfill({ json: MOCK_PAPER_SUMMARY }); });
  await page.route("**/api/v1/paper/orders", async (route: Route) => { await route.fulfill({ json: MOCK_PAPER_ORDERS }); });
  await page.route("**/api/v1/paper/positions", async (route: Route) => { await route.fulfill({ json: MOCK_PAPER_POSITIONS }); });
  await page.route("**/api/v1/risk/summary", async (route: Route) => { await route.fulfill({ json: MOCK_RISK_SUMMARY }); });
  await page.route("**/api/v1/backtests", async (route: Route) => { await route.fulfill({ json: MOCK_BACKTESTS }); });
  await page.route("**/api/v1/oms/reconciliations", async (route: Route) => { await route.fulfill({ json: MOCK_OMS_RECONCILIATIONS }); });
  await page.route("**/api/v1/system/scheduler", async (route: Route) => { await route.fulfill({ json: MOCK_SCHEDULER }); });
  await page.route("**/api/v1/shadow/execution-parity", async (route: Route) => { await route.fulfill({ json: MOCK_EXECUTION_PARITY }); });
  await page.route("**/api/v1/diagnostics/reports", async (route: Route) => { await route.fulfill({ json: [] }); });
  await page.route(/\/api\/v1\/live\/readiness(?:\/.*)?$/, async (route: Route) => {
    if (route.request().url().endsWith("/history")) {
      await route.fulfill({ json: [] });
    } else {
      await route.fulfill({ json: MOCK_LIVE_READINESS });
    }
  });
  await page.route("**/api/v1/live-shadow/submissions/unresolved", async (route: Route) => {
    await route.fulfill({ json: [] });
  });

  await page.route("**/api/v1/market-data/brokers", async (route: Route) => {
    await route.fulfill({ json: { upstox_paper_enabled: true, firstock_feed_enabled: false } });
  });

  await page.route("**/api/v1/market-data/candles/**", async (route: Route) => {
    await route.fulfill({ json: MOCK_CANDLES });
  });

  await page.route("**/api/v1/auth/sessions", async (route: Route) => {
    await route.fulfill({ json: MOCK_SESSIONS });
  });

  await page.route("**/api/v1/auth/sessions/*", async (route: Route) => {
    await route.fulfill({ status: 204 });
  });

  await page.route("**/api/v1/auth/audit-logs*", async (route: Route) => {
    const url = new URL(route.request().url());
    const search = (url.searchParams.get("search") ?? "").trim().toLowerCase();
    const eventType = (url.searchParams.get("event_type") ?? "").trim().toLowerCase();
    const filtered = MOCK_AUDIT.filter((row) => {
      if (eventType && !row.event_type.toLowerCase().includes(eventType)) return false;
      if (search) {
        const hay = `${row.event_type} ${row.message ?? ""} ${row.ip_address ?? ""}`.toLowerCase();
        if (!hay.includes(search)) return false;
      }
      return true;
    });
    await route.fulfill({ json: filtered });
  });

  await page.route("**/api/v1/history/broker-figures/*", async (route: Route) => {
    await route.fulfill({
      json: {
        session_date: "2026-09-24",
        broker: "UPSTOX",
        realized_pnl: "380.00",
        charges: "75.00",
        turnover: "12000.00",
        trade_count: 2,
        fetched_at: new Date().toISOString(),
        note: "Recorded beside the local figures, not over them.",
      },
    });
  });
  await page.route("**/api/v1/broker-books/brokers", async (route: Route) => {
    await route.fulfill({ json: MOCK_BROKER_CHOICES });
  });
  await page.route("**/api/v1/broker-books/snapshot*", async (route: Route) => {
    await route.fulfill({ json: MOCK_BROKER_SNAPSHOT });
  });
  await page.route("**/api/v1/history/overview*", async (route: Route) => {
    await route.fulfill({ json: MOCK_HISTORY_OVERVIEW });
  });
  await page.route("**/api/v1/history/daily*", async (route: Route) => {
    await route.fulfill({ json: MOCK_HISTORY_DAYS });
  });
  await page.route("**/api/v1/history/trades/*", async (route: Route) => {
    await route.fulfill({ json: MOCK_HISTORY_TRADE_DETAIL });
  });
  await page.route("**/api/v1/history/trades*", async (route: Route) => {
    await route.fulfill({ json: MOCK_HISTORY_TRADES });
  });

  await page.route("**/api/v1/journal/export.csv*", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "text/csv",
      headers: { "Content-Disposition": "attachment; filename=paper-journal.csv" },
      body: "signal_id,session_date,instrument,side,entry,stop,target,status\nsig-001,2026-08-31,NSE:RELIANCE,LONG,2850.5,2835.0,2880.0,OPEN\n",
    });
  });
}


const MOCK_HISTORY_OVERVIEW = {
  from_date: "2026-08-25",
  to_date: "2026-09-24",
  trading_days: 2,
  trades: 3,
  open_trades: 0,
  wins: 2,
  losses: 1,
  scratches: 0,
  win_rate_percent: "66.67",
  gross_pnl: "800.00",
  charges: "115.00",
  net_pnl: "685.00",
  best_day: "460.00",
  worst_day: "225.00",
  largest_win: "460.00",
  largest_loss: "-235.00",
  average_win: "460.00",
  average_loss: "-235.00",
  profit_factor: "3.91",
  expectancy: "228.33",
  charges_as_percent_of_gross: "14.38",
  halted_days: 1,
  live_trades: 1,
  reconciliation_counts: { ESTIMATED_CHARGES: 1, MISMATCH: 1 },
  reconciliation_labels: {
    MATCHED: "Matched",
    ESTIMATED_CHARGES: "Estimated charges",
    BROKER_DATA_PENDING: "Broker data pending",
    MISMATCH: "Mismatch",
  },
};

/**
 * The broker's own books. Two rows that matter: one order carrying our client
 * order id, and one working order without it -- the untracked order that blocks
 * reconciliation, which is the single thing an operator most needs this screen
 * to answer.
 */
const MOCK_BROKER_SNAPSHOT = {
  broker: "UPSTOX",
  fetched_at: new Date().toISOString(),
  stale: false,
  readable: true,
  detail: "2 order(s), 1 position row(s) at UPSTOX.",
  orders: [
    {
      broker_order_id: "2610010001",
      client_order_id: "sidra-7f2c",
      status: "COMPLETE",
      symbol: "BHARTIARTL",
      side: "SELL",
      order_type: "MARKET",
      quantity: 67,
      filled_quantity: 67,
      average_price: 183.56,
      placed_at: "2026-10-01T04:07:01Z",
      trigger_price: null,
      status_message: null,
      ours: true,
    },
    {
      broker_order_id: "2610010002",
      client_order_id: null,
      status: "OPEN",
      symbol: "TATASTEEL",
      side: "BUY",
      order_type: "LIMIT",
      quantity: 40,
      filled_quantity: 0,
      average_price: null,
      placed_at: "2026-10-01T04:31:00Z",
      trigger_price: null,
      status_message: null,
      ours: false,
    },
  ],
  positions: [
    {
      symbol: "BHARTIARTL",
      instrument_token: "NSE_EQ|INE397D01024",
      net_quantity: -67,
      average_price: 183.56,
      last_price: 181.02,
      realised: 0,
      unrealised: 170.18,
      day_pnl: 170.18,
    },
  ],
  realised: 0,
  unrealised: 170.18,
  open_positions: 1,
  working_orders: 1,
  untracked_working: 1,
};

const MOCK_BROKER_CHOICES = {
  selected: "UPSTOX",
  brokers: [
    { key: "UPSTOX", label: "Upstox", connected: true, detail: "Authorised." },
    { key: "FIRSTOCK", label: "Firstock", connected: false, detail: "Firstock credentials are not configured." },
  ],
};

const MOCK_HISTORY_DAYS = [
  {
    session_date: "2026-09-24",
    trades: 2,
    open_trades: 0,
    wins: 1,
    losses: 1,
    scratches: 0,
    win_rate_percent: "50.00",
    gross_pnl: "300.00",
    charges: "75.00",
    net_pnl: "225.00",
    unrealized_pnl: "0.00",
    best_trade: "460.00",
    worst_trade: "-235.00",
    live_trades: 1,
    halt_reason: "PAPER: DAILY_PROFIT_TARGET at ₹2040",
    reconciliation: "MISMATCH",
    reconciliation_label: "Mismatch",
    reconciliation_note: "UPSTOX reports ₹380 realised against our ₹300.",
    broker: "UPSTOX",
    broker_realized_pnl: "380.00",
    broker_charges: "75.00",
    broker_net_pnl: "305.00",
    broker_fetched_at: new Date().toISOString(),
    reconstructed: false,
  },
  {
    session_date: "2026-09-23",
    trades: 1,
    open_trades: 0,
    wins: 1,
    losses: 0,
    scratches: 0,
    win_rate_percent: "100.00",
    gross_pnl: "500.00",
    charges: "40.00",
    net_pnl: "460.00",
    unrealized_pnl: "0.00",
    best_trade: "460.00",
    worst_trade: "460.00",
    live_trades: 0,
    halt_reason: null,
    reconciliation: "ESTIMATED_CHARGES",
    reconciliation_label: "Estimated charges",
    reconciliation_note: "Paper session.",
    broker: null,
    broker_realized_pnl: null,
    broker_charges: null,
    broker_net_pnl: null,
    broker_fetched_at: null,
    reconstructed: false,
  },
];

const MOCK_HISTORY_TRADES = [
  {
    position_id: "pos-001",
    signal_id: "sig-001",
    session_date: "2026-09-24",
    instrument_token: "NSE_EQ|INE002A01018",
    script_name: "RELIANCE",
    side: "LONG",
    strategy_version: "orb-retest-v1@3",
    status: "CLOSED",
    execution_mode: "LIVE",
    is_open: false,
    quantity: 10,
    open_quantity: 0,
    entry_price: "100.0000",
    exit_price: "150.0000",
    stop_price: "98.0000",
    target_price: "106.0000",
    opened_at: "2026-09-24T04:05:00Z",
    closed_at: "2026-09-24T06:00:00Z",
    gross_pnl: "500.00",
    charges: "40.00",
    net_pnl: "460.00",
    unrealized_pnl: "0.00",
    risk_amount: "100.00",
    r_multiple: "4.60",
    reconciliation: "MISMATCH",
    reconciliation_label: "Mismatch",
    reconciliation_note: "UPSTOX reports ₹380 realised against our ₹500.",
    price_source: "BROKER",
    slippage: "-18.40",
  },
  {
    position_id: "pos-002",
    signal_id: "sig-002",
    session_date: "2026-09-24",
    instrument_token: "NSE_EQ|INE467B01029",
    script_name: "TCS",
    side: "LONG",
    strategy_version: "vwap-pullback-v1@1",
    status: "CLOSED",
    execution_mode: "PAPER",
    is_open: false,
    quantity: 5,
    open_quantity: 0,
    entry_price: "200.0000",
    exit_price: "160.0000",
    stop_price: "196.0000",
    target_price: "212.0000",
    opened_at: "2026-09-24T05:05:00Z",
    closed_at: "2026-09-24T07:00:00Z",
    gross_pnl: "-200.00",
    charges: "35.00",
    net_pnl: "-235.00",
    unrealized_pnl: "0.00",
    risk_amount: "100.00",
    r_multiple: "-2.35",
    reconciliation: "ESTIMATED_CHARGES",
    reconciliation_label: "Estimated charges",
    reconciliation_note: "Simulated. Charges are this system's estimate from the published rate card.",
    price_source: "MODEL",
    slippage: null,
  },
];

const MOCK_HISTORY_TRADE_DETAIL = {
  trade: MOCK_HISTORY_TRADES[0],
  orders: [
    {
      order_id: "ord-001",
      client_order_id: "coid-001",
      order_role: "ENTRY",
      order_type: "LIMIT",
      side: "BUY",
      status: "FILLED",
      quantity: 10,
      filled_quantity: 10,
      average_fill_price: "100.0000",
      limit_price: "100.0000",
      stop_price: null,
      fee_total: "20.00",
      rejection_reason: null,
      created_at: "2026-09-24T04:05:00Z",
    },
  ],
  fills: [
    {
      fill_id: "fill-001",
      order_id: "ord-001",
      side: "BUY",
      quantity: 10,
      price: "100.0000",
      gross_value: "1000.00",
      slippage_amount: "0.50",
      brokerage: "15.00",
      stt: "1.00",
      exchange_charge: "0.50",
      gst: "3.00",
      sebi_charge: "0.10",
      stamp_duty: "0.40",
      total_fees: "20.00",
      occurred_at: "2026-09-24T04:06:00Z",
    },
  ],
};

/**
 * Opens a screen through the menu.
 *
 * A screen is [area, tab, view]: the entry in the menu, the tab under the
 * title, and, for a tab holding several views, the smaller strip beneath it.
 * Tests name a screen by what it is; this says where the menu keeps it.
 */
const PLACES: Record<string, [string, string?, string?]> = {
  Dashboard: ["Home"],
  Intraday: ["Intraday", "Dashboard"],
  "Scanner & Universe": ["Intraday", "Scanner"],
  "Scanner & Universe/Scanner": ["Intraday", "Scanner", "Live scan"],
  Strategies: ["Intraday", "Strategies"],
  "Orders & Positions": ["Intraday", "Orders"],
  "Orders & Positions/Orders": ["Intraday", "Orders", "Order book"],
  History: ["Intraday", "Reports", "All trades"],
  Reports: ["Intraday", "Reports"],
  Risk: ["Intraday", "Risk"],
  "Swing desk": ["Swing", "Dashboard"],
  "Swing desk/Backtest": ["Swing", "Backtest"],
  "Swing desk/Data & events": ["Swing", "Backtest", "Data & events"],
  "Monthly portfolio": ["Portfolio"],
  "Monthly portfolio/Overview": ["Portfolio", "Dashboard"],
  "Monthly portfolio/Live (real money)": ["Portfolio", "Month plan"],
  "Monthly portfolio/Sleeve planner": ["Portfolio", "Research", "Sleeve planner"],
  "Monthly portfolio/Backtest": ["Portfolio", "Research", "Backtest"],
  "Research Lab": ["Research"],
  "Research Lab/Backtesting": ["Research", "Experiments"],
  Settings: ["Settings"],
  "Settings/General": ["Settings", "Desks & Trading"],
  "Settings/Intraday trading": ["Intraday", "Settings"],
  "Settings/Swing trading": ["Swing", "Settings"],
  "Settings/Connections": ["Settings", "Brokers & Data Hub"],
  "Settings/Charges": ["Settings", "Charges & Rate Cards"],
  "Settings/Alerts": ["Settings", "Notifications & Approvals"],
  "Settings/Sessions": ["Settings", "Account, Access & Backups"],
  "Settings/Users": ["Settings", "Account, Access & Backups"],
  Diagnostics: ["Admin", "Diagnostics"],
  "System health": ["Admin", "System health"],
  "Audit log": ["Admin", "Audit log"],
};

const menu = (page: Page) => page.getByRole("navigation", { name: "Main menu" });

async function go(page: Page, workspace: string, tab?: string) {
  const known = PLACES[tab ? `${workspace}/${tab}` : workspace];
  const [area, top, view] = known ?? [...PLACES[workspace].slice(0, 2), tab];
  await menu(page).getByRole("button", { name: area, exact: true }).click();
  if (top) await page.getByRole("tablist", { name: area, exact: true }).getByRole("tab", { name: top, exact: true }).click();
  if (view) await page.getByRole("tablist", { name: top, exact: true }).getByRole("tab", { name: view, exact: true }).click();
  if (tab === "Backtesting") await page.getByTestId("research-sections").getByRole("button", { name: "Backtests", exact: true }).click();
  if (tab === "Sessions") await page.getByTestId("settings-sections").getByRole("button", { name: "My sessions", exact: true }).click();
}

test.describe("Phase 9 Release Gate 1: Browser E2E Tests", () => {
  test("expired access token refreshes once and retries the protected request", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    let refreshed = false;
    let refreshCalls = 0;
    await page.route("**/api/v1/auth/refresh", async (route) => {
      refreshCalls += 1;
      refreshed = true;
      await route.fulfill({ json: { email: MOCK_ADMIN_USER.email, role: "ADMIN" } });
    });
    await page.route("**/api/v1/auth/me", async (route) => {
      await route.fulfill(refreshed ? { json: MOCK_ADMIN_USER } : { status: 401, json: { detail: "Access token expired" } });
    });

    await page.goto("/");

    await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
    expect(refreshCalls).toBe(1);
  });

  test("1. Login Page: Rejection on invalid credentials & successful login flow", async ({ page }) => {
    await page.route("**/api/v1/auth/me", async (route) => {
      await route.fulfill({ status: 401, json: { detail: "Authentication required" } });
    });

    await page.route("**/api/v1/auth/login", async (route) => {
      const data = route.request().postDataJSON();
      if (data.password === "wrongpassword") {
        await route.fulfill({ status: 401, json: { detail: "Invalid credentials" } });
      } else {
        await route.fulfill({ json: { email: data.email, role: "ADMIN" } });
      }
    });

    await page.goto("/login");
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();

    // Test rejection
    await page.fill("#email", "admin@sentinel.internal");
    await page.fill("#password", "wrongpassword");
    await page.click('button[type="submit"]');
    await expect(page.locator("form p[role='alert']")).toHaveText("Invalid credentials");

    // Test valid login
    await page.fill("#password", "correctpassword123");
    await page.click('button[type="submit"]');
  });

  test("2. RBAC Denial: Viewer role restrictions vs Admin controls", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await page.goto("/");

    // Verify user role shown as VIEWER
    await expect(page.getByText("VIEWER", { exact: true })).toBeVisible();

    // Navigate to Settings
    await go(page, "Settings", "General");

    // A viewer sees the settings and can change none of them.
    await expect(page.getByTestId("desk-intraday").getByLabel("Real orders go to")).toBeDisabled();
    await expect(page.getByTestId("desk-intraday").getByRole("radio", { name: "Off" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Use Account 2" })).toHaveCount(0);
    await go(page, "Settings", "Intraday trading");
    await expect(page.getByLabel("Use intraday leverage")).toBeDisabled();
    await page.getByRole("button", { name: "Daily limits" }).click();
    await expect(page.locator('input[type="number"]').first()).toBeDisabled();
    // No save, no discard, and no way to apply a risk profile in one click.
    await expect(page.getByRole("button", { name: /^Save/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^Apply/ })).toHaveCount(0);
  });

  test("3. Scanner Controls: Start and Stop triggers in Dashboard", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    // Check dashboard loaded
    await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();
    await expect(page.getByText("PAPER", { exact: true }).first()).toBeVisible();

    // Trigger Start Scanner
    const startBtn = page.getByRole("button", { name: "Start scanner" });
    await expect(startBtn).toBeEnabled();
    await startBtn.click();
    await expect(page.getByText("Scanner start requested.")).toBeVisible();

    // Trigger Stop Scanner
    const stopBtn = page.getByRole("button", { name: "Stop scanner" });
    await expect(stopBtn).toBeEnabled();
    await stopBtn.click();
    await expect(page.getByText("Scanner stopped.")).toBeVisible();
  });

  test("4. Signals Explorer: Filter by instrument, side, and completed-candle chart view", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    // Switch to Signals tab
    await go(page, "Scanner & Universe", "Signals");
    await expect(page.getByRole("heading", { name: "Signals" })).toBeVisible();

    // Verify both mock signals render in table
    await expect(page.getByRole("cell", { name: "RELIANCE", exact: true })).toBeVisible();
    await expect(page.getByRole("cell", { name: "INFY", exact: true })).toBeVisible();

    // Filter by search query
    const searchInput = page.locator('[data-testid="signals-search"]');
    await searchInput.fill("RELIANCE");
    await expect(page.getByRole("cell", { name: "RELIANCE", exact: true })).toBeVisible();
    await expect(page.getByRole("cell", { name: "INFY", exact: true })).toHaveCount(0);

    // Clear search and filter by Side dropdown
    await searchInput.fill("");
    const sideSelect = page.locator('[data-testid="signals-side-select"]');
    await sideSelect.selectOption("SHORT");
    await expect(page.getByRole("cell", { name: "INFY", exact: true })).toBeVisible();
    await expect(page.getByRole("cell", { name: "RELIANCE", exact: true })).toHaveCount(0);

    // Reset filter and inspect chart & score breakdown
    await sideSelect.selectOption("ALL");
    await page.click('td:has-text("RELIANCE")');
    await expect(page.getByText("Score breakdown")).toBeVisible();
    await expect(page.getByText("Completed-candle chart")).toBeVisible();
    await expect(page.locator('[data-testid="candle-chart"] svg polyline')).toBeVisible();
  });

  test("4b. Scanner: the summary answers the day, and a row opens the full reasoning", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Scanner & Universe", "Scanner");
    await expect(page.getByRole("heading", { name: "Scanner", exact: true })).toBeVisible();
    await expect(page.getByText("51,186", { exact: true })).toBeVisible();
    await expect(page.getByText("Awaiting a pullback to VWAP")).toBeVisible();
    await expect(page.getByRole("table", { name: "signals" })).toContainText("9:46 am");
    await page.getByRole("table", { name: "misses" }).getByRole("button", { name: "Inspect INFY" }).click();
    await expect(page.getByText("Failed conditions")).toBeVisible();
    await expect(page.locator("aside ul li").filter({ hasText: "EMA spread indicates choppy market" })).toBeVisible();
    await expect(page.getByTestId("setup-chart")).toContainText(/₹[\d,.]+₹[\d,.]+/);
    await page.keyboard.press("Escape");
    await page.getByRole("table", { name: "signals" }).getByRole("button", { name: /Inspect/ }).first().click();
    for (const level of ["Entry", "Stop", "Target"]) await expect(page.getByTestId("setup-chart")).toContainText(level);
    await shot(page, "setup-chart");
  });

  test("4c. Scanner: every check is paged and filtered by the server", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Scanner & Universe", "Scanner");
    await page.getByRole("button", { name: "All checks" }).click();
    await expect(page.getByText("1 to 25 of 51,186 checks")).toBeVisible();
    const asked = page.waitForRequest(/evaluations\/page\?.*offset=25/);
    await page.getByRole("button", { name: "Next", exact: true }).click();
    expect((await asked).url()).toContain("hide_outside=true");
    // A new filter starts again at the first page.
    const filtered = page.waitForRequest(/evaluations\/page\?.*status=REJECTED.*offset=0/);
    await page.getByLabel("Evaluation state").selectOption("REJECTED");
    await filtered;
    const table = page.getByRole("table", { name: "Every check" });
    await expect(table).toContainText("INFY");
    await expect(table).not.toContainText("RELIANCE");
  });

  test("4d. Scanner: shares turn pages, and the table scrolls under a fixed heading", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Scanner & Universe", "Scanner");
    await page.getByRole("button", { name: "By share" }).click();
    const table = page.getByRole("table", { name: "Shares this day" });
    await expect(table.getByRole("row")).toHaveCount(26);
    const box = page.locator(".table-scroll").filter({ has: table });
    const before = await table.getByRole("columnheader").first().boundingBox();
    await box.evaluate((node) => { node.scrollTop = 200; });
    expect(await box.evaluate((node) => node.scrollTop)).toBe(200);
    const after = await table.getByRole("columnheader").first().boundingBox();
    expect(Math.abs((after?.y ?? 0) - (before?.y ?? 0))).toBeLessThan(2);
    await page.getByRole("button", { name: "Next", exact: true }).click();
    await expect(page.getByText("26 to 33 of 33 shares")).toBeVisible();
    await expect(table).toContainText("SHARE33");
    await page.getByLabel("Find a share").fill("share02");
    await expect(table.getByRole("row")).toHaveCount(2);
    await expect(table).toContainText("SHARE02");
  });

  test("4e. Universe: with nothing built today, the last scanned day is shown and said to be", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const entry = (name: string, selected: boolean, eligible: boolean) => ({ instrument_token: `NSE:${name}`, script_name: name, session_date: "2026-08-31", rank: 1, score: 80, selected, eligible, rejection_reason: eligible ? null : "Share price above the limit", liquidity_score: 80, volatility_score: 70, gap_score: 60, trend_score: 50, metrics: { atr_percent: 1.2, gap_percent: 0.3 } });
    const summary = { session_date: "2026-08-31", enabled: true, universe_size: 33, total_candidates: 2, eligible: 1, selected: 1, last_built_at: null };
    await page.route(/\/api\/v1\/universe(\?.*)?$/, async (route) => route.fulfill({ json: route.request().url().includes("session_date=2026-08-31") ? [entry("INFY", true, true), entry("HINDUNILVR", false, false)] : [] }));
    await page.route(/\/api\/v1\/universe\/summary/, async (route) => route.fulfill({ json: summary }));
    await page.goto("/");
    await go(page, "Scanner & Universe", "Universe");
    await expect(page.getByText("This is the one from 2026-08-31")).toBeVisible();
    await expect(page.getByRole("table", { name: "Ranked shares" })).toContainText("INFY");
    await page.getByRole("button", { name: "Left out (1)" }).click();
    await expect(page.getByRole("table", { name: "Shares left out" })).toContainText("Share price above the limit");
  });

  test("5. Settings & Risk Controls: Form modification and submission", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    // Settings opens on General; the intraday desk's own settings have their own tab.
    await go(page, "Settings", "General");
    await expect(page.getByRole("heading", { name: "Desks & Trading", exact: true })).toBeVisible();
    await expect(page.getByTestId("desk-swing")).toContainText("₹750");
    await page.getByTestId("desk-intraday").getByRole("button", { name: "Capital and limits" }).click();
    await expect(page.getByRole("heading", { name: "Intraday settings", exact: true })).toBeVisible();

    // What the settings actually permit, shown above the inputs that set them.
    await expect(page.getByRole("heading", { name: "Effective limits" })).toBeVisible();
    // The contradiction is surfaced rather than left to be discovered from an
    // empty session: four configured, two reachable.
    await expect(page.getByText("of 4 configured")).toBeVisible();
    await expect(page.getByText(/only 2 of the 4 configured trades/)).toBeVisible();

    // The explanations wait behind the (i): not printed, shown on hover.
    await page.getByRole("button", { name: "Daily limits" }).click();
    await expect(page.getByText("Allowed: 1 to 20")).toHaveCount(0);
    await page.getByTestId("hint-maximum_daily_trades").hover();
    const tip = page.getByRole("tooltip");
    await expect(tip).toContainText("Allowed: 1 to 20");
    await expect(tip).toContainText(/Applies at once, including to the session already running/);
    await expect(tip).toContainText("maximum_daily_trades");
    await shot(page, "settings-hint");

    // Nothing to save until something is edited.
    await expect(page.getByTestId("save-bar")).toHaveCount(0);

    // Editing one control offers to save exactly that one, after a popup that shows it.
    await page.getByLabel("Maximum trades per day").fill("3");
    await expect(page.getByTestId("save-bar")).toContainText("1 unsaved change");
    await page.getByRole("button", { name: "Review and save" }).click();
    const review = page.getByTestId("changes-modal");
    await expect(review).toContainText("Maximum trades per day");
    await shot(page, "settings-review");
    await review.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Saved 1 change.")).toBeVisible();
  });

  test("5b. Strategy workspace: versioned glass panel and strategy metrics", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Strategies");
    await expect(page.getByRole("heading", { name: "Strategies" })).toBeVisible();
    await expect(page.getByText("ORB Retest — Default · v1")).toBeVisible();
    await expect(page.getByText("25%")).toBeVisible();
    // The long editor is gone: rules open in a popup from the row's Edit button.
    await expect(page.getByLabel("Strategy name ORB Retest — Default")).toHaveCount(0);
    await page.getByRole("button", { name: "Edit ORB Retest — Default" }).click();
    const editor = page.getByTestId("strategy-editor");
    await expect(editor.getByLabel("Name")).toHaveValue("ORB Retest — Default");
    await expect(editor.getByLabel("Minimum score (0-100)")).toHaveValue("90");
  });

  test("5c. Paper orderbook: simulated lifecycle and positions are clearly labeled", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    await expect(page.getByRole("heading", { name: "Paper orderbook" })).toBeVisible();
    await expect(page.getByText("Simulated orderbook")).toBeVisible();
    await expect(page.getByRole("cell", { name: "RELIANCE", exact: true })).toBeVisible();
    await expect(page.locator(".glass-inset").filter({ hasText: "Net today" })).toContainText("+₹110.25");

    await go(page, "Orders & Positions", "Positions");
    await expect(page.getByRole("heading", { name: "Paper positions", exact: true })).toBeVisible();
    await expect(page.getByText("Simulated positions")).toBeVisible();
    await expect(page.getByText("32/32")).toBeVisible();
  });

  test("5d. Paper: a strategy chip asks the server for that strategy, and earlier days open History", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Orders & Positions", "Positions");
    const asked = page.waitForRequest(/paper\/day\?strategy=cpr-breakout-v1/);
    await page.getByRole("button", { name: /CPR Breakout/ }).click();
    await asked;
    await page.getByRole("button", { name: "Earlier days" }).click();
    await expect(page.getByRole("heading", { name: "History" })).toBeVisible();
  });

  test("5d-1. Paper: the copy of a live trade is marked and said to be uncounted", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/paper/day*", async (route) => {
      const copy = { ...MOCK_PAPER_DAY.positions[0], id: "copy", script_name: "SBIN", strategy: "rs-pullback-v1", live_copy: true };
      await route.fulfill({ json: { ...MOCK_PAPER_DAY, live_copies: 1, positions: [...MOCK_PAPER_DAY.positions, copy] } });
    });
    await page.goto("/");
    await go(page, "Orders & Positions", "Positions");
    await expect(page.getByRole("row").filter({ hasText: "SBIN" })).toContainText("Live copy");
    await expect(page.getByRole("row").filter({ hasText: "RELIANCE" })).not.toContainText("Live copy");
    await expect(page.getByText("Plus 1 live copy, not counted")).toBeVisible();
  });

  test("5e. History: ledger and strategy filters reach the server and the exports", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");
    await page.getByRole("group", { name: "Ledger" }).getByRole("button", { name: "Paper" }).click();
    const asked = page.waitForRequest(/history\/overview\?.*mode=PAPER&strategy=cpr-breakout-v1/);
    await page.getByLabel("Strategy", { exact: true }).selectOption("cpr-breakout-v1");
    await asked;
    await expect(page.getByRole("link", { name: "CSV" })).toHaveAttribute("href", /mode=PAPER&strategy=cpr-breakout-v1/);
  });

  test("5f. Reports: by strategy keeps live and paper in separate tables", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Reports", "By strategy");
    const live = page.getByRole("table", { name: "Live: real orders" });
    await expect(live).toContainText("RS Pullback");
    await expect(live).not.toContainText("CPR Breakout");
    await expect(page.getByRole("table", { name: "Paper: simulated" })).toContainText("+₹877.17");
  });

  test("2z. Dashboard: live and paper are separate cards, and the period switch re-ranks strategies", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Intraday");
    const live = page.getByRole("article", { name: "Live today" });
    await expect(live).toContainText("₹685.00");
    await expect(live).not.toContainText("110.25");
    await expect(page.getByRole("article", { name: "Paper today" })).toContainText("+₹110.25");
    await expect(page.getByRole("article", { name: "Leading today" })).toContainText("CPR Breakout");
    const table = page.getByRole("table", { name: "Strategies by net result" });
    await expect(table.getByRole("row").nth(1)).toContainText("CPR Breakout");
    await page.getByRole("group", { name: "Strategy period" }).getByRole("button", { name: "30 days" }).click();
    await expect(table).toContainText("too few to judge");
    await page.getByRole("button", { name: "Open Leading today" }).click();
    await expect(page.getByRole("heading", { name: "By strategy" })).toBeVisible();
  });

  test("2y. Dashboard: the strip says when the market next opens, and how much of the day is used", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const tomorrow = (ahead: number) => {
      const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
      const value = new Date(`${today}T00:00:00Z`);
      value.setUTCDate(value.getUTCDate() + ahead);
      return value.toISOString().slice(0, 10);
    };
    await page.route("**/api/v1/system/market-session*", async (route) => {
      const at = new URL(route.request().url()).searchParams.get("at");
      const closed = at?.startsWith(tomorrow(1));
      await route.fulfill({
        json: { ...MOCK_MARKET_SESSION, trading_day: !closed, session_date: closed ? null : (at ?? tomorrow(0)).slice(0, 10), reason: closed ? "Guru Nanak Jayanti" : "Regular session" },
      });
    });
    await page.goto("/");
    await go(page, "Intraday");
    const strip = page.getByTestId("day-strip");
    await expect(strip).toContainText("Tomorrow closed: Guru Nanak Jayanti. Next:");
    await expect(strip).toContainText(`3 of ${MOCK_CONTROLS.maximum_daily_trades}`);
    await expect(page.getByText("command center", { exact: false }).filter({ hasText: /^(Live|Paper) command/ })).toHaveCount(0);
  });

  test("2z-2. Intraday dashboard: today, what is open, and a month of one ledger at a time", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const asked: string[] = [];
    await page.route("**/api/v1/history/overview*", async (route: Route) => {
      asked.push(new URL(route.request().url()).search);
      await route.fallback();
    });
    await page.goto("/");
    await go(page, "Intraday");
    await expect(page.getByRole("article", { name: "Paper today" })).toBeVisible();
    await expect(page.getByTestId("scanner-card")).toBeVisible();
    await expect(page.getByRole("article", { name: "Open on paper" })).toContainText("stop");
    const month = page.getByTestId("month-panel");
    await expect(month.getByRole("button", { name: "Paper" })).toHaveAttribute("aria-pressed", "true");
    await expect(month).toContainText("Too few to judge a strategy");
    await expect.poll(() => asked.some((query) => query.includes("mode=PAPER"))).toBe(true);
    await expect(month.getByRole("img")).toHaveAttribute("aria-label", /Total so far/);
    await month.getByRole("button", { name: "Live" }).click();
    await expect(month).toContainText("Live result, day by day");
    await shot(page, "intraday-dashboard");
    await month.scrollIntoViewIfNeeded();
    await month.getByRole("img").hover();
    await shot(page, "intraday-month");
    await month.getByRole("button", { name: "Open reports" }).click();
    await expect(page.getByRole("tab", { name: "Performance & calendar" })).toHaveAttribute("aria-selected", "true");
  });

  test("2z-1. Dashboard: one figure that cannot be read does not blank the others", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/paper/day*", async (route) => route.fulfill({ status: 500, json: { detail: "no" } }));
    await page.goto("/");
    await go(page, "Intraday");
    await expect(page.getByRole("article", { name: "Live today" })).toContainText("₹685.00");
    await expect(page.getByRole("article", { name: "Paper today" })).toContainText("Could not be read");
  });

  test("5c-0. Orders: the source toggle rides the tab row, and is not a tab", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    // It chooses what the tabs are showing, so it belongs on their line -- but
    // a button inside the tablist element would be announced as "tab 3 of 3"
    // to a screen reader, which is a lie told only to people who cannot see it.
    await expect(page.locator(".workspace-tabs").getByRole("button", { name: "Live", exact: true })).toBeVisible();
    await expect(page.getByRole("tablist", { name: "Orders" }).getByRole("tab")).toHaveCount(2);

    // And nowhere else: it is a control for this screen, not for the shell.
    await go(page, "History");
    await expect(page.locator(".workspace-tabs").getByRole("button", { name: "Live", exact: true })).toHaveCount(0);
  });

  test("5c-1. Orders: the source toggle says whose records are on the screen", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    // Paper is the default, because reaching the broker costs part of the
    // rate-limit budget that placing an order draws on.
    await go(page, "Orders & Positions", "Orders");
    await expect(page.getByRole("heading", { name: "Paper orderbook" })).toBeVisible();

    await page.getByRole("button", { name: "Live", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Upstox orderbook" })).toBeVisible();
    await expect(page.getByText("BHARTIARTL", { exact: true })).toBeVisible();
    // The paper book is gone, not merged into it. Two different claims about
    // the same day must never be added together on one screen.
    await expect(page.getByText("Simulated orderbook")).toHaveCount(0);
  });

  test("5c-2. Orders: an order we did not place is marked, and the block explained", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    // The question asked about every untracked order that stopped trading,
    // answered in the row rather than by comparing two screens.
    const book = page.getByRole("table");
    await expect(book.getByText("Manual", { exact: true })).toBeVisible();
    await expect(book.getByText("Sidra", { exact: true })).toBeVisible();
    await expect(page.getByText(/1 working order is not ours/)).toBeVisible();
    await expect(page.getByText(/Reconciliation refuses new live orders/)).toBeVisible();
  });

  test("5c-2a. Orders: a refused stop says what it asked for and why it was refused", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/broker-books/snapshot*", async (route: Route) => {
      await route.fulfill({
        json: {
          ...MOCK_BROKER_SNAPSHOT,
          orders: [
            {
              broker_order_id: "261005000053817",
              client_order_id: "sidra-stop",
              status: "REJECTED",
              symbol: "BAJFINANCE-EQ",
              side: "SELL",
              order_type: "SL",
              quantity: 12,
              filled_quantity: 0,
              average_price: 0,
              placed_at: "2026-10-05T06:37:00Z",
              trigger_price: 977.9632,
              status_message: "You've entered an invalid trigger price.",
              ours: true,
            },
          ],
          working_orders: 0,
          untracked_working: 0,
        },
      });
    });
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    // Both were sitting unparsed in the adapter on the day a stop was rejected
    // for a trigger that was not a multiple of the tick size. The screen showed
    // ₹0.00 -- the average price of an order that never filled -- and the
    // operator had to open the broker's own app to find out why.
    const stop = page.getByRole("row").filter({ hasText: "BAJFINANCE-EQ" });
    await expect(stop).toContainText("trigger ₹977.96");
    await expect(stop).toContainText("invalid trigger price");
  });

  test("5c-3. Orders: the broker view can look, and cannot touch", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    await page.getByRole("button", { name: "Live", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Upstox orderbook" })).toBeVisible();

    // A screen one misplaced tap can empty an account with is not what was
    // asked for. Flattening is done from Risk, deliberately.
    for (const forbidden of [/cancel/i, /square off/i, /exit position/i, /modify/i]) {
      await expect(page.getByRole("button", { name: forbidden })).toHaveCount(0);
    }
  });

  test("5c-4. Orders: a broker that cannot be read says so, and claims nothing else", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/broker-books/snapshot*", async (route: Route) => {
      await route.fulfill({
        json: {
          ...MOCK_BROKER_SNAPSHOT,
          readable: false,
          detail: "UPSTOX could not be read: connection reset",
          orders: [],
          positions: [],
          realised: null,
          unrealised: null,
          open_positions: 0,
          working_orders: 0,
          untracked_working: 0,
        },
      });
    });
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    await expect(page.getByText("connection reset")).toBeVisible();
    // The distinction that matters: this screen could not ask, which is not
    // the same as there being no position.
    await expect(page.getByText(/This says nothing about whether a position is open/)).toBeVisible();
    await expect(page.getByText("₹0.00")).toHaveCount(0);
  });

  test("5c-5. Orders: a broker with no credentials cannot be chosen", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions", "Orders");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    const selector = page.getByLabel("Broker to view");
    await expect(selector).toBeVisible();
    // toBeDisabled does not apply to <option>; the property is what the browser
    // actually enforces.
    await expect(selector.getByRole("option", { name: /Firstock — not connected/ })).toHaveJSProperty("disabled", true);
    // Looking at a broker is not pointing orders at one, and the screen says so.
    await expect(page.getByText(/changing the selection here does not change it/)).toBeVisible();
  });

  test("5d. Risk center: reservation capacity and exposure are visible", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Risk");
    await expect(page.getByRole("heading", { name: "Risk", exact: true })).toBeVisible();
    await expect(page.getByText(/The emergency stop, the live gates and today/)).toBeVisible();
    await expect(page.getByText("₹500 / ₹1,000")).toBeVisible();
    await expect(page.getByText("1/3")).toBeVisible();
    await expect(page.getByText("₹8,768")).toBeVisible();
  });

  test("5e. Backtesting lab: persisted completed-candle research is visible", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Research Lab", "Backtesting");
    await expect(page.getByRole("heading", { name: "Backtesting lab", exact: true })).toBeVisible();
    await expect(page.getByText("Historical replay uses only completed candles")).toBeVisible();
    await expect(page.getByText("₹1,250").first()).toBeVisible();
    // Scoped to the strategy-comparison row: the same name also appears as an
    // option in the sweep form, and the point of this assertion is the results table.
    await expect(page.getByRole("cell", { name: "ORB Retest — Default v1" })).toBeVisible();
  });

  test("5g. Live gates: readiness inspection arms nothing", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Risk");
    await expect(page.getByRole("heading", { name: "Live readiness gates", exact: true })).toBeVisible();
    // A failing gate means held, and the banner must say so from the gates it
    // read rather than from a constant that outlived the Release-1 lock.
    await expect(page.getByText("Live submission is held shut.")).toBeVisible();
    await expect(page.getByText("No broker submission adapter is implemented.")).toBeVisible();
    await page.getByRole("button", { name: "Record review" }).click();
    await expect(page.getByText(/Live-readiness review recorded.*arms nothing/)).toBeVisible();
  });

  test("5g2. Live gates: an armed account is not described as held shut", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/live/readiness", async (route: Route) => {
      await route.fulfill({
        json: {
          ...MOCK_LIVE_READINESS,
          status: "READY",
          overall_ready: true,
          live_execution_available: true,
          gates: MOCK_LIVE_READINESS.gates.map((gate) => ({ ...gate, passed: true })),
        },
      });
    });
    await page.goto("/");

    await go(page, "Risk");
    await expect(page.getByText("Live submission is open.")).toBeVisible();
    await expect(page.getByText("Live submission is held shut.")).not.toBeVisible();
  });

  test("5h. System health: durable startup reconciliation is observable", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "System health");
    await expect(page.getByRole("heading", { name: "System health", exact: true })).toBeVisible();
    await expect(page.getByText("Startup reconciliation")).toBeVisible();
    await expect(page.getByText("internal links are consistent.")).toBeVisible();
  });

  test("6. Security Panel: Active sessions list and session revocation", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Settings", "Sessions");
    await expect(page.getByRole("heading", { name: "Active sessions", exact: true })).toBeVisible();
    await expect(page.getByText("Chrome on Windows")).toBeVisible();
    await expect(page.getByText("Firefox on macOS")).toBeVisible();

    // Click revoke on first session
    const revokeButtons = page.getByRole("button", { name: "Revoke session" });
    await expect(revokeButtons).toHaveCount(2);
    await revokeButtons.first().click();

    // Verify session revoked notification and list updated
    await expect(page.getByText("Session revoked.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Revoke session" })).toHaveCount(1);
  });

  test("7. CSV Export: Paper journal export trigger link", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    // Navigate to Signals tab
    await go(page, "Scanner & Universe", "Signals");

    // Verify CSV Export link is present with correct attributes
    const exportBtn = page.locator('[data-testid="export-csv-btn"]');
    await expect(exportBtn).toBeVisible();
    await expect(exportBtn).toHaveAttribute("href", "/api/v1/journal/export.csv");
    await expect(exportBtn).toHaveAttribute("download", "paper-journal.csv");
  });
  test("8. History: gross, charges and net stay three separate figures", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");

    await expect(page.getByRole("heading", { name: "History" })).toBeVisible();
    // The three must never collapse into one "P&L". A screen that showed only
    // ₹800 would be reporting money that cannot be withdrawn.
    // Matched on the tile's own label, not on the text anywhere inside it: the
    // Net tile carries the note "after charges" and would answer for Charges.
    const tile = (label: string) => page.locator(".glass-inset").filter({ has: page.getByText(label, { exact: true }) });
    await expect(tile("Net P&L")).toContainText("₹685.00");
    await expect(tile("Gross P&L")).toContainText("₹800.00");
    await expect(tile("Charges")).toContainText("₹115.00");
  });

  test("8b. History: a broker figure is shown beside ours, never instead of it", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");

    const day = page.locator("tr", { hasText: "2026-09-24" }).first();
    await expect(day).toContainText("₹225.00");
    await expect(day).toContainText("UPSTOX: +₹380.00 realised");
    await expect(day.getByText("Mismatch")).toBeVisible();
  });

  test("8c. History: a paper day reads as estimated charges, not as a fault", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");

    const day = page.locator("tr", { hasText: "2026-09-23" }).first();
    await expect(day.getByText("Estimated charges")).toBeVisible();
  });

  test("8d. History: opening a trade shows the itemised cost of every fill", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");
    await page.getByRole("button", { name: /^Trades \(/ }).click();

    await page.locator("tr", { hasText: "RELIANCE" }).first().click();
    await expect(page.getByRole("heading", { name: /RELIANCE LONG/ })).toBeVisible();
    // One "charges" total cannot answer "which line is wrong"; these can.
    await expect(page.getByRole("columnheader", { name: "Brokerage" })).toBeVisible();
    await expect(page.getByRole("columnheader", { name: "STT" })).toBeVisible();
    await expect(page.getByRole("columnheader", { name: "Stamp duty" })).toBeVisible();
  });

  test("8e. History: both exports carry the chosen range", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");

    const csv = page.getByRole("link", { name: "CSV" });
    const excel = page.getByRole("link", { name: "Excel" });
    await expect(csv).toHaveAttribute("href", /\/api\/v1\/history\/export\.csv\?from_date=\d{4}-\d{2}-\d{2}&to_date=\d{4}-\d{2}-\d{2}/);
    await expect(excel).toHaveAttribute("href", /\/api\/v1\/history\/export\.xlsx\?from_date=/);
  });

  /**
   * The calendar reads the month currently on screen, so a fixture with fixed
   * dates would land in a month the test never looks at. These build the dates
   * from the same local date parts the component uses -- parsing "2026-10-01"
   * with the Date constructor gives UTC midnight, which is the previous day
   * west of Greenwich, and that is exactly the drift being guarded against.
   */
  function dayInThisMonth(day: number): string {
    const todayIst = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
    return `${todayIst.slice(0, 8)}${String(day).padStart(2, "0")}`;
  }

  function calendarDay(day: number, net: string, overrides: Record<string, unknown> = {}) {
    return {
      ...MOCK_HISTORY_DAYS[0],
      session_date: dayInThisMonth(day),
      net_pnl: net,
      gross_pnl: net,
      charges: "40.00",
      trades: 2,
      ...overrides,
    };
  }

  test("8f. Reports: the calendar colours a month by net, not by gross", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({ json: [calendarDay(2, "460.00"), calendarDay(3, "-300.00")] });
    });
    await page.goto("/");

    await go(page, "Reports");
    await expect(page.getByRole("heading", { name: "P&L calendar" })).toBeVisible();

    const profit = page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}: \\+₹460`) });
    const loss = page.getByRole("button", { name: new RegExp(`${dayInThisMonth(3)}: −₹300`) });
    await expect(profit).toHaveClass(/bg-emerald-500/);
    await expect(loss).toHaveClass(/bg-rose-500/);
  });

  test("8f-1. Reports: the month total counts only the month on screen", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    // A row from outside the range -- a widened window, a stale response -- must
    // not land in a total printed above a grid that cannot show it.
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({ json: [calendarDay(2, "460.00"), { ...MOCK_HISTORY_DAYS[0], session_date: "2020-01-15", net_pnl: "9999.00" }] });
    });
    await page.goto("/");

    await go(page, "Reports");
    await expect(page.getByText("+₹460.00").first()).toBeVisible();
    await expect(page.getByText("₹9,999.00")).toHaveCount(0);
  });

  test("8g. Reports: a day with no record is not drawn as a flat day", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({ json: [calendarDay(2, "460.00")] });
    });
    await page.goto("/");

    await go(page, "Reports");
    // A day this system has nothing to say about must not read as a ₹0 result,
    // and must not be clickable into an empty detail panel.
    const quiet = page.getByRole("button", { name: new RegExp(`${dayInThisMonth(4)}: no trades`) });
    await expect(quiet).toBeDisabled();
    await expect(quiet).not.toHaveClass(/bg-emerald-500|bg-rose-500/);
  });

  test("8h. Reports: opening a day lists the trades behind the figure", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({
        json: [calendarDay(2, "146.34", { gross_pnl: "172.27", charges: "25.93", broker: "UPSTOX", broker_realized_pnl: "146.34", broker_charges: "0.00" })],
      });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}:`) }).click();

    // The trade, not a summary of it: what was bought, how much of it, and
    // where it was meant to go.
    const row = page.getByRole("row").filter({ hasText: "RELIANCE" });
    await expect(row).toContainText("10");
    await expect(row).toContainText("₹100.00");
    await expect(row).toContainText("₹150.00");
    await expect(row).toContainText("₹106.00");
    await expect(row).toContainText("+₹460.00");

    // The broker's figure sits beside ours and is allowed to disagree. Nothing
    // on this screen replaces a local record with one.
    await expect(page.getByText(/UPSTOX reported \+₹146.34 realised/)).toBeVisible();
    await expect(page.getByText(/rather than replacing them/)).toBeVisible();
  });

  test("8h-1. Reports: the day total is the server's, not a sum of the rows", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    // The fixture's one trade nets ₹460 while the day nets ₹146.34. They differ
    // on purpose: adding Decimals in a browser is how a total comes to disagree
    // with the same day on the History screen, and the one that disagrees would
    // always be this one.
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({ json: [calendarDay(2, "146.34", { gross_pnl: "172.27", charges: "25.93" })] });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}:`) }).click();

    const total = page.getByRole("row").filter({ hasText: "Day total" });
    await expect(total).toContainText("+₹172.27");
    await expect(total).toContainText("₹25.93");
    await expect(total).toContainText("+₹146.34");
  });

  test("8h-2. Reports: a live row says whose fills priced it", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({ json: [calendarDay(2, "146.34")] });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}:`) }).click();

    // The broker-priced row carries its difference from the model. That gap is
    // slippage, and it was invisible for as long as only one of the two numbers
    // reached a screen.
    const broker = page.getByRole("row").filter({ hasText: "RELIANCE" });
    await expect(broker).toContainText("−₹18.40 vs model");
    await expect(broker).not.toContainText("modelled fills");

    // The paper row is not claiming to be anything else.
    const paper = page.getByRole("row").filter({ hasText: "TCS" });
    await expect(paper).not.toContainText("vs model");
  });

  test("8h-3. Reports: a live row with no recorded fill admits it", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({ json: [calendarDay(2, "146.34")] });
    });
    await page.route("**/api/v1/history/trades*", async (route: Route) => {
      await route.fulfill({
        json: [{ ...MOCK_HISTORY_TRADES[0], price_source: "MODEL", slippage: null }],
      });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}:`) }).click();

    // Saying so is the whole fix: a live row quietly showing the simulator's
    // prices is what sent an operator to compare two screens that disagreed.
    await expect(page.getByRole("row").filter({ hasText: "RELIANCE" })).toContainText("modelled fills");
    await expect(page.getByText(/priced from completed candles, not from what the broker filled/)).toBeVisible();
  });

  test("8k. Reports: the calendar says whose record it is showing", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const asked: string[] = [];
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      asked.push(new URL(route.request().url()).search);
      await route.fulfill({ json: [calendarDay(2, "146.34")] });
    });
    await page.goto("/");

    await go(page, "Reports");

    // Paper by default, and it says so rather than letting a simulated figure
    // be read as money.
    await expect(page.getByText(/Simulated trades only/)).toBeVisible();
    // Polled: Home asks for LIVE days of its own just before this screen opens.
    await expect.poll(() => asked.at(-1)).toContain("mode=PAPER");

    await page.getByRole("button", { name: "Live", exact: true }).click();
    await expect(page.getByText(/Only the trades that reached a broker/)).toBeVisible();
    await expect.poll(() => asked.at(-1)).toContain("mode=LIVE");
  });

  test("8l. Reports: the broker selector narrows the calendar to one account", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const asked: string[] = [];
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      asked.push(new URL(route.request().url()).search);
      await route.fulfill({ json: [calendarDay(2, "146.34")] });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: "Live", exact: true }).click();
    // Two connected brokers are two accounts; a figure summing them is true of
    // neither, so the selector has to reach the query.
    await page.getByLabel("Broker to view").selectOption("UPSTOX");

    await expect.poll(() => asked.at(-1)).toContain("broker=UPSTOX");
  });

  test("8m. Reports: the Broker view leads with the broker's own figures for the day", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    // 1 October 2026, as both screens showed it. Ours: gross +₹172.27, charges
    // ₹25.94, net +₹146.34. Upstox: realised +₹166.93, charges ₹37.65, net
    // +₹129.28. Under a heading that said "Broker", the operator was reading
    // ours.
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({
        json: [
          calendarDay(2, "146.34", {
            gross_pnl: "172.27",
            charges: "25.94",
            live_trades: 2,
            broker: "UPSTOX",
            broker_realized_pnl: "166.93",
            broker_charges: "37.65",
            broker_net_pnl: "129.28",
          }),
        ],
      });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    // The cell, the month tile and the day total all read the statement.
    const cell = page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}: \\+₹129.28`) });
    await expect(cell).toBeVisible();
    await cell.click();

    const total = page.getByRole("row").filter({ hasText: "as UPSTOX reports it" });
    await expect(total).toContainText("+₹166.93");
    await expect(total).toContainText("₹37.65");
    await expect(total).toContainText("+₹129.28");

    // And ours is still on the screen underneath, not overwritten.
    const ours = page.getByRole("row").filter({ hasText: "This system's own figures" });
    await expect(ours).toContainText("+₹172.27");
    await expect(ours).toContainText("₹25.94");
    await expect(ours).toContainText("+₹146.34");
  });

  test("8m-1. Reports: a day the broker has not settled says so rather than passing as one", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({
        json: [
          calendarDay(2, "146.34", {
            gross_pnl: "172.27",
            charges: "25.94",
            live_trades: 2,
            broker: null,
            broker_realized_pnl: null,
            broker_charges: null,
            broker_net_pnl: null,
          }),
        ],
      });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    // Still ours, and marked as ours. A broker's charges arrive after
    // settlement, so the newest days always read this way for a while.
    const cell = page.getByRole("button", {
      name: new RegExp(`${dayInThisMonth(2)}: \\+₹146.34 over 2 trade\\(s\\), estimated`),
    });
    await expect(cell).toBeVisible();
    await expect(cell).toContainText("est.");
    await expect(page.getByText(/still on this system's estimate/)).toBeVisible();
  });

  test("8n. Reports: a day rebuilt from the broker is shown, not reported as untraded", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    // After a history purge this is the only thing left of a session. The
    // calendar used to seed its days from local positions alone, so a day that
    // really happened read as a day on which nothing was traded.
    await page.route("**/api/v1/history/daily*", async (route: Route) => {
      await route.fulfill({
        json: [
          calendarDay(2, "129.28", {
            gross_pnl: "166.93",
            charges: "37.65",
            trades: 2,
            live_trades: 2,
            reconstructed: true,
            reconciliation: "RECONSTRUCTED",
            reconciliation_label: "Reconstructed from broker",
            reconciliation_note: "Rebuilt from UPSTOX's own report.",
            broker: "UPSTOX",
            broker_realized_pnl: "166.93",
            broker_charges: "37.65",
            broker_net_pnl: "129.28",
          }),
        ],
      });
    });
    await page.route("**/api/v1/history/broker-trades*", async (route: Route) => {
      await route.fulfill({
        json: [
          {
            session_date: dayInThisMonth(2),
            broker: "UPSTOX",
            script_name: "TATASTEEL",
            isin: "INE081A01020",
            trade_type: "INTRADAY",
            quantity: 67,
            buy_price: "183.63",
            sell_price: "180.97",
            gross_pnl: "-178.22",
            fetched_at: new Date().toISOString(),
          },
        ],
      });
    });
    await page.goto("/");

    await go(page, "Reports");
    await page.getByRole("button", { name: "Live", exact: true }).click();

    const cell = page.getByRole("button", { name: new RegExp(`${dayInThisMonth(2)}: \\+₹129.28`) });
    await expect(cell).toBeVisible();
    await cell.click();

    // The broker's own row, and the four columns it cannot fill drawn as
    // dashes rather than left to look like figures.
    const row = page.getByRole("row").filter({ hasText: "TATASTEEL" });
    await expect(row).toContainText("67");
    await expect(row).toContainText("₹183.63");
    await expect(row).toContainText("₹180.97");
    await expect(row).toContainText("−₹178.22");
    await expect(page.getByText(/they are unknown, not zero/)).toBeVisible();
  });

  test("8i. Reports: realised and unrealised are two figures, never one", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Reports", "Performance & calendar");
    await expect(page.getByRole("heading", { name: "P&L", exact: true })).toBeVisible();
    await expect(page.getByText("Realised today")).toBeVisible();
    await expect(page.getByText("Unrealised", { exact: true })).toBeVisible();
    await expect(page.getByText("₹170.18")).toBeVisible();
  });

  test("8j. Reports: a figure the broker did not report is not shown as zero", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/broker-books/snapshot*", async (route: Route) => {
      await route.fulfill({ json: { ...MOCK_BROKER_SNAPSHOT, realised: null, unrealised: null } });
    });
    await page.goto("/");

    await go(page, "Reports", "Performance & calendar");
    // A zero nobody claimed is worse than a blank: it reads as a settled fact.
    await expect(page.getByText("not reported").first()).toBeVisible();
  });

  test("8o. Reports: execution quality says what the sample supports before any number", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/history/quality*", async (route: Route) => {
      await route.fulfill({
        json: {
          from_date: "2026-09-08",
          to_date: "2026-10-07",
          verdict:
            "5 closed live trades. This is not a sample. Nothing below is evidence of an edge — it is evidence about execution.",
          notes: ["Charges came to 80.0% of gross profit, from the broker's own figures."],
          signals: 41,
          accepted: 9,
          refused: 32,
          refusals: { "Share price 1818.40 is above the 1500 cap": 12, "Daily trade ceiling reached": 20 },
          sent: 9,
          filled: 6,
          unknown_fills: 1,
          fill_rate_percent: "75.0",
          acceptance_percent: "22.0",
          entry_slippage_trades: 6,
          entry_slippage_average: "0.09",
          entry_slippage_worst: "0.14",
          trade_slippage_trades: 6,
          trade_slippage_total: "-12.40",
          trade_slippage_average: "-2.07",
          trades: 5,
          wins: 2,
          losses: 3,
          scratches: 0,
          win_rate_percent: "40.0",
          break_even_win_rate_percent: "49.6",
          average_win: "126.00",
          average_loss: "-124.00",
          gross_per_trade: "-9.12",
          net_per_trade: "-36.71",
          average_r: "-0.37",
          gross: "-45.61",
          charges_estimated: "64.85",
          charges_broker: "137.96",
          charges_per_trade: "27.59",
          charges_percent_of_gross: null,
          charge_days_settled: 4,
          charge_days_pending: 1,
          strategies: [
            { strategy_version: "orb-retest-v1@9", trades: 3, wins: 2, net: "48.00", net_per_trade: "16.00", average_r: "0.16" },
            { strategy_version: "rs-pullback-v1@4", trades: 2, wins: 0, net: "-231.55", net_per_trade: "-115.77", average_r: "-1.16" },
          ],
        },
      });
    });
    await page.goto("/");

    await go(page, "Reports", "Execution quality");

    // The sentence that stops five trades being read as a finding, above
    // everything else on the screen.
    await expect(page.getByText(/This is not a sample/)).toBeVisible();

    // The funnel: setups found, what survived risk, what filled.
    await expect(page.getByText("41", { exact: true })).toBeVisible();
    await expect(page.getByText(/1 unknown, left out/)).toBeVisible();
    // Why setups were refused — including the share-price band.
    await expect(page.getByText(/is above the 1500 cap/)).toBeVisible();

    // The comparison that decides everything: real win rate against the rate
    // this profile needs to come out level.
    await expect(page.getByText(/below what this profile needs/)).toBeVisible();

    // The broker's own charges, named as the broker's.
    await expect(page.getByText("broker's own").first()).toBeVisible();
    await expect(page.getByRole("row").filter({ hasText: "rs-pullback-v1@4" })).toContainText("−₹231.55");
  });

  test("9. Navigation: one area for each desk, and nothing kept twice", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await expect(menu(page).getByRole("button")).toHaveText(["Home", "Intraday", "Swing", "Portfolio", "Manual", "Research", "Settings", "Admin"]);
    const tabs = async (area: string) => {
      await menu(page).getByRole("button", { name: area, exact: true }).click();
      return page.getByRole("tablist", { name: area, exact: true }).getByRole("tab");
    };
    await expect(await tabs("Intraday")).toHaveText(["Dashboard", "Scanner", "Strategies", "Orders", "Reports", "Risk", "Settings"]);
    await expect(await tabs("Swing")).toHaveText(["Dashboard", "Tomorrow's plan", "Live desk", "Reports", "Backtest", "Settings"]);
    await expect(await tabs("Portfolio")).toHaveText(["Dashboard", "Month plan", "Books", "Reports", "Research", "Settings"]);
    await expect(await tabs("Manual")).toHaveText(["Today", "Ideas", "Watchlist", "Holdings", "Orders", "Scorecard", "Data", "Settings"]);
    await expect(await tabs("Admin")).toHaveText(["System health", "Diagnostics", "Audit log"]);
  });

  test("9b. Navigation: an address from before the desks had their own tabs still opens its screen", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    for (const [address, area, tab] of [
      ["orders/positions", "Intraday", "Orders"],
      ["history/trades", "Intraday", "Reports"],
      ["settings/intraday", "Intraday", "Settings"],
      ["settings/swing", "Swing", "Settings"],
      ["portfolio/live", "Portfolio", "Month plan"],
      ["settings/users", "Settings", "Account, Access & Backups"],
      ["scheduler", "Admin", "System health"],
    ]) {
      await page.goto(`/#${address}`);
      await page.reload();
      await expect(page.getByRole("heading", { level: 1, name: area })).toBeVisible();
      await expect(page.getByRole("tablist", { name: area, exact: true }).getByRole("tab", { name: tab, exact: true })).toHaveAttribute("aria-selected", "true");
    }
  });

  test("9b-1. Navigation: Stop is on every screen and opens the emergency controls", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/#portfolio/overview");
    await page.getByTitle("Open emergency controls").click();
    await expect(page.getByRole("heading", { name: "Risk", exact: true })).toBeVisible();
  });

  test("9c. Navigation: a tab changes the view without leaving the workspace", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions");
    await expect(page.getByRole("tab", { name: "Order book" })).toHaveAttribute("aria-selected", "true");
    await page.getByRole("tab", { name: "Positions" }).click();
    await expect(page.getByRole("tab", { name: "Positions" })).toHaveAttribute("aria-selected", "true");
    // Still in the same workspace; the tabs did not navigate away.
    await expect(page.getByRole("tab", { name: "Order book" })).toBeVisible();
  });

  test("9d. Navigation: leaving a workspace and returning lands on its first tab", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Orders & Positions", "Positions");
    await go(page, "Risk");
    await go(page, "Orders & Positions");
    await expect(page.getByRole("tab", { name: "Order book" })).toHaveAttribute("aria-selected", "true");
  });

  test("9d-1. Settings: the entry slippage cap is adjustable without touching a file", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Settings", "Intraday trading");
    await page.getByRole("button", { name: "Order entry" }).click();

    // The control that decides how far past its signal a live entry may fill,
    // and therefore whether the planned risk is a ceiling or an intention. It
    // has to be reachable here: a number that can only be changed by editing a
    // Python file is one nobody adjusts.
    await expect(page.getByText("Entry slippage cap")).toBeVisible();
    await page.getByTestId("hint-entry_slippage_cap_percent").hover();
    await expect(page.getByRole("tooltip")).toContainText(/sized from it, so a fill anywhere inside the cap/);
  });

  test("9e. Settings: alerts moved in from their own menu entry", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Settings", "Alerts");
    await expect(page.getByRole("heading", { name: "Notifications & Approvals", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Send test alert" })).toBeVisible();
    // A test alert only proves the outbound direction. Registering is what tells
    // Telegram where replies go and which secret to send, and without a control
    // for it here an operator has no way to recover from a rotated secret.
    await expect(page.getByRole("button", { name: "Register webhook" })).toBeVisible();
  });

  test("9f. Risk: a paper deployment says paper, and offers no way to arm", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");

    await go(page, "Risk");
    // The copy here has been wrong twice: gates that "do not exist", then a
    // start-up refusal that no longer exists either.
    await expect(page.getByText(/no order can reach a broker from it/)).toBeVisible();
    // Arm is absent entirely on a paper runtime, not merely disabled.
    await expect(page.getByRole("button", { name: "Arm live trading" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Reconcile" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Emergency stop", exact: true })).toBeVisible();
  });

  const LIVE_SAFETY = {
    application_mode: "LIVE",
    live_trading_enabled: true,
    live_execution_available: false,
  };

  async function liveRuntime(page: Page, overrides: Record<string, unknown> = {}) {
    await page.route("**/api/v1/safety/status", async (route: Route) => {
      await route.fulfill({ json: { ...MOCK_SAFETY, ...LIVE_SAFETY, ...overrides } });
    });
  }

  test("9g. Risk: an armed deployment is never described as locked", async ({ page }) => {
    // The regression that matters: a screen telling an operator their money is
    // safe while the system can place real orders.
    await setupMockRoutes(page, "ADMIN");
    await liveRuntime(page, { live_execution_available: true });
    await page.goto("/");

    await go(page, "Risk");
    await expect(page.getByText("Armed", { exact: true })).toBeVisible();
    await expect(page.getByText(/Real orders can reach the broker/)).toBeVisible();
    await expect(page.getByText(/no order can reach a broker from it/)).not.toBeVisible();
    // Disarm is always offered; arm is not offered while already armed.
    await expect(page.getByRole("button", { name: "Disarm" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "Arm live trading" })).toHaveCount(0);
  });

  test("9i. Risk: arming is refused until a reconciliation has passed", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await liveRuntime(page);
    await page.goto("/");

    await go(page, "Risk");
    const armButton = page.getByRole("button", { name: "Arm live trading" });
    // No reconciliation yet, and no reason typed: two independent reasons to refuse.
    await expect(armButton).toBeDisabled();

    await page.getByRole("button", { name: "Reconcile" }).click();
    await expect(page.getByText(/Reconciliation passed ·/)).toBeVisible();
    // Still refused: the reason is required and is checked separately.
    await expect(armButton).toBeDisabled();

    await page.getByPlaceholder(/at least 8 characters/).fill("first live session");
    await expect(armButton).toBeEnabled();
    await armButton.click();
    await expect(page.getByText(/Real orders can now be placed/)).toBeVisible();
  });

  test("9n. Risk: a refusing Arm button is visibly refusing, not just inert", async ({ page }) => {
    // A safety control that looks clickable and does nothing teaches the
    // operator that the screen is broken rather than that they are blocked.
    await setupMockRoutes(page, "ADMIN");
    await liveRuntime(page);
    await page.goto("/");

    await go(page, "Risk");
    const armButton = page.getByRole("button", { name: "Arm live trading" });
    await expect(armButton).toBeDisabled();
    const opacity = await armButton.evaluate((node) => getComputedStyle(node).opacity);
    expect(Number(opacity)).toBeLessThan(0.75);
    const cursor = await armButton.evaluate((node) => getComputedStyle(node).cursor);
    expect(cursor).toBe("not-allowed");
  });

  test("9j. Risk: a short reason cannot arm", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await liveRuntime(page);
    await page.goto("/");

    await go(page, "Risk");
    await page.getByRole("button", { name: "Reconcile" }).click();
    await expect(page.getByText(/Reconciliation passed ·/)).toBeVisible();
    await page.getByPlaceholder(/at least 8 characters/).fill("oops");
    await expect(page.getByRole("button", { name: "Arm live trading" })).toBeDisabled();
  });

  test("9k. Risk: a blocked reconciliation names the finding and refuses to arm", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await liveRuntime(page);
    await page.route("**/api/v1/live-shadow/reconcile", async (route: Route) => {
      await route.fulfill({
        json: {
          id: "rec-2",
          status: "BLOCKED",
          safe_to_trade: false,
          internal_orders: 1,
          external_orders: 1,
          unknown_orders: 0,
          detail: "Trading blocked: 1 blocking (UNTRACKED_BROKER_ORDER), 0 for review.",
          findings: [{ kind: "UNTRACKED_BROKER_ORDER", severity: "BLOCKING", detail: "Broker order 123 has no local record." }],
          created_at: new Date().toISOString(),
        },
      });
    });
    await page.goto("/");

    await go(page, "Risk");
    await page.getByRole("button", { name: "Reconcile" }).click();
    await expect(page.getByText(/Reconciliation blocked ·/)).toBeVisible();
    await expect(page.getByText(/Broker order 123 has no local record/)).toBeVisible();
    await page.getByPlaceholder(/at least 8 characters/).fill("trying anyway");
    // A typed reason must not be able to talk past a blocked reconciliation.
    await expect(page.getByRole("button", { name: "Arm live trading" })).toBeDisabled();
  });

  test("9l. Risk: a viewer is told arming is not theirs, and sees no arm button", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await liveRuntime(page);
    await page.goto("/");

    await go(page, "Risk");
    await expect(page.getByText(/Arming and disarming require an administrator/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Arm live trading" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Disarm" })).toHaveCount(0);
  });

  test("9m. Risk: the approval mode is stated where arming is decided", async ({ page }) => {
    // Whether orders need your thumb is the difference between a system that
    // trades while you sleep and one that does not. It lived three screens away.
    await setupMockRoutes(page, "ADMIN");
    await liveRuntime(page);
    await page.route("**/api/v1/settings/trading", async (route: Route) => {
      await route.fulfill({ json: { ...MOCK_CONTROLS, execution_approval_mode: "AUTOMATIC" } });
    });
    await page.goto("/");

    await go(page, "Risk");
    await expect(page.getByText(/orders are sent without asking you/)).toBeVisible();
  });

  test("9h. Dashboard: the perimeter panel follows the runtime, not a constant", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/safety/status", async (route: Route) => {
      await route.fulfill({
        json: { ...MOCK_SAFETY, application_mode: "LIVE", live_trading_enabled: true, live_execution_available: true },
      });
    });
    await page.goto("/");

    await expect(page.getByText("Live submission is open")).toBeVisible();
    await expect(page.getByText("Safety boundary intact")).not.toBeVisible();
  });
  test("10. Strategy detail: says what it is for and how the trade is left", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "Details" }).first().click();

    await expect(page.getByRole("heading", { name: "ORB Retest — Default" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Exit plan" })).toBeVisible();
    await expect(page.getByText(/Nothing closes it because the session is ending/)).toBeVisible();
    await expect(page.getByRole("heading", { name: "Required inputs" })).toBeVisible();
  });

  test("10b. Strategy detail: never calls a strategy profitable, and names what is missing", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "Details" }).first().click();

    // The verdict is the part of this screen that could do harm. It reports
    // what the evidence supports and what is absent, and the word "profitable"
    // appears nowhere.
    await expect(page.getByText("Losing money", { exact: true })).toBeVisible();
    await expect(page.getByText(/Backtest needs 18 more resolved trades/)).toBeVisible();
    await expect(page.getByText(/in-sample/).first()).toBeVisible();
    await expect(page.getByText(/profitable/i)).toHaveCount(0);
  });

  test("10c. Strategy detail: both bodies of evidence are shown, net of charges", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "Details" }).first().click();

    const backtest = page.locator(".glass-inset").filter({ hasText: "Backtest" }).first();
    await expect(backtest).toContainText("−₹320.00");
    await expect(backtest).toContainText("less ₹220.00 charges");
    const forward = page.locator(".glass-inset").filter({ hasText: "Paper forward" }).first();
    await expect(forward).toContainText("−₹180.00");
  });

  test("10d. Strategies: the exit rules are editable, and the missing square-off is flagged", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "Edit ORB Retest — Default" }).click();

    // No trading or strategy setting should need a Python file or a .env edit.
    await expect(page.getByLabel("Trailing")).toBeVisible();
    await expect(page.getByLabel(/Square off at/)).toBeVisible();
    await expect(page.getByText(/Nothing closes this strategy.s positions when the session ends/)).toBeVisible();

    await page.getByLabel("Trailing").selectOption("BREAKEVEN_AT_R");
    await expect(page.getByLabel("Move at (R ahead)")).toBeVisible();
    // The form says which side of the system a rule reaches. Break-even moves
    // the stop resting at the broker; the ATR trail does not, and the journal
    // showing trades exiting at a level the account never had is exactly the
    // trap this line exists to close.
    await expect(page.getByText(/the stop resting at the broker is moved/)).toBeVisible();

    await page.getByLabel("Trailing").selectOption("ATR_TRAIL");
    await expect(page.getByText(/Not applied live — paper and backtesting only/)).toBeVisible();
  });
  test("11. History: the broker figures can be fetched, and only where there is a broker", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "History");

    // The live day offers the fetch; the paper day has nothing at a broker to
    // ask about, so the button would only ever return an empty report.
    const live = page.locator("tr", { hasText: "2026-09-24" }).first();
    const paper = page.locator("tr", { hasText: "2026-09-23" }).first();
    await expect(live.getByRole("button", { name: "Re-fetch" })).toBeVisible();
    await expect(paper.getByRole("button", { name: /fetch/i })).toHaveCount(0);

    await live.getByRole("button", { name: "Re-fetch" }).click();
    await expect(page.getByText(/UPSTOX reported \+₹380.00 realised/)).toBeVisible();
    await expect(page.getByText(/Recorded beside the local figures/)).toBeVisible();
  });
});

// --- Trading desks (swing desk step 0.4b) --------------------------------------
//
// The switches live on the server and are enforced there; these check what the
// screen does with them: the menu, the banner above every page, and a switch
// that asks first and then saves exactly one change.

function deskSpec(key: "intraday_desk_enabled" | "swing_desk_enabled", value: boolean) {
  const intraday = key === "intraday_desk_enabled";
  return {
    key,
    group: "TRADING_DESKS",
    group_label: "Trading desks",
    label: intraday ? "Intraday trading" : "Swing trading",
    help: intraday
      ? "Buy and sell within the day; every position is closed by the square-off time. Turning this off stops new intraday trades from the next candle. Positions already open are not abandoned: their stops, targets and square-off keep working until they are closed."
      : "Hold delivery positions for several days. Paper only for now: switched on, the swing desk plans trades every evening after the close and simulates them with Rs 1,00,000 of paper money, and no swing order reaches the broker.",
    unit: "BOOLEAN",
    kind: "boolean",
    choices: [],
    is_ceiling: false,
    effect: "NEXT_SIGNAL",
    effect_label: "Applies to the next signal evaluated; signals already taken keep the old value.",
    value,
    minimum: null,
    maximum: null,
    exclusive_minimum: null,
    exclusive_maximum: null,
    last_changed_at: null,
  };
}

async function mockDesks(page: Page, desks: { intraday: boolean; swing: boolean }, over: Partial<typeof MOCK_DESKS> = {}) {
  const state = { ...desks };
  const view = { ...structuredClone(MOCK_DESKS), ...structuredClone(over) };
  if (!over.intraday) view.intraday.mode = desks.intraday ? "BOTH" : "OFF";
  if (!over.swing) view.swing.mode = desks.swing ? "PAPER" : "OFF";
  const puts: Record<string, unknown>[] = [];
  const catalog = () => ({
    ...MOCK_CATALOG,
    group_order: ["TRADING_DESKS", ...MOCK_CATALOG.group_order],
    group_labels: { TRADING_DESKS: "Trading desks", ...MOCK_CATALOG.group_labels },
    settings: [
      deskSpec("intraday_desk_enabled", state.intraday),
      deskSpec("swing_desk_enabled", state.swing),
      ...MOCK_CATALOG.settings,
    ],
  });
  const controls = () => ({
    ...MOCK_CONTROLS,
    intraday_desk_enabled: state.intraday,
    swing_desk_enabled: state.swing,
    ...(view.intraday.mode === "OFF" ? {} : { intraday_desk_trades: view.intraday.mode }),
    ...(view.swing.mode === "OFF" ? {} : { swing_desk_trades: view.swing.mode }),
  });
  await page.route(/\/api\/v1\/settings\/desks(\/\w+)?$/, async (route: Route) => {
    if (route.request().method() === "PUT") {
      const desk = route.request().url().endsWith("/swing") ? "swing" : "intraday";
      const { mode, broker, account, approval_mode, ...rest } = route.request().postDataJSON() as Record<string, string>;
      puts.push({ desk, ...(route.request().postDataJSON() as Record<string, unknown>), ...rest });
      Object.assign(view[desk], { ...(mode ? { mode } : {}), ...(broker ? { broker } : {}), ...(account ? { account } : {}) });
      if (approval_mode) view.approval_mode = approval_mode;
      state[desk] = view[desk].mode !== "OFF";
    }
    await route.fulfill({ json: view });
  });
  await page.route("**/api/v1/settings/trading/catalog", async (route: Route) => {
    await route.fulfill({ json: catalog() });
  });
  await page.route("**/api/v1/settings/trading", async (route: Route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      puts.push(body);
      state.intraday = body.intraday_desk_enabled as boolean;
      state.swing = body.swing_desk_enabled as boolean;
      await route.fulfill({ json: body });
    } else {
      await route.fulfill({ json: controls() });
    }
  });
  return puts;
}

async function shot(page: Page, name: string) {
  const dir = process.env.SCREENSHOT_DIR;
  if (!dir) return;
  await page.waitForTimeout(400); // let tab and pill transitions finish
  await page.screenshot({ path: `${dir}/${name}.png`, fullPage: false });
}

test.describe("Trading desks", () => {
  test("the usual state shows no banner and the whole menu", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: false });
    await page.goto("/");
    await expect(menu(page).getByRole("button", { name: "Intraday", exact: true })).toBeVisible();
    await expect(page.getByTestId("scanner-card")).toBeVisible();
    await expect(page.getByTestId("desk-banner")).toHaveCount(0);
  });

  test("intraday off is said on the desk itself, whose record and settings stay reachable", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: false, swing: true });
    await page.goto("/");
    const banner = page.getByTestId("desk-banner");
    await expect(banner).toContainText("Intraday trading is off");
    await expect(banner).toContainText("keep their stops");
    await expect(page.getByTestId("scanner-card")).toHaveCount(0);
    await go(page, "History");
    await expect(page.getByTestId("desk-state")).toHaveText("Off");
    await shot(page, "desk-intraday-off");
  });

  test("an information banner closes and stays closed; a different one still shows", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await page.goto("/");
    await page.getByRole("button", { name: "Close this notice" }).click();
    await expect(page.getByTestId("desk-banner")).toHaveCount(0);
    await page.reload();
    await expect(page.getByTestId("desk-cards")).toBeVisible();
    await expect(page.getByTestId("desk-banner")).toHaveCount(0);
    await mockDesks(page, { intraday: false, swing: true });
    await page.reload();
    await expect(page.getByTestId("desk-banner")).toContainText("Intraday trading is off");
  });

  test("both desks off is said in red on every page", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: false, swing: false });
    await page.goto("/");
    await expect(page.getByTestId("desk-banner")).toContainText("Both trading desks are off");
    await expect(page.getByRole("button", { name: "Close this notice" })).toHaveCount(0);
    await go(page, "Settings");
    await expect(page.getByTestId("desk-banner")).toContainText("Both trading desks are off");
  });

  test("a desk change asks first, then saves that one change and nothing else", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const puts = await mockDesks(page, { intraday: true, swing: false });
    await page.goto("/");
    await go(page, "Settings", "General");
    const card = page.getByTestId("desk-intraday");
    await expect(card.getByRole("radio", { name: "Paper + live" })).toBeChecked();
    await expect(page.getByTestId("desk-intraday-outcome")).toContainText("No strategy is set to Live");
    await shot(page, "desk-settings");

    await card.getByRole("radio", { name: "Paper only" }).click();
    await expect(page.getByTestId("desk-intraday-outcome")).toContainText("No real order is sent");
    expect(puts).toHaveLength(0);
    await card.getByRole("button", { name: "Save intraday desk" }).click();
    const ask = page.getByTestId("changes-modal");
    await expect(ask).toContainText("keep their stops and exits");
    await shot(page, "desk-confirm");
    await ask.getByRole("button", { name: "Save changes" }).click();

    await expect(card.getByRole("radio", { name: "Paper only" })).toBeChecked();
    await expect(card.getByRole("button", { name: "Save intraday desk" })).toHaveCount(0);
    expect(puts).toEqual([{ desk: "intraday", mode: "PAPER" }]);
    await expect(page.getByTestId("desk-banner")).toContainText("Paper trading only");
  });

  test("allowing real orders is confirmed in those words, and only then sent as confirmed", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const puts = await mockDesks(page, { intraday: true, swing: false }, {
      intraday: { ...MOCK_DESKS.intraday, mode: "PAPER", live_strategies: ["Opening Range"], needs_login: false },
    });
    await page.goto("/#settings/general");
    const card = page.getByTestId("desk-intraday");
    await expect(page.getByTestId("desk-intraday-outcome")).toContainText("Opening Range is set to Live and will run on paper");
    await expect(page.getByTestId("desk-intraday-login")).toContainText("No login needed");
    await card.getByRole("radio", { name: "Live only" }).click();
    await expect(page.getByTestId("desk-intraday-outcome")).toContainText("Real orders on Upstox Account 1: Opening Range. Paper strategies pause.");
    await card.getByRole("button", { name: "Save intraday desk" }).click();
    const ask = page.getByTestId("changes-modal");
    await expect(ask).toContainText("Allow real orders with real money?");
    await ask.getByRole("button", { name: "Cancel" }).click();
    expect(puts).toHaveLength(0);
    await card.getByRole("button", { name: "Save intraday desk" }).click();
    await ask.getByRole("button", { name: "Yes, allow real orders" }).click();
    await expect(ask).toHaveCount(0);
    expect(puts).toEqual([{ desk: "intraday", mode: "LIVE", confirm_live: true }]);
  });

  test("in the market window accounts are locked but a desk can still be stopped", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const puts = await mockDesks(page, { intraday: true, swing: true }, {
      change_blocked: "Switching is closed from 8:15 AM to 3:40 PM IST on a trading day.",
    });
    await page.goto("/#settings/general");
    await expect(page.getByTestId("desk-routes-blocked")).toContainText("8:15 AM");
    await expect(page.getByRole("button", { name: "Use Account 2" })).toBeDisabled();
    const card = page.getByTestId("desk-swing");
    const route = card.getByLabel("Real orders go to");
    await expect(route.locator('option[value="UPSTOX:1"]')).toHaveAttribute("disabled", "");
    await expect(route.locator('option[value="NONE"]')).not.toHaveAttribute("disabled");
    await route.selectOption("NONE");
    await card.getByRole("radio", { name: "Off" }).click();
    await card.getByRole("button", { name: "Save swing desk" }).click();
    await page.getByTestId("changes-modal").getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByTestId("changes-modal")).toHaveCount(0);
    expect(puts).toEqual([{ desk: "swing", mode: "OFF", broker: "NONE" }]);
  });

  test("the market data account moves on its own, with a reason", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const puts = await mockDesks(page, { intraday: true, swing: false });
    const calls = await mockConnections(page);
    await page.goto("/#settings/general");
    await expect(page.getByTestId("desk-market-data")).toContainText("Upstox Account 1");
    await page.getByRole("button", { name: "Use Account 2" }).click();
    const ask = page.getByTestId("changes-modal");
    await expect(ask).toContainText("Both desks keep the accounts their orders go to");
    await expect(ask.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await ask.getByLabel("Why (kept in the change history)").fill("NRI rules");
    await ask.getByRole("button", { name: "Save changes" }).click();
    await expect(ask).toHaveCount(0);
    expect(calls.at(-1)?.body).toEqual({ account: "2", reason: "NRI rules" });
    expect(puts).toHaveLength(0);
  });

  test("two live desks on one account say they share its money", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true }, { swing: { ...MOCK_DESKS.swing, mode: "BOTH", account: "1" } });
    await page.goto("/#settings/general");
    await expect(page.getByTestId("desk-swing")).toContainText("share its money");
  });

  test("the desk page fits a phone", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await page.goto("/#settings/general");
    await expect(page.getByTestId("desk-intraday")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.getByTestId("desk-intraday").scrollIntoViewIfNeeded();
    await shot(page, "desk-phone");
  });
});

// --- Swing desk (paper) screens ----------------------------------------------------

const SWING_POSITION = {
  id: "p1",
  symbol: "CGPOWER",
  sector: "Capital Goods",
  strategy: "swing-trend-pullback-v1",
  status: "OPEN",
  plan_date: "2026-11-18",
  entry_trigger: 681.2,
  quantity: 52,
  initial_stop: 668.0,
  stop: 668.0,
  target: 707.6,
  risk: 686.4,
  entry_price: 681.2,
  entry_date: "2026-11-19",
  last_close: 702.35,
  last_close_date: "2026-11-20",
  unrealised: 1099.8,
  r_now: 1.6,
  holding_days: 1,
  max_holding_days: 12,
  partial_done: false,
  next_action: "Hold",
  exit_date: null,
  exit_reason: null,
  net_pnl: null,
  charges: null,
  reasons: { rs_vs_nifty_pct: 6.4 },
};

const SWING_SUMMARY = {
  enabled: true,
  paper_only: true,
  strategies: ["swing-trend-pullback-v1"],
  status_note: "Forward test on paper. Did not pass the backtest gate after charges.",
  last_processed: "2026-11-20",
  capital: 100000,
  risk_per_trade: 750,
  heat_cap: 4000,
  max_open_positions: 5,
  invested: 35422.4,
  open_risk: 686.4,
  unrealised: 1099.8,
  realised: -312.5,
  closed_trades: 2,
  open_positions: [SWING_POSITION],
  planned: [
    {
      ...SWING_POSITION,
      id: "p2",
      symbol: "BEL",
      sector: "Capital Goods",
      status: "PLANNED",
      entry_trigger: 412.4,
      initial_stop: 401.1,
      target: 435.0,
      quantity: 66,
      risk: 745.8,
      entry_price: null,
      entry_date: null,
      next_action: "Buy-stop at 412.4 next session",
      reasons: { rs_vs_nifty_pct: 3.1, atr14: 7.5 },
    },
  ],
};

const SWING_HISTORY = [
  {
    ...SWING_POSITION,
    id: "p3",
    symbol: "DIXON",
    status: "CLOSED",
    exit_date: "2026-11-17",
    exit_reason: "trail",
    net_pnl: 1250.25,
    charges: 96.4,
  },
  {
    ...SWING_POSITION,
    id: "p4",
    symbol: "TRENT",
    status: "CANCELLED",
    entry_price: null,
    exit_reason: "gapped above trigger",
    net_pnl: null,
    charges: null,
  },
];

async function mockSwing(page: Page) {
  await page.route("**/api/v1/swing/summary", async (route: Route) => {
    await route.fulfill({ json: SWING_SUMMARY });
  });
  await page.route("**/api/v1/swing/history*", async (route: Route) => {
    await route.fulfill({ json: SWING_HISTORY });
  });
}

test.describe("Swing desk (paper)", () => {
  test("says Off while the swing desk is off", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: false });
    await page.goto("/");
    await go(page, "Swing desk");
    await expect(page.getByTestId("desk-state")).toHaveText("Off");
  });

  test("shows the paper portfolio, plan and history, marked paper only", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    await page.goto("/");
    await go(page, "Swing desk");

    const screen = page.getByTestId("swing-workspace");
    await expect(screen).toContainText("Paper only.");
    await expect(screen).toContainText("No order from this desk reaches the broker");
    await expect(page.getByTestId("swing-strategies")).toContainText("Running: Trend Pullback. Forward test on paper.");
    const portfolio = page.getByTestId("swing-portfolio");
    await expect(portfolio).toContainText("CGPOWER");
    await expect(portfolio).toContainText("1.6R");
    await shot(page, "swing-portfolio");
    await expect(page.getByLabel("Swing desk now")).toContainText("Open risk");
    await expect(page.getByRole("article", { name: "Next session's plan" })).toContainText("Buy at 412.4");

    await page.getByRole("tab", { name: "Tomorrow's plan", exact: true }).click();
    const plan = page.getByTestId("swing-plan");
    await expect(plan).toContainText("BEL");
    await expect(plan).toContainText("412.4");
    await shot(page, "swing-plan");

    await page.getByRole("tab", { name: "Reports", exact: true }).click();
    const results = page.getByTestId("swing-results");
    await expect(results).toContainText("Too few to judge a strategy");
    await expect(results).toContainText("Why trades closed");
    const history = page.getByTestId("swing-history");
    await expect(history).toContainText("Trailing exit");
    await expect(history).toContainText("Not bought: Opened too far above the buy level");
    await shot(page, "swing-history");
  });

  test("the live desk shows its real-money plan and approves only that plan", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    const settings = {
      enabled: true, capital: 50000, risk_per_trade_percent: 0.5, max_open_positions: 3, max_per_sector: 1,
      heat_cap_percent: 2, max_position_percent: 35, alert_drawdown_percent: 10, halt_drawdown_percent: 15,
      entry_band_percent: 1, stop_band_percent: 3, exit_band_percent: 2,
    };
    const plan = {
      id: "plan-live-1", created_on: "2027-01-04", for_session: "2027-01-05", status: "PROPOSED", warnings: [], refused: [],
      lines: [{ n: 1, token: "NSE_EQ|BEL", symbol: "BEL", sector: "Defence", strategy: "swing-trend-pullback-v1", trigger: "412.4",
        initial_stop: "398", target: "441.2", quantity: 17, risk: "244.8", status: "PENDING", filled: 0, average_price: null, detail: "" }],
    };
    const view = {
      settings, defaults: settings, live_strategies: ["swing-trend-pullback-v1"], today: "2027-01-05", plan,
      book: { started_on: "2027-01-01", capital: "50000", realised: "0", peak_equity: "50000", positions: [], closed: [],
        halted: null, reconciled_on: null, warnings: [] },
    };
    const approved: string[] = [];
    await page.route("**/api/v1/swing/live", async (route: Route) => route.fulfill({ json: view }));
    await page.route("**/api/v1/swing/live/plan/*/approve", async (route: Route) => {
      approved.push(route.request().url());
      await route.fulfill({ json: { ...view, plan: { ...plan, status: "APPROVED" } } });
    });
    await page.goto("/");
    await go(page, "Swing desk");
    await page.getByRole("tab", { name: "Live desk", exact: true }).click();
    await expect(page.getByTestId("swing-live-status")).toContainText("Live: real money on Upstox.");
    await expect(page.getByTestId("swing-live-line-1")).toContainText("BEL");
    await shot(page, "swing-live-desk");
    await page.getByTestId("swing-live-approve").click();
    // Real money takes a second click: nothing is sent by the first.
    await expect(page.getByTestId("confirm-dialog")).toBeVisible();
    expect(approved).toHaveLength(0);
    await page.getByTestId("confirm-dialog-yes").click();
    await expect.poll(() => approved.length).toBe(1);
    expect(approved[0]).toContain("/swing/live/plan/plan-live-1/approve");
    await expect(page.getByTestId("swing-live-plan")).toContainText("APPROVED");
  });
});

// --- Strategy control center (U1) ---------------------------------------------------

const SWING_STRATEGIES = [
  {
    id: "swing-trend-pullback-v1",
    name: "Trend Pullback",
    mode: "PAPER",
    live_available: false,
    live_blocked_reason: "Swing live trading is not available yet: the swing desk has no live risk limits.",
    evidence: "Backtest 2024-26, out-of-sample: 40 trades, -Rs 33 a trade after charges (in-sample +Rs 67).",
  },
  {
    id: "swing-base-breakout-v1",
    name: "Base Breakout",
    mode: "OFF",
    live_available: false,
    live_blocked_reason: "Swing live trading is not available yet: the swing desk has no live risk limits.",
    evidence: "Backtest 2024-26, out-of-sample: 3 trades, -Rs 354 a trade; negative in-sample too.",
  },
];

async function mockModes(page: Page) {
  const calls: { url: string; body: Record<string, unknown> }[] = [];
  await page.route("**/api/v1/swing/strategies", async (route: Route) => {
    await route.fulfill({ json: SWING_STRATEGIES });
  });
  await page.route("**/api/v1/swing/strategies/*/mode", async (route: Route) => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    calls.push({ url: route.request().url(), body });
    await route.fulfill({ json: SWING_STRATEGIES.map((s) => (route.request().url().includes(s.id) ? { ...s, mode: body.mode } : s)) });
  });
  await page.route("**/api/v1/settings/strategies/*/mode", async (route: Route) => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    calls.push({ url: route.request().url(), body });
    const live = body.mode === "LIVE";
    await route.fulfill({ json: MOCK_STRATEGIES.map((s) => ({ ...s, enabled: body.mode !== "OFF", live_orders: live })) });
  });
  return calls;
}

test.describe("Strategy control center", () => {
  test("lists intraday and swing strategies with what each mode means", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockModes(page);
    await page.goto("/");
    await go(page, "Strategies");
    const center = page.getByTestId("strategy-control-center");
    await expect(center).toContainText("ORB Retest — Default");
    await expect(center).toContainText("Trend Pullback");
    await expect(page.getByTestId("mode-row-intraday-orb-default")).toContainText("No order reaches the broker");
    await shot(page, "u1-control-center");
  });

  test("going live asks first, says real money, and sends the confirmation", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const calls = await mockModes(page);
    await page.goto("/");
    await go(page, "Strategies");
    const row = page.getByTestId("mode-row-intraday-orb-default");
    await row.getByRole("button", { name: "Live", exact: true }).click();
    const confirm = page.getByTestId("mode-confirm");
    await expect(confirm).toContainText("Real money");
    expect(calls).toHaveLength(0);
    await shot(page, "u1-live-confirm");
    await confirm.getByLabel("Why (kept in the change history)").fill("RS Pullback is the live one");
    await confirm.getByRole("button", { name: "Yes, trade this live" }).click();
    await expect(confirm).toHaveCount(0);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toContain("/settings/strategies/orb-default/mode");
    expect(calls[0].body).toEqual({ mode: "LIVE", confirm_live: true, reason: "RS Pullback is the live one" });
    await expect(row.getByRole("button", { name: "Live", exact: true })).toHaveAttribute("aria-pressed", "true");
  });

  test("a swing strategy whose live is blocked shows Live disabled; paper or off is one confirmed change", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const calls = await mockModes(page);
    await page.goto("/");
    await go(page, "Strategies");
    const row = page.getByTestId("mode-row-swing-swing-base-breakout-v1");
    await expect(row.getByRole("button", { name: "Live", exact: true })).toBeDisabled();
    await row.getByRole("button", { name: "Paper", exact: true }).click();
    await page.getByTestId("mode-confirm").getByRole("button", { name: "Yes, set to paper" }).click();
    expect(calls[0].url).toContain("/swing/strategies/swing-base-breakout-v1/mode");
    expect(calls[0].body).toEqual({ mode: "PAPER", reason: null });
  });

  test("a viewer sees the modes but cannot change them", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await mockModes(page);
    await page.goto("/");
    await go(page, "Strategies");
    await expect(page.getByTestId("mode-row-intraday-orb-default").getByRole("button", { name: "Live", exact: true })).toBeDisabled();
  });
});

// --- Charges (U2) -------------------------------------------------------------------

const INTRADAY_CARD = { slippage_bps: 2, participation_percent: 10, brokerage_percent: 0.03, brokerage_cap: 20, stt_sell_percent: 0.025, exchange_transaction_percent: 0.00297, gst_percent: 18, sebi_percent: 0.0001, stamp_duty_buy_percent: 0.003 };
const SWING_CARD = { brokerage_per_order: 20, stt_percent: 0.1, exchange_transaction_percent: 0.00297, sebi_percent: 0.0001, stamp_duty_buy_percent: 0.015, gst_percent: 18, dp_charge_per_sale: 20 };
const trip = (total: number, brokerage: number, dp = 0) => ({ trade_value: 50000, buy: total / 2, sell: total / 2, total, lines: { brokerage, stt: 12.5, exchange: 2.97, gst: 3.33, sebi: 0.1, stamp_duty: 1.5, dp } });

async function mockCharges(page: Page) {
  const calls: { url: string; method: string; body: Record<string, unknown> | null }[] = [];
  const view = { intraday: INTRADAY_CARD, swing: SWING_CARD, intraday_example: trip(50.4, 30), swing_example: trip(184.2, 40, 20) };
  await page.route("**/api/v1/charges", async (route: Route) => {
    await route.fulfill({ json: view });
  });
  await page.route("**/api/v1/charges/preview", async (route: Route) => {
    const body = route.request().postDataJSON() as Record<string, Record<string, number>>;
    calls.push({ url: route.request().url(), method: "POST", body });
    await route.fulfill({ json: { intraday: null, swing: body.swing ? trip(144.2, body.swing.brokerage_per_order * 2, 20) : null } });
  });
  await page.route("**/api/v1/charges/swing", async (route: Route) => {
    const body = route.request().postDataJSON() as { charges: typeof SWING_CARD };
    calls.push({ url: route.request().url(), method: "PUT", body });
    await route.fulfill({ json: { ...view, swing: body.charges, swing_example: trip(144.2, 0, 20) } });
  });
  return calls;
}

test.describe("Charges", () => {
  test("shows each desk's rate card with a worked example; swing only when its desk is on", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: false });
    await mockCharges(page);
    await page.goto("/");
    await go(page, "Settings", "Charges");
    await expect(page.getByTestId("charges-broker-fyers")).toBeDisabled();
    await expect(page.getByTestId("charges-broker-fyers")).toContainText("Coming soon");
    await shot(page, "charges-cards");
    await page.getByTestId("charges-broker-upstox").click();
    await expect(page.getByTestId("charges-intraday")).toContainText("Brokerage cap");
    await expect(page.getByTestId("charges-intraday-total")).toHaveText("₹50.40");
    await expect(page.getByTestId("charges-swing")).toHaveCount(0);
  });

  test("a changed figure updates the example, then saves once with the reason", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    const calls = await mockCharges(page);
    await page.goto("/");
    await go(page, "Settings", "Charges");
    await page.getByTestId("charges-broker-upstox").click();
    await page.getByTestId("charges-modal").getByRole("button", { name: "Swing (delivery)" }).click();
    const card = page.getByTestId("charges-swing");
    await expect(card.getByRole("button", { name: "Save swing charges" })).toBeDisabled();
    await card.getByLabel("Brokerage per order").fill("0");
    await expect(page.getByTestId("charges-swing-total")).toHaveText("₹144.20");
    expect(calls.filter((c) => c.method === "PUT")).toHaveLength(0);
    await page.getByTestId("charges-swing-example").scrollIntoViewIfNeeded();
    await shot(page, "u2-charges");
    await card.getByLabel("Why (kept in the change history)").fill("zero-brokerage delivery plan");
    await card.getByRole("button", { name: "Save swing charges" }).click();
    await expect(card.getByRole("button", { name: "Save swing charges" })).toBeDisabled();
    const puts = calls.filter((c) => c.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(puts[0].body).toEqual({ charges: { ...SWING_CARD, brokerage_per_order: 0 }, reason: "zero-brokerage delivery plan" });
  });

  test("a viewer sees the charges but cannot change them", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await mockCharges(page);
    await page.goto("/");
    await go(page, "Settings", "Charges");
    await page.getByTestId("charges-broker-upstox").click();
    await expect(page.getByTestId("charges-intraday").getByLabel("Brokerage cap")).toBeDisabled();
    await expect(page.getByRole("button", { name: /Save .* charges/ })).toHaveCount(0);
  });
});
// --- Connections (U3) ---------------------------------------------------------------

const cred = (name: string, label: string, kind: string, configured: boolean, source: string | null, shown: string | null, value: boolean | null = null) =>
  ({ name, label, kind, help: `${label} help`, configured, source, shown, value });

const UPSTOX_1 = {
  fields: [
    cred("api_key", "API key", "identifier", true, "server file", "••••123"),
    cred("api_secret", "API secret", "secret", true, "server file", "Set"),
    cred("redirect_uri", "Redirect URL", "text", true, "server file", "https://host/cb"),
    cred("mobile_number", "Mobile number", "identifier", false, null, null),
    cred("pin", "Login PIN", "secret", false, null, null),
    cred("totp_secret", "TOTP secret", "secret", false, null, null),
    cred("auto_auth_enabled", "Morning auto-login", "boolean", false, null, null, false),
  ],
  login_ready: true,
  auto_login_ready: false,
  token_valid_until: null,
  account: "1",
  label: "Account 1",
  active: true,
};

const UPSTOX_2 = {
  fields: [
    cred("api_key", "API key", "identifier", true, "screen", "••••222"),
    cred("api_secret", "API secret", "secret", true, "screen", "Set"),
    cred("redirect_uri", "Redirect URL", "text", true, "server file", "https://host/cb"),
    cred("mobile_number", "Mobile number", "identifier", false, null, null),
    cred("pin", "Login PIN", "secret", false, null, null),
    cred("totp_secret", "TOTP secret", "secret", false, null, null),
    cred("auto_auth_enabled", "Morning auto-login", "boolean", false, null, null, false),
  ],
  login_ready: true,
  auto_login_ready: false,
  token_valid_until: null,
  account: "2",
  label: "Account 2",
  active: false,
};

const CONNECTIONS = {
  encryption_ready: true,
  upstox: UPSTOX_1,
  upstox_accounts: { active: "1", switch_blocked: null as string | null, accounts: [UPSTOX_1, UPSTOX_2], switches: [] as { account: string; at: string; reason: string }[] },
  fyers: {
    fields: [
      cred("app_id", "App ID", "identifier", false, null, null),
      cred("secret_id", "Secret ID", "secret", false, null, null),
      cred("redirect_uri", "Redirect URL", "text", false, null, null),
      cred("client_id", "Fyers client ID", "identifier", false, null, null),
      cred("pin", "Login PIN", "secret", false, null, null),
      cred("auto_refresh_enabled", "Morning token refresh", "boolean", false, null, null, false),
    ],
    login_ready: false,
    auto_refresh_ready: false,
    token_valid_until: null as string | null,
    refresh_valid_until: null as string | null,
  },
  firstock: {
    fields: [
      cred("user_id", "Firstock user ID", "identifier", false, null, null),
      cred("password", "Password", "secret", false, null, null),
      cred("totp_secret", "TOTP secret", "secret", false, null, null),
      cred("vendor_code", "Vendor code", "identifier", false, null, null),
      cred("api_key", "API key", "secret", false, null, null),
    ],
    login_ready: false,
  },
  zerodha: {
    fields: [
      cred("api_key", "API key", "identifier", false, null, null),
      cred("api_secret", "API secret", "secret", false, null, null),
      cred("redirect_uri", "Redirect URL", "text", false, null, null),
    ],
    login_ready: false,
    token_valid_until: null as string | null,
  },
  roles: [
    { job: "Market data (scanner feed)", broker: "Upstox (Account 1)", note: "Candles and live quotes." },
    { job: "Intraday live orders", broker: "Upstox (Account 1)", note: "The live_broker trading setting." },
    { job: "Swing desk", broker: "Paper only", note: "No swing order reaches any broker." },
  ],
  telegram: {
    fields: [cred("bot_token", "Bot token", "secret", true, "server file", "Set"), cred("chat_id", "Chat ID", "identifier", true, "server file", "••••789")],
    ready: true,
  },
};

async function mockConnections(page: Page, view = CONNECTIONS) {
  const calls: { url: string; body: Record<string, unknown> | null }[] = [];
  await page.route("**/api/v1/connections", async (route: Route) => {
    await route.fulfill({ json: view });
  });
  await page.route(/\/api\/v1\/connections\/upstox(\?.*)?$/, async (route: Route) => {
    calls.push({ url: route.request().url(), body: route.request().postDataJSON() as Record<string, unknown> });
    const first = { ...view.upstox, auto_login_ready: true };
    await route.fulfill({
      json: { ...view, upstox: first, upstox_accounts: { ...view.upstox_accounts, accounts: [first, view.upstox_accounts.accounts[1]] } },
    });
  });
  await page.route("**/api/v1/connections/upstox/check", async (route: Route) => {
    calls.push({ url: route.request().url(), body: null });
    await route.fulfill({ json: { ok: true, detail: "Account 1 (active) is connected to Upstox client ••••4K2 (exchanges: NSE).", checked_at: "2026-11-21T03:00:00Z" } });
  });
  await page.route("**/api/v1/connections/upstox/active", async (route: Route) => {
    calls.push({ url: route.request().url(), body: route.request().postDataJSON() as Record<string, unknown> });
    const first = { ...view.upstox_accounts.accounts[0], active: false };
    const second = { ...view.upstox_accounts.accounts[1], active: true };
    await route.fulfill({
      json: {
        ...view,
        upstox: second,
        upstox_accounts: { ...view.upstox_accounts, active: "2", accounts: [first, second], switches: [{ account: "2", at: "2026-12-05T12:30:00Z", reason: "NRI rules" }] },
      },
    });
  });
  return calls;
}

test.describe("Connections", () => {
  test("shows where each credential comes from, never the secret itself", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page);
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await page.getByTestId("broker-upstox").click();
    const upstox = page.getByTestId("connection-upstox");
    await expect(upstox).toContainText("From server file");
    await expect(upstox).toContainText("Morning auto-login not set");
    await expect(upstox.getByLabel("API secret")).toHaveValue("");
    await expect(upstox.getByLabel("API secret")).toHaveAttribute("type", "password");
    await shot(page, "u3-connections");
  });

  test("saving sends only the boxes that were filled, then the connection can be checked", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const calls = await mockConnections(page);
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await page.getByTestId("broker-upstox").click();
    const upstox = page.getByTestId("connection-upstox");
    await expect(upstox.getByRole("button", { name: "Save Account 1" })).toBeDisabled();
    await upstox.getByLabel("Mobile number").fill("9876543210");
    await upstox.getByLabel("Login PIN").fill("246810");
    await upstox.getByLabel("Morning auto-login").check();
    await upstox.getByRole("button", { name: "Save Account 1" }).click();
    await expect(upstox).toContainText("Morning auto-login ready");
    expect(calls[0].body).toEqual({ values: { mobile_number: "9876543210", pin: "246810", auto_auth_enabled: true }, clear: [], reason: null });
    await expect(upstox.getByLabel("Login PIN")).toHaveValue("");
    await upstox.getByRole("button", { name: "Check connection" }).click();
    await expect(page.getByTestId("upstox-check")).toContainText("Account 1 (active) is connected");
  });

  test("without a server key the boxes are locked and the reason is given", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page, { ...CONNECTIONS, encryption_ready: false });
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await expect(page.getByTestId("no-server-key")).toBeVisible();
    await page.getByTestId("broker-upstox").click();
    await expect(page.getByTestId("connection-upstox").getByLabel("Login PIN")).toBeDisabled();
  });

  test("account 2 saves to its own slot, and switching needs a reason and a confirmation", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const calls = await mockConnections(page);
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await page.getByTestId("broker-upstox").click();
    const upstox = page.getByTestId("connection-upstox");
    await page.getByTestId("upstox-account-2").click();
    await expect(upstox.getByRole("button", { name: "Log in to Upstox" })).toBeDisabled();
    await upstox.getByLabel("Mobile number").fill("9123456780");
    await upstox.getByRole("button", { name: "Save Account 2" }).click();
    expect(calls[0].url).toContain("account=2");
    const panel = page.getByTestId("upstox-switch");
    await expect(panel.getByRole("button", { name: "Use Account 2 for market data" })).toBeDisabled();
    await panel.getByLabel("Why are you switching? (required)").fill("NRI rules");
    await panel.getByRole("button", { name: "Use Account 2 for market data" }).click();
    await page.getByTestId("upstox-switch-confirm").click();
    expect(calls.at(-1)?.body).toEqual({ account: "2", reason: "NRI rules" });
    await expect(page.getByTestId("upstox-account-2")).toContainText("Market data");
    await expect(page.getByTestId("upstox-switch-history")).toContainText("Account 2 chosen (NRI rules)");
  });

  test("Fyers and Firstock are configured from their own windows, with a setup guide and the roles table", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const puts: { url: string; body: Record<string, unknown> }[] = [];
    await mockConnections(page);
    await page.route(/\/api\/v1\/connections\/(fyers|firstock)$/, async (route: Route) => {
      puts.push({ url: route.request().url(), body: route.request().postDataJSON() as Record<string, unknown> });
      await route.fulfill({ json: CONNECTIONS });
    });
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await expect(page.getByTestId("broker-roles")).toContainText("Paper only");
    await page.getByTestId("broker-fyers").click();
    const fyers = page.getByTestId("connection-fyers");
    await expect(fyers).toContainText("Orders through Fyers: only when it is the live broker");
    await page.getByTestId("guide-fyers").locator("summary").click();
    await expect(page.getByTestId("guide-fyers")).toContainText("static IP");
    // No address is saved for Fyers here, so the guide gives this site's own.
    await expect(page.getByTestId("guide-fyers")).toContainText("Redirect URL: http://localhost:3100/fyers/callback");
    await fyers.getByLabel("App ID").fill("XB12345-100");
    await fyers.getByLabel("Login PIN").fill("4321");
    await fyers.getByRole("button", { name: "Save Fyers" }).click();
    await expect.poll(() => puts.length).toBe(1);
    expect(puts[0].url).toContain("/connections/fyers");
    expect(puts[0].body).toEqual({ values: { app_id: "XB12345-100", pin: "4321" }, clear: [], reason: null });
    await expect(fyers.getByLabel("Login PIN")).toHaveAttribute("type", "password");
  });

  test("a broker's account is shown read-only: funds, positions, holdings, today's orders", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page);
    await page.route("**/api/v1/connections/firstock/account", async (route: Route) => {
      await route.fulfill({
        json: {
          broker: "FIRSTOCK",
          fetched_at: "2026-12-04T15:00:00Z",
          funds_available: 51234.75,
          positions: [],
          holdings: [{ symbol: "ITC-EQ", quantity: 20, average_price: 410, last_price: 415.5, pnl: 110, product: null }],
          orders: [{ symbol: "SBIN-EQ", side: "S", quantity: 5, filled: 5, status: "COMPLETE", order_type: "MKT", price: 800, trigger: null, placed_at: null, order_id: "123" }],
          warnings: ["Firstock limits: example warning"],
        },
      });
    });
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await page.getByTestId("broker-firstock").click();
    await page.getByTestId("firstock-account-button").click();
    const account = page.getByTestId("broker-account");
    await expect(account).toContainText("Nothing was changed");
    await expect(account).toContainText("51,234.75");
    await expect(page.getByTestId("account-holdings")).toContainText("ITC-EQ");
    await expect(page.getByTestId("account-orders")).toContainText("COMPLETE");
    await expect(account).toContainText("example warning");
  });

  test("a switch that is not allowed now says why and offers no button", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page, {
      ...CONNECTIONS,
      upstox_accounts: { ...CONNECTIONS.upstox_accounts, switch_blocked: "Switching is closed from 8:15 AM to 3:40 PM IST on a trading day." },
    });
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await page.getByTestId("broker-upstox").click();
    await expect(page.getByTestId("upstox-switch-blocked")).toContainText("8:15 AM");
    await expect(page.getByTestId("upstox-switch").getByRole("button", { name: "Use Account 2 for market data" })).toHaveCount(0);
  });
});

test.describe("Swing trading settings", () => {
  test("each desk's settings are in its own tab, and the shared ones link to them", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/#settings/general");
    await expect(page.getByTestId("settings-sections")).toHaveCount(0);
    await page.getByTestId("desk-swing").getByRole("button", { name: "Capital and limits" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Swing" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Swing settings" })).toBeVisible();
  });

  test("capital and limits are set from the screen, and a save needs a reason", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    const puts: Record<string, unknown>[] = [];
    await page.route("**/api/v1/settings/swing", async (route: Route) => {
      if (route.request().method() === "PUT") {
        const body = route.request().postDataJSON() as { values: Record<string, unknown> };
        puts.push(body);
        await route.fulfill({
          json: {
            ...MOCK_SWING_SETTINGS,
            saved: true,
            settings: MOCK_SWING_SETTINGS.settings.map((spec) => ({ ...spec, value: body.values[spec.key] })),
          },
        });
        return;
      }
      await route.fulfill({ json: MOCK_SWING_SETTINGS });
    });
    await page.goto("/");
    await go(page, "Settings", "Swing trading");
    const tab = page.getByTestId("settings-swing");
    await expect(tab).toContainText("₹750");
    await expect(tab).toContainText("6:00 PM IST");
    await page.getByLabel("Swing capital").fill("200000");
    await expect(tab).toContainText("₹1,500 a trade");
    await shot(page, "settings-swing");
    await page.getByRole("button", { name: "Review and save" }).click();
    const review = page.getByTestId("changes-modal");
    await expect(review).toContainText("₹1,00,000");
    await expect(review).toContainText("₹2,00,000");
    await expect(review.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await review.getByLabel("Why (kept in the change history)").fill("more paper capital");
    await shot(page, "settings-swing-review");
    await review.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Swing settings saved.")).toBeVisible();
    expect(puts).toHaveLength(1);
    expect(puts[0]).toEqual({
      values: { capital: 200000, risk_per_trade_percent: 0.75, heat_cap_percent: 4, max_open_positions: 5 },
      reason: "more paper capital",
    });
  });

  test("a connection is a card; each broker opens its own window, and order-less brokers say so", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page);
    await page.goto("/");
    await go(page, "Settings", "Connections");
    await expect(page.getByTestId("broker-fyers")).toContainText("untested live");
    await expect(page.getByTestId("broker-firstock")).toContainText("untested live");
    await expect(page.getByTestId("connection-upstox")).toHaveCount(0);
    await shot(page, "connections-cards");
    await page.getByTestId("broker-upstox").click();
    await expect(page.getByTestId("upstox-modal")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("upstox-modal")).toHaveCount(0);
    await page.getByTestId("broker-firstock").click();
    await expect(page.getByTestId("firstock-modal")).toContainText("Orders through Firstock: only when it is the live broker");
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("broker-zerodha")).toContainText("Read-only");
    await page.getByTestId("broker-zerodha").click();
    await expect(page.getByTestId("zerodha-modal")).toContainText("no order is ever sent through Zerodha");
    await expect(page.getByTestId("zerodha-modal").getByRole("button", { name: "Log in to Zerodha" })).toBeDisabled();
    await expect(page.getByTestId("zerodha-account-button")).toHaveCount(0);
  });
});

// --- Swing backtest and data (U4) ----------------------------------------------------

const M = (trades: number, perTrade: number) => ({ trades, wins: Math.round(trades * 0.4), win_rate: 0.4, net_pnl: trades * perTrade, charges: trades * 120, per_trade: perTrade, average_r: 0.1, profit_factor: 1.1, max_drawdown: 3000, average_holding_days: 6 });
const RUN = {
  id: "r1", finished_at: "2026-11-21T12:00:00Z", years: 2, from_date: "2024-11-21", to_date: "2026-11-20", out_of_sample_from: "2026-04-10",
  strategies: ["swing-trend-pullback-v1"], shares_with_data: 200, charges: { brokerage_per_order: 20, stt_percent: 0.1, exchange_transaction_percent: 0.00297, sebi_percent: 0.0001, stamp_duty_buy_percent: 0.015, gst_percent: 18, dp_charge_per_sale: 20 },
  in_sample: M(90, 67), out_of_sample: M(40, -33),
  per_strategy: { "swing-trend-pullback-v1": { in_sample: M(90, 67), out_of_sample: M(40, -33) } },
  exits: { trail: 20 }, skipped: { regime: 5 },
};

async function mockSwingTools(page: Page, opts: { marketHours?: boolean } = {}) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  let jobs: Record<string, unknown> = {};
  await page.route("**/api/v1/swing/jobs", async (route: Route) => {
    await route.fulfill({ json: { market_hours: Boolean(opts.marketHours), research_window_open: !opts.marketHours, jobs } });
  });
  await page.route("**/api/v1/swing/backtests", async (route: Route) => {
    if (route.request().method() === "POST") {
      calls.push({ url: route.request().url(), method: "POST", body: route.request().postDataJSON() });
      jobs = { backtest: { id: "j", status: "running", started_at: "", finished_at: null, detail: "Started." } };
      await route.fulfill({ status: 202, json: { market_hours: false, jobs } });
    } else {
      await route.fulfill({ json: [RUN] });
    }
  });
  await page.route("**/api/v1/swing/data/coverage", async (route: Route) => {
    await route.fulfill({
      json: {
        from_date: "2024-11-21", to_date: "2026-11-21", index_days: 496, last_index_day: "2026-11-20", minimum_sessions: 250,
        counts: { complete: 197, gaps: 0, short: 3, empty: 0 },
        shares: [{ symbol: "VAML", instrument_token: "NSE_EQ|X", sessions: 110, first: "2026-06-01", last: "2026-11-20", missing: 0, status: "short" }],
        suspects: [{ symbol: "SIEMENS", instrument_token: "NSE_EQ|S", ex_date: "2025-04-07", previous_close: 5400, open: 2686, jump: 2.0104, nearest_factor: 2, confirmed: false }],
      },
    });
  });
  await page.route("**/api/v1/swing/corporate-events", async (route: Route) => {
    if (route.request().method() === "POST") {
      calls.push({ url: route.request().url(), method: "POST", body: route.request().postDataJSON() });
      await route.fulfill({ status: 201, json: {} });
    } else {
      await route.fulfill({ json: [] });
    }
  });
  return calls;
}

test.describe("Swing backtest and data", () => {
  test("shows the last backtest with out-of-sample first-class, and starts a new one", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    const calls = await mockSwingTools(page);
    await page.goto("/");
    await go(page, "Swing desk", "Backtest");
    await expect(page.getByTestId("metrics-OUT-OF-SAMPLE")).toContainText("−₹33");
    await shot(page, "u4-backtest");
    await page.getByLabel("Base Breakout").uncheck();
    await page.getByRole("button", { name: "Run backtest" }).click();
    await expect(page.getByTestId("job-backtest")).toContainText("Running");
    expect(calls[0].body).toEqual({ years: 2, strategies: ["swing-trend-pullback-v1"] });
  });

  test("during market hours the candle fetch is locked and a backtest can still be queued", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    await mockSwingTools(page, { marketHours: true });
    await page.goto("/");
    await go(page, "Swing desk", "Data & events");
    await expect(page.getByRole("button", { name: "Fetch daily candles (2 years)" })).toBeDisabled();
    await expect(page.getByTestId("market-hours-note")).toBeVisible();
    await go(page, "Swing desk", "Backtest");
    await expect(page.getByRole("button", { name: "Run backtest" })).toBeEnabled();
    await expect(page.getByTestId("research-window-note")).toBeVisible();
  });

  test("a suspected split is reviewed and recorded from the screen", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    const calls = await mockSwingTools(page);
    await page.goto("/");
    await go(page, "Swing desk", "Data & events");
    await page.getByRole("button", { name: "Check data" }).click();
    await expect(page.getByTestId("swing-coverage")).toContainText("VAML");
    await page.getByTestId("suspect-SIEMENS").getByRole("button", { name: "Review" }).click();
    const form = page.getByTestId("event-form");
    await form.getByLabel("Note").fill("Siemens Energy demerger");
    await shot(page, "u4-data");
    await form.getByRole("button", { name: "Record" }).click();
    const post = calls.find((call) => call.url.includes("corporate-events"));
    expect(post?.body).toEqual({ symbol: "SIEMENS", event_type: "SPLIT", ex_date: "2025-04-07", price_factor: 2.0104, amount: null, note: "Siemens Energy demerger" });
  });
});


// --- Diagnostics (U5) ----------------------------------------------------------------

test.describe("Diagnostics", () => {
  test("runs a read-only report with its date and shows the script's own output", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const bodies: unknown[] = [];
    await page.route("**/api/v1/diagnostics/reports", async (route: Route) => {
      await route.fulfill({
        json: [
          { name: "daily_review", title: "Daily review", help: "The day in one place.", options: ["date"], when: "After 3:30 PM for the full day" },
          { name: "check_settings", title: "Settings check", help: "Every setting in force.", options: [], when: "Any time" },
        ],
      });
    });
    await page.route("**/api/v1/diagnostics/reports/*", async (route: Route) => {
      bodies.push(route.request().postDataJSON());
      await route.fulfill({
        json: { name: "daily_review", command: "python scripts/daily_review.py --date 2026-11-20", exit_code: 0, output: "DAILY REVIEW 2026-11-20\n  trades: 2", started_at: "2026-11-21T10:00:00", seconds: 3.2, truncated: false },
      });
    });
    await page.route("**/api/v1/diagnostics/today", async (route: Route) => {
      await route.fulfill({
        json: {
          checked_at: "2026-11-21T04:00:00Z",
          checks: [
            { key: "workers", title: "Workers running", status: "ok", detail: "Scanner and swing worker are running." },
            { key: "daily", title: "Previous day's candle", status: "fail", detail: "56 of 507 shares have the daily candle." },
          ],
        },
      });
    });
    await page.goto("/");
    await go(page, "Diagnostics");
    await page.getByRole("button", { name: "Check today" }).click();
    await expect(page.getByTestId("today-checks")).toContainText("1 problem(s)");
    await expect(page.getByTestId("check-daily")).toContainText("56 of 507");
    await page.getByLabel("Session date").fill("2026-11-20");
    await page.getByRole("button", { name: "Run Daily review" }).click();
    await expect(page.getByTestId("diagnostics-output")).toContainText("DAILY REVIEW 2026-11-20");
    expect(bodies[0]).toEqual({ session_date: "2026-11-20", from_date: null, to_date: null, after: null, no_broker: false });
    await shot(page, "u5-diagnostics");
    await page.getByRole("radio", { name: /Settings check/ }).click();
    await expect(page.getByLabel("Session date")).toHaveCount(0);
  });
});


// --- First run, users and the setup checklist (U6) ------------------------------------

const CHECKLIST = [
  { id: "admin", title: "Administrator account", done: true, detail: "1 account(s).", workspace: "settings", tab: "users", required: true },
  { id: "upstox_app", title: "Upstox app keys", done: false, detail: "API key, secret and redirect URL.", workspace: "settings", tab: "connections", required: true },
  { id: "telegram", title: "Telegram alerts", done: false, detail: "A bot token and chat ID.", workspace: "settings", tab: "connections", required: false },
];

test.describe("First run and users", () => {
  test("a fresh install offers the first administrator, then signs in", async ({ page }) => {
    await page.route("**/api/v1/auth/me", async (route) => route.fulfill({ status: 401, json: { detail: "Authentication required" } }));
    await page.route("**/api/v1/setup/status", async (route) => route.fulfill({ json: { needs_first_admin: true } }));
    const made: unknown[] = [];
    await page.route("**/api/v1/setup/first-admin", async (route) => {
      made.push(route.request().postDataJSON());
      await route.fulfill({ status: 201, json: { id: "u1", email: "owner@example.com", role: "ADMIN", is_active: true, locked: false, created_at: "2026-11-21T10:00:00Z" } });
    });
    let signedIn = false;
    await page.route("**/api/v1/auth/login", async (route) => {
      signedIn = true;
      await route.fulfill({ json: { email: "owner@example.com", role: "ADMIN" } });
    });
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: "Create the first administrator" })).toBeVisible();
    await page.getByLabel("Email").fill("owner@example.com");
    await page.getByLabel("Password", { exact: true }).fill("a long enough passphrase");
    await page.getByLabel("Confirm password").fill("not the same passphrase");
    await page.getByRole("button", { name: "Create administrator and sign in" }).click();
    await expect(page.getByText("The two passwords are not the same.")).toBeVisible();
    expect(made).toHaveLength(0);
    await page.getByLabel("Confirm password").fill("a long enough passphrase");
    await shot(page, "u6-first-admin");
    await page.getByRole("button", { name: "Create administrator and sign in" }).click();
    await expect.poll(() => signedIn).toBe(true);
    expect(made[0]).toEqual({ email: "owner@example.com", password: "a long enough passphrase" });
  });

  test("an existing install shows the normal sign-in", async ({ page }) => {
    await page.route("**/api/v1/auth/me", async (route) => route.fulfill({ status: 401, json: { detail: "Authentication required" } }));
    await page.route("**/api/v1/setup/status", async (route) => route.fulfill({ json: { needs_first_admin: false } }));
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    await expect(page.getByLabel("Confirm password")).toHaveCount(0);
  });

  test("an administrator adds a viewer and changes a role", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const calls: { method: string; url: string; body: unknown }[] = [];
    const rows = [
      { id: "a1", email: "admin@sidra.test", role: "ADMIN", is_active: true, locked: false, created_at: "2026-11-01T04:00:00Z" },
      { id: "t1", email: "partner@sidra.test", role: "TRADER", is_active: true, locked: false, created_at: "2026-11-10T04:00:00Z" },
    ];
    await page.route("**/api/v1/users", async (route) => {
      if (route.request().method() === "POST") {
        const body = route.request().postDataJSON();
        calls.push({ method: "POST", url: route.request().url(), body });
        await route.fulfill({ status: 201, json: { id: "v1", email: body.email, role: body.role, is_active: true, locked: false, created_at: "2026-11-21T04:00:00Z" } });
      } else {
        await route.fulfill({ json: rows });
      }
    });
    await page.route("**/api/v1/users/*", async (route) => {
      calls.push({ method: route.request().method(), url: route.request().url(), body: route.request().postDataJSON() });
      await route.fulfill({ json: { ...rows[1], role: "VIEWER" } });
    });
    await page.goto("/");
    await go(page, "Settings", "Users");
    await expect(page.getByTestId("user-row")).toHaveCount(2);
    await page.getByLabel("Role for partner@sidra.test").selectOption("VIEWER");
    await expect.poll(() => calls.length).toBe(1);
    expect(calls[0]).toMatchObject({ method: "PUT", body: { role: "VIEWER" } });
    expect(calls[0].url).toContain("/users/t1");
    const form = page.locator("form").filter({ hasText: "Add account" });
    await form.getByLabel("Email").fill("viewer@sidra.test");
    await form.getByLabel(/First password/).fill("twelve chars ok");
    await shot(page, "u6-users");
    await form.getByRole("button", { name: "Add account" }).click();
    await expect.poll(() => calls.length).toBe(2);
    expect(calls[1].body).toEqual({ email: "viewer@sidra.test", password: "twelve chars ok", role: "VIEWER" });
  });

  test("a viewer sees only their own password card", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await page.goto("/");
    await go(page, "Settings", "Users");
    await expect(page.getByRole("heading", { name: "My password" })).toBeVisible();
    await expect(page.getByTestId("user-row")).toHaveCount(0);
  });

  test("an unfinished setup shows a banner that opens the checklist, and a step opens its screen", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/setup/checklist", async (route) => route.fulfill({ json: CHECKLIST }));
    await page.goto("/");
    await expect(page.getByTestId("setup-banner")).toContainText("1 required step left");
    await page.getByRole("button", { name: "Open the setup checklist" }).click();
    await expect(page.getByTestId("setup-checklist")).toContainText("Upstox app keys");
    await shot(page, "u6-checklist");
    await page.getByTestId("step-upstox_app").getByRole("button", { name: "Open" }).click();
    await expect(page.getByRole("heading", { name: "Brokers & Data Hub › Connections", exact: true })).toBeVisible();
  });
});


// --- Strategy builder (U7) ----------------------------------------------------------------

test.describe("Strategy builder", () => {
  test("builds a draft from a template, backtests it unsaved, and saves it off", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const base = MOCK_STRATEGIES[0];
    const live = { ...base, id: "rs-live", name: "RS Pullback", strategy_type: "rs-pullback-v1", enabled: true, live_orders: true };
    const off = { ...base, id: "old-draft", name: "Old draft", enabled: false, live_orders: false };
    await page.route("**/api/v1/strategy-builder/catalog", async (route) => {
      await route.fulfill({
        json: {
          templates: [
            { strategy_type: "rs-pullback-v1", name: "Relative-Strength Pullback", about: "Shares stronger than NIFTY, on a pullback.", prerequisites: [], defaults: { ...base, id: "new", name: "My Relative-Strength Pullback", strategy_type: "rs-pullback-v1", enabled: false, live_orders: false } },
            { strategy_type: "orb-retest-v1", name: "Opening Range Breakout Retest", about: "First 15 minutes' range, broken and retested.", prerequisites: [], defaults: { ...base, id: "new", name: "My ORB", enabled: false, live_orders: false } },
          ],
          strategies: [
            { id: live.id, name: live.name, strategy_type: live.strategy_type, mode: "LIVE", version: 4, configuration: live },
            { id: off.id, name: off.name, strategy_type: off.strategy_type, mode: "OFF", version: 1, configuration: off },
          ],
        },
      });
    });
    await page.route("**/api/v1/strategy-builder/instruments", async (route) => {
      await route.fulfill({ json: [{ instrument_token: "NSE_EQ|INE002A01018", symbol: "RELIANCE" }, { instrument_token: "NSE_EQ|INE467B01029", symbol: "TCS" }] });
    });
    const posted: { url: string; body: Record<string, unknown> }[] = [];
    await page.route("**/api/v1/strategy-builder/backtest", async (route) => {
      posted.push({ url: route.request().url(), body: route.request().postDataJSON() });
      await route.fulfill({ status: 201, json: { ...MOCK_BACKTEST_RESULT_LIKE, trades: [] } });
    });
    await page.route("**/api/v1/strategy-builder/strategies", async (route) => {
      posted.push({ url: route.request().url(), body: route.request().postDataJSON() });
      await route.fulfill({ status: 201, json: [live] });
    });

    await page.goto("/");
    await go(page, "Strategies", "Builder");
    const builder = page.getByTestId("strategy-builder");
    await expect(builder.getByTestId("existing-rs-live").getByRole("button", { name: "Edit" })).toBeDisabled();
    await expect(builder.getByRole("button", { name: "Delete RS Pullback" })).toBeDisabled();
    await expect(builder.getByRole("button", { name: "Delete Old draft" })).toBeEnabled();

    await builder.getByRole("radio", { name: /Relative-Strength Pullback/ }).click();
    await builder.getByLabel("Minimum score (0-100)").fill("88");
    await page.getByTestId("builder-test").getByText("RELIANCE", { exact: true }).click();
    await builder.getByRole("button", { name: "Run backtest" }).click();
    await expect(page.getByTestId("builder-result")).toContainText("Trades");
    expect(posted[0].body.instrument_tokens).toEqual(["NSE_EQ|INE002A01018"]);
    expect((posted[0].body.draft as { minimum_score: number }).minimum_score).toBe(88);
    await shot(page, "u7-builder");

    await builder.getByLabel("Why (kept in the change history)").fill("a stricter RS variant to paper trade");
    await builder.getByRole("button", { name: "Save strategy" }).click();
    await expect.poll(() => posted.length).toBe(2);
    expect(posted[1].body).toMatchObject({ reason: "a stricter RS variant to paper trade", draft: { name: "My Relative-Strength Pullback", minimum_score: 88 } });
  });

  test("a viewer is told the builder is for administrators", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await page.goto("/");
    await go(page, "Strategies", "Builder");
    await expect(page.getByText("Only an administrator can build or change strategies.")).toBeVisible();
  });
});

const MOCK_BACKTEST_RESULT_LIKE = {
  id: "bt-u7", status: "COMPLETED", start_date: "2026-10-26", end_date: "2026-11-20", timeframe_seconds: 60,
  instrument_tokens: ["NSE_EQ|INE002A01018"], source_candle_count: 7125, data_fingerprint: "abc", initial_capital: 50000,
  final_equity: 50412, net_pnl: 412, max_drawdown: 380, failure_detail: null, created_at: "2026-11-21T10:00:00Z",
  summary: { trades: 6, winners: 3, losers: 3, win_rate: 50, net_pnl: 412, profit_factor: 1.4, initial_capital: 50000, final_equity: 50412, return_percent: 0.82, max_drawdown: 380, equity_curve: [], strategy_comparison: [] },
};


// --- Strategies: actions and popups --------------------------------------------------------

test.describe("Strategy actions and popups", () => {
  async function mockSave(page: Page) {
    const calls: { method: string; url: string; body: Record<string, unknown> | null }[] = [];
    await page.route("**/api/v1/strategy-builder/instruments", async (route) => {
      await route.fulfill({ json: [{ instrument_token: "NSE:RELIANCE", symbol: "RELIANCE" }, { instrument_token: "NSE:INFY", symbol: "INFY" }] });
    });
    await page.route("**/api/v1/strategy-builder/strategies/*", async (route) => {
      const body = route.request().method() === "DELETE" ? null : (route.request().postDataJSON() as Record<string, unknown>);
      calls.push({ method: route.request().method(), url: route.request().url(), body });
      await route.fulfill({ json: MOCK_STRATEGIES });
    });
    return calls;
  }

  test("Edit opens the rules in a popup and saves them without touching the mode", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockModes(page);
    const calls = await mockSave(page);
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "Edit ORB Retest — Default" }).click();
    const editor = page.getByTestId("strategy-editor");
    await expect(editor).toBeVisible();
    await expect(editor.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await editor.getByLabel("Minimum score (0-100)").fill("85");
    await editor.getByLabel("Why (kept in the change history)").fill("fewer, cleaner setups");
    await shot(page, "strategy-edit-popup");
    await editor.getByRole("button", { name: "Save changes" }).click();
    await expect(editor).toHaveCount(0);
    expect(calls[0].method).toBe("PUT");
    expect(calls[0].url).toContain("/strategy-builder/strategies/orb-default");
    expect(calls[0].body).toMatchObject({ reason: "fewer, cleaner setups", confirm_live: false, draft: { minimum_score: 85, enabled: true, live_orders: false } });
  });

  test("editing a live strategy needs a reason and a real-money tick", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockModes(page);
    const calls = await mockSave(page);
    await page.route("**/api/v1/settings/strategies", async (route) => {
      await route.fulfill({ json: [{ ...MOCK_STRATEGIES[0], live_orders: true }] });
    });
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "Edit ORB Retest — Default" }).click();
    const editor = page.getByTestId("strategy-editor");
    await expect(editor.getByTestId("live-edit-warning")).toContainText("real money");
    await editor.getByLabel("Minimum score (0-100)").fill("92");
    const save = editor.getByRole("button", { name: "Save live strategy" });
    await expect(save).toBeDisabled();
    await editor.getByLabel(/Why/).fill("one change: stricter score");
    await expect(save).toBeDisabled();
    await editor.getByLabel("I understand this changes a strategy that trades real money.").check();
    await shot(page, "strategy-edit-live");
    await save.click();
    await expect.poll(() => calls.length).toBe(1);
    expect(calls[0].body).toMatchObject({ confirm_live: true, reason: "one change: stricter score", draft: { minimum_score: 92 } });
  });

  test("a mode change is confirmed in a popup in front of the table", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockModes(page);
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByTestId("mode-row-intraday-orb-default").getByRole("button", { name: "Off", exact: true }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();
    await expect(dialog).toHaveAttribute("aria-modal", "true");
    await shot(page, "mode-popup");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  });

  test("only an Off strategy offers Delete, and it asks in a popup", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockModes(page);
    const calls = await mockSave(page);
    await page.route("**/api/v1/settings/strategies", async (route) => {
      await route.fulfill({ json: [MOCK_STRATEGIES[0], { ...MOCK_STRATEGIES[0], id: "old", name: "Old draft", enabled: false, live_orders: false }] });
    });
    await page.goto("/");
    await go(page, "Strategies");
    await expect(page.getByRole("button", { name: "Delete ORB Retest — Default" })).toHaveCount(0);
    await page.getByRole("button", { name: "Delete Old draft" }).click();
    const confirm = page.getByTestId("delete-confirm");
    await expect(confirm).toContainText("kept");
    await confirm.getByRole("button", { name: "Yes, delete it" }).click();
    await expect.poll(() => calls.length).toBe(1);
    expect(calls[0]).toMatchObject({ method: "DELETE" });
    expect(calls[0].url).toContain("/strategy-builder/strategies/old");
  });

  test("New strategy opens the builder", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await go(page, "Strategies");
    await page.getByRole("button", { name: "New strategy" }).click();
    await expect(page.getByRole("tab", { name: "Builder" })).toHaveAttribute("aria-selected", "true");
  });
});


// --- Strategies > Subscriptions ---------------------------------------------------------

test.describe("Subscriptions", () => {
  const VIEW = {
    source: "server file",
    benchmark: "NSE_INDEX|Nifty 50",
    benchmark_name: "NIFTY 50",
    benchmarks: [{ key: "NSE_INDEX|Nifty 50", name: "NIFTY 50" }, { key: "NSE_INDEX|Nifty Bank", name: "NIFTY BANK" }],
    shares: [
      { instrument_key: "NSE_EQ|INE062A01020", symbol: "SBIN", name: "State Bank of India", in_nifty200: true, index: "NIFTY 50", known: true, sector: "BANK" },
      { instrument_key: "NSE_EQ|INE467B01029", symbol: "TCS", name: "Tata Consultancy Services Ltd.", in_nifty200: true, known: true, sector: "IT" },
    ],
    applies: "A change saved now applies from the next trading day; today's scan keeps the list it started with.",
    max_shares: 100,
    updated_at: null,
    refresh: { automatic: true, as_of: "2026-12-16", short_history: [] },
  };

  async function mockWatchlist(page: Page, extra: Record<string, unknown> = {}) {
    const saved: Record<string, unknown>[] = [];
    const view = { ...VIEW, ...extra };
    await page.route("**/api/v1/watchlist", async (route) => {
      if (route.request().method() === "PUT") {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        saved.push(body);
        await route.fulfill({ json: { ...view, source: "screen" } });
      } else {
        await route.fulfill({ json: view });
      }
    });
    await page.route("**/api/v1/watchlist/search*", async (route) => {
      await route.fulfill({
        json: [
          { instrument_key: "NSE_EQ|INE742F01042", symbol: "ADANIPORTS", name: "Adani Ports and Special Economic Zone Ltd.", in_nifty200: true, source: "NIFTY 200 file", sector: "ADANI" },
          { instrument_key: "NSE_EQ|INE423A01024", symbol: "ADANIENT", name: "Adani Enterprises Ltd.", in_nifty200: true, source: "NIFTY 200 file", sector: "ADANI" },
        ],
      });
    });
    return saved;
  }

  test("a share is found by symbol, confirmed by its full company name, and saved with the removal", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const saved = await mockWatchlist(page);
    await page.goto("/");
    await go(page, "Scanner & Universe", "Watchlist");
    await expect(page.getByTestId("share-SBIN")).toContainText("State Bank of India");
    await expect(page.getByTestId("share-SBIN")).toContainText("NIFTY 50");
    await expect(page.getByTestId("share-TCS")).toContainText("Outside the top 750");
    await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();

    await page.getByLabel("Add a share").fill("ADANIPORTS");
    await page.getByTestId("search-results").getByRole("button", { name: /ADANIPORTS/ }).click();
    const add = page.getByTestId("add-confirm");
    await expect(add.getByTestId("add-confirm-name")).toHaveText("Adani Ports and Special Economic Zone Ltd.");
    await shot(page, "subscriptions-add-confirm");
    await add.getByRole("button", { name: "Yes, add ADANIPORTS" }).click();
    await expect(page.getByTestId("share-ADANIPORTS")).toContainText("New");

    await page.getByRole("button", { name: "Remove TCS" }).click();
    await expect(page.getByTestId("share-TCS")).toContainText("Removing");
    await page.getByRole("button", { name: "Save changes" }).click();

    const confirm = page.getByTestId("save-confirm");
    await expect(confirm).toContainText("+ ADANIPORTS — Adani Ports and Special Economic Zone Ltd.");
    await expect(confirm).toContainText("− TCS — Tata Consultancy Services Ltd.");
    await expect(confirm).toContainText("real money");
    const yes = confirm.getByRole("button", { name: "Yes, save the watchlist" });
    await expect(yes).toBeDisabled();
    await confirm.getByLabel("Why (kept in the audit log)").fill("add ports, drop TCS");
    await confirm.getByLabel(/I have checked the company names/).check();
    await shot(page, "subscriptions-save-confirm");
    await yes.click();
    await expect.poll(() => saved.length).toBe(1);
    expect(saved[0]).toEqual({
      instruments: ["NSE_EQ|INE062A01020", "NSE_EQ|INE742F01042"],
      benchmark: "NSE_INDEX|Nifty 50",
      reason: "add ports, drop TCS",
      confirm: true,
      // No live list was ever set here, so the screen sends null: the server keeps the previous list.
      live_instruments: null,
      live_all: false,
    });
  });

  test("every share is made live with one button, after the confirmation says so", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const saved = await mockWatchlist(page, { live_instruments: [VIEW.shares[0].instrument_key], live_max_shares: 600, live_ranked_to: 33 });
    await page.goto("/");
    await go(page, "Scanner & Universe", "Watchlist");
    await expect(page.getByTestId("live-ranking-note")).toContainText("only the 33 best-ranked");
    await expect(page.getByLabel("Live-eligible TCS")).not.toBeChecked();
    await page.getByRole("button", { name: "Make every share live" }).click();
    await expect(page.getByLabel("Live-eligible TCS")).toBeChecked();
    await page.getByRole("button", { name: "Save changes" }).click();
    const confirm = page.getByTestId("save-confirm");
    await expect(confirm).toContainText("Live shares: 1 → every share (2), and each one a refresh brings in");
    await expect(confirm).toContainText("any share on this list with real money");
    await shot(page, "subscriptions-every-share-live");
    await confirm.getByLabel("Why (kept in the audit log)").fill("same shares as paper");
    await confirm.getByLabel(/I have checked the company names/).check();
    await confirm.getByRole("button", { name: "Yes, save the watchlist" }).click();
    await expect.poll(() => saved.length).toBe(1);
    expect(saved[0]).toMatchObject({ live_instruments: null, live_all: true });
  });

  test("unticking one share, or clearing them all, ends every-share-live", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const saved = await mockWatchlist(page, { live_all: true, live_instruments: null });
    await page.goto("/");
    await go(page, "Scanner & Universe", "Watchlist");
    await expect(page.getByTestId("watchlist-refresh")).toContainText("new shares go to live strategies too");
    await page.getByRole("button", { name: "Clear all Live ticks" }).click();
    await expect(page.getByLabel("Live-eligible SBIN")).not.toBeChecked();
    await page.getByRole("button", { name: "Discard changes" }).click();
    await page.getByLabel("Live-eligible TCS").click();
    await page.getByRole("button", { name: "Save changes" }).click();
    const confirm = page.getByTestId("save-confirm");
    await expect(confirm).toContainText("Live shares: 2 → 1");
    await confirm.getByLabel("Why (kept in the audit log)").fill("SBIN only");
    await confirm.getByLabel(/I have checked the company names/).check();
    await confirm.getByRole("button", { name: "Yes, save the watchlist" }).click();
    await expect.poll(() => saved.length).toBe(1);
    expect(saved[0]).toMatchObject({ live_instruments: ["NSE_EQ|INE062A01020"], live_all: false });
  });

  test("a refresh shows what comes in and goes out, and saves only after a yes", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockWatchlist(page);
    const calls: { url: string; body: unknown }[] = [];
    await page.route("**/api/v1/watchlist/refresh/preview", async (route) => {
      await route.fulfill({
        json: {
          as_of: "2026-12-24",
          count: 2,
          added: [{ instrument_key: "NSE_EQ|INE927D01051", symbol: "JBMA", name: "JBM Auto Ltd.", in_nifty200: false, known: true, sector: "AUTO" }],
          removed: [VIEW.shares[1]],
        },
      });
    });
    await page.route(/\/api\/v1\/watchlist\/refresh(\/automatic)?$/, async (route) => {
      calls.push({ url: route.request().url(), body: route.request().postDataJSON() });
      await route.fulfill({ json: { ...VIEW, source: "screen", refresh: { automatic: false, as_of: "2026-12-24", short_history: ["JBMA"] } } });
    });
    await page.goto("/");
    await go(page, "Scanner & Universe", "Watchlist");
    const panel = page.getByTestId("watchlist-refresh");
    await expect(panel).toContainText("Ranked to 2026-12-16");
    await panel.getByRole("button", { name: "Refresh the top 500 from NSE" }).click();
    const confirm = page.getByTestId("refresh-confirm");
    await expect(confirm).toContainText("JBMA");
    await expect(confirm).toContainText("TCS");
    expect(calls).toHaveLength(0);
    await shot(page, "watchlist-refresh-confirm");
    await confirm.getByRole("button", { name: "Yes, refresh the watchlist" }).click();
    await expect(panel).toContainText("Ranked to 2026-12-24");
    await expect(panel).toContainText("Not enough past volume yet");
    expect(calls[0].body).toMatchObject({ as_of: "2026-12-24", confirm: true });
    await panel.getByLabel("Refresh by itself on trading days at 6:45 PM").click();
    await expect.poll(() => calls.length).toBe(2);
    expect(calls[1].body).toEqual({ enabled: true });
  });

  test("a share already listed cannot be added twice, and a viewer cannot change anything", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await mockWatchlist(page);
    await page.goto("/");
    await go(page, "Scanner & Universe", "Watchlist");
    await expect(page.getByTestId("share-SBIN")).toBeVisible();
    await expect(page.getByLabel("Add a share")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Remove SBIN" })).toHaveCount(0);
    await expect(page.getByLabel("Benchmark index")).toBeDisabled();
  });

  test("changing the benchmark warns about the live strategy and is listed in the confirmation", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockWatchlist(page);
    await page.goto("/");
    await go(page, "Scanner & Universe", "Watchlist");
    await page.getByLabel("Benchmark index").selectOption("NSE_INDEX|Nifty Bank");
    await expect(page.getByText(/changes what every strategy that checks the market/)).toBeVisible();
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByTestId("save-confirm")).toContainText("Benchmark: NIFTY 50 → NIFTY BANK");
  });
});

// --- Themes -------------------------------------------------------------------

/** WCAG relative luminance of a computed `rgb(...)` colour. */
function luminance(css: string): number {
  const [r, g, b] = (css.match(/[\d.]+/g) ?? ["0", "0", "0"]).slice(0, 3).map((part) => {
    const c = Number(part) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

const THEME_SCREENS: [string, string | undefined][] = [
  ["Dashboard", undefined],
  ["Orders & Positions", undefined],
  ["Scanner & Universe", "Scanner"],
  ["Scanner & Universe", "Signals"],
  ["Scanner & Universe", "Market"],
  ["Reports", undefined],
  ["Settings", "General"],
  ["Settings", "Intraday trading"],
  ["Settings", "Swing trading"],
  ["Settings", "Connections"],
];

const PHONE_SCREENS = [
  "dashboard", "intraday", "portfolio/overview", "portfolio/report", "portfolio/books", "portfolio/live", "portfolio/settings",
  "strategies/control", "strategies/builder", "scanner/scanner", "scanner/watchlist", "scanner/universe", "scanner/signals", "scanner/market",
  "orders/orders", "orders/positions", "history/trades", "reports/calendar", "reports/strategies", "reports/quality", "risk",
  "research/studies", "research/data", "swing/portfolio", "swing/plan", "swing/live", "swing/history", "swing/backtest",
  "settings/setup", "settings/general", "settings/intraday", "settings/connections", "settings/charges", "settings/users",
  "manual/today", "manual/ideas", "manual/watchlist", "manual/holdings", "manual/orders", "manual/scorecard", "manual/data", "manual/settings",
  "diagnostics", "system", "audit",
];

for (const theme of ["light", "dark"] as const) {
  test.describe(`Theme: ${theme}`, () => {
    test("secondary text and headings read against their panel", async ({ page }) => {
      await page.addInitScript((value) => window.localStorage.setItem("sidra-theme", value), theme);
      await setupMockRoutes(page, "ADMIN");
      await mockDesks(page, { intraday: true, swing: true });
      await page.goto("/");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      for (const [workspace, tab] of THEME_SCREENS) {
        await go(page, workspace, tab);
        await shot(page, `theme-${theme}-${workspace}-${tab ?? "main"}`.toLowerCase().replace(/[^a-z0-9-]+/g, "-"));
      }
      // Every grey a screen uses for secondary text, measured against the page:
      // dark ink on the Day theme, light ink on the Night theme.
      const tones = await page.evaluate(() => {
        const out: Record<string, string> = {};
        for (const cls of ["text-white", "text-slate-200", "text-slate-400", "text-slate-500", "text-emerald-300", "text-amber-300"]) {
          const el = document.createElement("span");
          el.className = cls;
          document.body.appendChild(el);
          out[cls] = getComputedStyle(el).color;
          el.remove();
        }
        out.panel = getComputedStyle(document.querySelector(".panel") as Element).backgroundColor;
        return out;
      });
      for (const [cls, colour] of Object.entries(tones)) {
        if (cls === "panel") continue;
        const l = luminance(colour);
        if (theme === "light") expect(l, `${cls} is dark enough on white`).toBeLessThan(0.2);
        else expect(l, `${cls} is light enough on the night desk`).toBeGreaterThan(0.15);
      }
      // A `dark:` tone follows the app's switch, not the operating system's.
      await page.emulateMedia({ colorScheme: theme === "light" ? "dark" : "light" });
      const probe = await page.evaluate(() => {
        const el = document.createElement("span");
        el.className = "text-slate-900 dark:text-white";
        document.body.appendChild(el);
        const colour = getComputedStyle(el).color;
        el.remove();
        return colour;
      });
      if (theme === "light") expect(luminance(probe)).toBeLessThan(0.05);
      else expect(luminance(probe)).toBeGreaterThan(0.9);
    });
  });
}

test("with nothing chosen the app opens in the milk theme, whatever the operating system prefers", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await setupMockRoutes(page, "ADMIN");
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(page.getByLabel("Theme")).toHaveValue("light");
});

/** Texts that run past the right edge where nothing can be scrolled to reach them. */
const cutOff = (page: Page) =>
  page.evaluate(() => {
    const scrolls = (el: Element | null): boolean => Boolean(el) && (["auto", "scroll"].includes(getComputedStyle(el as Element).overflowX) || scrolls((el as Element).parentElement));
    return Array.from(document.querySelectorAll("main *"))
      .filter((el) => !el.children.length && el.textContent?.trim() && el.getBoundingClientRect().right > window.innerWidth + 1 && el.getBoundingClientRect().width > 1 && getComputedStyle(el.closest("thead") ?? el).clipPath === "none" && !scrolls(el))
      .map((el) => (el.textContent ?? "").trim().slice(0, 60));
  });

test.describe("On a tablet", () => {
  test.use({ viewport: { width: 820, height: 1180 } });

  test("no screen slides sideways or is cut off", async ({ page }) => {
    test.setTimeout(120_000);
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    await mockSwingTools(page);
    await mockStage3cPortfolio(page);
    await mockManual(page);
    for (const address of PHONE_SCREENS) {
      await page.goto(`/#${address}`);
      await page.reload();
      await expect(page.locator("main h1")).toBeVisible();
      await page.waitForTimeout(400);
      await shot(page, `tablet-${address.replace("/", "-")}`);
      const [content, screen] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
      expect.soft(content, `${address} fits the screen`).toBeLessThanOrEqual(screen);
      expect.soft(await cutOff(page), `${address} is cut off at the edge`).toEqual([]);
    }
  });
});

test.describe("On a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("no screen slides sideways", async ({ page }) => {
    test.setTimeout(120_000);
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await mockSwing(page);
    await mockSwingTools(page);
    await mockStage3cPortfolio(page);
    await mockManual(page);
    for (const address of PHONE_SCREENS) {
      await page.goto(`/#${address}`);
      await page.reload();
      await expect(page.locator("main h1")).toBeVisible();
      await page.waitForTimeout(400);
      await shot(page, `phone-${address.replace("/", "-")}`);
      const [content, screen] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
      expect(content, `${address} fits the screen`).toBeLessThanOrEqual(screen);
      expect.soft(await cutOff(page), `${address} is cut off at the edge`).toEqual([]);
    }
  });

  test("the footer holds the desks, and More the rest", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    const footer = page.getByTestId("mobile-nav");
    await expect(footer.getByRole("button")).toHaveText(["Home", "Intraday", "Swing", "Portfolio", "Manual", "More"]);
    await footer.getByRole("button", { name: "Swing" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Swing" })).toBeVisible();
    await expect(footer.getByRole("button", { name: "Swing" })).toHaveAttribute("aria-current", "page");
    await footer.getByRole("button", { name: "More" }).click();
    const more = page.getByRole("dialog", { name: "More" });
    await shot(page, "phone-more");
    await more.getByRole("button", { name: "Settings" }).click();
    await expect(more).toHaveCount(0);
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    // The page can be scrolled until its end is clear of the footer.
    const clear = await page.evaluate(() => parseFloat(getComputedStyle(document.querySelector(".page-body") as Element).paddingBottom) >= (document.querySelector(".mobile-nav") as HTMLElement).offsetHeight);
    expect(clear).toBe(true);
  });

  test("a table is a stack of cards that name every value", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/#history/trades");
    const cell = page.locator("main table td[data-label]:not(:first-child)").first();
    await expect(cell).toBeVisible();
    const shown = await cell.evaluate((el) => ({
      display: getComputedStyle(el).display,
      label: getComputedStyle(el, "::before").content,
      name: el.getAttribute("data-label"),
    }));
    expect(shown.display).toBe("flow-root");
    expect(shown.label).toBe(`"${shown.name}"`);
  });
});

// --- Research Lab (Phase 5) ------------------------------------------------------------

const RESEARCH_EXPERIMENT = {
  id: "exp-1",
  hypothesis_id: "hyp-1",
  name: "RS Pullback 2022-26 walk-forward",
  dataset_id: "ds-1",
  instruments: ["NSE_EQ|INE002A01018", "NSE_EQ|INE009A01021"],
  strategy: { id: "rs-pullback-default", name: "RS Pullback", strategy_type: "rs-pullback-v1" },
  parameter_grid: { minimum_score: [65, 71, 77] },
  variants: 3,
  selection_start: "2022-01-03",
  selection_end: "2025-06-30",
  holdout_start: "2025-07-01",
  holdout_end: "2026-11-26",
  train_sessions: 60,
  test_sessions: 20,
  success_mean_r: 0.1,
  status: "SELECTED",
  chosen_index: 1,
  chosen_parameters: { minimum_score: 71 },
  holdout_used: false,
  verdict: null,
  registered_at: "2026-11-28T10:00:00Z",
  created_at: "2026-11-28T09:00:00Z",
};

async function mockResearch(page: Page, holdoutBodies: unknown[]) {
  await page.route("**/api/v1/research/worker", (route: Route) =>
    route.fulfill({ json: { status: "healthy", detail: "research worker is running.", last_seen: null, research_window_open: true, window_detail: "Outside market hours.", queued: 0, running: 0, worker_commit: "3bfba5c013e0", api_commit: "3bfba5c013e0aa", same_code: true } }),
  );
  await page.route("**/api/v1/research/datasets", (route: Route) =>
    route.fulfill({ json: [{ id: "ds-1", name: "nifty200-1m-2022", status: "COMPLETE", timeframe: "1minute", source: "upstox-public-v3", price_adjustment: "ADJUSTED_BY_PROVIDER", start_date: "2022-01-01", end_date: "2026-11-26", instrument_count: 201, row_count: 90000000, content_sha256: "a".repeat(64), sessions: 1215, complete_instrument_sessions: 240000, instrument_sessions: 244215, created_at: "2026-11-28T00:00:00Z", finalized_at: "2026-11-28T02:00:00Z" }] }),
  );
  await page.route("**/api/v1/research/hypotheses", (route: Route) =>
    route.fulfill({ json: [{ id: "hyp-1", title: "RS Pullback has an edge", statement: "The live strategy makes money after costs.", rationale: null, status: "OPEN", created_at: "2026-11-28T09:00:00Z" }] }),
  );
  await page.route("**/api/v1/research/experiments", (route: Route) => route.fulfill({ json: [RESEARCH_EXPERIMENT] }));
  await page.route("**/api/v1/research/experiments/exp-1", (route: Route) =>
    route.fulfill({
      json: {
        ...RESEARCH_EXPERIMENT,
        results: [{
          kind: "SELECTION", code_fingerprint: "b".repeat(64), dataset_sha256: "a".repeat(64), created_at: "2026-11-28T11:00:00Z",
          summary: {
            selection_sessions: 860, variants_tested: 3, dataset: { name: "nifty200-1m-2022" },
            walk_forward: {
              stitched: { trades: 410, mean_r: -0.03, t_stat: -0.6, win_rate: 0.39, ci95_mean_r: [-0.12, 0.06] },
              deflated_sharpe: { sharpe: -0.02, threshold: 0.07, dsr: 0.04, trials: 3 },
              cost_sensitivity: { x1: -0.03, x1_5: -0.08, x2: -0.13 },
              regimes: { UP: { trades: 200, mean_r: 0.01, ci95_mean_r: [-0.1, 0.12] } },
              folds: [{ train: ["2022-01-03", "2022-03-31"], test: ["2022-04-01", "2022-04-29"], chosen_index: 1, out_of_sample: { trades: 9, average_realized_r: -0.2 } }],
            },
          },
        }],
      },
    }),
  );
  await page.route("**/api/v1/research/experiments/exp-1/holdout", async (route: Route) => {
    holdoutBodies.push(route.request().postDataJSON());
    await route.fulfill({ json: { ...RESEARCH_EXPERIMENT, status: "HOLDOUT_QUEUED" } });
  });
  await page.route("**/api/v1/research/jobs", (route: Route) =>
    route.fulfill({ json: [{ id: "job-12345678", job_type: "experiment_selection", status: "SUCCEEDED", attempts: 1, max_attempts: 2, cancel_requested: false, result: { status: "SELECTED" }, failure_detail: null, worker_id: "research:w", created_at: "2026-11-28T10:00:00Z", started_at: null, heartbeat_at: null, finished_at: "2026-11-28T11:00:00Z" }] }),
  );
}

test.describe("Research Lab", () => {
  test("shows datasets, a pre-registered experiment, and scores the holdout only after confirming", async ({ page }) => {
    const holdoutBodies: unknown[] = [];
    await setupMockRoutes(page, "ADMIN");
    await mockResearch(page, holdoutBodies);
    await page.goto("/");
    await go(page, "Research Lab");
    await expect(page.getByText("How an experiment decides")).toBeVisible();
    await expect(page.getByTestId("worker-code")).toHaveText("Same code as the NAS (3bfba5c).");

    await page.getByRole("tab", { name: "Data & jobs", exact: true }).click();
    await expect(page.getByText("nifty200-1m-2022")).toBeVisible();
    await expect(page.getByText("aaaaaaaaaaaaaaaa")).toBeVisible();

    await page.getByRole("tab", { name: "Experiments", exact: true }).click();
    await expect(page.getByText("Selection: walk-forward, out of sample")).toBeVisible();
    await expect(page.getByText("-0.120 … 0.060")).toBeVisible();
    await expect(page.getByText("4.0%")).toBeVisible();
    // Nothing here can change a strategy.
    await expect(page.getByRole("button", { name: /promote/i })).toHaveCount(0);

    await page.getByRole("button", { name: "Score the holdout" }).click();
    await expect(page.getByText("can be scored", { exact: false })).toBeVisible();
    expect(holdoutBodies).toHaveLength(0);
    await page.getByRole("button", { name: "Score it once" }).click();
    await expect.poll(() => holdoutBodies.length).toBe(1);
    expect(holdoutBodies[0]).toEqual({ confirm_single_use: true });

    await page.getByRole("tab", { name: "Data & jobs", exact: true }).click();
    await expect(page.getByText("Experiment Selection")).toBeVisible();
  });
});

test.describe("Research Lab studies", () => {
  test("lists every study with its verdict, filters by verdict, and opens the detail", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockResearch(page, []);
    const study = (id: string, title: string, verdict: string, holdout: string, source = "script") => ({
      id, title, decided_on: "2026-12-04", desk: "intraday", question: `Does ${title} work after costs?`, data: "Top-500 5-minute",
      result: `${title} result text.`, verdict, holdout, lesson: `${title} lesson.`, docs: [{ label: "Results", path: `docs/research/${id}.md` }], source,
    });
    await page.route("**/api/v1/research/studies", (route: Route) =>
      route.fulfill({ json: [
        study("gap-fade-2026-12-04", "Gap-up fade", "FAIL", "sealed"),
        study("results-day-orb-2026-12-01", "Results-day ORB", "CONSISTENT", "spent"),
        study("lab-exp-1", "rs-pullback-watchlist33-v1", "OPEN", "sealed", "app"),
      ] }),
    );
    await page.goto("/");
    await go(page, "Research Lab");
    await page.getByRole("tab", { name: "Studies", exact: true }).click();
    await expect(page.getByTestId("studies-list").getByRole("article")).toHaveCount(3);
    await expect(page.getByTestId("study-lab-exp-1")).toContainText("Lab experiment");
    await page.getByLabel("Verdict").selectOption("FAIL");
    await expect(page.getByTestId("studies-list").getByRole("article")).toHaveCount(1);
    await page.getByRole("button", { name: /Gap-up fade/ }).click();
    await expect(page.getByTestId("study-gap-fade-2026-12-04")).toContainText("Holdout sealed (usable once)");
    await expect(page.getByTestId("study-gap-fade-2026-12-04")).toContainText("docs/research/gap-fade-2026-12-04.md");
    await page.getByLabel("Verdict").selectOption("all");
    await page.getByTestId("studies-search").fill("results-day");
    await expect(page.getByTestId("studies-list").getByRole("article")).toHaveCount(1);
  });
});

// --- Day type (advisory) --------------------------------------------------------

test("Market page shows today's advisory day type and why", async ({ page }) => {
  await setupMockRoutes(page, "ADMIN");
  await page.route("**/api/v1/market-data/day-type", async (route: Route) => {
    await route.fulfill({
      json: {
        available: true,
        advisory: true,
        day_type: "TREND_DOWN",
        allowed_sides: ["SHORT"],
        reasons: ["NIFTY is below its opening range", "Move efficiency 0.41 (directional, trend needs 0.25)"],
        metrics: { gap_percent: -0.42, move_percent: -0.85, efficiency: 0.41, opening_range_atr: 0.38, breadth_ratio: 0.27 },
        version: "day-type-v1",
        session_date: "2026-11-30",
        computed_at: "2026-11-30T05:00:00Z",
        changes: [
          { at: "2026-11-30T04:01:00Z", from: null, to: "RANGE" },
          { at: "2026-11-30T04:40:00Z", from: "RANGE", to: "TREND_DOWN" },
        ],
      },
    });
  });
  await page.goto("/");
  await go(page, "Scanner & Universe", "Market");
  await expect(page.getByText("Trend down", { exact: true })).toBeVisible();
  await expect(page.getByText("Short setups only")).toBeVisible();
  await expect(page.getByText("Advisory only · no trade reads this")).toBeVisible();
  await expect(page.getByText("NIFTY is below its opening range")).toBeVisible();
});

test.describe("Research Lab dataset builds", () => {
  test("an admin queues a dataset build and resumes an unfinished one", async ({ page }) => {
    const builds: unknown[] = [];
    const resumes: string[] = [];
    await setupMockRoutes(page, "ADMIN");
    await mockResearch(page, []);
    await page.route("**/api/v1/research/datasets", (route: Route) => {
      if (route.request().method() === "POST") {
        builds.push(route.request().postDataJSON());
        return route.fulfill({ status: 202, json: { id: "job-9", job_type: "backfill", status: "QUEUED" } });
      }
      return route.fulfill({ json: [{ id: "ds-2", name: "nifty200-1m-2022", status: "BUILDING", timeframe: "1minute", source: "upstox-public-v3", price_adjustment: "ADJUSTED_BY_PROVIDER", start_date: "2022-01-01", end_date: "2026-11-26", instrument_count: 0, row_count: 0, content_sha256: null, sessions: 0, complete_instrument_sessions: 0, instrument_sessions: 0, created_at: "2026-11-27T19:23:53Z", finalized_at: null, build: { job_id: "job-1", status: "CANCELLED", files: 373, files_expected: 11799, stopped_early: null, failure_detail: "Cancelled while running", queued_at: "2026-11-27T19:23:49Z", finished_at: null } }] });
    });
    await page.route("**/api/v1/research/datasets/ds-2/resume", (route: Route) => {
      resumes.push("ds-2");
      return route.fulfill({ status: 202, json: { id: "job-10", job_type: "backfill", status: "QUEUED" } });
    });
    await page.goto("/");
    await go(page, "Research Lab");
    await page.getByRole("tab", { name: "Data & jobs", exact: true }).click();

    await expect(page.getByTestId("dataset-build-nifty200-1m-2022")).toContainText("373 of 11,799 files");
    await expect(page.getByTestId("dataset-build-nifty200-1m-2022")).toContainText("Cancelled while running");
    await page.getByTestId("resume-nifty200-1m-2022").click();
    await expect.poll(() => resumes.length).toBe(1);

    const queue = page.getByRole("button", { name: "Queue build" });
    await expect(queue).toBeDisabled();
    await page.getByTestId("dataset-name").fill("nifty200-5m-2022");
    await queue.click();
    await expect.poll(() => builds.length).toBe(1);
    expect(builds[0]).toMatchObject({ name: "nifty200-5m-2022", universe: "nifty200", timeframe: "5minute", start: "2022-01-01" });
  });
});

test.describe("Backtesting queue", () => {
  test("a backtest and a sweep queue at once and the screen follows the jobs", async ({ page }) => {
    const queued: { path: string; body: unknown }[] = [];
    let jobs: Record<string, unknown>[] = [{ id: "job-a", job_type: "backtest", status: "QUEUED", attempts: 0, max_attempts: 2, cancel_requested: false, result: null, failure_detail: null, worker_id: null, created_at: "2026-12-04T12:00:00Z", started_at: null, heartbeat_at: null, finished_at: null }];
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/research/jobs", (route: Route) => route.fulfill({ json: jobs }));
    for (const path of ["**/api/v1/backtests/run/queue", "**/api/v1/backtests/sweeps/queue"]) {
      await page.route(path, (route: Route) => {
        queued.push({ path: route.request().url(), body: route.request().postDataJSON() });
        return route.fulfill({ status: 202, json: { job_id: "job-b", job_type: path.includes("sweeps") ? "sweep" : "backtest", status: "QUEUED", research_window_open: true, detail: "Queued; the research worker starts it shortly." } });
      });
    }
    await page.goto("/");
    await go(page, "Research Lab", "Backtesting");

    await expect(page.getByTestId("backtest-job-job-a")).toContainText("Waiting for the research worker");
    await page.getByLabel("Backtest instruments").fill("NSE_EQ|INE002A01018");
    await page.getByTestId("run-backtest-btn").click();
    await expect.poll(() => queued.length).toBe(1);
    expect(queued[0].path).toContain("/backtests/run/queue");
    await expect(page.getByTestId("run-backtest-btn")).toBeEnabled();

    jobs = [{ ...jobs[0], status: "FAILED", failure_detail: "No stored candles for that range." }];
    await page.getByRole("button", { name: "Refresh" }).first().click();
    await page.getByPlaceholder("NSE_EQ|INE002A01018, NSE_EQ|INE467B01029").nth(1).fill("NSE_EQ|INE002A01018");
    await page.getByRole("button", { name: "Run sweep" }).click();
    await expect.poll(() => queued.length).toBe(2);
    expect(queued[1].path).toContain("/backtests/sweeps/queue");
    await expect(page.getByTestId("backtest-job-job-a")).toContainText("No stored candles for that range.");
  });
});

test.describe("Menu after the 4 Dec tidy", () => {
  test("desks are named for what they do and Backtesting lives in the Research Lab", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: true, swing: true });
    await page.goto("/");
    await expect(page.getByRole("button", { name: "Backtesting", exact: true })).toHaveCount(0);
    await go(page, "Research Lab", "Backtesting");
    await expect(page.getByRole("heading", { name: "Backtesting lab", exact: true })).toBeVisible();
  });
});

test.describe("Stage 3A UI bug fixes & live safety UI", () => {
  test("Emergency stop uses confirmation modal, History defaults away from blended All, header reflects LIVE LOCKED, and Money stays colored in tables", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/safety/status", async (route: Route) => {
      await route.fulfill({
        json: {
          ...MOCK_SAFETY,
          application_mode: "LIVE",
          live_trading_enabled: true,
          live_execution_available: false,
        },
      });
    });
    const stops: unknown[] = [];
    await page.route("**/api/v1/safety/emergency-stop", async (route: Route) => {
      stops.push(route.request().postDataJSON());
      await route.fulfill({ json: { ...MOCK_SAFETY, emergency_stop_active: true, emergency_stop_reason: "Test halt" } });
    });

    let unresolvedRows = [
      {
        id: "u1",
        client_order_id: "sidra-unknown-1",
        trading_symbol: "INFY",
        transaction_type: "BUY",
        quantity: 10,
        status: "NEEDS_REVIEW",
        resolution_attempts: 3,
        resolution_detail: "Not found during auto-recovery",
        created_at: new Date().toISOString(),
      },
    ];
    await page.route("**/api/v1/live-shadow/submissions/unresolved", async (route: Route) => {
      await route.fulfill({ json: unresolvedRows });
    });
    const clears: unknown[] = [];
    await page.route("**/api/v1/live-shadow/submissions/sidra-unknown-1/clear", async (route: Route) => {
      clears.push(route.request().postDataJSON());
      unresolvedRows = [];
      await route.fulfill({
        json: {
          id: "u1",
          client_order_id: "sidra-unknown-1",
          trading_symbol: "INFY",
          transaction_type: "BUY",
          quantity: 10,
          status: "RESOLVED_NOT_PLACED",
          resolution_attempts: 3,
          resolution_detail: "Cleared",
          created_at: new Date().toISOString(),
        },
      });
    });

    await page.goto("/");
    await expect(page.getByText("LIVE LOCKED")).toBeVisible();

    await go(page, "History");
    await expect(page.getByRole("button", { name: "All", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Live", exact: true })).toHaveAttribute("aria-pressed", "true");
    const profitColor = await page.locator(".terminal-table td .money-figure").first().evaluate((el) => getComputedStyle(el).color);
    expect(profitColor).not.toBe("rgb(139, 149, 168)");

    await go(page, "Risk");
    await expect(page.getByTestId("unresolved-submissions-panel")).toContainText("sidra-unknown-1");
    await page.getByRole("button", { name: "Manual clear…" }).click();
    const clearModal = page.getByRole("dialog", { name: /Clear INFY/i });
    await expect(clearModal).toBeVisible();
    await clearModal.getByPlaceholder("NOT_AT_BROKER").fill("NOT_AT_BROKER");
    await clearModal.getByPlaceholder(/Verified in Upstox/i).fill("Confirmed absent in Upstox order book");
    await clearModal.getByRole("button", { name: "Confirm clear" }).click();
    await expect.poll(() => clears.length).toBe(1);

    await page.getByRole("button", { name: "Emergency stop", exact: true }).click();
    const stopModal = page.getByRole("dialog", { name: "Engage emergency stop" });
    await expect(stopModal).toBeVisible();
    await expect(stopModal.getByRole("button", { name: "Confirm emergency stop" })).toBeDisabled();
    await stopModal.getByPlaceholder(/Unexpected slippage/i).fill("Manual test halt");
    await stopModal.getByRole("button", { name: "Confirm emergency stop" }).click();
    await expect.poll(() => stops.length).toBe(1);
  });
});

const STAGE3C_LIVE = {
  settings: { enabled: true, variant: "V3_SHARPE_MOM20", capital: 500000, limit_band_percent: 0.5, mode: "MANUAL", broker: "ZERODHA", monthly_sip: 100000, tax_regime: "NRI_TDS", plan_from_day: 1 },
  book: { started_on: "2025-11-03", contributed: "1300000", cash: "20000", peak_value: "1500000", lots: [] },
  plan: {
    id: "plan-dec",
    created_on: "2026-12-01",
    month: "2026-12",
    variant: "V3_SHARPE_MOM20",
    status: "OPEN",
    lines: [{ n: 1, side: "BUY", token: "T1", symbol: "HDFCBANK", quantity: 10, ref_price: "1000", limit_price: "1005", reason: "top 20", status: "PENDING", filled: 0, average_price: null, detail: "", applied: 0 }],
    warnings: [],
    refused: null,
  },
  today: "2026-12-08",
  disclaimer: "Real money.",
  tax: { tds_estimated: "0", tds_actual: "0", refunds: "0" },
  zerodha: { token_valid_until: null },
  order_text: "BUY HDFCBANK 10 @ 1005",
  variants: [],
};
const curvePoint = (month: string, nav: number, bench: number, dd: number) => ({ month, contributed: 100000, value: nav * 1000, benchmark_value: bench * 1000, nav_index: nav, benchmark_index: bench, drawdown_pct: dd, benchmark_drawdown_pct: 0 });
const STAGE3C_ANALYTICS = {
  today: "2026-12-08",
  variant: "V3_SHARPE_MOM20",
  enabled: true,
  mode: "MANUAL",
  book: { started_on: "2025-11-03", contributed: 1300000, withdrawn: 0, cash: 20000, value: 1452000, gain: 152000, prices_as_of: "2026-12-07", months: {} },
  holdings: [
    { token: "T1", symbol: "HDFCBANK", sector: "BANK", quantity: 400, buy_date: "2025-11-03", buy_price: 1500, cost: 600000, last_close: 1800, value: 720000, pnl: 120000, pnl_pct: 20, weight_pct: 49.6, days_held: 400, term: "LTCG", days_to_ltcg: 0 },
    { token: "T2", symbol: "TRENT", sector: "Other (unmapped)", quantity: 100, buy_date: "2026-10-01", buy_price: 6800, cost: 680000, last_close: 7120, value: 712000, pnl: 32000, pnl_pct: 4.71, weight_pct: 49.03, days_held: 68, term: "STCG", days_to_ltcg: 298 },
  ],
  sectors: [
    { sector: "BANK", value: 720000, weight_pct: 49.59, symbols: ["HDFCBANK"] },
    { sector: "Other (unmapped)", value: 712000, weight_pct: 49.04, symbols: ["TRENT"] },
    { sector: "Cash", value: 20000, weight_pct: 1.38, symbols: [] },
  ],
  ledger: [{ kind: "TAX_REFUND", date: "2026-07-31", amount: "15600", note: "LTCG exemption refund" }],
  rule_curve: {
    source: "Paper book of V3_SHARPE_MOM20: the same rule, filled monthly on paper.",
    points: [curvePoint("2026-09-01", 100, 100, 0), curvePoint("2026-10-01", 94, 98, -6), curvePoint("2026-11-01", 104, 101, 0), curvePoint("2026-12-01", 110, 102, 0)],
    xirr: 0.214,
    benchmark_xirr: 0.112,
    max_drawdown_pct: -6,
  },
};
const STAGE3C_SLEEVES = {
  sleeves: [{ variant: "V3_SHARPE_MOM20", weight: 100 }],
  rebalance_day: 1,
  preset: "V3_100",
  presets: [
    { id: "V3_100", label: "100% V3_SHARPE_MOM20", sleeves: [{ variant: "V3_SHARPE_MOM20", weight: 100 }] },
    { id: "V3_60_V2_40", label: "60% V3_SHARPE_MOM20 + 40% V2_MOMLV20", sleeves: [{ variant: "V3_SHARPE_MOM20", weight: 60 }, { variant: "V2_MOMLV20", weight: 40 }] },
  ],
  targets: [{ symbol: "HDFCBANK", weight_pct: 5, sleeves: ["V3_SHARPE_MOM20"] }],
  as_of: "2026-12-07",
  live_variant: "V3_SHARPE_MOM20",
  applies_to_live: false,
  note: "Planner only. The live desk keeps running the single rule in Live settings (V3_SHARPE_MOM20) and rebalances on the first trading day of the month.",
};

async function mockStage3cPortfolio(page: Page) {
  const puts: Record<string, unknown>[] = [];
  await page.route("**/api/v1/portfolio/live", async (route: Route) => { await route.fulfill({ json: STAGE3C_LIVE }); });
  await page.route("**/api/v1/portfolio/live/analytics", async (route: Route) => { await route.fulfill({ json: STAGE3C_ANALYTICS }); });
  await page.route("**/api/v1/portfolio", async (route: Route) => { await route.fulfill({ json: { settings: { enabled: false, monthly_contribution: 100000, variants: [] }, paper_only: true, books: [], variants: [], disclaimer: "Paper only." } }); });
  await page.route("**/api/v1/portfolio/sleeves", async (route: Route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      puts.push(body);
      await route.fulfill({ json: { ...STAGE3C_SLEEVES, sleeves: body.sleeves, rebalance_day: body.rebalance_day, preset: "V3_60_V2_40" } });
      return;
    }
    await route.fulfill({ json: STAGE3C_SLEEVES });
  });
  return puts;
}

test.describe("Stage 3C flagship dashboard & Monthly portfolio pro", () => {
  test("Home shows each desk on its own card, what needs you, and never adds paper to real money", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockDesks(page, { intraday: false, swing: false });
    await mockSwing(page);
    await mockStage3cPortfolio(page);
    await page.goto("/");
    const desk = (name: string) => page.getByRole("article", { name: `${name} desk` });
    await expect(desk("Intraday")).toContainText("Paper today, after charges");
    await expect(desk("Intraday")).toContainText("+₹110.25");
    await expect(desk("Intraday")).toContainText("+₹685.00");
    await expect(desk("Intraday")).toContainText("Off");
    await expect(desk("Swing")).toContainText("1 of 5");
    await expect(desk("Portfolio")).toContainText("14,52,000");
    await expect(page.getByTestId("needs-you")).toContainText("Portfolio: Place / send on Kite");
    await expect(page.getByTestId("desk-banner")).toContainText("Only the Monthly portfolio desk is on");
    await expect(page.getByTestId("scanner-card")).toHaveCount(0);
    await expect(page.getByTestId("safety-perimeter")).toContainText("Emergency protection");
    await shot(page, "home");
    await page.getByTestId("needs-you").getByRole("button", { name: /Place \/ send/ }).click();
    await expect(page.getByTestId("portfolio-live")).toBeVisible();
    await go(page, "Dashboard");
    await desk("Portfolio").getByRole("button", { name: "Open portfolio" }).click();
    await expect(page.getByTestId("portfolio-overview")).toBeVisible();
  });

  test("Home asks for approval of a live swing plan, and one unread desk does not blank the others", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockStage3cPortfolio(page);
    await page.route("**/api/v1/swing/summary", async (route: Route) => route.fulfill({ status: 500, json: { detail: "no" } }));
    await page.route("**/api/v1/swing/live", async (route: Route) => route.fulfill({ json: { settings: {}, defaults: {}, live_strategies: [], book: null, today: "2027-01-05", plan: { id: "p", created_on: "2027-01-04", for_session: "2027-01-05", status: "PROPOSED", lines: [], refused: [], warnings: [] } } }));
    await page.goto("/");
    await expect(page.getByTestId("needs-you")).toContainText("approve or refuse the live plan");
    await expect(page.getByRole("article", { name: "Swing desk" })).toContainText("Could not be read");
    await expect(page.getByRole("article", { name: "Intraday desk" })).toContainText("+₹110.25");
  });

  test("the portfolio overview shows curves, holdings with tax terms, sectors, ledger and the export", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockStage3cPortfolio(page);
    await page.goto("/");
    await go(page, "Monthly portfolio", "Overview");
    const overview = page.getByTestId("portfolio-overview");
    await expect(overview.getByTestId("growth-chart")).toBeVisible();
    await expect(overview).toContainText("Next plan");
    const holdings = overview.getByTestId("live-holdings");
    await expect(holdings.getByRole("row", { name: /HDFCBANK/ })).toContainText("LTCG");
    await expect(holdings.getByRole("row", { name: /TRENT/ })).toContainText("LTCG in 298d");
    await expect(overview.getByTestId("sector-allocation")).toContainText("BANK");
    await expect(overview.getByTestId("sector-allocation")).toContainText("Cash");
    await expect(overview.getByTestId("execution-stepper")).toBeVisible();
    await shot(page, "portfolio-overview");
    await overview.getByRole("button", { name: "Open reports" }).click();
    const report = page.getByTestId("portfolio-report");
    await expect(report.getByTestId("drawdown-chart")).toBeVisible();
    await expect(report.getByTestId("portfolio-months").getByRole("row")).toHaveCount(5);
    await expect(report.getByTestId("portfolio-ledger")).toContainText("Tax refund");
    await expect(report.getByRole("button", { name: "Export advisor report (PDF)" })).toBeVisible();
    await shot(page, "portfolio-report");
  });

  test("a share bought today is shown at its buying price until the day's close is in", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockStage3cPortfolio(page);
    const bought = { ...STAGE3C_ANALYTICS.holdings[1], token: "T3", symbol: "MAHABANK", quantity: 1, buy_date: "2026-12-08", buy_price: 88.97, cost: 88.97, last_close: 84.37, at_cost: true, value: 88.97, pnl: 0, pnl_pct: 0, weight_pct: 0.1, days_held: 0, days_to_ltcg: 366 };
    await page.route("**/api/v1/portfolio/live/analytics", async (route: Route) => { await route.fulfill({ json: { ...STAGE3C_ANALYTICS, holdings: [...STAGE3C_ANALYTICS.holdings, bought] } }); });
    await page.goto("/");
    await go(page, "Monthly portfolio", "Overview");
    const overview = page.getByTestId("portfolio-overview");
    await expect(overview).toContainText("at the close of 2026-12-07; 1 new share at buying price until the day's close is in");
    const holdings = overview.getByTestId("live-holdings");
    await expect(holdings.getByRole("row", { name: /MAHABANK/ })).toContainText("at buying price");
    await expect(holdings.getByRole("row", { name: /TRENT/ })).not.toContainText("at buying price");
  });

  test("the live desk names its next plan day, and a one-share rehearsal is made and cleared", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockStage3cPortfolio(page);
    const calls: string[] = [];
    // The desk was on for a minute, so an empty, unused book is already there.
    let live: Record<string, unknown> = { ...STAGE3C_LIVE, book: { ...STAGE3C_LIVE.book, lots: [] }, can_rehearse: true, plan: null, next_plan_day: "2027-01-11", calendar_missing_year: 2027 };
    await page.route("**/api/v1/portfolio/live", async (route: Route) => { await route.fulfill({ json: live }); });
    await page.route("**/api/v1/portfolio/live/manual/rehearse", async (route: Route) => {
      calls.push("rehearse");
      const plan = { ...STAGE3C_LIVE.plan, rehearsal: true, status: "CLOSED" };
      live = { ...live, plan, book: { ...STAGE3C_LIVE.book, rehearsal: true, lots: [{ token: "T1", symbol: "HDFCBANK", quantity: 1, buy_date: "2026-12-08", price: "1000" }] } };
      await route.fulfill({ json: plan });
    });
    await page.route("**/api/v1/portfolio/live/manual/rehearse/clear", async (route: Route) => {
      calls.push(JSON.stringify(route.request().postDataJSON()));
      live = { ...live, plan: null, book: null };
      await route.fulfill({ json: { cleared: true } });
    });
    await page.goto("/");
    await page.route("**/api/v1/portfolio/calendar", async (route: Route) => {
      await route.fulfill({ json: { overrides: { confirmed_years: [], holidays: [] }, env_confirmed_years: [2026], usable: { "2026": true }, coverage: "" } });
    });
    // The desk's switch, amount and calendar are settings; the month's work is not.
    await go(page, "Monthly portfolio", "Live (real money)");
    await expect(page.getByTestId("portfolio-live-settings")).toHaveCount(0);
    await page.getByTestId("portfolio-live").getByRole("button", { name: "Settings" }).click();
    await expect(page.getByTestId("portfolio-live-settings")).toBeVisible();
    await expect(page.getByTestId("nse-calendar")).toBeVisible();
    await go(page, "Monthly portfolio", "Live (real money)");
    await expect(page.getByTestId("next-plan-day")).toContainText(/11 Jan,? 2027/);
    await expect(page.getByTestId("next-plan-day")).toContainText("calendar for 2027 is not confirmed");
    const rehearsal = page.getByTestId("rehearsal");
    await rehearsal.getByRole("button", { name: "Make a one-share plan" }).click();
    await expect(page.getByTestId("portfolio-book")).toContainText("Rehearsal book");
    await rehearsal.getByLabel("Reason to clear the rehearsal").fill("rehearsal finished");
    const clear = rehearsal.getByRole("button", { name: "Clear the rehearsal" });
    await expect(clear).toBeDisabled();
    await rehearsal.getByRole("checkbox").check();
    await clear.click();
    await expect(rehearsal.getByRole("button", { name: "Make a one-share plan" })).toBeVisible();
    expect(calls).toEqual(["rehearse", JSON.stringify({ reason: "rehearsal finished", discard_shares: true })]);
  });

  test("the sleeve planner applies the 60/40 preset and saves it with a reason, planner only", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const puts = await mockStage3cPortfolio(page);
    await page.goto("/");
    await go(page, "Monthly portfolio", "Sleeve planner");
    const planner = page.getByTestId("sleeve-planner");
    await expect(planner).toContainText("Planner only");
    await planner.getByRole("button", { name: "60% V3_SHARPE_MOM20 + 40% V2_MOMLV20" }).click();
    await expect(planner.getByTestId("sleeve-total")).toHaveText("Total 100%");
    const save = planner.getByRole("button", { name: "Save sleeve plan" });
    await expect(save).toBeDisabled();
    await expect(planner.getByTestId("save-hint")).toContainText("Type a reason for the change to enable Save (10 more characters)");
    await planner.getByLabel("Reason for the change").fill("Plan the 60/40 split for review");
    await expect(planner.getByTestId("save-hint")).toHaveCount(0);
    await save.click();
    await expect.poll(() => puts.length).toBe(1);
    expect(puts[0]).toEqual({
      sleeves: [{ variant: "V3_SHARPE_MOM20", weight: 60 }, { variant: "V2_MOMLV20", weight: 40 }],
      rebalance_day: 1,
      reason: "Plan the 60/40 split for review",
    });
  });
});

test.describe("Stage 3B navigation declutter & consolidated admin views", () => {
  test("Admin menu is narrowed to System health + Audit log, scheduler/parity/connections merge cleanly, and Audit log filters & expands JSON", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page);
    await page.route("**/api/v1/settings/upstox-instruments/refresh", async (route: Route) => {
      await route.fulfill({ json: { status: "ok", instrument_count: 2150 } });
    });

    await page.goto("/");
    for (const removed of ["OMS", "Shadow comparison", "Live readiness", "Upstox console", "Firstock console", "Scheduler"]) {
      await expect(page.getByRole("button", { name: removed, exact: true })).toHaveCount(0);
    }

    await go(page, "System health");
    await expect(page.getByTestId("portfolio-streamer-card")).toContainText("Upstox Portfolio Streamer");
    await expect(page.getByTestId("scheduler-jobs-table")).toContainText("Live exit sweep");

    await go(page, "Audit log");
    await expect(page.getByTestId("audit-panel")).toContainText("2 events matched");
    await page.getByRole("button", { name: "Live & safety", exact: true }).click();
    await expect(page.getByTestId("audit-panel")).toContainText("1 event matched");
    await expect(page.getByTestId("audit-panel")).toContainText("live.activation_requested");
    await page.getByRole("button", { name: "Details", exact: true }).click();
    await expect(page.getByTestId("audit-panel")).toContainText('"gate_count": 14');
    await page.getByRole("button", { name: "All events", exact: true }).click();
    await page.getByLabel("Search audit events").fill("Sign-in");
    await expect(page.getByTestId("audit-panel")).toContainText("auth.login_success");

    await go(page, "Reports", "Execution quality");
    await expect(page.getByTestId("live-spreads-card")).toBeVisible();
    await expect(page.getByTestId("protective-invariants-card")).toBeVisible();
    await expect(page.getByTestId("execution-parity-table")).toContainText("RELIANCE");

    await go(page, "Settings", "Connections");
    await page.getByTestId("broker-upstox").click();
    const upstox = page.getByTestId("connection-upstox");
    await expect(upstox.getByRole("button", { name: "Run auto-login" })).toBeVisible();
    await expect(upstox.getByRole("button", { name: "Refresh scrip master" })).toBeVisible();
  });
});

test.describe("Stage 3D guided settings, Data Hub and Research Lab tabs", () => {
  test("Settings has six guided tabs, old links land on their section, and the Data Hub gathers the data sets", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.route("**/api/v1/research/lake", async (route: Route) => {
      await route.fulfill({ json: { available: true, source: "vm160", datasets: [{ dataset_name: "nse-daily", timeframe: "1d", row_count: 1250000, instrument_count: 1182, min_date: "2008-01-01", max_date: "2026-12-07" }], benchmarks: [] } });
    });
    await page.goto("/#settings/connections");
    const tabs = page.locator(".workspace-tabs").getByRole("tablist");
    for (const name of ["Setup & Status", "Desks & Trading", "Brokers & Data Hub", "Notifications & Approvals", "Charges & Rate Cards", "Account, Access & Backups"]) {
      await expect(tabs.getByRole("tab", { name, exact: true })).toBeVisible();
    }
    await expect(tabs.getByRole("tab", { name: "Brokers & Data Hub", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("heading", { name: "Brokers & Data Hub › Connections", exact: true })).toBeVisible();

    await page.getByTestId("settings-sections").getByRole("button", { name: "Data Hub", exact: true }).click();
    await expect(page.getByTestId("data-hub")).toBeVisible();
    await expect(page.getByTestId("lake-status")).toContainText("nse-daily");
    await expect(page.getByTestId("lake-status")).toContainText("12,50,000 rows");

    await page.getByRole("tab", { name: "Account, Access & Backups", exact: true }).click();
    await page.getByTestId("settings-sections").getByRole("button", { name: "Backups & revisions", exact: true }).click();
    await expect(page.getByRole("button", { name: "Export settings (JSON)" })).toBeVisible();
  });

  test("Research Lab has four tabs and the backtesting lab no longer promotes in one click", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockResearch(page, []);
    await page.goto("/#research/backtesting");
    const tabs = page.locator(".workspace-tabs").getByRole("tablist");
    await expect(tabs.getByRole("tab")).toHaveCount(4);
    await expect(tabs.getByRole("tab", { name: "Experiments", exact: true })).toHaveAttribute("aria-selected", "true");
    await page.getByTestId("research-sections").getByRole("button", { name: "Backtests", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Backtesting lab", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Promote", exact: true })).toHaveCount(0);
  });
});

const PBT_RESULT = {
  variant: "V3_SHARPE_MOM20",
  study_name: "P3_SHARPE_MOM_SECCAP20",
  start_date: "2010-01-01",
  end_date: "2026-12-08",
  first_month: "2010-01",
  last_month: "2010-03",
  initial_capital: 100000,
  monthly_sip: 100000,
  contributed: 300000,
  final_value: 312345,
  fees: 1500,
  tax: 0,
  portfolio: { cagr_pct: 18.57, max_dd_pct: 31.2, sharpe: 0.88, sortino: 1.2, ann_vol_pct: 20.1 },
  nifty: { cagr_pct: 10.81, max_dd_pct: 38.0 },
  excess_cagr_pct: 7.76,
  curve: [
    { month: "2010-01", contributed: 100000, value: 101000, benchmark_value: 100500, nav_index: 101, benchmark_index: 100.5, drawdown_pct: 0, benchmark_drawdown_pct: 0 },
    { month: "2010-02", contributed: 200000, value: 199000, benchmark_value: 200100, nav_index: 99, benchmark_index: 100.2, drawdown_pct: -1.98, benchmark_drawdown_pct: -0.3 },
    { month: "2010-03", contributed: 300000, value: 312345, benchmark_value: 305000, nav_index: 104, benchmark_index: 102, drawdown_pct: 0, benchmark_drawdown_pct: 0 },
  ],
  years: [{ year: 2010, months: 3, return_pct: 4.0, nifty_pct: 2.0, excess_pct: 2.0 }],
  note: "Survivorship-free NSE bhavcopy data. A reproduction, not new evidence.",
};

test.describe("Monthly portfolio backtest from the UI", () => {
  test("a rule is chosen, queued for the research VM, and a finished run shows its figures, curve and years", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockStage3cPortfolio(page);
    const posts: Record<string, unknown>[] = [];
    const variants = [
      { id: "V1_MOM20", name: "Momentum 20", study_name: "P1_MOM20_BASE" },
      { id: "V3_SHARPE_MOM20", name: "Risk-Adjusted Momentum 20 (Sector Cap 4)", study_name: "P3_SHARPE_MOM_SECCAP20" },
    ];
    const base = { variants, earliest: "2010-01-01", today: "2026-12-08", research_window_open: true, note: "n" };
    const doneRun = {
      id: "r1", status: "done", queued_at: "2026-12-08T18:00:00Z", finished_at: "2026-12-08T18:03:00Z",
      params: { variant: "V3_SHARPE_MOM20", start_date: "2010-01-01", end_date: "2026-12-08", initial_capital: 100000, monthly_sip: 100000 },
      detail: "done", result: PBT_RESULT,
    };
    await page.route("**/api/v1/portfolio/backtests", async (route: Route) => {
      if (route.request().method() === "POST") {
        posts.push(route.request().postDataJSON() as Record<string, unknown>);
        const queued = { ...doneRun, id: "r2", status: "queued", result: null, params: { ...doneRun.params, variant: "V1_MOM20", monthly_sip: 0 }, detail: "Queued for the research VM; it starts within a minute." };
        await route.fulfill({ json: { ...base, runs: [queued, doneRun] } });
        return;
      }
      await route.fulfill({ json: { ...base, runs: [doneRun] } });
    });
    await page.goto("/");
    await go(page, "Monthly portfolio", "Backtest");
    const panel = page.getByTestId("portfolio-backtest");
    await expect(panel.getByTestId("backtest-result")).toContainText("18.57%");
    await expect(panel.getByTestId("backtest-result")).toContainText("excess +7.76%");
    await expect(panel.getByTestId("backtest-years")).toContainText("2010");
    await panel.getByTestId("backtest-rule").selectOption("V1_MOM20");
    await panel.getByTestId("backtest-sip").fill("0");
    await panel.getByRole("button", { name: "Run backtest" }).click();
    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0]).toEqual({ variant: "V1_MOM20", start_date: "2010-01-01", end_date: "2026-12-08", initial_capital: 100000, monthly_sip: 0 });
    await expect(panel.getByTestId("backtest-status")).toContainText("V1_MOM20: Queued for the research VM");
    await expect(panel.getByRole("button", { name: "Run backtest" })).toBeDisabled();
    await expect(panel.getByTestId("backtest-runs")).toContainText("queued");
  });
});

test.describe("Close all positions", () => {
  test("needs a reason and the typed words, then shows what happened to each position", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const posts: unknown[] = [];
    await page.route("**/api/v1/safety/close-all", async (route: Route) => {
      posts.push(route.request().postDataJSON());
      await route.fulfill({
        json: {
          ran: true,
          complete: false,
          detail: "1 of 2 positions closed.",
          cancelled: 2,
          cancel_problems: ["Stop for INFY could not be cancelled"],
          lines: [
            { symbol: "SBIN", action: "CLOSED", detail: "5 sold at market" },
            { symbol: "INFY", action: "FAILED", detail: "The broker refused the order" },
          ],
        },
      });
    });
    await page.goto("/");
    await go(page, "Risk");
    await page.getByTestId("close-all-open").click();
    const confirm = page.getByTestId("close-all-confirm");
    await expect(confirm).toBeDisabled();
    await page.getByTestId("close-all-typed").fill("CLOSE ALL");
    await expect(confirm).toBeDisabled();
    await page.getByRole("dialog").getByRole("textbox").first().fill("power cut at home");
    await page.getByTestId("close-all-typed").fill("CLOSE");
    await expect(confirm).toBeDisabled();
    expect(posts).toEqual([]);

    await page.getByTestId("close-all-typed").fill("close all");
    await confirm.click();
    const result = page.getByTestId("close-all-result");
    await expect(result).toContainText("1 of 2 positions closed.");
    await expect(result).toContainText("The broker refused the order");
    await expect(result).toContainText("Stop for INFY could not be cancelled");
    expect(posts).toEqual([{ reason: "power cut at home", confirm: "close all" }]);
    // One press, one request: the button is gone once there is a result.
    await expect(confirm).toHaveCount(0);
  });
});

test.describe("Navigation and links", () => {
  test("the icon-only sidebar still reaches the admin screens", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await page.goto("/");
    await page.getByTitle("Collapse sidebar").click();
    await page.getByTitle("Admin").click();
    await page.getByRole("tab", { name: "Audit log", exact: true }).click();
    await expect(page.getByTestId("audit-panel")).toBeVisible();
  });

  test("the market data page links to Connections itself", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockConnections(page);
    await page.goto("/#settings/data");
    await page.getByRole("button", { name: /Open Settings › Connections/ }).click();
    await expect(page.getByTestId("broker-roles")).toBeVisible();
  });
});

test.describe("Background refresh", () => {
  test("one socket for the visit, reopened when dropped, and market state only on the Scanner", async ({ page }) => {
    await page.clock.install();
    await setupMockRoutes(page, "ADMIN");
    await mockStage3cPortfolio(page);
    const asked: string[] = [];
    page.on("request", (request) => asked.push(new URL(request.url()).pathname));
    const count = (path: string) => asked.filter((item) => item === `/api/v1${path}`).length;
    const sockets: { close: () => Promise<void> }[] = [];
    await page.routeWebSocket("**/api/v1/events/scanner", (socket) => { sockets.push(socket); });

    await page.goto("/");
    await expect(page.getByRole("article", { name: "Portfolio desk" })).toContainText("14,52,000");
    await expect.poll(() => sockets.length).toBeGreaterThan(0);
    // React's development mode mounts twice; what matters is that polling adds none.
    const opened = sockets.length;
    const polls = count("/auth/me");
    const desks = count("/portfolio/live");
    for (let turn = 1; turn <= 3; turn += 1) {
      await page.clock.runFor(15000);
      await expect.poll(() => count("/auth/me")).toBeGreaterThanOrEqual(polls + turn);
    }
    expect(sockets.length).toBe(opened);
    expect(count("/portfolio/live")).toBe(desks);
    expect(count("/market-data/regime")).toBe(0);

    await sockets[sockets.length - 1].close();
    await expect.poll(async () => { await page.clock.runFor(2000); return sockets.length; }).toBe(opened + 1);

    await go(page, "Scanner & Universe");
    await expect.poll(() => count("/market-data/regime")).toBeGreaterThan(0);
    const regime = count("/market-data/regime");
    await page.clock.runFor(15000);
    await expect.poll(() => count("/market-data/regime")).toBeGreaterThan(regime);
  });

  test("a hidden tab asks for nothing and catches up when it is shown", async ({ page }) => {
    await page.clock.install();
    await setupMockRoutes(page, "ADMIN");
    let polls = 0;
    page.on("request", (request) => { if (request.url().endsWith("/api/v1/auth/me")) polls += 1; });
    await page.goto("/");
    await expect(page.getByTestId("safety-perimeter")).toBeVisible();
    const show = (hidden: boolean) => page.evaluate((value) => {
      Object.defineProperty(document, "hidden", { configurable: true, get: () => value });
      document.dispatchEvent(new Event("visibilitychange"));
    }, hidden);
    await show(true);
    const before = polls;
    await page.clock.runFor(60000);
    expect(polls).toBe(before);
    await show(false);
    await expect.poll(() => polls).toBe(before + 1);
  });
});

// --- The Manual Desk ---------------------------------------------------------------------

const MANUAL_SETTINGS = {
  enabled: false, capital: 500000, risk_per_trade_percent: 0.75, max_position_percent: 20, max_sector_percent: 30, max_open_risk_percent: 4,
  monthly_loss_stop_percent: 6, max_positions: 7, invested_strong_percent: 90, invested_range_percent: 50, invested_weak_percent: 20,
  risk_multiplier_strong: 1, risk_multiplier_range: 0.67, risk_multiplier_narrow: 0.33, risk_multiplier_weak: 0,
  max_turnover_percent: 1, slippage_bps: 0, universe: "WATCHLIST", candidates: 40, max_ideas: 5, max_holding_days: 15, ai_model: "claude-sonnet-5-6", ai_web_search: true, telegram: true,
};
const SCORE = { count: 6, won: 2, average: -0.12, total: -0.72, best: 1.9, worst: -1.1, range: null, win_rate: 33.3, average_win: 1.4, average_loss: -0.88, profit_factor: 0.8 };
const NO_SCORE = { count: 0, won: 0, average: null, total: 0, best: null, worst: null, range: null, win_rate: null, average_win: null, average_loss: null, profit_factor: null };
const MANUAL_VERSION = {
  model: "claude-sonnet-5-6", prompt: "2026-12-24.2", first: "2026-12-28", last: "2027-01-08", ideas: 14, ends: { TARGET: 2, STOP: 4, PENDING: 3, ACTIVE: 2, EXPIRED: 3 }, results: SCORE,
  confidence: [{ level: "HIGH", ...NO_SCORE }, { level: "MEDIUM", ...SCORE }, { level: "LOW", ...NO_SCORE }],
  against: { others: { count: 4, ideas: 0.2, yardstick: 0.05 }, nifty: { count: 6, ideas: -0.6, yardstick: 0.4 } },
  progress: { trades: 6, enough_trades: 100, days: 14, enough_days: 91, ready: false },
  fingerprint: "1a2b3c4d",
  curve: [{ day: "2026-12-29", total: -1.05 }, { day: "2026-12-31", total: 0.85 }, { day: "2027-01-05", total: -0.72 }],
  max_drawdown: 1.57,
  excursion: { count: 6, mfe: 0.9, mae: -0.7, winners_mae: -0.35, losers_mfe: 0.6 },
  open: { count: 3, average: 0.2, total: 0.6 },
  cohorts: [{ week: "2026-12-28", ideas: 9, finished: 4, average: -0.2, open: 3, open_average: 0.2 }],
  breakdowns: {
    setup: [{ name: "BREAKOUT_20D", ...SCORE }], sector: [{ name: "IT", ...SCORE }],
    regime: [{ name: "RANGE", ...SCORE }], morning: [{ name: "STILL_VALID", ...SCORE }],
  },
};
const MANUAL_SCORECARD = {
  drift: { count: 2, entry_bps: 4.5, r: -0.03 },
  since: "2026-12-24", refused: 2, not_counted: 1, versions: [MANUAL_VERSION, { ...MANUAL_VERSION, prompt: "2026-12-24.1", first: "2026-12-24", last: "2026-12-24", ideas: 3 }],
  groups: { ai: SCORE, taken: SCORE, left: NO_SCORE, rejected: NO_SCORE, your_ai_trades: { ...SCORE, rupees: -2150 }, your_edited_ai_trades: { ...NO_SCORE, rupees: 0 }, your_own_trades: { ...NO_SCORE, rupees: 0 }, swing_desk: SCORE },
};
const MANUAL_FUNDAMENTALS = {
  day: "2026-12-24", file: "Uploaded december.csv", state: "GOOD", listed: 506, covered: 504, missing: ["JPL", "HUBTOWN"], columns: [{ label: "ROE %", also: ["Return on equity"] }, { label: "Pledged %", also: ["Pledged percentage"] }],
  report: { columns: ["ROE %", "Pledged %"], ignored_columns: ["Name"], not_in_list: 3, unreadable: 1 },
};

const MANUAL_VIEW = { stance: "STRONG", view: "Most shares are above their averages.", global_cues: "US markets rose overnight.", sources: [{ title: "Markets wrap", url: "https://example.com/wrap", host: "example.com" }] };
const MANUAL_IDEA = {
  id: "i1", day: "2026-12-24", symbol: "INFY", sector: "Information Technology", status: "PENDING", entry_type: "TRIGGER", entry: 1500, stop: 1450, target: 1610, valid_until: "2026-12-31", r: null,
  detail: {
    name: "Infosys Ltd.", weekly_trend: "UP", rs_52w_high: true,
    why: "Large order and a rising sector.", wait_for: "A move above the 20-day high.", risks: "A weak US market.", close: 1480, capital: 500000, quantity: 66, reward: 2.1, confidence: "MEDIUM", holding_days: 10,
    fundamentals: { roe_percent: 28.4, pledged_percent: 0 }, refused: [], notes: ["The app does not know the next results date; check it before buying."],
    news: [{ id: "N1", day: "2026-12-24", headline: "Order win", url: "https://nsearchives.nseindia.in/x.pdf" }], sources: [{ title: "Order report", url: "https://example.com/order", host: "example.com" }],
  },
};
const MANUAL_BRIEF = {
  id: "b1", kind: "DAILY", day: "2026-12-24", status: "DONE", model: "claude-sonnet-5-6", failure: null, started_at: "2026-12-24T13:00:00+00:00", finished_at: "2026-12-24T13:08:00+00:00",
  facts: {
    looked_at: 506, usable: 410, left_out: { "too little trading": 60, "under ASM, GSM or ESM": 36 }, warnings: [],
    freshness: { surveillance: { state: "OK", at: "2026-12-24T12:40:00+00:00", count: 290 }, results: { state: "PARTIAL", at: "2026-12-24T12:40:00+00:00", count: 0 } },
    market: { stance: "RANGE", nifty: { close: 26100, change_1d: 0.4, change_20d: 1.8 }, percent_above: { "20_day": 61, "50_day": 54, "200_day": 58 }, rose_today: 250, fell_today: 160, vix: { day: "2026-12-24", level: 12.66, change_5d: -1.5 } },
    sectors: [
      { sector: "Information Technology", shares: 30, change_1d: 1.1, change_5d: 2.4, change_20d: 6.2, percent_above_50_day: 80, rank_change_5d: 3 },
      { sector: "Realty", shares: 12, change_1d: -0.9, change_5d: -2.1, change_20d: -5.5, percent_above_50_day: 20, rank_change_5d: -12 },
    ],
  },
  result: { market: MANUAL_VIEW, why_so_few: "Only one share had a clear level.", weak: [{ symbol: "DLF", why: "Falling with its sector." }], removed: [{ symbol: "TCS", why: "Broke its average." }], links: { "https://example.com/order": "MISSING" } },
};
const MANUAL_ANALYSIS = {
  connection: { status: "READY", seen_at: "2026-12-24T13:10:00+00:00" }, running: false, last_run: MANUAL_BRIEF, plan: MANUAL_BRIEF, morning: null, ideas: [MANUAL_IDEA],
  watch: [{ ...MANUAL_IDEA, id: "w1", symbol: "HCLTECH", status: "WATCHING", valid_until: null, detail: { ...MANUAL_IDEA.detail, wait_for: "A close above 1,700." } }],
  history: [
    { ...MANUAL_IDEA, id: "h1", symbol: "SBIN", status: "TARGET", r: 1.9, detail: { ...MANUAL_IDEA.detail, outcome: { reason: "Target reached.", entry_day: "2026-12-10", entry_price: 800, exit_day: "2026-12-18", exit_price: 860, last_close: 861 } } },
    { ...MANUAL_IDEA, id: "h2", symbol: "WIPRO", status: "REFUSED", detail: { ...MANUAL_IDEA.detail, refused: ["The stop is 4.0 ATR from the entry; it must be 1 to 3."] } },
  ],
};

const MANUAL_REVIEW = {
  share: { symbol: "INFY", name: "Infosys", sector: "Information Technology" }, last: { price: 1480, day: "2026-12-24" }, entry: 1500, quantity: 66, suggested: 60, amount: 99000, capital_percent: 19.8,
  risk: 3300, charges: 310, reward: 2.1, stance: "RANGE", blocks: ["Money in Information Technology is over the limit."], warnings: ["The app does not know the next results date; check it before buying."],
  checks: [
    { id: "risk", label: "Risk on this trade", used: 3300, limit: 3750, ok: true },
    { id: "sector", label: "Money in Information Technology", used: 159000, limit: 150000, ok: false },
  ],
  first_session: "2026-12-28", expires_on: "2026-12-31",
};
const MANUAL_HOLDING = {
  id: "p1", source: "PAPER", symbol: "HCLTECH", sector: "Information Technology", quantity: 40, bought_quantity: 40, entry_date: "2026-12-21", entry: 1500, stop: 1450, target: 1650,
  last: { day: "2026-12-24", close: 1605 }, pnl: 4080, charges: 120, exit_date: null, exit_reason: null, sales: [], selling: false,
  advice: { action: "BOOK", why: "It has made twice the risk. Sell half and move the stop to your entry price." }, news: [{ id: "N2", day: "2026-12-24", headline: "Order win", url: "https://nsearchives.nseindia.in/y.pdf" }],
};
const MANUAL_ORDER = {
  id: "o1", symbol: "SBIN", purpose: "ENTRY", order_type: "TRIGGER", status: "PENDING", quantity: 100, price: 850, stop: 820, target: 920, submitted_at: "2026-12-24T14:00:00+00:00", expires_on: "2026-12-31",
  cancelling: false, reason: null, filled_on: null, filled_price: null, charges: null,
};
const MANUAL_BOOK = {
  enabled: true, played_through: "2026-12-24",
  summary: { capital: 500000, positions: 2, max_positions: 7, invested: 145000, invested_limit: 250000, stance: "RANGE", open_risk: 5000, open_risk_limit: 20000, month: -1250, month_limit: 30000 },
  holdings: [MANUAL_HOLDING, { ...MANUAL_HOLDING, id: "p2", source: "OWN", symbol: "ITC", sector: "Fast Moving Consumer Goods", stop: null, target: null, last: null, pnl: -80, news: [], advice: { action: "HOLD", why: "Not checked yet. It is checked each evening." } }],
  closed: [{ ...MANUAL_HOLDING, id: "p3", symbol: "WIPRO", quantity: 0, exit_date: "2026-12-18", exit_reason: "Stop reached.", pnl: -1250, advice: null }],
  orders: [MANUAL_ORDER], order_history: [{ ...MANUAL_ORDER, id: "o2", symbol: "HCLTECH", order_type: "MARKET", price: null, status: "FILLED", filled_on: "2026-12-21", filled_price: 1500, charges: 100 }],
};

async function mockManual(page: Page) {
  await page.route("**/api/v1/manual-desk/scorecard", (route: Route) => route.fulfill({ json: MANUAL_SCORECARD }));
  await page.route("**/api/v1/manual-desk/fundamentals", (route: Route) => route.fulfill({ json: MANUAL_FUNDAMENTALS }));
  await page.route("**/api/v1/manual-desk/book", (route: Route) => route.fulfill({ json: MANUAL_BOOK }));
  await page.route("**/api/v1/manual-desk/shares", (route: Route) => route.fulfill({ json: [MANUAL_REVIEW.share] }));
  await page.route("**/api/v1/manual-desk/analysis", (route: Route) => route.fulfill({ json: MANUAL_ANALYSIS }));
  const saved: Record<string, unknown>[] = [];
  let settings: Record<string, unknown> = MANUAL_SETTINGS;
  await page.route("**/api/v1/manual-desk/settings", async (route: Route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      saved.push(body);
      settings = Object.fromEntries(Object.entries(body).filter(([key]) => key !== "reason"));
    }
    await route.fulfill({ json: { settings, limits: {}, paper_only: true } });
  });
  const news = { published_at: null, symbol: "INFY", category: "BUY", url: null, detail: {} };
  await page.route("**/api/v1/manual-desk/market", async (route: Route) => {
    await route.fulfill({
      json: {
        enabled: true,
        sources: [
          { id: "filings", label: "Company filings", ok: true, last_ok: "2026-12-24T12:40:00+00:00" },
          { id: "fii_dii", label: "FII / DII", ok: true, last_ok: "2026-12-24T12:40:00+00:00" },
          { id: "deals", label: "Bulk and block deals", ok: false, detail: "ReadTimeout", last_ok: "2026-12-23T12:40:00+00:00" },
          { id: "surveillance", label: "ASM / GSM lists" },
          { id: "results", label: "Results dates", ok: false, state: "PARTIAL", detail: "NSE's two results lists do not agree" },
        ],
        stale: ["Unknown: the last read of results dates was not complete."],
        results: [{ day: "2026-12-29", symbol: "INFY", status: "WITHDRAWN" }],
        flows: [{ ...news, id: "f1", kind: "FII_DII", day: "2026-12-23", symbol: null, category: "FII", headline: "", detail: { buy: 10367.89, sell: 10353.56, net: 14.33 } }],
        filings_day: "2026-12-24",
        filings: [{ ...news, id: "n1", kind: "FILING", day: "2026-12-24", published_at: "2026-12-24T08:19:47+00:00", category: "Bagging/Receiving of orders/contracts", headline: "Infosys has informed the Exchange about a large order", url: "https://nsearchives.nseindia.in/corporate/x.pdf" }],
        deals: [{ ...news, id: "d1", kind: "BLOCK_DEAL", day: "2026-12-23", headline: "A FUND bought 3,340,000 shares at Rs 523.90" }],
        surveillance: { day: "2026-12-24", shares: [{ symbol: "MARSONS", measure: "Long Term Additional Surveillance Measure (LTASM) - Stage I" }] },
      },
    });
  });
  await page.route("**/api/v1/manual-desk/data", async (route: Route) => {
    await route.fulfill({
      json: {
        shares: 506, minimum_sessions: 250, counts: { ready: 200, short: 300, gaps: 3, stale: 2, empty: 1 }, unknown_sector: ["JPL", "HUBTOWN"],
        not_ready: [{ symbol: "HUBTOWN", sector: "Unknown", sessions: 52, first: "2026-10-12", last: "2026-12-23", status: "short" }],
        splits: [{ symbol: "TECHM", ex_date: "2026-11-30", previous_close: 1500, open: 750, factor: 2, confirmed: false, adjusted: true }],
        market_hours: false, job: { status: "done", started_at: "2026-12-24T12:00:00+00:00", finished_at: "2026-12-24T12:06:00+00:00", detail: "98,000 new daily candles stored for 306 shares." },
      },
    });
  });
  return saved;
}

test.describe("Manual Desk", () => {
  test("the scorecard says how little a few results mean, and never mixes versions", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await mockManual(page);
    await page.goto("/#manual/scorecard");
    const now = page.getByTestId("manual-score-now");
    await expect(now).toContainText("Too early");
    await expect(now).toContainText("6 of 100");
    await expect(page.getByTestId("manual-score-against")).toContainText("+0.05R");
    await expect(page.getByTestId("manual-score-groups")).toContainText("−₹2,150");
    await expect(page.getByTestId("manual-score-versions")).toContainText("2026-12-24.1");
    await expect(page.getByTestId("manual-score-quality")).toContainText("33.3%");
    await expect(page.getByTestId("manual-score-curve")).toContainText("−0.72R");
    await expect(page.getByTestId("manual-score-cohorts")).toContainText("28 Dec 2026");
    await expect(page.getByTestId("manual-score-breakdowns")).toContainText("breakout 20d");
    await shot(page, "manual-scorecard");
    const enough = { ...MANUAL_VERSION, results: { ...SCORE, count: 120, average: 0.3, range: [0.1, 0.5] }, progress: { ...MANUAL_VERSION.progress, trades: 120, days: 100, ready: true }, against: { ...MANUAL_VERSION.against, others: { count: 120, ideas: 0.3, yardstick: 0.35 } } };
    await page.route("**/api/v1/manual-desk/scorecard", (route: Route) => route.fulfill({ json: { ...MANUAL_SCORECARD, versions: [enough] } }));
    await page.reload();
    await expect(now).toContainText("the other shares on its list did as well");
  });

  test("a fundamentals file is uploaded, and a bad one is explained", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const sent: Record<string, unknown>[] = [];
    let bad = false;
    await page.route("**/api/v1/manual-desk/fundamentals", (route: Route) => {
      if (route.request().method() === "GET") return route.fulfill({ json: MANUAL_FUNDAMENTALS });
      sent.push(route.request().postDataJSON() as Record<string, unknown>);
      return bad ? route.fulfill({ status: 409, json: { detail: "No column names the share." } }) : route.fulfill({ status: 201, json: { detail: "Figures saved for 504 of 506 shares." } });
    });
    await page.goto("/#manual/data");
    const panel = page.getByTestId("manual-fundamentals");
    await expect(panel).toContainText("504 of 506");
    const file = (text: string) => ({ name: "december.csv", mimeType: "text/csv", buffer: Buffer.from(text) });
    await panel.locator("input[type=file]").setInputFiles(file("Symbol,ROE %\nINFY,28\n"));
    await expect(page.getByText("Figures saved for 504 of 506 shares.")).toBeVisible();
    expect(sent[0]).toEqual({ filename: "december.csv", text: "Symbol,ROE %\nINFY,28\n" });
    bad = true;
    await panel.locator("input[type=file]").setInputFiles(file("x"));
    await expect(panel.getByRole("alert")).toContainText("No column names the share. Nothing was changed.");
    const download = page.waitForEvent("download");
    await panel.getByRole("button", { name: "Empty file" }).click();
    expect((await download).suggestedFilename()).toBe("manual-desk-fundamentals.csv");
    await shot(page, "manual-fundamentals");
  });

  test("Today shows each source's state, the facts, and only a safe link", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    await page.goto("/#manual/today");
    await expect(page.getByRole("heading", { level: 1, name: "Manual" })).toBeVisible();
    await expect(page.getByTestId("manual-sources").getByRole("listitem").filter({ hasText: "Bulk and block" })).toContainText("Failed");
    await expect(page.getByTestId("manual-sources").getByRole("listitem").filter({ hasText: "ASM" })).toContainText("Not read");
    await expect(page.getByTestId("manual-flows")).toContainText("14.33");
    await expect(page.getByTestId("manual-surveillance")).toContainText("MARSONS");
    await expect(page.getByTestId("manual-sources").getByRole("listitem").filter({ hasText: "Results dates" })).toContainText("Incomplete");
    await expect(page.getByTestId("manual-stale")).toContainText("No new ideas");
    await expect(page.getByTestId("manual-results")).toContainText("no longer listed by NSE");
    await expect(page.getByTestId("manual-filings").getByRole("link", { name: "Filing" })).toHaveAttribute("rel", "noopener noreferrer");
    await shot(page, "manual-today");
  });

  test("Today shows the AI's view beside the rule, and a run can be started", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const asked: unknown[] = [];
    await page.route("**/api/v1/manual-desk/analysis", async (route: Route) => {
      if (route.request().method() === "POST") {
        asked.push(route.request().postDataJSON());
        return route.fulfill({ status: 202, json: { detail: "Reading the market." } });
      }
      return route.fulfill({ json: { ...MANUAL_ANALYSIS, running: asked.length > 0 } });
    });
    await page.goto("/#manual/today");
    await expect(page.getByTestId("manual-ai")).toContainText("Connected");
    await expect(page.getByTestId("manual-freshness").first()).toContainText("Results dates not complete");
    await expect(page.getByTestId("manual-view")).toContainText("Sideways");
    await expect(page.getByTestId("manual-view")).toContainText("Most shares are above their averages.");
    await expect(page.getByTestId("manual-sectors")).toContainText("Realty");
    await expect(page.getByTestId("manual-sectors")).toContainText("+3");
    await expect(page.getByTestId("manual-sectors")).toContainText("−12");
    await expect(page.getByTestId("manual-view")).toContainText("12.66 (-1.50 points in 5 days)");
    await shot(page, "manual-today");
    await expect(page.getByTestId("manual-weak")).toContainText("DLF");
    await page.getByRole("button", { name: "Run analysis now" }).click();
    await expect(page.getByRole("button", { name: "Running…" })).toBeDisabled();
    expect(asked).toEqual([{ kind: "DAILY" }]);
  });

  test("a failed run says why, and earlier picks are not shown as today's", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const failed = { ...MANUAL_BRIEF, id: "b2", day: "2026-12-25", status: "FAILED", result: null, failure: "The Claude plan's usage limit is reached, so there are no picks." };
    await page.route("**/api/v1/manual-desk/analysis", (route: Route) => route.fulfill({ json: { ...MANUAL_ANALYSIS, connection: { status: "OFFLINE", seen_at: null }, last_run: failed } }));
    await page.goto("/#manual/today");
    await expect(page.getByTestId("manual-ai")).toContainText("Not connected");
    await expect(page.getByTestId("manual-ai")).toContainText("usage limit is reached");
    await expect(page.getByTestId("manual-view")).toContainText("24 Dec 2026");
    await page.goto("/#manual/ideas");
    await page.reload();
    await expect(page.getByTestId("manual-old-picks")).toContainText("24 Dec 2026");
  });

  test("Ideas give the price, size and reason, and keep refused and finished ones", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    await page.goto("/#manual/ideas");
    const card = page.getByTestId("manual-idea-INFY");
    await expect(card).toContainText("Buy when it rises to");
    await expect(card).toContainText("66 shares");
    await expect(card).toContainText("₹99,000");
    await expect(card).toContainText("19.8% of capital");
    await expect(card).toContainText("Infosys Ltd.");
    await expect(card).toContainText("Weekly up");
    await expect(card).toContainText("RS 52W high");
    await expect(card).toContainText("(Page not found)");
    await expect(card.getByRole("link", { name: /example\.com/ })).toHaveAttribute("rel", "noopener noreferrer");
    await expect(page.getByTestId("manual-finished")).toContainText("Target reached.");
    await expect(page.getByTestId("manual-refused")).toContainText("4.0 ATR");
    await shot(page, "manual-ideas");
    await page.goto("/#manual/watchlist");
    await page.reload();
    await expect(page.getByTestId("manual-watch")).toContainText("A close above 1,700.");
    await expect(page.getByTestId("manual-removed")).toContainText("TCS");
    await shot(page, "manual-watchlist");
  });

  test("an idea is rejected only with a reason", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const sent: unknown[] = [];
    await page.route("**/api/v1/manual-desk/ideas/*/reject", (route: Route) => {
      sent.push(route.request().postDataJSON());
      return route.fulfill({ json: { detail: "INFY rejected. No order was placed." } });
    });
    await page.route("**/api/v1/manual-desk/analysis", (route: Route) => route.fulfill({ json: { ...MANUAL_ANALYSIS, ideas: [{ ...MANUAL_ANALYSIS.ideas[0], status: "PENDING" }] } }));
    await page.goto("/#manual/ideas");
    const card = page.getByTestId("manual-idea-INFY");
    await card.getByRole("button", { name: "Reject", exact: true }).click();
    await card.getByLabel("Why reject INFY").selectOption("OTHER");
    await expect(card.getByRole("button", { name: "Confirm reject" })).toBeDisabled();
    await card.getByLabel("Note on rejecting INFY").fill("The move already looks tired.");
    await card.getByRole("button", { name: "Confirm reject" }).click();
    await expect(page.getByText("No order was placed.")).toBeVisible();
    expect(sent).toEqual([{ reason: "OTHER", note: "The move already looks tired." }]);
  });

  test("a morning DROP is shown and set aside only with a reason", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const drop = { id: "d1", symbol: "INFY", day: "2026-12-28", why: "A large order was cancelled.", brief_id: "b9", idea_ids: ["i1"] };
    await page.route("**/api/v1/manual-desk/analysis", (route: Route) => route.fulfill({ json: { ...MANUAL_ANALYSIS, drops: [drop] } }));
    const sent: unknown[] = [];
    await page.route("**/api/v1/manual-desk/drops/d1/resolution", (route: Route) => {
      sent.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: { detail: "The DROP on INFY is resolved. No order was placed." } });
    });
    await page.goto("/#manual/ideas");
    const row = page.getByTestId("manual-drop-INFY");
    await expect(row.getByRole("button", { name: "Set aside" })).toBeDisabled();
    const reason = "The cancelled order is under one percent of yearly sales.";
    await row.getByRole("textbox").fill(reason);
    await row.getByRole("button", { name: "Set aside" }).click();
    await expect(page.getByText("No order was placed.")).toBeVisible();
    expect(sent).toEqual([{ idea_id: "i1", brief_id: "b9", reason }]);
  });

  test("a paper ticket is filled from the idea, held back by a limit, reviewed and then approved", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const placed: unknown[] = [];
    await page.route("**/api/v1/manual-desk/ticket/review", (route: Route) => {
      const { quantity } = route.request().postDataJSON() as { quantity: number };
      const inside = quantity <= 60;
      return route.fulfill({ json: inside ? { ...MANUAL_REVIEW, quantity, amount: 90000, risk: 3000, blocks: [], checks: MANUAL_REVIEW.checks.map((row) => ({ ...row, ok: true })) } : MANUAL_REVIEW });
    });
    await page.route("**/api/v1/manual-desk/orders", (route: Route) => {
      placed.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: { detail: "Paper order for 60 INFY placed." } });
    });
    await page.goto("/#manual/ideas");
    await page.getByTestId("manual-idea-INFY").getByRole("button", { name: "Paper Ticket" }).click();
    const ticket = page.getByTestId("manual-ticket");
    await expect(ticket).toContainText("Paper, no real money");
    await expect(ticket.getByLabel("Entry price (₹)")).toHaveValue("1500");
    await expect(ticket.getByLabel("Stop loss (₹)")).toHaveValue("1450");
    await expect(ticket.getByRole("alert")).toContainText("Information Technology is over the limit");
    await expect(ticket.getByRole("button", { name: "Review" })).toBeDisabled();
    await shot(page, "manual-ticket");
    await ticket.getByRole("button", { name: "Use 60" }).click();
    await ticket.getByRole("button", { name: "Review" }).click();
    await expect(ticket.getByTestId("ticket-sentence")).toContainText("Buy 60 INFY when it rises to 1,500");
    await shot(page, "manual-ticket-review");
    expect(placed).toEqual([]);
    await ticket.getByRole("button", { name: "Submit & Approve" }).click();
    await expect(ticket).toHaveCount(0);
    expect(placed).toEqual([{ symbol: "INFY", order_type: "TRIGGER", price: "1500", stop: "1450", target: "1610", quantity: 60, idea_id: "i1" }]);
  });

  test("Holdings give the advice and sell only after a question; a refusal is shown", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const sent: unknown[] = [];
    await page.route("**/api/v1/manual-desk/holdings/p1/sell", (route: Route) => {
      sent.push(route.request().postDataJSON());
      return route.fulfill({ json: { detail: "It will be sold at the next opening price." } });
    });
    await page.route("**/api/v1/manual-desk/holdings/p1/levels", (route: Route) => route.fulfill({ status: 409, json: { detail: "A stop loss is never moved down. It is 1450.00 now." } }));
    await page.goto("/#manual/holdings");
    const card = page.getByTestId("holding-HCLTECH");
    await expect(card).toContainText("Book half");
    await expect(card).toContainText("+₹4,080");
    await expect(page.getByTestId("holding-ITC")).toContainText("Keep the stop loss placed at your broker");
    await expect(page.getByTestId("manual-summary")).toContainText("₹1,45,000");
    await expect(page.getByTestId("manual-closed")).toContainText("Stop reached.");
    await shot(page, "manual-holdings");
    await card.getByRole("button", { name: "Book half" }).click();
    await expect(page.getByTestId("manual-ask")).toContainText("20 shares will be sold");
    expect(sent).toEqual([]);
    await page.getByTestId("manual-ask").getByRole("button", { name: "Sell 20" }).click();
    await expect.poll(() => sent).toEqual([{ purpose: "BOOK" }]);
    await card.getByRole("button", { name: "Change stop / target" }).click();
    await page.getByTestId("manual-ask").getByLabel("Stop loss (₹)").fill("1400");
    await page.getByTestId("manual-ask").getByRole("button", { name: "Save" }).click();
    await expect(page.getByTestId("manual-ask").getByRole("alert")).toContainText("never moved down");
  });

  test("a share held at a broker is added by hand", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    const added: Record<string, unknown>[] = [];
    await page.route("**/api/v1/manual-desk/holdings", (route: Route) => {
      added.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({ status: 201, json: { detail: "INFY added." } });
    });
    await page.goto("/#manual/holdings");
    await page.getByRole("button", { name: "Add a share I own" }).click();
    const box = page.getByTestId("manual-ask");
    await expect(box.getByRole("button", { name: "Add", exact: true })).toBeDisabled();
    await box.getByLabel("Share").fill("infy");
    await box.getByLabel("Quantity").fill("5");
    await box.getByLabel("Bought at (₹)").fill("1490");
    await shot(page, "manual-own");
    await box.getByRole("button", { name: "Add", exact: true }).click();
    await expect.poll(() => added.length).toBe(1);
    expect(added[0]).toMatchObject({ symbol: "INFY", quantity: 5, price: "1490", stop: null, target: null });
  });

  test("Orders wait, can be cancelled, and keep their history", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    let cancelled = 0;
    await page.route("**/api/v1/manual-desk/orders/o1/cancel", (route: Route) => { cancelled += 1; return route.fulfill({ json: { detail: "Order cancelled." } }); });
    await page.goto("/#manual/orders");
    await expect(page.getByTestId("manual-waiting")).toContainText("Rises to 850");
    await expect(page.getByTestId("manual-order-history")).toContainText("Done");
    await shot(page, "manual-orders");
    await page.getByRole("button", { name: "Cancel the order for SBIN" }).click();
    await expect.poll(() => cancelled).toBe(1);
    await expect(page.getByRole("button", { name: "New paper ticket" })).toBeVisible();
  });

  test("Data says how many shares are ready and offers the fetch", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    await mockManual(page);
    let started = 0;
    await page.route("**/api/v1/manual-desk/data/history", async (route: Route) => { started += 1; await route.fulfill({ status: 202, json: { detail: "Fetching daily candles." } }); });
    await page.goto("/#manual/data");
    await expect(page.getByTestId("history-ready")).toContainText("200");
    await expect(page.getByTestId("manual-splits")).toContainText("Adjusted, not confirmed");
    await shot(page, "manual-data");
    await page.getByRole("button", { name: "Fetch missing history" }).click();
    await expect.poll(() => started).toBe(1);
  });

  test("Settings: the capital moves every rupee limit, and a save needs a reason", async ({ page }) => {
    await setupMockRoutes(page, "ADMIN");
    const saved = await mockManual(page);
    await page.goto("/#manual/settings");
    await expect(page.getByTestId("rupees-risk_per_trade_percent")).toHaveText("₹3,750");
    await expect(page.getByTestId("desk-state")).toHaveText("Off");
    await page.getByRole("button", { name: "₹1 crore" }).click();
    await expect(page.getByTestId("rupees-risk_per_trade_percent")).toHaveText("₹75,000");
    await page.getByLabel(/Desk on/).check();
    await page.getByLabel("AI model").selectOption("claude-opus-5-6");
    const save = page.getByRole("button", { name: "Save", exact: true });
    await expect(save).toBeDisabled();
    await page.getByLabel("Reason for the change").fill("Start with one crore on paper");
    await shot(page, "manual-settings");
    await save.click();
    await expect(page.getByTestId("desk-state")).toHaveText("On");
    expect(saved).toEqual([{ ...MANUAL_SETTINGS, enabled: true, capital: 10000000, ai_model: "claude-opus-5-6", reason: "Start with one crore on paper" }]);
  });

  test("a viewer can read the desk but change nothing", async ({ page }) => {
    await setupMockRoutes(page, "VIEWER");
    await mockManual(page);
    await page.goto("/#manual/settings");
    await expect(page.getByLabel("Capital (₹)")).toBeDisabled();
    await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
    await page.goto("/#manual/today");
    await page.reload();
    await expect(page.getByTestId("manual-today")).toBeVisible();
    await expect(page.getByRole("button", { name: "Read NSE now" })).toHaveCount(0);
    await page.goto("/#manual/ideas");
    await page.reload();
    await expect(page.getByTestId("manual-idea-INFY")).toBeVisible();
    await expect(page.getByRole("button", { name: "Paper Ticket" })).toHaveCount(0);
    await page.goto("/#manual/holdings");
    await page.reload();
    await expect(page.getByTestId("holding-HCLTECH")).toBeVisible();
    await expect(page.getByRole("button", { name: /Book half|Exit|Add a share/ })).toHaveCount(0);
  });
});

// Signed out in the browser while the installed app still showed the desk: every
// later press got a 403 and nothing happened (25 Dec 2026).
test("on a phone, Sign out leaves the page even when the session is already gone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setupMockRoutes(page, "ADMIN");
  await page.route("**/api/v1/auth/logout", async (route) => route.fulfill({ status: 403, json: { detail: "CSRF validation failed" } }));
  await page.goto("/");
  await page.getByTestId("mobile-nav").getByRole("button", { name: "More" }).click();
  await page.getByRole("dialog", { name: "More" }).getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
});
