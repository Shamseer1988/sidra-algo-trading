# Result: gap fade exit at 3:00, 3:10 or 3:15 PM (24 December 2026)

1,475 trades, Jan 2023 - May 2026, 2 bps slippage a side. Paired against 3:00 PM on the same trades.

| Exit | Net R a trade | Total | Minus 3:00 | 95% range of the difference |
|---|---|---|---|---|
| 3:00 | +0.0429 | +63.3R | | |
| 3:10 | +0.0404 | +59.6R | -0.0025 | -0.0101 to +0.0048 |
| 3:15 | +0.0589 | +86.9R | +0.0160 | +0.0071 to +0.0244 |

- By the registered reading 3:15 is better than 3:00 (2025 +0.0072, 2026 +0.0320); 3:10 is not.
- At 8 bps slippage: -0.007, -0.009 and +0.009R. No exit time makes the strategy robust to cost.
- 97 published trades, Oct - Dec 2026: +5.6R, +8.4R, +9.8R. Second look only.
- Exploratory, not registered (gapfade-exit-time-minutes.txt): 3:05 and 3:08 gain about +0.01R over 3:00, 3:10 dips, and the gain grows
  to 3:19. Why 3:10 dips was not established.
- Caveats: this period was already seen by earlier studies. The closing auction (3 Aug 2026) and the 3:30 PM close with a 3:20 PM broker
  square-off (7 Dec 2026) came after this data, so late-session prices may behave differently now.
