export type BrokerBookOrder = { broker_order_id: string; client_order_id: string | null; status: string; symbol: string; side: string | null; order_type: string | null; quantity: number | null; filled_quantity: number | null; average_price: number | null; placed_at: string | null; trigger_price: number | null; status_message: string | null; ours: boolean };
export type BrokerBookPosition = { symbol: string; instrument_token: string | null; net_quantity: number | null; average_price: number | null; last_price: number | null; realised: number | null; unrealised: number | null; day_pnl: number | null };
export type BrokerChoice = { key: string; label: string; connected: boolean; detail: string };
export type BrokerChoices = { selected: string; brokers: BrokerChoice[] };
export type BrokerSnapshot = { broker: string; fetched_at: string; stale: boolean; readable: boolean; detail: string; orders: BrokerBookOrder[]; positions: BrokerBookPosition[]; realised: number | null; unrealised: number | null; open_positions: number; working_orders: number; untracked_working: number };
export type TradingStatus = { state: "TRADING" | "PAUSED" | "BLOCKED" | "STOPPED" | "PAPER"; headline: string; detail: string; remedy: string; blocker: string | null; trading: boolean; can_resume: boolean; can_pause: boolean; emergency_stop_active: boolean };
export type NotificationToggle = { key: string; label: string; help: string; value: boolean };
export type NotificationCatalog = { toggles: NotificationToggle[]; always_sent: string[] };
export type SetupStatus = { needs_first_admin: boolean };
export type ManagedUser = { id: string; email: string; role: "ADMIN" | "TRADER" | "VIEWER"; is_active: boolean; locked: boolean; created_at: string };
export type ChecklistItem = { id: string; title: string; done: boolean; detail: string; workspace: string; tab: string | null; required: boolean };
export type BuilderTemplate = { strategy_type: string; name: string; about: string; prerequisites: string[]; defaults: PaperStrategy; status?: "VETTED" | "ARCHIVED"; verdict?: string };
export type BuilderExisting = { id: string; name: string; strategy_type: string; mode: "OFF" | "PAPER" | "LIVE"; version: number; configuration: PaperStrategy };
export type BuilderCatalog = { templates: BuilderTemplate[]; strategies: BuilderExisting[] };
export type BuilderInstrument = { instrument_token: string; symbol: string };
export type WatchShare = { instrument_key: string; symbol: string; name: string; in_nifty200: boolean; index?: string | null; known: boolean; sector: string | null; live_eligible?: boolean };
export type WatchlistView = { source: string; benchmark: string; benchmark_name: string; benchmarks: { key: string; name: string }[]; shares: WatchShare[]; applies: string; max_shares: number; updated_at: string | null; live_max_shares?: number; live_instruments?: string[] | null; live_all?: boolean; live_ranked_to?: number | null; nifty200?: WatchShare[]; refresh?: { automatic: boolean; as_of: string; short_history: string[] } };
export type WatchlistRefresh = { as_of: string; added: WatchShare[]; removed: WatchShare[]; count: number };
export type WatchSearchResult = { instrument_key: string; symbol: string; name: string; in_nifty200: boolean; index?: string | null; source: string; sector: string | null };
export type User = { email: string; role: "ADMIN" | "TRADER" | "VIEWER"; is_active: boolean };
export type ServiceStatus = { status: string; detail: string; checked_at: string };
export type QueuedResearch = { job_id: string; job_type: string; status: string; research_window_open: boolean; detail: string };
export type ResearchJob = { id: string; job_type: string; status: string; attempts: number; max_attempts: number; cancel_requested: boolean; result: Record<string, unknown> | null; failure_detail: string | null; worker_id: string | null; created_at: string; started_at: string | null; heartbeat_at: string | null; finished_at: string | null };
export type ResearchDataset = { id: string; name: string; status: string; timeframe: string; source: string; price_adjustment: string; start_date: string; end_date: string; instrument_count: number; row_count: number; content_sha256: string | null; sessions: number; complete_instrument_sessions: number; instrument_sessions: number; created_at: string; finalized_at: string | null; build?: DatasetBuild | null };
export type DatasetBuild = { job_id: string; status: string; files: number; files_expected: number | null; stopped_early: string | null; failure_detail: string | null; queued_at: string | null; finished_at: string | null };
export type NewDataset = { name: string; universe: "nifty200" | "watchlist" | "liquid_nse"; timeframe: "1minute" | "5minute" | "day"; start: string; end: string };
export type ForwardVariant = { trades: number; mean_net_r: number | null; se: number | null; mean_minus_2se: number | null; win_rate: number | null; rupees: number; days: number; decision: string };
export type ForwardTrade = Record<string, string>;
export type ForwardResult = { title: string; rule: string; forward_start: string; primary: string; decision_trades: number; decision_rule: string; ran_at: string; log: string[]; sessions: number; last_session: string | null; summary: Record<string, ForwardVariant>; trades: ForwardTrade[]; setups: ForwardTrade[] };
export type StudyRun = { study: string; title: string; prereg: string; job: ResearchJob };
export type ForwardDesk = { desk: string; title: string; rule: string; schedule: string; latest_job: ResearchJob | null; result: ForwardResult | null; result_job_id: string | null; result_finished_at: string | null };
export type ResearchHypothesis = { id: string; title: string; statement: string; rationale: string | null; status: string; created_at: string };
export type ResearchExperiment = { id: string; hypothesis_id: string; name: string; dataset_id: string; instruments: string[]; strategy: Record<string, unknown>; parameter_grid: Record<string, unknown[]>; variants: number; selection_start: string; selection_end: string; holdout_start: string; holdout_end: string; train_sessions: number; test_sessions: number; success_mean_r: number; status: string; chosen_index: number | null; chosen_parameters: Record<string, unknown> | null; holdout_used: boolean; verdict: string | null; registered_at: string | null; created_at: string };
export type ResearchStudy = { id: string; title: string; decided_on: string; desk: "intraday" | "swing" | "portfolio" | "fo"; question: string; data: string; result: string; verdict: "PASS" | "CONSISTENT" | "PROMISING" | "FAIL" | "INCONCLUSIVE" | "FINDING" | "OPEN"; holdout: "none" | "sealed" | "spent"; lesson: string; docs: { label: string; path: string }[]; source: "script" | "app" };
export type ResearchStat = { trades: number; mean_r: number | null; stdev_r?: number | null; t_stat?: number | null; win_rate?: number | null; ci95_mean_r?: [number, number] | null };
export type ResearchResult = { kind: string; code_fingerprint: string; dataset_sha256: string; summary: Record<string, unknown>; created_at: string };
export type ResearchExperimentDetail = ResearchExperiment & { results: ResearchResult[] };
export type NewExperiment = { hypothesis_id: string; name: string; dataset_id: string; strategy_id: string; instruments: string[]; parameter_grid: Record<string, unknown[]>; selection_start: string; selection_end: string; holdout_start: string; holdout_end: string; train_sessions: number; test_sessions: number; success_mean_r: number };
export type ResearchWorkerStatus = { status: string; detail: string; last_seen: string | null; research_window_open: boolean; window_detail: string; queued: number; running: number; worker_commit?: string | null; api_commit?: string; same_code?: boolean | null };
export type BuildStatus = { commit: string; source_fingerprint: string };
export type Overview = { mode: string; live_trading_enabled: boolean; api: ServiceStatus; database: ServiceStatus; redis: ServiceStatus; scanner: ServiceStatus; market_data: ServiceStatus; firstock: ServiceStatus; telegram: ServiceStatus; calendar?: ServiceStatus | null; build?: BuildStatus | null };
export type ScannerStatus = { status: string; last_heartbeat: string | null; detail: string; worker_restart_count: number };
export type MarketSession = { phase: string; trading_day: boolean; reason: string; local_timestamp: string; session_date: string | null; regular_open: string | null; regular_close: string | null; is_special_session: boolean };
export type ScannerMoment = { id: string; instrument_token: string; script_name: string; at: string; strategy_name: string; side: "LONG" | "SHORT" | null; score: number; reason: string };
export type ScannerStrategyDay = { strategy_id: string; strategy_name: string; checks: number; outside_hours: number; scored: number; accepted: number; best_score: number };
export type ScannerShareDay = { instrument_token: string; script_name: string; last_close: number | null; accepted: number; scored: number; blocked: number; best: ScannerMoment | null };
export type ScannerDay = { session_date: string; sessions: string[]; totals: { checks: number; outside_hours: number; blocked_by_data: number; scored: number; accepted: number; shares: number; last_candle: string | null }; strategies: ScannerStrategyDay[]; reasons: { reason: string; count: number }[]; signals: ScannerMoment[]; near: ScannerMoment[]; shares: ScannerShareDay[] };
export type EvaluationPage = { total: number; items: ScannerEvaluation[] };
export type DataQuality = { script_name?: string; instrument_token: string; state: "GOOD" | "DEGRADED" | "STALE" | "INVALID"; reason: string; session_date: string; expected_bars: number; received_bars: number; missing_buckets: string[]; received_ticks: number; duplicate_ticks: number; out_of_order_ticks: number; invalid_ticks: number; average_latency_ms: number; max_latency_ms: number; last_exchange_timestamp: string | null; last_received_timestamp: string | null; observed_at: string; allows_signals: boolean; no_trade_minutes?: number; missing_data_minutes?: number; synthetic_candles?: number; stale_feed_minutes?: number; invalid_candles?: number };
export type ScannerEvaluation = { id: string; instrument_token: string; script_name?: string; session_date: string; candle_opened_at: string; strategy_id: string; strategy_name: string; strategy_version: number; status: "ACCEPTED" | "WATCHING" | "REJECTED"; decision_state: string; side: "LONG" | "SHORT" | null; reason: string; failed_conditions: string[]; data_quality_state: "GOOD" | "DEGRADED" | "STALE" | "INVALID" | "MISSING"; candle_close: number; candle_volume: number; score: number; score_breakdown: Record<string, number>; indicator_snapshot: Record<string, unknown>; entry_price: number | null; stop_price: number | null; target_price: number | null; quantity: number | null; risk_amount: number | null; created_at: string };
export type PaperSignal = { strategy_version?: string; id: string; instrument_token: string; script_name?: string; session_date: string; candle_opened_at: string; side: "LONG" | "SHORT"; status: string; entry_price: number; stop_price: number; target_price: number; quantity: number; score: number; score_breakdown: Record<string, number>; created_at: string };
export type PaperOrder = { id: string; paper_signal_id: string; client_order_id: string; instrument_token: string; session_date: string; side: "BUY" | "SELL"; order_type: string; order_role: string; status: string; quantity: number; filled_quantity: number; average_fill_price: number | null; limit_price: number | null; stop_price: number | null; fee_total: number; eligible_after: string; rejection_reason: string | null; created_at: string };
export type PaperPosition = { id: string; paper_signal_id: string; instrument_token: string; session_date: string; strategy_version: string; side: "LONG" | "SHORT"; status: string; initial_quantity: number; open_quantity: number; average_entry_price: number | null; average_exit_price: number | null; current_price: number | null; stop_price: number; target_price: number; realized_pnl: number; unrealized_pnl: number; fees_total: number; total_pnl: number; opened_at: string | null; closed_at: string | null };
export type PaperDayOrder = PaperOrder & { script_name: string; strategy: string; live_copy: boolean };
export type PaperDayPosition = PaperPosition & { script_name: string; strategy: string; live_copy: boolean };
export type PaperDayTotals = { trades: number; open_positions: number; wins: number; losses: number; scratches: number; gross_pnl: number; charges: number; net_pnl: number };
export type PaperDay = { session_date: string; totals: PaperDayTotals; pending_orders: number; live_copies: number; strategies: (PaperDayTotals & { strategy: string })[]; positions: PaperDayPosition[]; orders: PaperDayOrder[] };
export type PaperExecutionSummary = { orders: number; pending_orders: number; fills: number; open_positions: number; realized_pnl: number; unrealized_pnl: number; total_pnl: number; fees_total: number };
export type PaperRiskSummary = { session_date: string; daily_risk_limit: number; daily_risk_allocated: number; daily_risk_available: number; maximum_open_positions: number; active_reservations: number; open_positions: number; exposure_limit: number; current_exposure: number; exposure_available: number; leverage_multiplier: number; rejected_reservations: number };
export type LiveActivation = { id: string | null; armed: boolean; reason: string; expires_at: string | null; revoked_at: string | null; revoked_reason: string | null; blocking_gates: string[] };
export type LiveReconciliation = { id: string; status: string; safe_to_trade: boolean; internal_orders: number; external_orders: number; unknown_orders: number; detail: string; findings: { kind?: string; severity?: string; detail?: string }[]; created_at: string };
export type BacktestStrategyMetric = { strategy_id: string; strategy_name: string; strategy_version: number; trades: number; winners: number; losers: number; win_rate: number; net_pnl: number; profit_factor: number | null };
export type BacktestSummary = { trades: number; winners: number; losers: number; win_rate: number; net_pnl: number; profit_factor: number | null; initial_capital: number; final_equity: number; return_percent: number; max_drawdown: number; equity_curve: { at: string | null; equity: number; drawdown: number }[]; strategy_comparison: BacktestStrategyMetric[] };
export type BacktestRun = { id: string; status: string; start_date: string; end_date: string; timeframe_seconds: number; instrument_tokens: string[]; source_candle_count: number; data_fingerprint: string; initial_capital: number; final_equity: number | null; net_pnl: number | null; max_drawdown: number | null; summary: BacktestSummary; failure_detail: string | null; created_at: string };
export type BacktestTrade = { id: string; strategy_id: string; strategy_name: string; strategy_version: number; instrument_token: string; session_date: string; side: string; quantity: number; signal_at: string; entered_at: string; exited_at: string; entry_price: number; exit_price: number; gross_pnl: number; fees_total: number; net_pnl: number; realized_r: number; exit_reason: string };
export type BacktestRunDetail = BacktestRun & { trades: BacktestTrade[] };
export type OmsReconciliation = { id: string; mode: string; status: string; internal_orders: number; external_orders: number; unknown_orders: number; detail: string; created_at: string };
export type ScheduledJob = { id: string; name: string; trigger: string; next_run_at: string | null; misfire_grace_time: number | null };
export type SchedulerStatus = { running: boolean; timezone: string; jobs: ScheduledJob[] };
export type ExecutionParityReport = {
  generated_at: string;
  live_trading_enabled: boolean;
  application_mode: string;
  portfolio_streamer: {
    enabled: boolean;
    status: string;
    detail: string;
    updated_at?: string | null;
    last_heartbeat: string | null;
    metrics: Record<string, number>;
    recent_events: {
      event_key: string;
      update_type: string;
      order_id: string | null;
      symbol: string | null;
      side: string | null;
      canonical_status: string;
      quantity: number;
      filled_quantity: number;
      pending_quantity: number;
      average_price: string | null;
      received_at: string;
    }[];
  };
  live_spreads: {
    available: boolean;
    instruments: number;
    avg_spread_bps?: number;
    median_spread_bps?: number;
    max_spread_bps?: number;
    above_20bps_count?: number;
    widest: { instrument_token: string; best_bid: number; best_ask: number; spread_bps: number; top5_bid_value: number; top5_ask_value: number }[];
  };
  microstructure_gates: { max_cost_to_risk_percent: number; max_entry_spread_bps: number; min_orderbook_depth_multiple: number };
  adaptive_chase_policy: { initial_offset_bps: number; step_bps: number; max_reprices: number; reprice_interval_seconds: number; max_chase_seconds: number; max_drift_bps: number; max_drift_r: number; allow_market_fallback: boolean };
  protective_invariants: { sl_order_type: string; upstox_market_protection_percent: number; paper_stop_limit_band_percent: number; cancel_before_exit: boolean; flatten_if_unprotected: boolean; exit_sweep_interval_seconds: number; submission_recovery_interval_seconds: number; reconciliation_interval_seconds: number; market_order_fallback_on_limit_miss: boolean };
  parity_summary: { matched_entries: number; partial_fills: number; avg_live_shortfall_bps: number | null; avg_paper_shortfall_bps: number | null; avg_live_minus_paper_bps: number | null };
  recent_matched: { signal_id: string; session_date: string; script_name: string; strategy_version: string; side: string; requested_quantity: number; live_filled_quantity: number; signal_price: number; paper_entry_price: number | null; live_entry_price: number; paper_shortfall_bps: number | null; live_shortfall_bps: number; live_minus_paper_bps: number | null }[];
};
export type LiveGate = { key: string; label: string; passed: boolean; detail: string };
export type LiveReadiness = { status: string; overall_ready: boolean; live_execution_available: boolean; checked_at: string; gates: LiveGate[] };
export type LiveReadinessHistory = { id: string; status: string; overall_ready: boolean; checked_at: string; checked_by_user_id: string | null };
export type MarketCandle = { opened_at: string; closed_at: string; open: number; high: number; low: number; close: number; volume: number };
export type ExecutionApprovalMode = "DISABLED" | "TELEGRAM_APPROVAL" | "AUTOMATIC";
export type LiveBroker = "NONE" | "UPSTOX" | "FIRSTOCK" | "FYERS";
export type SettingSpec = {
  key: string;
  group: string;
  group_label: string;
  label: string;
  help: string;
  unit: "INR" | "PERCENT" | "COUNT" | "MULTIPLE" | "POINTS" | "RATIO" | "TIME_IST" | "CHOICE" | "BOOLEAN";
  kind: "number" | "integer" | "boolean" | "time" | "choice";
  choices: string[];
  is_ceiling: boolean;
  effect: "IMMEDIATE" | "NEXT_SIGNAL" | "NEXT_SESSION";
  effect_label: string;
  value: unknown;
  minimum: number | null;
  maximum: number | null;
  exclusive_minimum: number | null;
  exclusive_maximum: number | null;
  last_changed_at: string | null;
};
export type EffectiveLimits = {
  capital: string;
  planned_risk_per_trade: string;
  daily_risk_budget: string;
  trades_the_budget_allows: number;
  configured_trade_ceiling: number;
  effective_trade_ceiling: number;
  binding_control: string;
  maximum_open_positions: number;
  exposure_ceiling: string;
  leverage_multiplier: string;
  daily_loss_limit: string;
  daily_loss_percent: string | null;
  daily_profit_target: string;
  daily_profit_percent: string | null;
  warnings: string[];
};
export type SettingsCatalog = {
  group_order: string[];
  group_labels: Record<string, string>;
  settings: SettingSpec[];
  effective: EffectiveLimits;
};
export type IndicatorSettings = {
  candle_timeframe_seconds: number;
  opening_range_minutes: number;
  ema_fast_period: number;
  ema_slow_period: number;
  atr_period: number;
  volume_lookback_candles: number;
  rvol_baseline_sessions: number;
  daily_history_sessions: number;
};
// "ENVIRONMENT" means nobody has saved these through the UI yet, so the
// deployment is still reading its .env. Worth showing rather than hiding.
export type IndicatorCatalog = { settings: SettingSpec[]; source: "DATABASE" | "ENVIRONMENT" };
export type ReconciliationStatus =
  | "MATCHED"
  | "ESTIMATED_CHARGES"
  | "BROKER_DATA_PENDING"
  | "MISMATCH"
  // A day we hold no local record of, rebuilt from the broker's own report.
  // The other four say what a comparison found; this one says there was
  // nothing to compare.
  | "RECONSTRUCTED";
