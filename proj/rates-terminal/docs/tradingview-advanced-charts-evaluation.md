# Rates terminal charting: TradingView Advanced Charts vs our Lightweight Charts stack

As of 15 December 2026

## Summary

Keep the rates terminal on our own Lightweight Charts (LWC) stack and close its chart-feature gaps; do not adopt TradingView Advanced Charts. Advanced Charts is far ahead on the chart widget itself (97 drawing tools, about 100 indicators, 17 chart types). Our stack is far ahead on everything a production terminal needs around the chart: server-pushed data, shared server-side computation, alerts, persistence the server can read, multi-chart layouts and linked panels.

This document is for the product managers and developers building the production version of the rates terminal mockup. It records an evaluation of TradingView Advanced Charts (a copy at version 29.0.0, compared against an older copy at 26.004) against what we built in `dh-charts`, `rates-terminal` and `lwc-vendor`.

Key conclusions:

- **Advanced Charts is a chart widget, not an application.** It ships no server, no data and none of the watchlists, screeners, calendars, news or chat seen on tradingview.com. Those come from TradingView's own web application and back-end services, which are not licensable.
- **Its data contract is bar-oriented and browser-driven.** You implement a JavaScript Datafeed (`getBars`, `subscribeBars`, `resolveSymbol`…). UDF, its stock HTTP implementation, polls for live data every 10 seconds.
- **Its indicators are computed in each browser.** Ours are columns computed once on the server and shared, so the same values feed charts, alerts, backtests and grids. That is our main structural advantage.
- **Our biggest gaps** are drawing tools and their management, event marks (auctions, data releases, FOMC, rolls), a chart settings dialog with templates, more chart types, and smaller conveniences such as screenshot and a data window.
- **Three changes to our data and study model** would give us their responsiveness without losing our consistency: a browser-side study path for instant parameter changes, per-study server nodes, and paged history subscriptions.
- **Licensing.** Advanced Charts is proprietary. Both copies examined are public GitHub repositories, which TradingView's licence does not permit; production use would need a licence from TradingView.

## Background: what the mockup is built on

The rates terminal mockup is a US rates trading terminal on a simulated market: Treasuries, Treasury futures, STIR, swaps and other datasets, indicators on them, and a hypothetical desk with books, positions, risk, P&L attribution and RFQs. It runs on Deephaven Community 42.6 from Python, with no Docker. The same terminal is built three ways on one server:

| Version | What draws the panels | Notes |
| --- | --- | --- |
| A | deephaven.ui: one dashboard written in Python | Every interaction is a server round trip and re-render; a click updates tables in 3–5 s and the chart in about 15 s |
| B | Our dockable React shell; each panel is a deephaven.ui widget from the server | Selections link through the server, so one click moves every open B page |
| C | Our React panels and our own LWC charts, from live tables and the chart API | The production candidate; also runs on an in-page mock server with no back end |

The reusable parts live in `dh-charts` as four layers:

| Layer | Package | What it holds |
| --- | --- | --- |
| 1 Chart component | `@acme/chart-ext` 0.5.0 | LWC 5.2.0 plus our plugins: drawings, price lines, legend, sync, navigation and history, sessions, countdown, alert lines, compare, themes from CSS variables, studies computed on bars, spread expressions. No Deephaven dependency |
| 2 Deephaven bindings | `@acme/dh-bindings` 0.3.0 | Connection, `tableFeed` (a table as a chart feed), annotation and alert stores over input tables, the request-API client, `TableViewport` |
| 3 App shell and widgets | `@acme/app-shell` 0.3.4, `@acme/chart-react` 0.6.1 | Dockview layout, saved workspaces per user, link groups, `DataGrid`, chart workspace, toolbar, legend, watchlist, alerts, strategies and backtests |
| 4 Server framework | `dh_chart_ext` (Python) | Request API (`rpc.Api`), shared chart nodes with reference counts (`NodeCache`), studies via `update_by`, alert engine, stores, sessions, backtests |

