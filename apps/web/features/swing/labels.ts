/** The swing desk's strategy and outcome codes, in words. */
export const STRATEGY_LABELS: Record<string, string> = {
  "swing-trend-pullback-v1": "Trend Pullback",
  "swing-base-breakout-v1": "Base Breakout",
};

export const REASON_LABELS: Record<string, string> = {
  "not triggered": "Price never reached the buy level",
  "gapped above trigger": "Opened too far above the buy level",
  "no candle": "No price data that day",
  stop: "Stop hit",
  "stop same day": "Bought and stopped the same day",
  "breakeven stop": "Stopped at entry after taking half",
  trail: "Trailing exit",
  time: "Holding limit reached",
  results: "Sold before results",
  "corporate action": "A split or bonus was read as a price fall",
};