// Every money field arrives as a string because the API sends Decimals: a
// rupee figure that round-trips through a JavaScript number is a rupee figure
// that can come back a paisa short.
export type HistoryTrade = {
  position_id: string;
  signal_id: string;
  session_date: string;
  instrument_token: string;
  script_name: string;
  side: string;
  strategy_version: string;
  status: string;
  execution_mode: "PAPER" | "LIVE";
  is_open: boolean;
  quantity: number;
  open_quantity: number;
  entry_price: string | null;
  exit_price: string | null;
  stop_price: string;
  target_price: string;
  opened_at: string | null;
  closed_at: string | null;
  gross_pnl: string;
  charges: string;
  net_pnl: string;
  unrealized_pnl: string;
  risk_amount: string;
  r_multiple: string | null;
  reconciliation: ReconciliationStatus;
  reconciliation_label: string;
  reconciliation_note: string;
  price_source: "BROKER" | "MODEL";
  slippage: string | null;
  broker: string | null;
};
export type HistoryDay = {
  session_date: string;
  trades: number;
  open_trades: number;
  wins: number;
  losses: number;
  scratches: number;
  win_rate_percent: string | null;
  gross_pnl: string;
  charges: string;
  net_pnl: string;
  unrealized_pnl: string;
  best_trade: string | null;
  worst_trade: string | null;
  live_trades: number;
  halt_reason: string | null;
  reconciliation: ReconciliationStatus;
  reconciliation_label: string;
  reconciliation_note: string;
  broker: string | null;
  broker_realized_pnl: string | null;
  broker_charges: string | null;
  /** Realised minus charges, as the broker's own statement nets the day. Null
   *  unless the broker reported both halves; never assembled in the browser. */
  broker_net_pnl: string | null;
  broker_fetched_at: string | null;
  /** Every figure on this day came from the broker because no local record of
   *  it survives. It carries no stop, target or strategy. */
  reconstructed: boolean;
};

/** One matched buy/sell pair, as the broker reported it. No stop, no target
 *  and no net: the first two are ours, and no broker publishes a per-trade
 *  cost for the third. */
export type BrokerTrade = {
  session_date: string;
  broker: string;
  script_name: string;
  isin: string | null;
  trade_type: string | null;
  quantity: number | null;
  buy_price: string | null;
  sell_price: string | null;
  gross_pnl: string | null;
  fetched_at: string | null;
};
export type HistoryOverview = {
  from_date: string;
  to_date: string;
  trading_days: number;
  trades: number;
  open_trades: number;
  wins: number;
  losses: number;
  scratches: number;
  win_rate_percent: string | null;
  gross_pnl: string;
  charges: string;
  net_pnl: string;
  best_day: string | null;
  worst_day: string | null;
  largest_win: string | null;
  largest_loss: string | null;
  average_win: string | null;
  average_loss: string | null;
  profit_factor: string | null;
  expectancy: string | null;
  charges_as_percent_of_gross: string | null;
  halted_days: number;
  live_trades: number;
  reconciliation_counts: Record<string, number>;
  reconciliation_labels: Record<string, string>;
  broker_realized_pnl: string | null;
  broker_charges: string | null;
  broker_net_pnl: string | null;
  /** How many of the period's days the broker has settled, and how many live
   *  days are still waiting on its figures. */
  broker_days: number;
  days_pending_broker: number;
};
export type ExecutionQuality = {
  from_date: string;
  to_date: string;
  verdict: string;
  notes: string[];
  signals: number;
  accepted: number;
  refused: number;
  refusals: Record<string, number>;
  sent: number;
  filled: number;
  unknown_fills: number;
  fill_rate_percent: string | null;
  acceptance_percent: string | null;
  entry_slippage_trades: number;
  entry_slippage_average: string | null;
  entry_slippage_worst: string | null;
  trade_slippage_trades: number;
  trade_slippage_total: string;
  trade_slippage_average: string | null;
  trades: number;
  wins: number;
  losses: number;
  scratches: number;
  win_rate_percent: string | null;
  break_even_win_rate_percent: string | null;
  average_win: string | null;
  average_loss: string | null;
  gross_per_trade: string | null;
  net_per_trade: string | null;
  average_r: string | null;
  gross: string;
  charges_estimated: string;
  charges_broker: string | null;
  charges_per_trade: string | null;
  charges_percent_of_gross: string | null;
  charge_days_settled: number;
  charge_days_pending: number;
  strategies: {
    strategy_version: string;
    trades: number;
    wins: number;
    net: string;
    net_per_trade: string | null;
    average_r: string | null;
  }[];
};