`lwc-vendor` carries third-party packages byte-identical to their registries (LWC 5.2.0, TradingView's `lwc-plugin-user-price-lines` and `lwc-toolkit`, the `@deephaven` packages) plus our own packages as tarballs, for environments whose package mirror lacks them. The project's stated non-goal is a TradingView clone: build the widgets the desk uses, with no TradingView name, branding or look beyond the familiar layout.

## What TradingView Advanced Charts is

Advanced Charts is TradingView's licensed charting library: a compiled, client-only chart widget. The copy examined (`taylorm0192/tradingview-chart`) is version 29.0.0, released 5 February 2025, in TradingView's standard release layout:

| Part | Contents |
| --- | --- |
| `charting_library/bundles/` | 1,678 minified files (about 23 MB): 378 code chunks, 1,300 language chunks, 190 stylesheets. No source |
| `charting_library.d.ts` | The public API as TypeScript types: 29,522 lines, 771 exported types |
| `datafeed-api.d.ts` | The data contract the host application implements |
| `datafeeds/udf/` | Source of the UDF datafeed client (about 45 KB of TypeScript): the only readable code |
| Demo pages | `index.html`, `themed.html`, `mobile_*.html`, `test.html`. They load data from TradingView's demo feed (`demo-feed-data.tradingview.com`) and save layouts to TradingView's demo storage (`saveload.tradingview.com`) |

There is no server code. The widget renders inside an iframe that it creates in the host page. Everything it shows comes from the host: bars through the datafeed, saved layouts through a storage adapter.

### Product tiers

TradingView sells two library products built from the same code; the type definitions cover both and mark the extra features "Trading Platform only".

|  | Advanced Charts | Trading Platform |
| --- | --- | --- |
| Chart, drawings, indicators, save/load | Yes | Yes |
| Multi-chart layouts (32 grid types) and sync | No: one chart per widget | Yes |
| Right sidebar: watchlist, details, news | No | Yes; content from the host's `getQuotes`/`subscribeQuotes` and `news_provider` or an RSS URL |
| Depth of market | No | Yes; from the host's `subscribeDepth` |
| Order ticket, positions, account manager, order and position lines | No (removed from Advanced Charts in 29.0) | Yes; through the host's Broker API (`broker_factory`) |

### Licensing

Advanced Charts is proprietary and licensed per company. TradingView's terms require licensees to keep the library private. Both copies examined here are public GitHub repositories (`taylorm0192/tradingview-chart` and `hellopina/Tradingview-Charting`); their existence grants no right to use the library. Any production use requires a licence from TradingView, which would supply its current release. Separately, our own packages are Apache-2.0 and carry no TradingView attribution, by decision.

## Where TradingView's application features come from

The watchlists, screeners, calendars, news, yield curves, options tools, macro maps and chat on tradingview.com belong to TradingView's own web application and back-end services, not to the library. A licensee gets the chart component, not the application. There are three distinct sources:

1. **Advanced Charts** (the library examined): the chart and its toolbars only. No data, no panels around it.
2. **Trading Platform** (a separate, more expensive licence): adds the sidebar panels, depth of market, trading and multi-chart layouts. TradingView supplies the panels; the host supplies all their content (quotes, news, depth, orders).
3. **tradingview.com itself**: a proprietary application over services TradingView runs and does not license out.

| Feature on tradingview.com | What powers it |
| --- | --- |
| Market data on every symbol | Exchange feeds and data vendors that TradingView licenses and pays for |
| Screeners | Server-side scanning over TradingView's symbol database |
| Economic calendar, macro maps | Licensed economic datasets and TradingView's own pages |
| News flow | Licensed news feeds and TradingView's own editorial content |
| Yield curves, options tools | Product pages over TradingView's own data |
| Alerts | TradingView's servers evaluate conditions and Pine Script continuously, then notify |
| Chat, ideas, streams, profiles | TradingView's social platform: accounts, moderation, storage |
| Broker trading | Integrations TradingView negotiated with each broker |

TradingView also offers free embeddable widgets (ticker tape, screener, economic calendar, heatmaps, market overview). They are iframes showing TradingView's data with TradingView's branding and links back to its site; they cannot show the host's own data, so they do not suit a desk running on its own market data and books.

### The rates terminal against those features

The "full application" feeling comes from an app shell (panels that share a selection, saved layouts), back-end services (screening, alerts, news) and licensed data. Our layers already provide the first two; the cost of the missing features is mostly the data behind them.

| TradingView feature | Rates terminal today | Path for production |
| --- | --- | --- |
| Watchlist | Built: Watchlist and Universe panels | Per-user lists; user-chosen columns as server nodes |
| Yield curve | Built: Curve panel | Historical comparison curves (today vs 1 week or 1 month ago) |
| Depth of book, instrument details | Built: DOM and Security panels | — |
| Heatmaps | Built: correlation heatmap | A change heatmap by tenor and asset |
| Trading and P&L | Built: books, positions, risk, P&L attribution, RFQs | Real order routing (see open decisions) |
| Alerts | Built: server-side alert engine, chart lines, toasts | Delivery channels (email, chat); evaluation finer than one update cycle |
| Screener | Not built | A server-side filtered and ranked table (rich/cheap, z-scores, carry and roll) in a `DataGrid`, publishing clicks to the link bus. Deephaven suits this well |
| Economic calendar | Not built | A vendor event table, shown as a panel and as event marks on charts (both read the same table) |
| News | Not built | A licensed feed (for example Bloomberg or Refinitiv) streamed into a table, shown in a panel filtered by the linked symbol |
| Options and volatility | Not built | Needs swaption and futures-options volatility data, then surface and smile panels |
| Macro maps | Not built | Low priority for a rates desk |
| Chat | Not built | Do not build. Desks already use Symphony or Bloomberg chat; integrate instead (share a chart snapshot or a deep link into a chat) |

## Data contract: TradingView's Datafeed vs our Deephaven model

TradingView's chart pulls bars from a JavaScript object the host writes; ours subscribes to server tables that the server pushes changes into. The two differ in latency, in what can be pushed, in where work is shared, and in how history is loaded.

![TradingView pulls bars through your code; our server pushes shared tables](img/data-paths.png)

In TradingView's model the host writes and runs the data path; in ours the server computes once and pushes the same columns to the chart and to every other consumer.

### TradingView's Datafeed API

The chart never contacts a server itself. It calls a Datafeed object (`IDatafeedChartApi`), which runs in the page and may reach any back end by any transport.

| Call | What the library expects |
| --- | --- |
| `onReady(cb)` | Configuration: supported resolutions, exchanges, symbol types; whether marks, server time and search are supported |
| `searchSymbols` | Results for the symbol search dialog |
| `resolveSymbol` | A `LibrarySymbolInfo`: session, holidays, time zone, price format (`pricescale`, `minmov`, `minmove2`, `fractional`: native 1/32 and quarter-32nd Treasury prices), available resolutions and the multipliers the library may build others from, data status |
| `getBars(symbol, res, {from, to, countBack, firstDataRequest})` | Bars in ascending time, or `noData` with `nextTime` (where older data resumes). The library drives paging, asking for older ranges as the user scrolls left |
| `subscribeBars(…, onTick, guid, onResetCache)` | The host calls `onTick(bar)` per update. Only the last bar may change or a new bar be appended; to correct earlier bars the host calls `onResetCache` and the library refetches history |
| `getMarks`, `getTimescaleMarks` | Event markers on bars (up to 10 per bar) and on the time axis |
| `getServerTime` | The clock for the bar countdown |
| `getQuotes`, `subscribeQuotes`, `subscribeDepth` | Watchlist, details and depth panels (Trading Platform) |

Each symbol and resolution carries one OHLCV series; the contract has no other columns. The library builds coarser resolutions from declared multipliers (for example 2h from 1h).

### UDF vs a custom JavaScript datafeed

UDF is not an alternative to the JavaScript API: it is TradingView's ready-made implementation of it (`UDFCompatibleDatafeed`), mapping each call to an HTTP GET on `/config`, `/symbols` (or `/symbol_info` for a group), `/search`, `/history`, `/marks`, `/timescale_marks`, `/time` and `/quotes`. `/history` returns column arrays (`{s, t, o, h, l, c, v}`) or `{s: "no_data", nextTime}`; `maxResponseLength` and `expectedOrder` page through servers that cap responses.

Live data in UDF is polling. `data-pulse-provider.ts` requests `/history` again every 10 seconds per open subscription, for the last two bars. `quotes-pulse-provider.ts` polls quotes every 10 seconds for "fast" symbols and every 60 seconds for the rest.

|  | UDF | Custom JS datafeed |
| --- | --- | --- |
| Effort | A small HTTP service in any framework | The host writes the client |
| Transport | HTTP polling | Any: websocket, SSE, gRPC-web, Deephaven's JS API |
| Latency | Up to the poll interval (10 s by default) | As fast as the host pushes |
| Server load | Requests grow with users × charts on every poll | Host's choice; streams can be shared between charts |
| HTTP/CDN caching | Easy: stateless GETs | Up to the host |
| Fit for a live desk | Demos and end-of-day data | The usual choice for real-time data |

### Our model

Control and data travel separately.

1. **Control: a request.** The chart sends `chart {sym, res, studies}` through our request API (JSON over a Deephaven object stream; `rpc.py`, `api.py`). The server canonicalises the request (`2m` = `120s` = `PT2M`; studies sorted) and returns a shared node holding bars plus study columns, with drawing instructions: each study's pane and reference levels, and the instrument's tick size.
2. **Data: a table subscription.** The browser subscribes to the node over Barrage: a snapshot, then added, modified and removed rows as Arrow columns. `tableFeed` turns it into a `SeriesFeed` with any number of columns. A change before the last row becomes a new snapshot, because LWC, like Advanced Charts, can only update at or after its last bar.
3. **Lifetime is leased.** The client holds the node and pings; a node nobody holds is freed after a 60-second grace period, with its idle parents. Nodes are layered: ticks (spreads) → bars → chart (bars + studies). A cold `NQ 2m EMA 20` builds in 0.9 s; a second client's identical request returns the same node in about 10 ms; a cold `ES-NQ` spread takes about 4 s.
4. **History is subscribed whole.** The terminal subscribes to a node's entire history (`historyComplete: true`). `nav.ts` supports paging older data, but the terminal does not use it.

### Comparison

|  | TradingView Datafeed | Ours |
| --- | --- | --- |
| Latency | The host's transport (UDF: 10 s) | The engine's update cycle; pushed |
| What is pushed | The last bar | Any row, any column: corrections, late trades and study values arrive as row changes |
| Columns | OHLCV only | Bars plus any number of server-computed columns |
| Sharing | Each browser computes independently | One node per distinct (symbol, resolution, studies); server cost follows distinct charts, not users × charts. Measured: 16 live charts at a 100 ms cadence |
| History | Paged by the library; browser memory stays small | Whole history subscribed: simple, but wire volume, memory and LWC's O(n) cost per new time point grow with history length |
| One protocol for everything | Bars only; grids and alerts need other APIs | The same tables feed charts, grids, alerts and backtests |
| Portability | Any back end; a widely known contract | Tied to Deephaven's JS API (`dh-core.js`, served by the server) and Barrage |
| Server state | UDF none; custom up to the host | A stream per client, holds and leases; scaling out means more Deephaven workers |
| HTTP/CDN caching | Easy with UDF | None |
| Identity | Not part of the contract | `hello` with HMAC-signed tokens (Community itself has no user identity) |

The models do not exclude each other. A Deephaven-backed Datafeed for Advanced Charts is possible (`getBars` as a chart request plus snapshot, `subscribeBars` as a table listener emitting the last row), but it would drop our study columns. In the other direction, `countBack`/`nextTime`-style paging over `TableViewport` would fix our whole-history subscription.

## Indicators: computed in the browser vs on the server

TradingView computes every indicator in each user's browser; we compute studies once on the server as table columns and share them. Ours gives one number everywhere; theirs gives instant parameter changes and a much larger catalogue.

**TradingView.** Indicators run in the browser on the bars the chart has loaded. About 100 are built in, each with a style dialog; study templates save sets of them. Custom indicators are written in PineJS, a JavaScript API (`custom_indicators_getter`); Pine Script, the language, exists only on tradingview.com. An indicator can pull another "symbol" from the datafeed (`PineJS.new_sym`, or the "another symbol" inputs), which is the only way to bring in a series computed elsewhere.

**Ours.** Studies are columns computed with Deephaven's `update_by` operations (`ema_tick`, `rolling_*_tick`, `cum_sum`, `delta`) in `dh_chart_ext/data.py`, inside the shared chart node. There are 15: EMA, SMA, WMA, Bollinger, Keltner, Donchian, VWAP, Volume, RSI, Stochastic, MACD, rate of change, ATR, realized volatility and z-score. `ext/src/studies.ts` holds TypeScript versions of the same 15 that recompute only the last bar on each update; today only the in-page mock uses them, and the live terminal takes the server's columns. Studies respect instrument type: volume studies only for instruments that trade, and for yields and spreads ROC is a change rather than a percentage and realized volatility is in basis points.

|  | TradingView (browser) | Ours (server) |
| --- | --- | --- |
| Changing a parameter | Instant, no round trip | A new node: about 0.9 s cold, about 10 ms if already built, then a fresh snapshot |
| Coverage | About 100 indicators, style dialogs, templates | 15 |
| Adding one | PineJS in the front end; no deploy | Python in `data.py` plus the TypeScript copy for the mock; a server deploy |
| Cost with many users | Spread across browsers; the server pays nothing | Paid once per distinct chart; bounded by the node cache |
| Warm-up | Only the loaded bars, so long lookbacks start cold at the left edge unless more history is loaded | Computed on full history before the range is cut |
| One number everywhere | The chart's EMA is the chart's alone; alerts, backtests and grids need their own copy, which can drift | The same column feeds the chart, alerts (alerts on study values at 1m and 5m exist), backtests, grids and screeners |
| Cross-asset and model studies | Awkward: curve fits, PCA, carry and roll, spread z-scores must reach the chart as fake symbols | Any Python or Java computation over any tables is a study |
| Reuse across combinations | Not applicable | Weak: the node key is the whole study set, so `EMA_20+RSI` and `EMA_20+RSI+BB` are separate nodes and EMA is computed twice |
| Implementations to maintain | One | Two (Python and TypeScript), with a parity risk and no parity test yet |

For a rates desk the server model is the right foundation: traders act on alerts, backtests and screens, and those must agree with the chart. The gaps in the last four rows are fixable (see recommendations).

## Chart features and styling

Advanced Charts leads on almost every feature of the chart widget itself; we lead on multi-chart layouts and on how the chart fits into the terminal.

| Area | Advanced Charts 29.0 | Ours | Gap |
| --- | --- | --- | --- |
| Drawing tools | 97 kinds: Fibonacci, pitchforks, Gann, Elliott waves, chart patterns, long/short position, date and price ranges, measure, text, callouts, brush, regression trend, anchored VWAP, fixed-range volume profile, table and more | 3: horizontal line, horizontal ray, trend line | Largest |
| Drawing management | Object tree, groups, lock and hide, drawing templates, magnet (snap to OHLC), copy and clone, an undo/redo stack | Context menu, move, Ctrl+Z, alert bell on lines; saved per user, with sharing | Large |
| Indicators | About 100, style tab per indicator, study templates, favourites, "another symbol" inputs | 15, parameter dialog, computed on the server | Medium (rates desks use few) |
| Chart types | 17: bars, candles, hollow candles, Heikin Ashi, line, line with markers, step line, area, HLC area, baseline, columns, high-low, volume candles, Renko, Kagi, point and figure, line break | 4 in the terminal: candles, bars, line, area | Medium |
| Multi-chart layouts | Trading Platform only; Advanced Charts is one chart per widget | 1–4 charts with symbol, interval, crosshair and time sync, inside dockview panels with link groups | Ours ahead |
| Event marks | `getMarks` on bars, `getTimescaleMarks` on the time axis | None | High value for rates: auctions, FOMC, data releases, roll and delivery dates |
| Price formatting | Native fractional prices (`minmov`, `pricescale`, `minmove2`) for 1/32 and quarter-32nds; `custom_formatters` | `fmt32` with eighths of a 32nd (110-16+), % for yields, bp for spreads, from the instrument catalogue | Equal |
| Sessions | Sessions, holidays and corrections, extended-hours subsessions, time zone menu | Session shading, market status, time zone; no holidays or early closes | Small |
| Settings dialog | Full (symbol, status line, scales, canvas, trading, events) plus chart templates | None; toolbar toggles only | Medium |
| Utilities | Screenshot, data window, go to date, compare, symbol info, crosshair "+" menu, timeframe buttons, countdown | Go to date, compare, countdown, ranges; no screenshot or data window | Small to medium, mostly cheap |
| Keyboard, touch, languages | Full shortcut set, touch gestures and mobile layouts, accessibility options, more than 30 languages | Six Alt shortcuts plus Ctrl+Z, desktop only, English | Low priority for a desk |
| Customisation | 140 featuresets, `overrides`, `studies_overrides`, `context_menu`, `custom_css_url`, custom header buttons (`createButton`) | Unlimited, since we own the source, but each change costs code | Different trade-off |
| Spreads and expressions | Spread operators in symbol search; both legs fetched and combined in the browser | Server-side expressions (`ZN-ZNH7`, `100*(US10Y-US2Y)`) as cached nodes | Ours ahead for sharing |
| Alerts | None in the library | Server-evaluated, with chart lines and toasts | Ours ahead |

### Styling

Advanced Charts renders inside an iframe. Its interface is themed through about 30 `--tv-color-*` CSS variables (see `themed.css`) and `custom_themes`; the chart canvas is styled through `overrides`, not CSS. It cannot share the terminal's dockview frame, fonts or grid styles, and it does not join our link bus: the host reaches it only through the widget API.

Our chart renders in the page and is themed from the same CSS custom properties as the shell and `DataGrid` (`@acme/chart-ext` 0.5.0), so the terminal reads as one product, with one light and dark theme switch.

## Advanced Charts 26.004 vs 29.0.0

The two public copies share a layout but are 14 releases apart; the data contract barely changed, while the widget API grew by about 60%. Nothing in this evaluation depends on which copy is used, and 29.0.0 is the better reference.

|  | `hellopina/Tradingview-Charting` | `taylorm0192/tradingview-chart` |
| --- | --- | --- |
| Version | 26.004 (committed 17 November 2023) | 29.0.0 (released 5 February 2025) |
| Bundle files | 537 (14 MB): 240 code, 297 language | 1,678 (23 MB): 378 code, 1,300 language |
| Identical files | 12 (presumably fonts and images) |  |
| `charting_library.d.ts` | 18,352 lines, 601 exported types | 29,522 lines, 771 types (180 added, 10 removed) |
| `datafeed-api.d.ts` | 1,053 lines | 1,129 lines |
| Featuresets | 131 | 140 |
| Drawing tools | 95 | 97 (adds `table`, `text_note`) |
| Chart types | 16 | 17 (adds volume candles) |

The bundles cannot be compared directly: they are minified, and 29.0 splits them differently, loading drawing tools on demand and splitting language files far more finely.

**Data contract.** The methods and paging are unchanged. `full_name` was removed from search results, `ErrorCallback` was renamed `DatafeedErrorCallback`, and symbol info gained `build_seconds_from_ticks` and `library_custom_fields`. A datafeed for one version ports to the other in minutes.

**Breaking changes affecting integration code:**

- **29.0:** drawing creation (`createShape`, `createMultipointShape`, `createAnchoredShape`) returns Promises and rejects on failure instead of returning `null`.
- **29.0:** order and position lines (`createOrderLine`, `createPositionLine`, `createExecutionShape`) moved to Trading Platform only; 26.004's Advanced Charts could still draw them.
- **29.0:** Note renamed Pin, Anchored Note removed, MACD smoothing inputs added, Volume Profile default colours changed.
- **28.0:** custom translation API changed, Symbol Info dialog renamed, several methods deprecated, `selectedCurrency` behaviour changed.
- **27.004:** crosshair event time parameters fixed.
- **27:** trading types renamed throughout the Broker API (Trading Platform), crosshair "+" menu behaviour changed, order panel button removed from the right toolbar.

**Features in 29.0 that 26.004 lacks:**

- **Save and load:** drawings stored separately from the layout (`saveload_separate_drawings_storage`, with types for drawings and groups), closer to our row-per-drawing model; an image storage adapter for screenshots.
- **Styling:** a custom themes API (`custom_themes`, `ICustomThemesApi`); about 120 typed `…IndicatorOverrides` types, most of the 180 added types.
- **UX:** quick search, in-place editing of indicator settings in the legend, daily change in the legend, redrawn drawing icons, "another symbol" inputs on more indicators, a Rank Correlation indicator.
- **Data:** seconds bars built from ticks; column baseline position.
- **Accessibility:** keyboard-shortcut and screen-reader featuresets (`accessible_keyboard_shortcuts`, `aria_*`).

## Recommendations for the production build

Build on version C (our React shell and LWC charts over Deephaven tables and the chart API), close the chart-feature gaps in the order below, and make three changes to the data and study model. Sizes are rough estimates (S about a day, M a few days, L a week or more).

### Chart-feature gaps, in order of value to a rates desk

| # | Gap | What to build | Where it plugs in | Rough size |
| --- | --- | --- | --- | --- |
| 1 | Drawing tools | Rectangle, date and price ranges, measure, Fibonacci retracement, parallel channel, vertical line, text and callout | Each a new kind in `ext/src/drawings.ts`, saved through the existing `AnnotationStore`. `@tradingview/lwc-toolkit` 1.1.0 (Apache-2.0, already in `lwc-vendor`, unused) provides hit-testing and axis-label helpers | L |
| 2 | Drawing management | Object tree, lock and hide, snap to OHLC, drawing templates, an undo/redo stack across all chart edits | Layer 1 plus per-user templates in the workspaces store | M |
| 3 | Event marks | Markers on bars and the time axis for Treasury auctions, data releases, FOMC meetings, roll and delivery dates; fills from the blotter; backtest signals (`ctx.signal` is stored but not drawn) | A server event table; LWC 5 series markers. The same table drives an economic calendar panel | S–M |
| 4 | Settings dialog and templates | Per-panel settings (colours, scales, status line, canvas) and per-user study and chart templates | Layer 3 panel params with a versioned schema, as the layout already has | M |
| 5 | Chart types | Heikin Ashi, hollow candles, baseline (spreads about zero), step line in the browser; Renko and point and figure as server-built bar nodes | `ext/src/price-chart.ts`; `dh_chart_ext/nodes.py` | S each, M for server bars |
| 6 | Utilities | Screenshot (LWC `takeScreenshot`), CSV export of visible bars, data window, crosshair "+" menu, timeframe bar | Layer 1 and the toolbar | S each |
| 7 | Indicators | Linear regression channel, correlation coefficient, anchored VWAP, volume profile (futures), Ichimoku, Parabolic SAR | `data.py` and `studies.ts` together | S–M each |

### Data and study model

1. **Keep server studies as the source of truth** for anything that also feeds alerts, backtests, grids or screens.
2. **Add a browser-side study path for exploration.** Use the existing `studies.ts` to show a study instantly when a parameter changes or for one-off settings; the server node takes over once built, or never, if nothing else needs the value. This gives TradingView's instant feel without its consistency problem.
3. **Make each study its own node** over the bars, joined into the chart node, so adding a study does not recompute the others (today `EMA_20+RSI` and `EMA_20+RSI+BB` compute EMA twice).
4. **Page history.** Add `countBack`/`nextTime`-style paging to `SeriesFeed` over a viewport subscription (`TableViewport`) instead of subscribing to whole histories. This matters once 1-second and 1-minute bars reach back two years.
5. **Test parity** between the Python and TypeScript implementation of every study on identical bars, in CI.

### Panels beyond the chart

- **Screener:** a server-side ranked table (rich/cheap, z-scores, carry and roll) in `DataGrid`, publishing selections to the link bus.
- **Economic calendar and news:** vendor tables streamed into Deephaven; panels filtered by the linked symbol; calendar events reused as chart marks.
- **Curve:** historical comparison curves.
- **Chat:** integrate with the desk's existing chat (share a snapshot or deep link); do not build one.

### Production readiness items already known from the mockup

- **Identity:** `hello` accepts an unverified `user:<name>` unless `ACME_API_SECRET` is set; production needs a token issuer (single sign-on) or a Java authentication handler.
- **Authorization:** row and column ACLs exist only on Deephaven Enterprise; per-user visibility of run tables and API requests is open.
- **Sessions:** no holidays or early closes yet; shading and market status are wrong on holidays without a calendar source.
- **Alerts:** evaluated once per update cycle (1 s), so a move through a level and back within one cycle is missed.
- **Scaling:** one Deephaven server today; sharding by symbol group and routing requests are not started.
- **Long tick histories:** LWC rebuilds the series on each new time point, so long views should use bars, not raw ticks.

## Open decisions and risks

Six decisions need owners before the production build starts; the licensing question should be settled first.

| Decision or risk | Options | Recommendation |
| --- | --- | --- |
| Chart engine | Stay on LWC and close gaps; or license Advanced Charts and write a Deephaven Datafeed adapter | Stay on LWC. Advanced Charts would lose server-side study columns, sit in an iframe with its own look outside the link bus, and add a closed-source dependency with licence cost. Revisit only if the drawing and indicator catalogue proves essential to users |
| Public copies of Advanced Charts | Leave `taylorm0192/tradingview-chart` public; make it private; delete it | Not decided. The repository remains public. Do not use either public copy in our code or builds |
| Market data, news and calendar sources | Bloomberg, Refinitiv or other vendors per dataset | Decide per panel; the vendor contracts, not the panels, set the timeline for screener, calendar, news and options features |
| Keep front ends A and B | Supported front ends; or prototype and operator views only | Make C the production front end; keep A and B for operators if useful. Dropping them also retires our fork of Deephaven's TradingView Lightweight plugin (0.1.0 alpha) |
| Identity | Token issuer behind single sign-on; or a Java authentication handler; or Deephaven Enterprise | Decide before per-user workspaces, drawings and alerts are trusted in production |
| Where the server framework lives | Inside `dhapp` (with charts and the request API as parts) or a new package | Decide before the production repository layout is fixed |

## Sources

Everything here was read from the repositories below on 15 December 2026; figures for TradingView come from its type definitions, UDF source and changelog, not from running the library.

| Source | What was used |
| --- | --- |
| [taylorm0192/tradingview-chart](https://github.com/taylorm0192/tradingview-chart) | Advanced Charts 29.0.0: `charting_library.d.ts`, `datafeed-api.d.ts`, `datafeeds/udf/src/*`, `changelog.md`, demo pages, `themed.css` |
| [hellopina/Tradingview-Charting](https://github.com/hellopina/Tradingview-Charting) | Advanced Charts 26.004, for the version comparison |
| [taymarti/dh-charts](https://github.com/taymarti/dh-charts) | `README.md`, `docs/component-map.md`, `ext/src` (drawings, studies, format, nav), `shell/src/chart/ChartWorkspace.tsx`, `bindings/src` (table feed, chart request), `dh-plugin/src/dh_chart_ext` (data, nodes, api) |
| [taymarti/rates-terminal](https://github.com/taymarti/rates-terminal) | `README.md`, `docs/prototype-notes.md`, `src/panels`, `package.json` |
| [taymarti/lwc-vendor](https://github.com/taymarti/lwc-vendor) | Package inventory and versions, `@tradingview/lwc-toolkit` 1.1.0 |
| [TradingView Advanced Charts documentation](https://www.tradingview.com/charting-library-docs/) | Referenced by the type definitions for product tiers and the Datafeed contract |

Measured figures quoted (node build times, 16 charts at 100 ms, A/B/C interaction times) come from `dh-charts` and `rates-terminal` documentation, not from new measurements.
