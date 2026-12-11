# Design — 持倉行情牆

World: brokerage-hall quote wall (號子行情牆). Operate surface; the world lends type, palette, density and one signature move only.

## Color (dark; scene: owner glances on phone in transit and at a desk in the evening)
| Token | Value | Role |
|---|---|---|
| --ink | #070B14 | page ground |
| --board / --panel | #0D1422 / #111A2B | P&L wall, top bar, inputs |
| --line / --line-2 | #1E2940 / #2A3756 | rules, borders |
| --bone | #E9E5D8 | primary text |
| --mute / --dim | #A3ACBD / #7C8699 | secondary text |
| --amber | #F2B640 | column heads, active tab, primary action, focus ring, selection |
| --up | #FF5A5C | price up / gain (Taiwan convention) |
| --down | #2FCB74 | price down / loss |

Gain/loss always carries sign and a drawn triangle, never color alone.

### Light theme (daytime brokerage hall, white board) — `[data-theme="light"]`
| Token | Value |
|---|---|
| --ink / --board / --sunk | #EDF0F4 / #FFFFFF / #F5F7FA |
| --line / --line-2 | #DCE1E8 / #C3CBD7 |
| --bone / --mute / --dim | #0E1524 / #465265 / #5D697B |
| --amber (fills) / --accent (text) / --focus | #F2B640 / #8A5800 / #9A6200 |
| --up / --down | #CF2428 / #0C7A41 |
| --s-bench (0050 series) | #2F6FD6 (dark: #6FA8FF) |

Theme preference: system / light / dark, cycled from the header button or set in 設定; applied before first paint from localStorage.

## Type
- Numerals: Chivo Mono (self-hosted, `assets/fonts/`), tabular-nums.
- CJK/UI: system stack (PingFang TC, Microsoft JhengHei, Noto Sans TC).
- Holdings table uses one size (15px); rank by weight and the amber reversed header.
- P&L wall figure: clamp(40px, 11vw, 72px), weight 700.

## Signature move
Price cell flashes red/green for 1s when a refreshed quote differs (disabled under reduced motion).

## Quote state as form
Solid dot = live; dashed ring = delayed/close/last-known; hollow ring = manual price; struck ring = no quote. The header carries the feed state for the whole board; rows show a mark only when they differ from it (manual or no quote), so a full board is not a column of identical dots.

## Components
Squared board geometry: radius 3px everywhere (buttons, tabs, panels). Buttons 44px min height; tabs follow WAI-ARIA (arrow/Home/End); dialogs are native `<dialog>` bottom sheets on phone, centered ≥720px; deleted lots are struck and restorable until purged.

## Monthly model list (策略 portfolios)
- 新進 = solid amber chip; 續抱 = blue (--hold) outlined chip with a light tint, so the two read apart at a glance; sold names struck through in the 換股 list (taken from the CSV 動作=賣出 rows on a first period, otherwise from comparing with the previous period).
- Gates (only those the user filled in under 設定 → 投資計畫): a ruled board strip (heavy top/bottom rule, hairline cell rules, no boxes). Each gate shows a tick track where one tick is one month (long periods use dense ticks) or 5 pp of lag to the stop threshold. Label, value and lit ticks turn --up when a stop condition trips. With no plan filled in, a single notice points to settings.
- Period switcher: pressed button with amber inset ring; live period marked with a green dot.
- Charts: three stacked, never a view toggle. Points are each period end plus every Friday close inside a period (charts only; the stats table keeps the plan's period-end drawdown). 累積報酬 (model solid amber, 0050 dashed --s-bench) with a one-line lead stating the current lead/lag in pp; 超額報酬 (single line, pp, red above 0 / green below per TW convention); 回撤 below (model area wash 12% + line). Each has hairline gridlines, clean % ticks without sign, ≤6 date labels, end dots ringed in the surface color, legend with latest values, and a hover/tap crosshair tooltip per period; industry bars turn amber at the user's per-industry cap (if set).

## Wall
- One bordered panel per portfolio. Header plate = amber reversed strip (same as table column heads): title left, state right (扣費稅後 / 進行中 / 已結算).
- Big net figure, then the fact grid, then the P&L breakdown as a ruled board strip (未實現｜已實現｜配息｜合計; 合計 in bold). Never a card inside the wall.
- Notices are lines with a leading info/alert icon (alert icon in --up for warnings), not boxed callouts.

## Layout
<720px: table restacks into two-line quote rows + fixed bottom dock; meta segments break only between `・` segments. ≥720px: full sortable table. ≥1200px: side column (allocation, charts in 16:7 reserved boxes). When the main column is ≤879px (container query), columns duplicated in the side panel (已領息, 產業) collapse and cell padding tightens so tables never scroll sideways.