export type HistoryOrder = {
  order_id: string;
  client_order_id: string;
  order_role: string;
  order_type: string;
  side: string;
  status: string;
  quantity: number;
  filled_quantity: number;
  average_fill_price: string | null;
  limit_price: string | null;
  stop_price: string | null;
  fee_total: string;
  rejection_reason: string | null;
  created_at: string;
};
export type HistoryFill = {
  fill_id: string;
  order_id: string;
  side: string;
  quantity: number;
  price: string;
  gross_value: string;
  slippage_amount: string;
  brokerage: string;
  stt: string;
  exchange_charge: string;
  gst: string;
  sebi_charge: string;
  stamp_duty: string;
  total_fees: string;
  occurred_at: string;
};
export type HistoryTradeDetail = { trade: HistoryTrade; orders: HistoryOrder[]; fills: HistoryFill[] };
export type BrokerFetchResult = {
  session_date: string;
  broker: string;
  realized_pnl: string | null;
  charges: string | null;
  turnover: string | null;
  trade_count: number | null;
  fetched_at: string;
  note: string;
};
export type HistoryRange = { from_date?: string; to_date?: string; mode?: "PAPER" | "LIVE"; broker?: string; strategy?: string };
export type StrategyResult = { strategy: string; execution_mode: "LIVE" | "PAPER"; trades: number; open_trades: number; wins: number; losses: number; scratches: number; win_rate_percent: string | null; gross_pnl: string; charges: string; net_pnl: string; average_r: string | null; best_trade: string | null; worst_trade: string | null };
export type SwingSettingsView = {
  settings: SettingSpec[];
  group_order: string[];
  group_labels: Record<string, string>;
  effective: { risk_per_trade: number; heat_cap: number; largest_position: number; trades_the_cap_allows: number };
  schedule: { quiet_hours: string; plan_after: string; entry: string; results_avoid_days: number; results_exit_days: number };
  saved: boolean;
};
export type RiskPreset = { key: string; label: string; description: string; controls: Record<string, number>; effective: EffectiveLimits };
export type SettingRevision = { created_at: string; changed_keys: string[]; risk_increased: string[]; changed_by_user_id: string | null };
export type SwingPosition = {
  id: string;
  symbol: string;
  sector: string | null;
  strategy: string;
  status: "PLANNED" | "OPEN" | "CLOSED" | "CANCELLED";
  plan_date: string;
  entry_trigger: number;
  quantity: number;
  initial_stop: number;
  stop: number;
  target: number | null;
  risk: number;
  entry_price: number | null;
  entry_date: string | null;
  last_close: number | null;
  last_close_date: string | null;
  unrealised: number | null;
  r_now: number | null;
  holding_days: number;
  max_holding_days: number;
  partial_done: boolean;
  next_action: string | null;
  exit_date: string | null;
  exit_reason: string | null;
  net_pnl: number | null;
  charges: number | null;
  reasons: Record<string, number | string>;
};
export type SwingSummary = {
  enabled: boolean;
  paper_only: boolean;
  strategies: string[];
  status_note: string;
  last_processed: string | null;
  capital: number;
  risk_per_trade: number;
  heat_cap: number;
  max_open_positions: number;
  invested: number;
  open_risk: number;
  unrealised: number;
  realised: number;
  closed_trades: number;
  open_positions: SwingPosition[];
  planned: SwingPosition[];
};
export type DeskMode = "OFF" | "PAPER" | "LIVE" | "BOTH";
/** One desk on Settings > Desks & Trading, with its route already worked out. */
export type DeskSettings = {
  mode: DeskMode;
  broker: "NONE" | "UPSTOX" | "FIRSTOCK" | "FYERS";
  account: "1" | "2";
  live_strategies: string[];
  paper_strategies: string[];
  needs_login: boolean;
};
export type DesksView = {
  market_data_account: "1" | "2";
  accounts: { account: "1" | "2"; label: string; logged_in_until: string | null; auto_login_ready: boolean }[];
  change_blocked: string | null;
  intraday: DeskSettings;
  swing: DeskSettings;
  approval_mode: ExecutionApprovalMode;
  swing_live_on: boolean;
};
export type DeskChange = {
  mode?: DeskMode;
  broker?: DeskSettings["broker"];
  account?: "1" | "2";
  approval_mode?: ExecutionApprovalMode;
  confirm_live?: boolean;
};
export type TradingControls = { intraday_desk_enabled?: boolean; swing_desk_enabled?: boolean; intraday_desk_trades?: Exclude<DeskMode, "OFF">; swing_desk_trades?: Exclude<DeskMode, "OFF">; account_capital: number; risk_per_trade_percent: number; maximum_daily_risk_percent: number; maximum_open_positions: number; maximum_open_exposure_percent: number; maximum_daily_trades: number; daily_loss_limit?: number; minimum_score: number; minimum_rr: number; volume_multiplier: number; retest_tolerance_percent: number; minimum_ema_spread_percent: number; stop_atr_multiple: number; min_stop_distance_percent: number; max_cost_to_risk_percent?: number; max_entry_spread_bps?: number; min_orderbook_depth_multiple?: number; trade_start_time: string; trade_cutoff_time: string; intraday_leverage_enabled?: boolean; intraday_leverage_multiplier?: number; execution_approval_mode?: ExecutionApprovalMode; live_broker?: LiveBroker; portfolio_live_broker?: "SAME" | LiveBroker; live_entry_order_type?: "MARKET" | "LIMIT"; entry_slippage_cap_percent?: number; entry_slippage_cap_r?: number; universe_max_share_price?: number; universe_min_share_price?: number; session_square_off_time?: string };
export type ExitRules = {
  stop_rule: "WIDEST_OF_STRUCTURE_ATR_PERCENT";
  stop_atr_multiple: number | null;
  min_stop_distance_percent: number | null;
  target_rule: "RR_MULTIPLE" | "ATR_MULTIPLE";
  target_rr: number | null;
  target_atr_multiple: number;
  trailing_rule: "NONE" | "BREAKEVEN_AT_R" | "ATR_TRAIL";
  trailing_trigger_r: number;
  trailing_atr_multiple: number;
  time_exit_minutes: number | null;
  square_off_time: string | null;
};
export type StrategyEvidence = {
  source: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate_percent: string | null;
  net_pnl: string;
  gross_pnl: string;
  charges: string;
  average_r: string | null;
  from_date: string | null;
  to_date: string | null;
  out_of_sample: boolean;
  sufficient: boolean;
  shortfall: number;
};
export type StrategyVersionChange = { at: string; version: number; changed_keys: string[]; risk_increased: string[] };
export type StrategyRecentSignal = {
  id: string;
  session_date: string;
  instrument_token: string;
  side: string;
  status: string;
  score: number;
  entry_price: string;
  stop_price: string;
  target_price: string;
  created_at: string;
};
export type StrategyDetail = {
  configuration: PaperStrategy;
  strategy_name: string;
  prerequisites: string[];
  purpose: string;
  regime: string;
  entry: string;
  does_not: string;
  required_inputs: string[];
  exit_plan: string[];
  limits: Record<string, unknown>;
  signals_last_30_days: number;
  last_signal_on: string | null;
  backtest: StrategyEvidence;
  forward: StrategyEvidence;
  verdict: "NOT_ENOUGH_EVIDENCE" | "NEGATIVE" | "INCONCLUSIVE" | "PROMISING";
  verdict_label: string;
  verdict_headline: string;
  verdict_caveats: string[];
  version_history: StrategyVersionChange[];
  recent_signals: StrategyRecentSignal[];
};
export type StrategyMode = "OFF" | "PAPER" | "LIVE";
export type SwingLiveSettings = {
  enabled: boolean; capital: number; risk_per_trade_percent: number; max_open_positions: number; max_per_sector: number;
  heat_cap_percent: number; max_position_percent: number; alert_drawdown_percent: number; halt_drawdown_percent: number;
  entry_band_percent: number; stop_band_percent: number; exit_band_percent: number;
};
export type SwingLiveLine = {
  n: number; token: string; symbol: string; sector: string; strategy: string; trigger: string; initial_stop: string; target: string;
  quantity: number; risk: string; status: string; filled: number; average_price: string | null; detail: string; order_type?: string;
};
export type SwingLivePlan = {
  id: string; created_on: string; for_session: string; status: string; lines: SwingLiveLine[]; refused: [string, string, string][];
  warnings: string[]; equity?: string; peak_equity?: string; drawdown?: string;
  exits_at_open?: { symbol: string; quantity: number; reason: string }[];
};
export type SwingLivePosition = {
  id: string; token: string; symbol: string; strategy: string; entry_date: string; entry_price: string; quantity: number; remaining: number;
  stop: string; target: string; initial_stop: string; holding_days: number; max_holding_days: number; partial_done: boolean;
  exit_next_open: string | null; protected_on: string | null; last_close?: string; exit_reason?: string; exit_date?: string; net_pnl?: string;
};
export type SwingLiveBook = {
  started_on: string; capital: string; realised: string; peak_equity: string; positions: SwingLivePosition[];
  closed: SwingLivePosition[]; halted: string | null; reconciled_on: string | null; warnings: string[];
};
export type SwingLiveView = {
  /** Why Settings > Desks & Trading stops real buys, or null. */
  desk_block?: string | null;
  settings: SwingLiveSettings; defaults: SwingLiveSettings; live_strategies: string[];
  book: SwingLiveBook | null; plan: SwingLivePlan | null; today: string;
};
export type SwingStrategy = { id: string; name: string; mode: StrategyMode; live_available: boolean; live_blocked_reason: string; evidence: string };
export type IntradayCharges = { slippage_bps: number; participation_percent: number; brokerage_percent: number; brokerage_cap: number; stt_sell_percent: number; exchange_transaction_percent: number; gst_percent: number; sebi_percent: number; stamp_duty_buy_percent: number };
export type SwingCharges = { brokerage_per_order: number; stt_percent: number; exchange_transaction_percent: number; sebi_percent: number; stamp_duty_buy_percent: number; gst_percent: number; dp_charge_per_sale: number };
export type RoundTrip = { trade_value: number; buy: number; sell: number; total: number; lines: Record<string, number> };
export type CredentialField = { name: string; label: string; kind: "secret" | "identifier" | "text" | "boolean"; help: string; configured: boolean; source: "screen" | "server file" | null; shown: string | null; value: boolean | null };
export type UpstoxAccountView = { fields: CredentialField[]; login_ready: boolean; auto_login_ready: boolean; token_valid_until: string | null; account: "1" | "2"; label: string; active: boolean; roles?: string[] };
export type BrokerRow = { symbol: string; quantity: number | null; average_price: number | null; last_price: number | null; pnl: number | null; product: string | null };
export type BrokerOrderRow = { symbol: string; side: string | null; quantity: number | null; filled: number | null; status: string | null; order_type: string | null; price: number | null; trigger: number | null; placed_at: string | null; order_id: string | null };
export type BrokerAccount = { broker: string; fetched_at: string; funds_available: number | null; positions: BrokerRow[]; holdings: BrokerRow[]; orders: BrokerOrderRow[]; warnings: string[] };
export type ConnectionsView = {
  encryption_ready: boolean;
  upstox: UpstoxAccountView;
  upstox_accounts: { active: "1" | "2"; switch_blocked: string | null; accounts: UpstoxAccountView[]; switches: { account: "1" | "2"; at: string; reason: string }[] };
  fyers: { fields: CredentialField[]; login_ready: boolean; auto_refresh_ready: boolean; token_valid_until: string | null; refresh_valid_until: string | null };
  firstock: { fields: CredentialField[]; login_ready: boolean };
  zerodha: { fields: CredentialField[]; login_ready: boolean; token_valid_until: string | null };
  roles: { job: string; broker: string; note: string }[];
  telegram: { fields: CredentialField[]; ready: boolean };
};
export type DiagnosticReport = { name: string; title: string; help: string; options: string[]; when: string };
export type TodayCheck = { key: string; title: string; status: "ok" | "warn" | "fail" | "info"; detail: string };
export type TodayChecks = { checked_at: string; checks: TodayCheck[] };
export type DiagnosticRun = { name: string; command: string; exit_code: number; output: string; started_at: string; seconds: number; truncated: boolean };
export type SwingJob = { id: string; status: "queued" | "running" | "done" | "failed"; started_at: string; finished_at: string | null; detail: string };
export type SwingJobs = { market_hours: boolean; research_window_open?: boolean; jobs: Partial<Record<"backfill" | "backtest", SwingJob>> };
export type SwingMetrics = { trades: number; wins: number; win_rate: number; net_pnl: number; charges: number; per_trade: number; average_r: number; profit_factor: number | null; max_drawdown: number; average_holding_days: number };
export type SwingBacktestRun = {
  id: string; finished_at: string; years: number; from_date: string | null; to_date: string | null; out_of_sample_from: string | null;
  strategies: string[]; shares_with_data: number; charges: SwingCharges;
  in_sample: SwingMetrics; out_of_sample: SwingMetrics; per_strategy: Record<string, { in_sample: SwingMetrics; out_of_sample: SwingMetrics }>;
  exits: Record<string, number>; skipped: Record<string, number>;
};
export type SwingCoverage = {
  from_date: string; to_date: string; index_days: number; last_index_day: string | null; minimum_sessions: number;
  counts: Record<"complete" | "gaps" | "short" | "empty", number>;
  shares: { symbol: string; instrument_token: string; sessions: number; first: string | null; last: string | null; missing: number; status: string }[];
  suspects: { symbol: string; instrument_token: string; ex_date: string; previous_close: number; open: number; jump: number; nearest_factor: number; confirmed: boolean }[];
};
export type CorporateEvent = { id: string; symbol: string | null; instrument_token: string; event_type: string; ex_date: string; price_factor: number | null; amount: number | null; confirmed: boolean; source: string; note: string | null };
export type ConnectionCheck ={ ok: boolean; detail: string; checked_at: string };
export type ChargesView = { intraday: IntradayCharges; swing: SwingCharges; intraday_example: RoundTrip; swing_example: RoundTrip };
export type PaperStrategy = { id: string; name: string; enabled: boolean; live_orders: boolean; strategy_type: string; version: number; universe: string[]; allowed_sides: string[]; allowed_sessions: string[]; max_trades_per_day: number; max_trades_per_side: number | null; cooldown_minutes: number; risk_per_trade_percent: number | null; minimum_score: number; minimum_rr: number; volume_multiplier: number; retest_tolerance_percent: number; minimum_ema_spread_percent: number; rs_threshold_percent: number | null; max_position_value?: number | null; top_by_opening_volume?: number | null; entry_trigger?: "CANDLE_CLOSE" | "LOW_BREAK"; skip_near_price_band?: boolean; exit_rules: ExitRules };
export type UniverseEntry = { instrument_token: string; script_name: string; session_date: string; rank: number; score: number; selected: boolean; eligible: boolean; rejection_reason: string | null; liquidity_score: number; volatility_score: number; gap_score: number; trend_score: number; metrics: Record<string, number> };
export type UniverseSummary = { session_date: string; enabled: boolean; universe_size: number; total_candidates: number; eligible: number; selected: number; last_built_at: string | null };
export type ScoreBucket = { samples: number; win_rate_percent: number; average_realized_r: number };
export type ScoreComponentInsight = { component: string; threshold: number; lift_r: number; above: ScoreBucket; below: ScoreBucket };
export type ScoreAnalysis = { resolved_signals: number; insufficient_data: boolean; overall?: ScoreBucket; components: ScoreComponentInsight[] };
export type SweepMetrics = { trades: number; wins: number; losses: number; win_rate_percent: number; net_pnl: number; return_percent: number; profit_factor: number | null; average_realized_r: number };
export type SweepCombination = { index: number; parameters: Record<string, number>; in_sample: SweepMetrics; validation: SweepMetrics; proven: boolean };
export type BacktestSweep = { id: string; status: string; strategy_id: string; start_date: string; end_date: string; validation_fraction: number; instrument_tokens: string[]; parameter_grid: Record<string, number[]>; combination_count: number; best_index: number | null; promoted_index: number | null; combinations: SweepCombination[]; failure_detail: string | null; created_at: string };
export type DayType = { available: boolean; advisory: boolean; day_type: string | null; allowed_sides: string[]; reasons: string[]; metrics: Record<string, number | string | null>; version: string | null; session_date: string | null; computed_at: string | null; changes: { at: string; from: string | null; to: string }[] };
export type MarketRegime = { enabled: boolean; available: boolean; regime: string | null; score: number | null; allow_long: boolean | null; allow_short: boolean | null; size_multiplier: number | null; reason: string | null; components: Record<string, number>; vix: Record<string, unknown> | null; breadth: Record<string, unknown> | null; session_date: string | null; computed_at: string | null };
export type StrategyDefinition = { identifier: string; name: string; prerequisites: string[] };
export type StrategyMetric = { strategy_id: string; strategy_name: string; strategy_version: number; evaluations: number; accepted: number; rejected: number; watching: number; acceptance_rate: number; sessions: number; first_session: string | null; last_session: string | null };
export type StrategyDemotion = { rule: { fuse_trades: number; fuse_r: number; test_from: number; expected_r: number; rule_start: string }; since: Record<string, string>; last: Record<string, { trades: number; total_r: number; mean_r: number | null; upper_r: number | null; reason: string; demote: boolean; since: string; checked_on: string }> };
export type PortfolioLiveSettings = { enabled: boolean; variant: string; capital: number; limit_band_percent: number; mode: "MANUAL" | "APPROVE_AND_SEND"; broker: "ZERODHA" | "ROUTED"; monthly_sip: number; tax_regime: "RESIDENT" | "NRI_TDS"; plan_from_day?: number };

