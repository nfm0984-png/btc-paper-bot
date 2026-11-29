# Version 2.2 edge-weighted sizing — running review

Change landed **Nov 29, 2026, about 3:25 AM PT**. Version 2.2 (and the ongoing $100 book, which uses the same V2 signal path) now sizes **$4 when fair-value edge is under 8¢** and **$8 when it is 8¢ or more**. Version 1.2 is unchanged ($4 / $6 / $8 by chart conviction). No other V2 filter was touched. No 2× press or martingale.

Right after that, Noel asked to restart the bankroll. Race 2 is archived on the Trades tab with its full trade log (do not delete it). Race 3 starts both books at $100 / 0–0 under the new Version 2 sizing. That makes the comparison cleaner: Race 2 is the pre-change baseline, Race 3 is the first race that uses edge-weighted $4 / $8 tickets.

Use this note to judge whether the change helped. Do not treat the short pre-change sample as proof.

## Baseline (Race 2, just before the restart)

Snapshot from the dashboard at **Nov 29, 2026, 3:20 AM PT**. Race 2 started Friday, Nov 27, 2026, 4:04 PM PT, and was archived when Race 3 started.

| Book | Equity | Record | P&L | Closed trades |
| --- | ---: | --- | ---: | ---: |
| Version 2.2 | $113.97 | 9–2 | +$13.97 | 11 |
| Version 1.2 | $83.31 | 7–7 | −$16.69 | 14 |

Version 2 pre-change tape (old $4 / $6 / $8 by chart strength):

| Entry (PT) | Side | Entry | Edge | Old stake | P&L | What new rule would have done |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| Nov 27, 4:04 PM | YES | 74¢ | +11¢ | $8 | +$2.46 | $8 (same) |
| Nov 27, 9:02 PM | NO | 68¢ | +5¢ | $4 | +$1.82 | $4 (same) |
| Nov 27, 9:32 PM | NO | 75¢ | +9¢ | $6 | +$1.65 | $8 |
| Nov 28, 12:51 AM | NO | 64¢ | +14¢ | $8 | +$4.12 | $8 (same) |
| Nov 28, 2:52 AM | NO | 65¢ | +4¢ | $8 | −$8.00 | $4 (the thin-edge loss) |
| Nov 28, 4:39 AM | NO | 75¢ | +6¢ | $4 | +$1.42 | $4 (same) |
| Nov 28, 7:02 AM | YES | 53¢ | +11¢ | $8 | +$6.33 | $8 (same) |
| Nov 28, 2:31 PM | YES | 69¢ | +10¢ | $6 | +$2.36 | $8 |
| Nov 29, 12:01 AM | NO | 65¢ | +18¢ | $8 | +$4.00 | $8 (same) |
| Nov 29, 1:33 AM | NO | 57¢ | +9¢ | $8 | +$5.36 | $8 (same) |
| Nov 29, 1:48 AM | NO | 67¢ | +3¢ | $8 | −$7.55 | $4 (the thin-edge loss) |

On this 11-trade sample, linearly rescaling those two thin-edge losses to $4 and the two $6 winners to $8 would have been about **+$23** instead of **+$13.97**. That is the hypothesis to test going forward, not a guarantee. Average entry was 66.6¢; average edge +9.1¢; wins averaged +10.3¢ of edge, losses +3.5¢. Average win +$3.28, average loss −$7.78, so this book needs about a 70% win rate to break even at those prices.

## How to review later

Look only at Version 2 **Race 3** trades (entries after the Race 3 start time, which is also after Nov 29, 2026, 3:25 AM PT).

Check:

1. Every new V2 ticket is $4 or $8 (no new $6), still inside the $4–$8 band after fees, and not pressed.
2. Tickets with spot-fair edge under 8¢ are $4; tickets at 8¢ or more are $8.
3. Compare post-change V2 win rate, average P&L per trade, and equity path against the baseline above. Also compare thin-edge (under 8¢) P&L vs real-edge (8¢+) P&L.
4. Leave Version 1.2 out of the “did this help?” verdict except as a control. Its sizing did not change.
5. Stay honest if the new sample is still small. A handful of tickets cannot prove the rule.

Add a short dated update under this heading after the next weekly BTC review, or sooner if a clear pattern shows up.

## Post-change log

- *(none yet — first review goes here)*