/** When the month's plan is made, in words: "the first trading day of the month" or "... from the 10th". */
export function planDayText(fromDay: number | undefined): string {
  const day = fromDay ?? 1;
  if (day <= 1) return "the first trading day of the month";
  const suffix = day % 10 === 1 && day !== 11 ? "st" : day % 10 === 2 && day !== 12 ? "nd" : day % 10 === 3 && day !== 13 ? "rd" : "th";
  return `the first trading day from the ${day}${suffix} of the month`;
}
export type PortfolioLiveLine = { n: number; side: "BUY" | "SELL"; token: string; symbol: string; quantity: number; ref_price: string; limit_price: string; reason: string; status: string; filled: number; average_price: string | null; detail: string; applied?: number; fill_source?: string };
export type FillReading = { source: "KITE" | "CSV" | "MANUAL"; read_at: string; filename?: string; lines: { n: number; filled: number; average_price: string | null }[]; outside: { symbol: string; side: string; quantity: number; average_price: string | null; note: string }[]; warnings: string[] };
export type PortfolioLivePlan = { id: string; created_on: string; month: string; variant: string; mode?: string; rehearsal?: boolean; status: string; lines: PortfolioLiveLine[]; warnings: string[]; refused: string | null; value?: string; peak_value?: string; drawdown?: string; buys_halted?: boolean; cash?: string; signal_date?: string; reading?: FillReading | null; confirmations?: { at: string; tds: string; cash_change: string }[] };
export type PortfolioLive = { settings: PortfolioLiveSettings; book: { started_on: string; contributed: string; cash: string; peak_value: string; sip_total?: string; rehearsal?: boolean; lots: { token: string; symbol: string; quantity: number; buy_date: string; price: string }[] } | null; can_rehearse?: boolean; plan: PortfolioLivePlan | null; today: string; next_plan_day?: string | null; calendar_missing_year?: number | null; disclaimer: string; tax: { tds_estimated: string; tds_actual: string; refunds: string }; zerodha: { token_valid_until: string | null }; order_text: string; variants?: PortfolioVariantInfo[] };
export type PortfolioHoldingRow = { token: string; symbol: string; sector: string; quantity: number; buy_date: string; buy_price: number; cost: number; last_close: number | null; at_cost?: boolean; value: number | null; pnl: number | null; pnl_pct: number | null; weight_pct: number | null; days_held: number; term: "STCG" | "LTCG"; days_to_ltcg: number };
export type PortfolioCurvePoint = { month: string; contributed: number; value: number; benchmark_value: number; nav_index: number; benchmark_index: number; drawdown_pct: number; benchmark_drawdown_pct: number };
export type PortfolioSectorSlice = { sector: string; value: number; weight_pct: number; symbols: string[] };
export type PortfolioLedgerEntry = { kind: "CASH" | "TAX_REFUND"; type?: "TRANSFER" | "CORRECTION"; date: string; amount: string; note: string };
export type PortfolioAnalytics = {
  today: string;
  variant: string;
  enabled: boolean;
  mode: string;
  book: { started_on: string | null; contributed: number; withdrawn: number; cash: number; value: number; gain: number; prices_as_of: string | null; months: Record<string, { attempts?: number; done?: string }> } | null;
  holdings: PortfolioHoldingRow[];
  sectors: PortfolioSectorSlice[];
  ledger: PortfolioLedgerEntry[];
  rule_curve: { source: string; points: PortfolioCurvePoint[]; xirr: number | null; benchmark_xirr: number | null; max_drawdown_pct: number | null };
};
export type PortfolioSleeve = { variant: string; weight: number };
export type PortfolioBacktestMetrics = { months?: number; total_return_pct?: number | null; cagr_pct?: number | null; ann_vol_pct?: number | null; sharpe?: number | null; sortino?: number | null; max_dd_pct?: number | null; calmar?: number | null };
export type PortfolioBacktestYear = { year: number; months: number; return_pct: number; nifty_pct: number; excess_pct: number };
export type PortfolioBacktestResult = {
  variant: string;
  study_name: string;
  start_date: string;
  end_date: string;
  first_month: string;
  last_month: string;
  initial_capital: number;
  monthly_sip: number;
  contributed: number | null;
  final_value: number | null;
  fees: number | null;
  tax: number | null;
  portfolio: PortfolioBacktestMetrics;
  nifty: PortfolioBacktestMetrics;
  excess_cagr_pct: number | null;
  curve: PortfolioCurvePoint[];
  years: PortfolioBacktestYear[];
  note: string;
};
export type PortfolioBacktestRun = {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  queued_at: string | null;
  finished_at: string | null;
  params: { variant: string; start_date: string; end_date: string; initial_capital: number; monthly_sip: number };
  detail: string;
  result: PortfolioBacktestResult | null;
};
export type PortfolioBacktests = {
  variants: { id: string; name: string; study_name: string }[];
  earliest: string;
  today: string;
  research_window_open: boolean;
  note: string;
  runs: PortfolioBacktestRun[];
};
export type PortfolioSleevePlan = {
  sleeves: PortfolioSleeve[];
  rebalance_day: number;
  preset: string | null;
  presets: { id: string; label: string; sleeves: PortfolioSleeve[] }[];
  targets: { symbol: string; weight_pct: number; sleeves: string[] }[];
  as_of: string | null;
  live_variant: string;
  applies_to_live: boolean;
  note: string;
};
export type SafetyStatus = { paper_tracking_enabled: boolean; application_mode: string; live_trading_enabled: boolean; live_execution_available: boolean; emergency_stop_active: boolean; emergency_stop_reason: string | null; emergency_stop_source: string | null; emergency_stop_at: string | null };
export type CloseAllResult = { ran: boolean; complete: boolean; detail: string; cancelled: number; cancel_problems: string[]; lines: { symbol: string; action: string; detail: string }[] };
export type DrawdownBreaker = { level: "OK" | "REDUCED" | "HALTED" | "WEEK_HALTED" | string; blocks_entries: boolean; risk_multiplier: string; detail: string; capital: string; baseline_date: string; cumulative_net: string; peak_net: string; drawdown_rs: string; week_net: string; reduce_at_rs: string; halt_at_rs: string; week_halt_at_rs: string; last_reset_reason: string | null; last_reset_at: string | null };
export type TelegramStatus = { configured: boolean; webhook_configured: boolean; inbound_enabled: boolean; detail: string; webhook_registered?: boolean | null; webhook_detail?: string | null };
export type BrokerControls = { upstox_paper_enabled: boolean; firstock_feed_enabled: boolean };
export type UpstoxOAuthStart = { authorization_url: string };
export type AutoAuthStatus = { enabled: boolean; configured: boolean; last_run_at: string | null; last_success: boolean | null; expires_at: string | null; error: string | null; next_run: string | null };
export type AutoAuthTriggerResponse = { status: string; expires_at: string | null; error: string | null };
export type InstrumentRefreshResponse = { status: string; instrument_count: number; missing_keys: string[]; fetched_at: string };
export type FirstockBrokerStatus = { configured: boolean; user_id_masked: string | null; websocket_status: string; detail: string; updated_at: string | null; subscription_count: number };
export type UserSession = { id: string; created_at: string; expires_at: string; ip_address: string | null; user_agent: string | null };
export type AuditLog = { id: string; event_type: string; created_at: string; user_id: string | null; ip_address: string | null; message: string | null; metadata_json: Record<string, unknown> };
export type UnresolvedSubmission = {
  id: string;
  client_order_id: string;
  trading_symbol: string;
  transaction_type: string;
  quantity: number;
  status: string;
  resolution_attempts: number;
  resolution_detail: string | null;
  created_at: string;
};

function csrfToken(): string | undefined {
  return document.cookie.split("; ").find((value) => value.startsWith("csrf_token="))?.split("=")[1];
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

let refreshInFlight: Promise<boolean> | null = null;

async function refreshAccessToken(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      const token = csrfToken();
      const response = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", ...(token ? { "X-CSRF-Token": decodeURIComponent(token) } : {}) },
      });
      return response.ok;
    })().finally(() => { refreshInFlight = null; });
  }
  return refreshInFlight;
}

/** One validation problem, as a sentence naming the field it is about.
 *
 * `loc` arrives as ["body", "instrument_tokens", 0]: the leading "body" or
 * "query" names the part of the request rather than anything the person
 * filled in, and a trailing index is noise on a message that already says
 * "at least 1 item". Pydantic also prefixes its own custom errors with
 * "Value error, ", which reads as a stutter in a toast.
 */
function problemLine(item: unknown): string {
  if (typeof item === "string") return item;
  if (!item || typeof item !== "object") return "";
  const { loc, msg } = item as { loc?: unknown; msg?: unknown };
  const text = (typeof msg === "string" ? msg : "").replace(/^Value error,\s*/, "");
  const field = Array.isArray(loc)
    ? loc.filter((part) => typeof part === "string" && part !== "body" && part !== "query").join(".")
    : "";
  if (field && text) return `${field}: ${text}`;
  return text || field;
}

/** What to show for a failed response.
 *
 * `detail` was typed as a string and handed straight to `ApiError`. FastAPI
 * answers a 422 with a **list of objects**, so the list was coerced by
 * `Error` and every validation failure in the app surfaced as
 * "[object Object]" — the Backtesting lab most visibly, because its form
 * posts a date range and an instrument list that are easy to get wrong. The
 * cast was the bug: it told the compiler a shape the server does not send.
 */
function errorMessage(detail: unknown, status: number): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const lines = detail.map(problemLine).filter(Boolean);
    if (lines.length) return lines.join("; ");
  }
  if (detail && typeof detail === "object") {
    const line = problemLine(detail);
    if (line) return line;
  }
  return `Request failed (${status})`;
}

async function request<T>(path: string, init?: RequestInit, allowRefresh = true): Promise<T> {
  const method = init?.method?.toUpperCase() ?? "GET";
  const csrf = ["POST", "PUT", "PATCH", "DELETE"].includes(method) && path !== "/auth/login" ? csrfToken() : undefined;
  const response = await fetch(`/api/v1${path}`, { ...init, credentials: "include", headers: { "Content-Type": "application/json", ...(csrf ? { "X-CSRF-Token": decodeURIComponent(csrf) } : {}), ...(init?.headers ?? {}) } });
  if (response.status === 401 && allowRefresh && !["/auth/login", "/auth/refresh"].includes(path)) {
    if (await refreshAccessToken()) return request<T>(path, init, false);
  }
  if (!response.ok) { const body = await response.json().catch(() => null) as { detail?: unknown } | null; throw new ApiError(errorMessage(body?.detail, response.status), response.status); }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

/** Only the parameters that were actually given; an empty `to_date=` is not the same as omitting it. */
function historyQuery(range: Record<string, string | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(range)) if (value) params.set(key, value);
  const query = params.toString();
  return query ? `?${query}` : "";
}

function brokerBookQuery({ broker, force }: { broker?: string; force?: boolean }): string {
  const parts: string[] = [];
  if (broker) parts.push(`broker=${encodeURIComponent(broker)}`);
  if (force) parts.push("force=true");
  return parts.length ? `?${parts.join("&")}` : "";
}

export type ResultsCalendar = { days: Record<string, { symbols: string[]; sources: string[] }>; updated_at?: string };
export type DataInventory = {
  as_of: string;
  database: {
    size: string;
    candles: { timeframe_seconds: number; shares: number; rows: number; first: string; last: string }[];
    tables: { name: string; size: string; rows: number }[];
  };
  research: { name: string; candles: string; period: string; shares: string; size: string; where: string }[];
  files: { name: string; where: string; size: string }[];
};
export type ResultsUpload = { parsed: { rows: number; kind: string | null; nifty200: number; other: number }; event_days_added: string[]; calendar: ResultsCalendar };
export type ManualDeskSettings = {
  enabled: boolean;
  capital: number;
  risk_per_trade_percent: number;
  max_position_percent: number;
  max_sector_percent: number;
  max_open_risk_percent: number;
  monthly_loss_stop_percent: number;
  max_positions: number;
  invested_strong_percent: number;
  invested_range_percent: number;
  invested_weak_percent: number;
  risk_multiplier_strong: number;
  risk_multiplier_range: number;
  risk_multiplier_narrow: number;
  risk_multiplier_weak: number;
  slippage_bps: number;
  max_turnover_percent: number;
  universe: "WATCHLIST" | "NIFTY200";
  candidates: number;
  max_ideas: number;
  max_holding_days: number;
  ai_model: "claude-sonnet-5-6" | "claude-opus-5-6" | "claude-haiku-5-5";
  ai_web_search: boolean;
  telegram: boolean;
};
export type ManualDeskSettingsView = { settings: ManualDeskSettings; limits: Record<string, number>; paper_only: boolean };
export type ManualNewsItem = { id: string; kind: string; day: string; published_at: string | null; symbol: string | null; category: string | null; headline: string; url: string | null; detail: { buy?: number; sell?: number; net?: number } };
export type ManualMarket = {
  enabled: boolean;
  sources: { id: string; label: string; ok?: boolean; state?: "OK" | "PARTIAL" | "FAILED"; checked_at?: string; last_ok?: string; count?: number; detail?: string | null }[];
  stale?: string[];
  results?: { day: string; symbol: string; status: string }[];
  flows: ManualNewsItem[];
  filings_day: string | null;
  filings: ManualNewsItem[];
  deals: ManualNewsItem[];
  surveillance: { day: string | null; shares: { symbol: string; measure: string }[] };
};
export type ManualData = {
  shares: number;
  minimum_sessions: number;
  counts: Record<"ready" | "short" | "gaps" | "stale" | "empty", number>;
  unknown_sector: string[];
  not_ready: { symbol: string; sector: string; sessions: number; first: string | null; last: string | null; status: "short" | "gaps" | "stale" | "empty" }[];
  splits: { symbol: string; ex_date: string; previous_close: number; open: number; factor: number; confirmed: boolean; adjusted: boolean }[];
  market_hours: boolean;
  job: { status: "running" | "done" | "failed"; started_at: string; finished_at: string | null; detail: string } | null;
};
export type ManualSource = { title: string; url: string; host: string };
export type ManualStance = "STRONG" | "RANGE" | "WEAK";
export type ManualIdea = {
  id: string;
  day: string;
  symbol: string;
  sector: string;
  status: "PENDING" | "ACTIVE" | "TARGET" | "STOP" | "TIME" | "EXPIRED" | "REFUSED" | "WATCHING" | "REJECTED" | "UNRESOLVED";
  entry_type: "MARKET" | "TRIGGER" | "LIMIT" | null;
  entry: number | null;
  stop: number | null;
  target: number | null;
  valid_until: string | null;
  r: number | null;
  detail: {
    why: string;
    wait_for: string;
    close: number;
    capital: number;
    quantity: number;
    reward: number | null;
    refused: string[];
    notes: string[];
    risks?: string;
    confidence?: "HIGH" | "MEDIUM" | "LOW";
    holding_days?: number;
    fundamentals?: Record<string, number> | null;
    news?: { id: string; day: string; headline: string; url: string | null }[];
    sources?: ManualSource[];
    setup_type?: string;
    name?: string;
    weekly_trend?: "UP" | "MIXED" | "DOWN" | null;
    rs_52w_high?: boolean;
    rs_3m?: number | null;
    results_on?: string | null;
    rejected?: { reason: ManualRejectReason; label: string; note: string };
    revises?: string;
    morning?: { day: string; verdict: ManualVerdict; why: string; sources: ManualSource[]; suggested_entry?: ManualSuggestion | null };
    outcome?: { reason: string; entry_day: string | null; entry_price: number | null; exit_day: string | null; exit_price: number | null; last_close: number | null };
  };
};
/** KEEP, CAUTION and DROP are how checks made before 27 Dec 2026 said it. */
export type ManualVerdict = "STILL_VALID" | "ENTRY_ADJUSTMENT" | "WAIT" | "CANCELLED" | "KEEP" | "CAUTION" | "DROP";
export type ManualRejectReason = "RISK" | "SETUP" | "NEWS" | "SECTOR" | "CASH" | "OTHER";
export type ManualSuggestion = { level: string; price: number };
export type ManualRead = { state?: string; at?: string; count?: number; day?: string | null };
export type ManualBrief = {
  id: string;
  kind: "DAILY" | "MORNING" | "WEEKLY";
  day: string;
  status: "QUEUED" | "DONE" | "FAILED";
  model: string | null;
  failure: string | null;
  started_at: string | null;
  finished_at: string | null;
  facts: {
    looked_at?: number | null;
    usable?: number | null;
    left_out?: Record<string, number> | null;
    market?: { stance?: ManualStance; nifty?: { close: number; change_1d: number; change_20d: number }; percent_above?: Record<"20_day" | "50_day" | "200_day", number>; rose_today?: number; fell_today?: number; vix?: { day: string; level: number; change_5d: number | null } | null } | null;
    sectors?: { sector: string; shares: number; change_1d: number; change_5d: number; change_20d: number; percent_above_50_day: number; rank_change_5d?: number | null }[] | null;
    warnings?: string[] | null;
    freshness?: Record<string, ManualRead> | null;
  };
  result: {
    links?: Record<string, string>;
    market: { stance: ManualStance; view: string; global_cues: string; sources: ManualSource[] };
    why_so_few?: string;
    weak?: { symbol: string; why: string }[];
    removed?: { symbol: string; why: string }[];
    verdicts?: { symbol: string; verdict: ManualVerdict | "NOT_CHECKED"; why: string; suggested_entry?: ManualSuggestion }[];
  } | null;
};
export type ManualAnalysis = {
  connection: { status: "READY" | "NO_LOGIN" | "OFFLINE"; seen_at: string | null };
  running: boolean;
  last_run: ManualBrief | null;
  plan: ManualBrief | null;
  morning: ManualBrief | null;
  ideas: ManualIdea[];
  watch: ManualIdea[];
  history: ManualIdea[];
  drops?: ManualDrop[];
};
export type ManualDrop = { id: string; symbol: string; day: string; why: string; brief_id: string; idea_ids: string[] };
export type ManualScore = { count: number; won: number; average: number | null; total: number; best: number | null; worst: number | null; range: [number, number] | null; rupees?: number; win_rate: number | null; average_win: number | null; average_loss: number | null; profit_factor: number | null };
export type ManualBreakdown = "setup" | "sector" | "regime" | "morning";
type ManualAgainst = { count: number; ideas: number | null; yardstick: number | null };
export type ManualScoreVersion = {
  model: string;
  prompt: string;
  first: string;
  last: string;
  ideas: number;
  ends: Partial<Record<ManualIdea["status"], number>>;
  results: ManualScore;
  confidence: (ManualScore & { level: "HIGH" | "MEDIUM" | "LOW" })[];
  against: { others: ManualAgainst; nifty: ManualAgainst };
  progress: { trades: number; enough_trades: number; days: number; enough_days: number; ready: boolean };
  fingerprint: string;
  curve: { day: string; total: number }[];
  max_drawdown: number;
  excursion: { count: number; mfe: number | null; mae: number | null; winners_mae: number | null; losers_mfe: number | null };
  open: { count: number; average: number | null; total: number };
  cohorts: { week: string; ideas: number; finished: number; average: number | null; open: number; open_average: number | null }[];
  breakdowns: Record<ManualBreakdown, (ManualScore & { name: string })[]>;
};
export type ManualScorecard = {
  drift: { count: number; entry_bps: number | null; r: number | null };
  since: string | null;
  refused: number;
  not_counted: number;
  versions: ManualScoreVersion[];
  groups: Record<"ai" | "taken" | "left" | "rejected" | "your_ai_trades" | "your_edited_ai_trades" | "your_own_trades" | "swing_desk", ManualScore>;
};
export type ManualFundamentals = {
  day: string | null;
  file: string | null;
  state: "NONE" | "GOOD" | "OLD" | "UNUSED";
  report: { columns: string[]; ignored_columns: string[]; not_in_list: number; unreadable: number } | null;
  listed: number;
  covered: number;
  missing: string[];
  columns: { label: string; also: string[] }[];
};
export type ManualShare = { symbol: string; name: string; sector: string };
export type ManualTicket = { symbol: string; order_type: "MARKET" | "TRIGGER" | "LIMIT"; price: string | null; stop: string; target: string | null; quantity: number; idea_id: string | null };
export type ManualReview = {
  share: ManualShare;
  last: { price: number; day: string };
  entry: number;
  quantity: number;
  suggested: number;
  amount: number;
  capital_percent: number;
  risk: number;
  charges: number;
  reward: number | null;
  stance: ManualStance;
  checks: { id: string; label: string; used: number; limit: number; ok: boolean }[];
  blocks: string[];
  warnings: string[];
  edited?: string[];
  first_session: string | null;
  expires_on: string;
};
export type ManualHolding = {
  id: string;
  edited?: boolean;
  source: "PAPER" | "OWN";
  symbol: string;
  sector: string;
  quantity: number;
  bought_quantity: number;
  entry_date: string;
  entry: number;
  stop: number | null;
  target: number | null;
  last: { day: string; close: number } | null;
  pnl: number;
  charges: number;
  exit_date: string | null;
  exit_reason: string | null;
  sales: { day: string; purpose: string; quantity: number; price: number; net: number }[];
  advice: { action: "HOLD" | "BOOK" | "EXIT" | "REVIEW"; why: string } | null;
  selling: boolean;
  news: { id: string; day: string; headline: string; url: string | null }[];
};
export type ManualOrder = {
  id: string;
  edited?: boolean;
  symbol: string;
  purpose: "ENTRY" | "BOOK" | "EXIT" | "STOP" | "TARGET";
  order_type: ManualTicket["order_type"];
  status: "PENDING" | "FILLED" | "CANCELLED" | "EXPIRED" | "HELD";
  quantity: number;
  price: number | null;
  stop: number | null;
  target: number | null;
  submitted_at: string;
  expires_on: string | null;
  cancelling: boolean;
  reason: string | null;
  filled_on: string | null;
  filled_price: number | null;
  charges: number | null;
};
export type ManualBook = {
  enabled: boolean;
  summary: { capital: number; positions: number; max_positions: number; invested: number; invested_limit: number; stance: ManualStance; open_risk: number; open_risk_limit: number; month: number; month_limit: number };
  played_through: string | null;
  holdings: ManualHolding[];
  closed: ManualHolding[];
  orders: ManualOrder[];
  order_history: ManualOrder[];
};
export type PortfolioSettings = { enabled: boolean; monthly_contribution: number; variants: string[] };
export type V3GSettings = { enabled: boolean; capital: number; name?: string; note?: string; paper_only?: boolean };
export type PortfolioTrade = { side: "BUY" | "SELL"; symbol: string; token: string; quantity: number; price: number; value: number; charges: number; reason: string };
export type PortfolioRankRow = { rank: number; symbol: string; mom_pct: number; vol_pct: number };
export type PortfolioRun = {
  month: string;
  signal_date: string;
  fill_date: string;
  contribution: number;
  tax_paid: number;
  charges: number;
  cash_after: number;
  value_after: number;
  benchmark_value_after: number;
  detail: { trades?: PortfolioTrade[]; ranking?: PortfolioRankRow[]; universe?: number; target_value?: number; skipped?: string[] };
};
export type PortfolioHolding = {
  symbol: string;
  quantity: number;
  basis: number;
  last_close: number | null;
  last_close_date: string | null;
  value: number | null;
  unrealised: number | null;
  first_bought: string;
  weight_pct: number | null;
};
export type PortfolioBook = {
  id: string;
  name: string;
  evidence: string;
  evidence_note: string;
  active: boolean;
  started_on: string;
  months_run: number;
  contributed: number;
  cash: number;
  value: number;
  realised_gain: number;
  tax_paid: number;
  charges_paid: number;
  xirr: number | null;
  benchmark_value: number;
  benchmark_xirr: number | null;
  as_of: string;
  holdings: PortfolioHolding[];
  last_run: PortfolioRun | null;
};
export type PortfolioVariantInfo = { id: string; name: string; evidence: string; note: string };
export type NseCalendar = {
  overrides: { confirmed_years: number[]; holidays: { date: string; label: string }[] };
  env_confirmed_years: number[];
  usable: Record<string, boolean>;
  coverage: Record<string, unknown> | string;
};
export type PortfolioOverview = { settings: PortfolioSettings; paper_only: boolean; books: PortfolioBook[]; variants: PortfolioVariantInfo[]; disclaimer: string };
export type PortfolioPreview = { as_of: string | null; universe?: number; variants: Record<string, PortfolioRankRow[]> };
export type InfraHost = { role: string; label: string; hostname: string; cpu_count: number; load_1m: number | null; load_5m: number | null; load_15m: number | null; mem_used_mb: number | null; mem_total_mb: number | null; mem_used_percent: number | null; disk_used_gb: number | null; disk_total_gb: number | null; disk_used_percent: number | null; uptime_seconds: number | null; commit: string; observed_at: string; age_seconds: number | null; status: string };
export type InfraWorker = { name: string; host_hint: string; last_heartbeat: string | null; age_seconds: number | null; status: string; detail?: string | null; commit?: string | null };
export type InfraScannerTelemetry = { available: boolean; tracked_instruments?: number; candles_processed?: number; synthetic_updates?: number; out_of_order_rebuilds?: number; avg_compute_ms?: number; max_compute_ms?: number; updated_at?: string | null; age_seconds?: number | null };
export type InfraUps = { available: boolean; status?: string | null; model?: string; battery_charge?: number | null; ups_load?: number | null; battery_runtime_seconds?: number | null; proxmox_nut_connected?: boolean; proxmox_shutdown_delay_seconds?: number; wol_watchdog_active?: boolean; wol_target_online?: boolean | null; wake_pending?: boolean; observed_at?: string | null; age_seconds?: number | null; fresh?: boolean };
export type SystemInfrastructure = {
  checked_at: string;
  database_size_mb: number | null;
  redis_memory: { used_memory_mb: number | null; maxmemory_mb: number | null };
  hosts: InfraHost[];
  workers: InfraWorker[];
  scanner_telemetry: InfraScannerTelemetry;
  websocket_feed: { status: string; detail: string; last_tick_at: string | null; last_tick_age_seconds: number | null };
  data_quality: { total: number; good: number; degraded: number; stale: number; invalid: number; allows_signals: number; no_trade_minutes: number; missing_data_minutes: number; synthetic_candles: number; stale_feed_minutes: number; invalid_candles: number };
  ups: InfraUps;
};
export type GovernanceLedger = { trades: number; closed_trades: number; open_trades: number; wins: number; losses: number; win_rate_percent: number | null; gross_pnl: number; charges: number; net_pnl: number; average_r: number | null; voided_trades: number };
export type GovernanceStrategyRow = {
  id: string;
  name: string;
  family: string;
  desk: "intraday" | "swing" | "portfolio";
  runtime_mode: "OFF" | "PAPER" | "LIVE";
  live_status: "LIVE DISABLED" | "LIVE ENABLED";
  governance_status: "PAPER ACTIVE" | "RESEARCH" | "SUSPENDED" | "VALIDATION REQUIRED";
  validation_required: boolean;
  audit_classification: string;
  study_id: string | null;
  study_verdict: string | null;
  holdout_status: string;
  selection_summary: string;
  holdout_summary: string;
  rationale: string;
  forward_paper: GovernanceLedger;
  actual_live: GovernanceLedger;
  forward_target_trades: number;
};
export type CapitalScalingIntradayRow = { capital: number; risk_percent: number; risk_inr: number; stop_percent: number; notional_inr: number; leverage_capped: boolean; statutory_charges_inr: number; slippage_inr: number; total_cost_inr: number; cost_to_risk_percent: number; passes_12pct_gate: boolean };
export type CapitalScalingSwingRow = { capital: number; risk_percent: number; risk_inr: number; stop_percent: number; notional_inr: number; statutory_charges_inr: number; slippage_inr: number; total_cost_inr: number; cost_to_risk_percent: number };
export type StrategyGovernance = {
  generated_at: string;
  live_trading_locked_off: boolean;
  application_mode: string;
  live_trading_enabled: boolean;
  execution_approval_mode: string;
  max_cost_to_risk_percent: number;
  strategies: GovernanceStrategyRow[];
  capital_scaling: {
    intraday_rate_card: { brokerage_percent: number; brokerage_cap_inr: number; slippage_bps_per_side: number };
    swing_rate_card: { brokerage_per_order_inr: number; dp_charge_per_sale_inr: number; stt_percent_each_side: number };
    intraday: CapitalScalingIntradayRow[];
    swing_delivery: CapitalScalingSwingRow[];
  };
};
export const api = {
  me: () => request<User>("/auth/me"), login: (email: string, password: string) => request<{ email: string; role: string }>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }), refresh: () => request<{ email: string; role: string }>("/auth/refresh", { method: "POST" }), logout: () => request<void>("/auth/logout", { method: "POST" }), sessions: () => request<UserSession[]>("/auth/sessions"), revokeSession: (id: string) => request<void>(`/auth/sessions/${id}`, { method: "DELETE" }), auditLogs: (params?: { limit?: number; search?: string; event_type?: string }) => {
  const qs = new URLSearchParams();
  if (params?.limit) qs.set("limit", String(params.limit));
  if (params?.search?.trim()) qs.set("search", params.search.trim());
  if (params?.event_type?.trim()) qs.set("event_type", params.event_type.trim());
  const suffix = qs.toString();
  return request<AuditLog[]>(`/auth/audit-logs${suffix ? `?${suffix}` : ""}`);
}, overview: () => request<Overview>("/system/overview"), infrastructure: () => request<SystemInfrastructure>("/system/infrastructure"), systemScheduler: () => request<SchedulerStatus>("/system/scheduler"), strategyGovernance: () => request<StrategyGovernance>("/system/strategy-governance"), researchWorker: () => request<ResearchWorkerStatus>("/research/worker"), researchJobs: () => request<ResearchJob[]>("/research/jobs"), cancelResearchJob: (id: string) => request<ResearchJob>(`/research/jobs/${id}/cancel`, { method: "POST" }), researchDatasets: () => request<ResearchDataset[]>("/research/datasets"), buildDataset: (body: NewDataset) => request<ResearchJob>("/research/datasets", { method: "POST", body: JSON.stringify(body) }), resumeDataset: (id: string) => request<ResearchJob>(`/research/datasets/${id}/resume`, { method: "POST" }), researchHypotheses: () => request<ResearchHypothesis[]>("/research/hypotheses"), createHypothesis: (body: { title: string; statement: string; rationale?: string }) => request<ResearchHypothesis>("/research/hypotheses", { method: "POST", body: JSON.stringify(body) }), researchStudies: () => request<ResearchStudy[]>("/research/studies"), researchForward: () => request<ForwardDesk[]>("/research/forward"), studyRuns: () => request<StudyRun[]>("/research/study-runs"), queueStudyRun: (study: string, phase: "selection" | "holdout") => request<ResearchJob>("/research/study-runs", { method: "POST", body: JSON.stringify({ study, phase }) }), runForwardGapFade: () => request<ResearchJob>("/research/forward/gap-fade/run", { method: "POST" }), researchExperiments: () => request<ResearchExperiment[]>("/research/experiments"), researchExperiment: (id: string) => request<ResearchExperimentDetail>(`/research/experiments/${id}`), createExperiment: (body: NewExperiment) => request<ResearchExperiment>("/research/experiments", { method: "POST", body: JSON.stringify(body) }), registerExperiment: (id: string) => request<ResearchExperiment>(`/research/experiments/${id}/register`, { method: "POST" }), scoreHoldout: (id: string) => request<ResearchExperiment>(`/research/experiments/${id}/holdout`, { method: "POST", body: JSON.stringify({ confirm_single_use: true }) }), marketSession: (at?: string) => request<MarketSession>(`/system/market-session${at ? `?at=${encodeURIComponent(at)}` : ""}`), scanner: () => request<ScannerStatus>("/scanner/status"), dataQuality: () => request<DataQuality[]>("/scanner/data-quality"), evaluations: (limit = 100) => request<ScannerEvaluation[]>(`/scanner/evaluations?limit=${limit}`), signals: () => request<PaperSignal[]>("/scanner/signals"), paperSummary: () => request<PaperExecutionSummary>("/paper/summary"), paperOrders: () => request<PaperOrder[]>("/paper/orders"), paperPositions: () => request<PaperPosition[]>("/paper/positions"), paperRiskSummary: () => request<PaperRiskSummary>("/risk/summary"), executionParity: () => request<ExecutionParityReport>("/shadow/execution-parity"), omsReconciliations: () => request<OmsReconciliation[]>("/oms/reconciliations"), backtests: () => request<BacktestRun[]>("/backtests"), runBacktest: (input: { start_date: string; end_date: string; instrument_tokens: string[]; strategy_ids: string[]; timeframe_seconds: number }) => request<BacktestRunDetail>("/backtests/run", { method: "POST", body: JSON.stringify(input) }), queueBacktest: (input: { start_date: string; end_date: string; instrument_tokens: string[]; strategy_ids: string[]; timeframe_seconds: number }) => request<QueuedResearch>("/backtests/run/queue", { method: "POST", body: JSON.stringify(input) }), queueSweep: (input: { strategy_id: string; start_date: string; end_date: string; instrument_tokens: string[]; validation_fraction: number; parameter_grid: Record<string, number[]> }) => request<QueuedResearch>("/backtests/sweeps/queue", { method: "POST", body: JSON.stringify(input) }), sweeps: () => request<BacktestSweep[]>("/backtests/sweeps"), createSweep: (input: { strategy_id: string; start_date: string; end_date: string; instrument_tokens: string[]; validation_fraction: number; parameter_grid: Record<string, number[]> }) => request<BacktestSweep>("/backtests/sweeps", { method: "POST", body: JSON.stringify(input) }), promoteSweepCombination: (id: string, index: number) => request<PaperStrategy[]>(`/backtests/sweeps/${id}/promote?combination_index=${index}`, { method: "POST" }), candles: (instrument: string, sessionDate: string) => request<MarketCandle[]>(`/market-data/candles/${encodeURIComponent(instrument)}?session_date=${encodeURIComponent(sessionDate)}`), strategies: () => request<PaperStrategy[]>("/settings/strategies"), strategyMetrics: () => request<StrategyMetric[]>("/settings/strategies/metrics"), strategyDefinitions: () => request<StrategyDefinition[]>("/settings/strategies/definitions"), strategyDetail: (id: string) => request<StrategyDetail>(`/settings/strategies/${encodeURIComponent(id)}/detail`), updateStrategies: (items: PaperStrategy[]) => request<PaperStrategy[]>("/settings/strategies", { method: "PUT", body: JSON.stringify(items) }), startScanner: () => request<ScannerStatus>("/scanner/start", { method: "POST" }), stopScanner: () => request<ScannerStatus>("/scanner/stop", { method: "POST" }), universe: (sessionDate?: string) => request<UniverseEntry[]>(`/universe${historyQuery({ session_date: sessionDate })}`), universeSummary: (sessionDate?: string) => request<UniverseSummary>(`/universe/summary${historyQuery({ session_date: sessionDate })}`), refreshUniverse: () => request<UniverseSummary>("/universe/refresh", { method: "POST" }), marketRegime: () => request<MarketRegime>("/market-data/regime"), dayType: () => request<DayType>("/market-data/day-type"), scoreAnalysis: () => request<ScoreAnalysis>("/journal/score-analysis"), controls: () => request<TradingControls>("/settings/trading"), updateControls: (controls: TradingControls) => request<TradingControls>("/settings/trading", { method: "PUT", body: JSON.stringify(controls) }), settingsCatalog: () => request<SettingsCatalog>("/settings/trading/catalog"), indicatorCatalog: () => request<IndicatorCatalog>("/settings/indicators/catalog"), updateIndicators: (indicators: IndicatorSettings) => request<IndicatorSettings>("/settings/indicators", { method: "PUT", body: JSON.stringify(indicators) }), brokerSnapshot: (options: { broker?: string; force?: boolean } = {}) => request<BrokerSnapshot>(`/broker-books/snapshot${brokerBookQuery(options)}`), brokerChoices: () => request<BrokerChoices>("/broker-books/brokers"), tradingStatus: () => request<TradingStatus>("/safety/trading-status"), notificationCatalog: () => request<NotificationCatalog>("/settings/notifications"), updateNotifications: (values: Record<string, boolean>) => request<Record<string, boolean>>("/settings/notifications", { method: "PUT", body: JSON.stringify(values) }), settingsHistory: () => request<SettingRevision[]>("/settings/trading/history"), riskPresets: () => request<RiskPreset[]>("/settings/trading/presets"), applyRiskPreset: (preset: string, confirmRiskIncrease: boolean) => request<TradingControls>(`/settings/trading/presets/${encodeURIComponent(preset)}`, { method: "POST", body: JSON.stringify({ preset, confirm_risk_increase: confirmRiskIncrease }) }),

  drawdownBreaker: () => request<DrawdownBreaker>("/safety/drawdown-breaker"),
  resetDrawdownBreaker: (reason: string) => request<DrawdownBreaker>("/safety/drawdown-breaker/reset", { method: "POST", body: JSON.stringify({ reason }) }),
  swingSummary: () => request<SwingSummary>("/swing/summary"),
  resultsCalendar: () => request<ResultsCalendar>("/results-calendar"),
  uploadResultsCalendar: (body: { csv_text: string; reason: string }) =>
    request<ResultsUpload>("/results-calendar/upload", { method: "POST", body: JSON.stringify(body) }),
  portfolioOverview: () => request<PortfolioOverview>("/portfolio"),
  portfolioRuns: (book: string) => request<PortfolioRun[]>(`/portfolio/runs/${encodeURIComponent(book)}`),
  portfolioPreview: () => request<PortfolioPreview>("/portfolio/preview"),
  portfolioLive: () => request<PortfolioLive>("/portfolio/live"),
  portfolioAnalytics: () => request<PortfolioAnalytics>("/portfolio/live/analytics"),
  dataInventory: () => request<DataInventory>("/research/data-inventory"),
  researchLake: () =>
    request<{ available: boolean; source: string; parquet_root?: string; datasets?: { dataset_name?: string; timeframe?: string | null; row_count?: number | null; instrument_count?: number | null; min_date?: string | null; max_date?: string | null }[]; benchmarks?: unknown[] }>("/research/lake"),
  portfolioSleeves: () => request<PortfolioSleevePlan>("/portfolio/sleeves"),
  portfolioBacktests: () => request<PortfolioBacktests>("/portfolio/backtests"),
  runPortfolioBacktest: (value: { variant: string; start_date: string; end_date: string; initial_capital: number; monthly_sip: number }) =>
    request<PortfolioBacktests>("/portfolio/backtests", { method: "POST", body: JSON.stringify(value) }),
  savePortfolioSleeves: (value: { sleeves: PortfolioSleeve[]; rebalance_day: number; reason: string }) =>
    request<PortfolioSleevePlan>("/portfolio/sleeves", { method: "PUT", body: JSON.stringify(value) }),
  savePortfolioLiveSettings: (value: PortfolioLiveSettings & { reason: string }) =>
    request<PortfolioLiveSettings>("/portfolio/live/settings", { method: "PUT", body: JSON.stringify(value) }),
  approvePortfolioPlan: (planId: string) =>
    request<PortfolioLivePlan>("/portfolio/live/approve", { method: "POST", body: JSON.stringify({ plan_id: planId }) }),
  rejectPortfolioPlan: (planId: string, reason: string) =>
    request<PortfolioLivePlan>("/portfolio/live/reject", { method: "POST", body: JSON.stringify({ plan_id: planId, reason }) }),
  startZerodhaLogin: () => request<{ authorization_url: string }>("/connections/zerodha/authorize", { method: "POST" }),
  completeZerodhaLogin: (requestToken: string, state: string) =>
    request<{ status: string; expires_at: string }>(`/connections/zerodha/callback?request_token=${encodeURIComponent(requestToken)}&state=${encodeURIComponent(state)}`),
  manualReplan: (skipBrokerCheck: boolean) =>
    request<PortfolioLivePlan>("/portfolio/live/manual/replan", { method: "POST", body: JSON.stringify({ skip_broker_check: skipBrokerCheck }) }),
  manualReadFills: (planId: string) =>
    request<PortfolioLivePlan>("/portfolio/live/manual/read", { method: "POST", body: JSON.stringify({ plan_id: planId }) }),
  manualUploadFills: (planId: string, filename: string, text: string) =>
    request<PortfolioLivePlan>("/portfolio/live/manual/upload", { method: "POST", body: JSON.stringify({ plan_id: planId, filename, text }) }),
  manualConfirmFills: (planId: string, lines: { n: number; filled: number; average_price: string | null }[]) =>
    request<PortfolioLivePlan>("/portfolio/live/manual/confirm", { method: "POST", body: JSON.stringify({ plan_id: planId, lines }) }),
  manualClosePlan: (planId: string, finishMonth: boolean, reason: string) =>
    request<PortfolioLivePlan>("/portfolio/live/manual/close", { method: "POST", body: JSON.stringify({ plan_id: planId, finish_month: finishMonth, reason }) }),
  manualActualTds: (day: string, amount: number) =>
    request<unknown>("/portfolio/live/manual/tds", { method: "POST", body: JSON.stringify({ day, amount }) }),
  manualRefund: (day: string, amount: number, note: string) =>
    request<unknown>("/portfolio/live/manual/refund", { method: "POST", body: JSON.stringify({ day, amount, note }) }),
  portfolioLiveCash: (day: string, amount: number, note: string, kind: "TRANSFER" | "CORRECTION") =>
    request<unknown>("/portfolio/live/cash", { method: "POST", body: JSON.stringify({ day, amount, note, kind }) }),
  manualRehearse: () => request<PortfolioLivePlan>("/portfolio/live/manual/rehearse", { method: "POST" }),
  manualClearRehearsal: (reason: string, discardShares: boolean) =>
    request<unknown>("/portfolio/live/manual/rehearse/clear", { method: "POST", body: JSON.stringify({ reason, discard_shares: discardShares }) }),
  nseCalendar: () => request<NseCalendar>("/portfolio/calendar"),
  saveNseCalendar: (value: { confirmed_years: number[]; holidays: { day: string; label: string }[]; reason: string }) =>
    request<unknown>("/portfolio/calendar", { method: "PUT", body: JSON.stringify(value) }),
  manualDeskSettings: () => request<ManualDeskSettingsView>("/manual-desk/settings"),
  saveManualDeskSettings: (value: ManualDeskSettings & { reason: string }) =>
    request<ManualDeskSettingsView>("/manual-desk/settings", { method: "PUT", body: JSON.stringify(value) }),
  manualMarket: () => request<ManualMarket>("/manual-desk/market"),
  collectManualMarket: () => request<{ detail: string }>("/manual-desk/market/collect", { method: "POST" }),
  manualAnalysis: () => request<ManualAnalysis>("/manual-desk/analysis"),
  resolveManualDrop: (id: string, body: { idea_id: string | null; brief_id: string; reason: string }) =>
    request<{ detail: string }>(`/manual-desk/drops/${id}/resolution`, { method: "POST", body: JSON.stringify(body) }),
  runManualAnalysis: (kind: ManualBrief["kind"]) => request<{ detail: string }>("/manual-desk/analysis", { method: "POST", body: JSON.stringify({ kind }) }),
  rejectManualIdea: (id: string, body: { reason: ManualRejectReason; note: string }) => request<{ detail: string }>(`/manual-desk/ideas/${encodeURIComponent(id)}/reject`, { method: "POST", body: JSON.stringify(body) }),
  manualShares: () => request<ManualShare[]>("/manual-desk/shares"),
  manualBook: () => request<ManualBook>("/manual-desk/book"),
  reviewManualTicket: (ticket: ManualTicket) => request<ManualReview>("/manual-desk/ticket/review", { method: "POST", body: JSON.stringify(ticket) }),
  approveManualTicket: (ticket: ManualTicket) => request<{ detail: string }>("/manual-desk/orders", { method: "POST", body: JSON.stringify(ticket) }),
  cancelManualOrder: (id: string) => request<{ detail: string }>(`/manual-desk/orders/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  addManualHolding: (value: { symbol: string; quantity: number; price: string; bought_on: string; stop: string | null; target: string | null }) =>
    request<{ detail: string }>("/manual-desk/holdings", { method: "POST", body: JSON.stringify(value) }),
  removeManualHolding: (id: string) => request<{ detail: string }>(`/manual-desk/holdings/${encodeURIComponent(id)}`, { method: "DELETE" }),
  sellManualHolding: (id: string, sale: { purpose: "BOOK" | "EXIT"; quantity?: number; price?: string; sold_on?: string }) =>
    request<{ detail: string }>(`/manual-desk/holdings/${encodeURIComponent(id)}/sell`, { method: "POST", body: JSON.stringify(sale) }),
  changeManualLevels: (id: string, levels: { stop: string | null; target: string | null }) =>
    request<{ detail: string }>(`/manual-desk/holdings/${encodeURIComponent(id)}/levels`, { method: "PUT", body: JSON.stringify(levels) }),
  manualScorecard: () => request<ManualScorecard>("/manual-desk/scorecard"),
  manualFundamentals: () => request<ManualFundamentals>("/manual-desk/fundamentals"),
  uploadManualFundamentals: (filename: string, text: string) =>
    request<{ detail: string }>("/manual-desk/fundamentals", { method: "POST", body: JSON.stringify({ filename, text }) }),
  manualData: () => request<ManualData>("/manual-desk/data"),
  fetchManualHistory: () => request<{ detail: string }>("/manual-desk/data/history", { method: "POST" }),
  portfolioSettings: () => request<PortfolioSettings>("/portfolio/settings"),
  v3gSettings: () => request<V3GSettings>("/portfolio/v3g/settings"),
  saveV3GSettings: (value: { enabled: boolean; capital: number; reason: string | null }) =>
    request<V3GSettings>("/portfolio/v3g/settings", { method: "PUT", body: JSON.stringify(value) }),
  savePortfolioSettings: (value: PortfolioSettings & { reason: string | null }) =>
    request<PortfolioSettings>("/portfolio/settings", { method: "PUT", body: JSON.stringify(value) }),
  swingLive: () => request<SwingLiveView>("/swing/live"),
  saveSwingLiveSettings: (value: Partial<SwingLiveSettings> & { reason?: string | null }) =>
    request<SwingLiveView>("/swing/live/settings", { method: "PUT", body: JSON.stringify(value) }),
  approveSwingPlan: (id: string) => request<SwingLiveView>(`/swing/live/plan/${encodeURIComponent(id)}/approve`, { method: "POST" }),
  rejectSwingPlan: (id: string, reason: string | null) =>
    request<SwingLiveView>(`/swing/live/plan/${encodeURIComponent(id)}/reject`, { method: "POST", body: JSON.stringify({ reason }) }),
  swingStrategies: () => request<SwingStrategy[]>("/swing/strategies"),
  setSwingStrategyMode: (id: string, mode: StrategyMode, reason: string | null) =>
    request<SwingStrategy[]>(`/swing/strategies/${encodeURIComponent(id)}/mode`, { method: "PUT", body: JSON.stringify({ mode, reason }) }),
  builderCatalog: () => request<BuilderCatalog>("/strategy-builder/catalog"),
  builderInstruments: () => request<BuilderInstrument[]>("/strategy-builder/instruments"),
  backtestDraft: (body: { draft: PaperStrategy; start_date: string; end_date: string; instrument_tokens: string[] }) => request<BacktestRunDetail>("/strategy-builder/backtest", { method: "POST", body: JSON.stringify(body) }),
  saveNewStrategy: (draft: PaperStrategy, reason: string) => request<PaperStrategy[]>("/strategy-builder/strategies", { method: "POST", body: JSON.stringify({ draft, reason: reason || null }) }),
  saveStrategy: (id: string, draft: PaperStrategy, reason: string, confirmLive = false) => request<PaperStrategy[]>(`/strategy-builder/strategies/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ draft, reason: reason || null, confirm_live: confirmLive }) }),
  deleteStrategy: (id: string) => request<PaperStrategy[]>(`/strategy-builder/strategies/${encodeURIComponent(id)}`, { method: "DELETE" }),
  watchlist: () => request<WatchlistView>("/watchlist"),
  searchWatchlist: (q: string) => request<WatchSearchResult[]>(`/watchlist/search?q=${encodeURIComponent(q)}`),
  saveWatchlist: (body: { instruments: string[]; benchmark: string; reason: string; confirm: boolean; live_instruments?: string[] | null; live_all: boolean }) => request<WatchlistView>("/watchlist", { method: "PUT", body: JSON.stringify(body) }),
  previewWatchlistRefresh: () => request<WatchlistRefresh>("/watchlist/refresh/preview", { method: "POST" }),
  applyWatchlistRefresh: (body: { as_of: string; reason: string; confirm: boolean }) => request<WatchlistView>("/watchlist/refresh", { method: "POST", body: JSON.stringify(body) }),
  setWatchlistAutoRefresh: (enabled: boolean) => request<WatchlistView>("/watchlist/refresh/automatic", { method: "PUT", body: JSON.stringify({ enabled }) }),
  resetWatchlist: () => request<WatchlistView>("/watchlist", { method: "DELETE" }),
  setupStatus: () => request<SetupStatus>("/setup/status"),
  createFirstAdmin: (email: string, password: string) => request<ManagedUser>("/setup/first-admin", { method: "POST", body: JSON.stringify({ email, password }) }),
  setupChecklist: () => request<ChecklistItem[]>("/setup/checklist"),
  users: () => request<ManagedUser[]>("/users"),
  addUser: (body: { email: string; password: string; role: ManagedUser["role"] }) => request<ManagedUser>("/users", { method: "POST", body: JSON.stringify(body) }),
  changeUser: (id: string, body: { role?: ManagedUser["role"]; is_active?: boolean }) => request<ManagedUser>(`/users/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(body) }),
  resetUserPassword: (id: string, password: string) => request<ManagedUser>(`/users/${encodeURIComponent(id)}/password`, { method: "POST", body: JSON.stringify({ password }) }),
  changeOwnPassword: (current_password: string, new_password: string) => request<void>("/account/password", { method: "POST", body: JSON.stringify({ current_password, new_password }) }),
  checkToday: () => request<TodayChecks>("/diagnostics/today"),
  diagnosticReports: () => request<DiagnosticReport[]>("/diagnostics/reports"),
  runDiagnosticReport: (name: string, body: { session_date: string | null; from_date: string | null; to_date: string | null; after: string | null; no_broker: boolean }) =>
    request<DiagnosticRun>(`/diagnostics/reports/${encodeURIComponent(name)}`, { method: "POST", body: JSON.stringify(body) }),
  swingJobs: () => request<SwingJobs>("/swing/jobs"),
  swingCoverage: () => request<SwingCoverage>("/swing/data/coverage"),
  startSwingBackfill: (years: number) => request<SwingJobs>("/swing/data/backfill", { method: "POST", body: JSON.stringify({ years }) }),
  startSwingBacktest: (years: number, strategies: string[]) =>
    request<SwingJobs>("/swing/backtests", { method: "POST", body: JSON.stringify({ years, strategies }) }),
  swingBacktests: () => request<SwingBacktestRun[]>("/swing/backtests"),
  corporateEvents: () => request<CorporateEvent[]>("/swing/corporate-events"),
  recordCorporateEvent: (body: { symbol: string; event_type: string; ex_date: string; price_factor: number | null; amount: number | null; note: string | null }) =>
    request<CorporateEvent>("/swing/corporate-events", { method: "POST", body: JSON.stringify(body) }),
  deleteCorporateEvent: (id: string) => request<void>(`/swing/corporate-events/${encodeURIComponent(id)}`, { method: "DELETE" }),
  connections: () => request<ConnectionsView>("/connections"),
  saveUpstoxConnection: (values: Record<string, string | boolean>, clear: string[], reason: string | null, account: "1" | "2" = "1") =>
    request<ConnectionsView>(`/connections/upstox?account=${account}`, { method: "PUT", body: JSON.stringify({ values, clear, reason }) }),
  desks: () => request<DesksView>("/settings/desks"),
  saveDesk: (desk: "intraday" | "swing", change: DeskChange) =>
    request<DesksView>(`/settings/desks/${desk}`, { method: "PUT", body: JSON.stringify(change) }),
  switchUpstoxAccount: (account: "1" | "2", reason: string) =>
    request<ConnectionsView>("/connections/upstox/active", { method: "POST", body: JSON.stringify({ account, reason }) }),
  saveTelegramConnection: (body: { bot_token: string; chat_id: string; reason: string | null }) =>
    request<ConnectionsView>("/connections/telegram", { method: "PUT", body: JSON.stringify(body) }),
  checkUpstoxConnection: (account?: "1" | "2") => request<ConnectionCheck>(`/connections/upstox/check${account ? `?account=${account}` : ""}`, { method: "POST" }),
  saveBrokerConnection: (broker: "fyers" | "firstock" | "zerodha", values: Record<string, string | boolean>, clear: string[], reason: string | null) =>
    request<ConnectionsView>(`/connections/${broker}`, { method: "PUT", body: JSON.stringify({ values, clear, reason }) }),
  checkBrokerConnection: (broker: "fyers" | "firstock" | "zerodha") => request<ConnectionCheck>(`/connections/${broker}/check`, { method: "POST" }),
  startFyersLogin: () => request<{ authorization_url: string }>("/connections/fyers/authorize", { method: "POST" }),
  completeFyersLogin: (authCode: string, state: string) =>
    request<{ status: string; expires_at: string }>(`/connections/fyers/callback?auth_code=${encodeURIComponent(authCode)}&state=${encodeURIComponent(state)}`),
  refreshFyers: () => request<{ status: string; expires_at: string }>("/connections/fyers/refresh", { method: "POST" }),
  brokerAccount: (broker: "fyers" | "firstock") => request<BrokerAccount>(`/connections/${broker}/account`),
  charges: () => request<ChargesView>("/charges"),
  swingSettings: () => request<SwingSettingsView>("/settings/swing"),
  saveSwingSettings: (values: Record<string, unknown>, reason: string) =>
    request<SwingSettingsView>("/settings/swing", { method: "PUT", body: JSON.stringify({ values, reason }) }),
  saveIntradayCharges: (charges: IntradayCharges, reason: string | null) =>
    request<ChargesView>("/charges/intraday", { method: "PUT", body: JSON.stringify({ charges, reason }) }),
  saveSwingCharges: (charges: SwingCharges, reason: string | null) =>
    request<ChargesView>("/charges/swing", { method: "PUT", body: JSON.stringify({ charges, reason }) }),
  previewCharges: (body: { intraday?: IntradayCharges; swing?: SwingCharges }) =>
    request<{ intraday: RoundTrip | null; swing: RoundTrip | null }>("/charges/preview", { method: "POST", body: JSON.stringify(body) }),
  strategyDemotion: () => request<StrategyDemotion>("/settings/strategies/demotion"),
  setStrategyMode: (id: string, mode: StrategyMode, confirmLive: boolean, reason: string | null) =>
    request<PaperStrategy[]>(`/settings/strategies/${encodeURIComponent(id)}/mode`, { method: "PUT", body: JSON.stringify({ mode, confirm_live: confirmLive, reason }) }),
  swingHistory: (limit = 100) => request<SwingPosition[]>(`/swing/history?limit=${limit}`),
  scannerDay: (sessionDate?: string) => request<ScannerDay>(`/scanner/day${historyQuery({ session_date: sessionDate })}`),
  scannerEvaluation: (id: string) => request<ScannerEvaluation>(`/scanner/evaluations/${encodeURIComponent(id)}`),
  evaluationPage: (filter: Record<string, string | undefined>) => request<EvaluationPage>(`/scanner/evaluations/page${historyQuery(filter)}`),
  paperDay: (filter: { strategy?: string }) => request<PaperDay>(`/paper/day${historyQuery(filter)}`),
  historyStrategies: (range: HistoryRange) => request<StrategyResult[]>(`/history/strategies${historyQuery(range)}`),
  historyOverview: (range: HistoryRange) => request<HistoryOverview>(`/history/overview${historyQuery(range)}`),
  historyDaily: (range: HistoryRange) => request<HistoryDay[]>(`/history/daily${historyQuery(range)}`),
  historyQuality: (range: HistoryRange) => request<ExecutionQuality>(`/history/quality${historyQuery(range)}`),
  historyBrokerTrades: (range: HistoryRange) =>
    request<BrokerTrade[]>(`/history/broker-trades${historyQuery(range)}`),
  historyTrades: (range: HistoryRange & { session_date?: string; instrument_token?: string; strategy_version?: string }) =>
    request<HistoryTrade[]>(`/history/trades${historyQuery(range)}`),
  historyTrade: (positionId: string) => request<HistoryTradeDetail>(`/history/trades/${encodeURIComponent(positionId)}`),
  historyExportUrl: (kind: "csv" | "xlsx", range: HistoryRange) => `/api/v1/history/export.${kind}${historyQuery(range)}`,
  fetchBrokerFigures: (sessionDate: string) =>
    request<BrokerFetchResult>(`/history/broker-figures/${encodeURIComponent(sessionDate)}`, { method: "POST" }),
  safety: () => request<SafetyStatus>("/safety/status"), enablePaper: () => request<SafetyStatus>("/safety/paper/enable", { method: "POST" }), disablePaper: () => request<SafetyStatus>("/safety/paper/disable", { method: "POST" }), emergencyStop: (reason: string) => request<SafetyStatus>("/safety/emergency-stop", { method: "POST", body: JSON.stringify({ reason }) }), closeAll: (reason: string, confirm: string) => request<CloseAllResult>("/safety/close-all", { method: "POST", body: JSON.stringify({ reason, confirm }) }), clearEmergencyStop: () => request<SafetyStatus>("/safety/emergency-stop/clear", { method: "POST" }), liveReadiness: () => request<LiveReadiness>("/live/readiness"), verifyLiveReadiness: () => request<LiveReadiness>("/live/readiness/verify", { method: "POST" }), liveReadinessHistory: () => request<LiveReadinessHistory[]>("/live/readiness/history"), liveActivation: () => request<LiveActivation>("/live-shadow/activation"), armLive: (reason: string) => request<LiveActivation>("/live-shadow/activation", { method: "POST", body: JSON.stringify({ reason }) }), disarmLive: () => request<LiveActivation>("/live-shadow/activation", { method: "DELETE" }), reconcileLive: () => request<LiveReconciliation>("/live-shadow/reconcile", { method: "POST" }), telegram: () => request<TelegramStatus>("/telegram/status"), testTelegram: () => request<TelegramStatus>("/telegram/test", { method: "POST" }), registerTelegramWebhook: () => request<TelegramStatus>("/telegram/webhook/register", { method: "POST" }), brokerControls: () => request<BrokerControls>("/market-data/brokers"), updateBrokerControls: (controls: BrokerControls) => request<BrokerControls>("/market-data/brokers", { method: "PUT", body: JSON.stringify(controls) }), startUpstoxOAuth: (account?: "1" | "2") => request<UpstoxOAuthStart>(`/market-data/upstox/authorize${account ? `?account=${account}` : ""}`, { method: "POST" }),
  completeUpstoxOAuth: (code: string, state: string) => request<{ status: string; expires_at: string }>(`/market-data/upstox/callback?code=${encodeURIComponent(code)}&state=${encodeURIComponent(state)}`),
  autoAuthStatus: () => request<AutoAuthStatus>("/market-data/upstox/auto-auth/status"),
  triggerAutoAuth: (account?: "1" | "2") => request<AutoAuthTriggerResponse>(`/market-data/upstox/auto-auth/trigger${account ? `?account=${account}` : ""}`, { method: "POST" }),
  refreshUpstoxInstruments: () => request<InstrumentRefreshResponse>("/market-data/upstox/instruments/refresh", { method: "POST" }),
  firstockStatus: () => request<FirstockBrokerStatus>("/broker/firstock/status"),
  testFirstock: () => request<FirstockBrokerStatus>("/broker/firstock/test", { method: "POST" }),
  unresolvedSubmissions: () => request<UnresolvedSubmission[]>("/live-shadow/submissions/unresolved"),
  resolveSubmission: (clientOrderId: string) =>
    request<UnresolvedSubmission>(`/live-shadow/submissions/${encodeURIComponent(clientOrderId)}/resolve`, { method: "POST" }),
  clearSubmission: (clientOrderId: string, body: { confirmation: string; reason: string }) =>
    request<UnresolvedSubmission>(`/live-shadow/submissions/${encodeURIComponent(clientOrderId)}/clear`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
};
