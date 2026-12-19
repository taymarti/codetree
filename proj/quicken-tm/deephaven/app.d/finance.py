"""
Personal finance dashboard over the Beancount ledger.

Data comes from deephaven/data/*.parquet, written by tools/export_tables.py. The ledger
files stay the source of truth; this is a read-only analytics view.

  Dashboard: http://localhost:10001/iframe/widget/?name=finance_dashboard
  IDE:       http://localhost:10001/ide/  (all tables below are also globals)
"""
import os

from deephaven import agg, parquet, ui
from deephaven.updateby import cum_sum
import deephaven.plot.express as dx

# Set by deephaven/run_server.py (a file:/// URI to deephaven/data); "/data" is the old Docker mount.
DATA = os.environ.get("BOOKS_DATA", "/data")
BALANCE_SHEET = "Root in `Assets`, `Liabilities`"
MONEY = "$#,##0.00"


def load() -> dict:
    """Read the Parquet projection and derive every table the dashboard uses."""
    postings = parquet.read(f"{DATA}/postings.parquet")
    recurring = parquet.read(f"{DATA}/recurring.parquet").sort_descending(["Month"])
    bva = parquet.read(f"{DATA}/budget_vs_actual.parquet")
    budget_2026 = parquet.read(f"{DATA}/budget_grid_2026.parquet")
    budget_2027 = parquet.read(f"{DATA}/budget_grid_2027.parquet")
    actual_2026 = parquet.read(f"{DATA}/actual_grid_2026.parquet")
    budget_2027_smoothed = parquet.read(f"{DATA}/budget_grid_2027_smoothed.parquet")
    budget_2027_runrate = parquet.read(f"{DATA}/budget_grid_2027_runrate.parquet")
    budget_2026_smoothed = parquet.read(f"{DATA}/budget_grid_2026_smoothed.parquet")
    # Monthly net under each view: Actual (books), Budget (cash timing), Smoothed bills, Run-rate.
    forecast = parquet.read(f"{DATA}/forecast_monthly.parquet").sort(["View", "Month"])
    forecast_compare = (
        forecast.where("View != `Actual`").view(["Month", "View", "Net"])
        .natural_join(forecast.where("View == `Actual`"), on=["Month"], joins=["Actual=Net"])
        .update("ActualVsView = Actual - Net")
        .sort(["Month", "View"])
    )
    budget_by_category = bva.agg_by([agg.sum_(["Budget", "Actual", "Variance"])], by=["Month", "Category"]).sort(["Month", "Category"])
    budget_by_tag = bva.agg_by([agg.sum_(["Budget", "Actual", "Variance"])], by=["Month", "Waterfall"]).sort(["Month", "Waterfall"])
    checks = parquet.read(f"{DATA}/statement_checks.parquet").update(
        "Status = Math.abs(Diff) < 0.005 ? `OK` : `MISMATCH`"
    )

    expenses = postings.where("Root == `Expenses`")
    spend_by_month = expenses.agg_by([agg.sum_("Spend=Amount")], by=["Month", "Group"]).sort(["Month", "Group"])
    spend_by_category = (
        expenses.agg_by([agg.sum_("Spend=Amount"), agg.count_("Txns")], by=["Category"])
        .sort_descending("Spend")
    )
    cash_flow = (
        postings.where("Root in `Income`, `Expenses`")
        .update(["Kind = Root == `Income` ? `Income` : `Spending`", "Amount = Math.abs(Amount)"])
        .agg_by([agg.sum_("Total=Amount")], by=["Month", "Kind"])
        .sort(["Month", "Kind"])
    )

    bs = postings.where(BALANCE_SHEET)
    balances = bs.agg_by([agg.sum_("Balance=Amount"), agg.last("AsOf=Date")], by=["Account"]).sort("Account")
    net_worth = (
        bs.agg_by([agg.sum_("Change=Amount")], by=["Date"])
        .sort("Date")
        .update_by(cum_sum("NetWorth=Change"))
    )
    register = (
        bs.sort(["Date", "TxnId"])
        .update_by(cum_sum("Balance=Amount"), by=["Account"])
        .view(["Date", "Account", "Flag", "Payee", "Narration", "Amount", "Balance", "Tags", "Source", "TxnId"])
        .reverse()
    )
    review = (
        postings.where(["Root in `Expenses`, `Income`", "Category == `Uncategorized` || Flag == `!`"])
        .view(["Date", "Payee", "Narration", "Account", "Tag", "Amount", "Review", "TagSource", "Source", "TxnId"])
        .sort_descending("Date")
    )
    # Second axis: the cash-flow waterfall (posting-level tag). Income shown positive, outflows negative.
    flows = postings.where("!Tag.isEmpty()").update("Flow = -Amount")
    waterfall = (
        flows.agg_by([agg.sum_("Flow"), agg.count_("Postings")], by=["Waterfall", "Tag"]).sort(["Waterfall", "Tag"])
    )
    waterfall_by_month = flows.agg_by([agg.sum_("Flow")], by=["Month", "Waterfall"]).sort(["Month", "Waterfall"])
    category_x_tag = (
        expenses.agg_by([agg.sum_("Spend=Amount"), agg.count_("Txns")], by=["Category", "Tag"]).sort(["Category", "Tag"])
    )
    ledger_view = (
        postings.where("Root in `Expenses`, `Income`")
        .view(["Date", "Flag", "Payee", "Narration", "Account", "Tag", "Amount", "TagSource", "Review", "TxnId"])
        .sort_descending("Date")
    )

    def total(where):
        return bs.where(where).agg_by([agg.sum_("V=Amount")])

    latest_month = spend_by_month.agg_by([agg.max_("Month")])
    kpis = (
        total("true").view("NetWorth=V")
        .natural_join(total("Root == `Assets` && !Account.startsWith(`Assets:Clearing`)").view("Cash=V"), on=[])
        .natural_join(total("Root == `Liabilities` && !Account.startsWith(`Liabilities:Personal`)").view("CardDebt=V"), on=[])
        .natural_join(latest_month.view("LatestMonth=Month"), on=[])
        .natural_join(
            spend_by_month.agg_by([agg.sum_("MonthSpend=Spend")], by=["Month"])
            .natural_join(latest_month.view("LatestMonth=Month"), on=[])
            .where("Month == LatestMonth")
            .view("MonthSpend"),
            on=[],
        )
        .natural_join(review.agg_by([agg.count_("ToReview")]), on=[])
        .natural_join(checks.where("Status == `MISMATCH`").agg_by([agg.count_("Mismatches")]), on=[])
    )

    return dict(
        postings=postings, checks=checks, spend_by_month=spend_by_month, spend_by_category=spend_by_category,
        cash_flow=cash_flow, balances=balances, net_worth=net_worth, register=register, review=review, kpis=kpis,
        waterfall=waterfall, waterfall_by_month=waterfall_by_month, category_x_tag=category_x_tag,
        ledger_view=ledger_view, recurring=recurring,
        budget_by_category=budget_by_category, budget_by_tag=budget_by_tag,
        budget_2026=budget_2026, budget_2027=budget_2027, actual_2026=actual_2026,
        budget_2027_smoothed=budget_2027_smoothed, budget_2027_runrate=budget_2027_runrate,
        budget_2026_smoothed=budget_2026_smoothed,
        forecast=forecast, forecast_compare=forecast_compare,
    )


# Publish the boot-time tables as globals for ad-hoc work in the IDE.
_t = load()
postings, balances, register, review = _t["postings"], _t["balances"], _t["register"], _t["review"]
spend_by_month, spend_by_category, cash_flow, net_worth = (
    _t["spend_by_month"], _t["spend_by_category"], _t["cash_flow"], _t["net_worth"])
statement_checks = _t["checks"]
waterfall, waterfall_by_month, category_x_tag, ledger_view = (
    _t["waterfall"], _t["waterfall_by_month"], _t["category_x_tag"], _t["ledger_view"])


# --- components ------------------------------------------------------------

def _money(x) -> str:
    return "–" if x is None else f"${x:,.2f}"


@ui.component
def kpi_card(label: str, value: str, variant: str = "neutral"):
    return ui.view(
        ui.flex(
            ui.text(label),
            ui.heading(value, level=3, margin=0),
            ui.badge(variant.upper(), variant=variant) if variant != "neutral" else None,
            direction="column",
            gap="size-50",
        ),
        padding="size-200",
        border_width="thin",
        border_color="gray-300",
        border_radius="medium",
        background_color="gray-75",
        flex_grow=1,
    )


@ui.component
def kpi_row(t, on_reload):
    k = ui.use_row_data(t["kpis"])
    if k is None:
        return ui.text("Loading…")
    review_n = int(k["ToReview"] or 0)
    bad = int(k["Mismatches"] or 0)
    return ui.flex(
        kpi_card("Net worth", _money(k["NetWorth"])),
        kpi_card("Cash", _money(k["Cash"])),
        kpi_card("Card balances", _money(k["CardDebt"])),
        kpi_card(f"Spending {k['LatestMonth']}", _money(k["MonthSpend"])),
        kpi_card("To review", f"{review_n:,}", "notice" if review_n else "positive"),
        kpi_card("Statement checks", "all match" if not bad else f"{bad} off", "negative" if bad else "positive"),
        ui.button("Reload", on_press=on_reload, align_self="center"),
        gap="size-200",
        width="100%",
    )


@ui.component
def register_panel(t):
    accounts = ui.use_column_data(t["balances"].view("Account")) or []
    # Default to the first asset account (checking sorts first in a typical ledger).
    chosen, set_account = ui.use_state(None)
    account = chosen or next((a for a in accounts if a.startswith("Assets:")), accounts[0] if accounts else "")
    rows = ui.use_memo(lambda: t["register"].where(f"Account == `{account}`"), [t, account])
    return ui.flex(
        ui.picker(*accounts, label="Account", selected_key=account, on_selection_change=set_account),
        ui.table(
            rows,
            format_=[
                ui.TableFormat(cols=["Amount", "Balance"], value=MONEY),
                ui.TableFormat(cols="Amount", if_="Amount < 0", color="negative"),
                ui.TableFormat(cols="Flag", if_="Flag == `!`", background_color="notice"),
            ],
            density="compact",
        ),
        direction="column",
        gap="size-100",
        height="100%",
    )


GRID_COLS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Total"]


def _grid_table(table):
    return ui.table(table, format_=[
        ui.TableFormat(cols=GRID_COLS, value="#,##0;(#,##0);-"),
        ui.TableFormat(if_="Section == `Totals`", background_color="gray-200"),
        ui.TableFormat(cols="Total", background_color="gray-100"),
    ], density="compact")


def _money_table(table, cols, **kw):
    return ui.table(table, format_=[ui.TableFormat(cols=cols, value=MONEY)], density="compact", **kw)


@ui.component
def finance_layout():
    version, set_version = ui.use_state(0)
    t = ui.use_memo(lambda: _t if version == 0 else load(), [version])
    reload = lambda _e=None: set_version(version + 1)

    spend_chart = ui.use_memo(
        lambda: dx.bar(t["spend_by_month"], x="Month", y="Spend", by="Group", title="Spending by month"), [t])
    flow_chart = ui.use_memo(
        lambda: dx.bar(t["cash_flow"], x="Month", y="Total", by="Kind", barmode="group", title="Income vs spending"), [t])
    nw_chart = ui.use_memo(lambda: dx.line(t["net_worth"], x="Date", y="NetWorth", title="Net worth"), [t])
    fc_chart = ui.use_memo(
        lambda: dx.line(t["forecast"], x="Month", y="Net", by="View", markers=True,
                        title="Monthly net: actual vs budget, smoothed, run-rate"), [t])
    fc_cum_chart = ui.use_memo(
        lambda: dx.line(t["forecast"], x="Month", y="Cumulative", by="View", markers=True,
                        title="Cumulative net savings since May 2026"), [t])
    wf_chart = ui.use_memo(
        lambda: dx.bar(t["waterfall_by_month"], x="Month", y="Flow", by="Waterfall", title="Waterfall by month (A income … M overage)"), [t])

    return ui.column(
        ui.row(ui.panel(kpi_row(t, reload), title="Summary"), height=16),
        ui.row(
            ui.stack(
                ui.panel(spend_chart, title="Spending"),
                ui.panel(flow_chart, title="Cash flow"),
                ui.panel(wf_chart, title="Waterfall"),
                ui.panel(fc_chart, title="Forecast"),
                ui.panel(fc_cum_chart, title="Forecast (cumulative)"),
            ),
            ui.panel(nw_chart, title="Net worth"),
            height=42,
        ),
        ui.row(
            ui.stack(
                ui.panel(register_panel(t), title="Register"),
                ui.panel(_money_table(t["spend_by_category"], "Spend"), title="By category"),
                ui.panel(_money_table(t["balances"], "Balance"), title="Balances"),
                ui.panel(_money_table(t["review"], "Amount"), title="Review queue"),
                ui.panel(
                    ui.table(t["ledger_view"], format_=[
                        ui.TableFormat(cols="Amount", value=MONEY),
                        ui.TableFormat(cols="Flag", if_="Flag == `!`", background_color="notice"),
                        ui.TableFormat(cols="Tag", if_="Tag.isEmpty()", background_color="negative"),
                    ], density="compact"),
                    title="Transactions (category × tag)",
                ),
                ui.panel(_money_table(t["waterfall"], "Flow"), title="Waterfall (by tag)"),
                ui.panel(
                    ui.table(t["recurring"], format_=[
                        ui.TableFormat(cols=["Expected", "Actual"], value=MONEY),
                        ui.TableFormat(cols="Status", if_="Status == `missing` || Status == `zombie` || Status == `resumed`", background_color="negative"),
                        ui.TableFormat(cols="Status", if_="Status == `changed`", background_color="notice"),
                        ui.TableFormat(cols="Status", if_="Status == `paid` || Status == `prepaid`", background_color="positive"),
                    ], density="compact"),
                    title="Recurring bills",
                ),
                ui.panel(
                    ui.table(t["forecast_compare"], format_=[
                        ui.TableFormat(cols=["Net", "Actual", "ActualVsView"], value=MONEY),
                        ui.TableFormat(cols="ActualVsView", if_="ActualVsView < 0", color="negative"),
                        ui.TableFormat(cols="ActualVsView", if_="ActualVsView >= 0", color="positive"),
                    ], density="compact"),
                    title="Forecast vs actual (monthly net)",
                ),
                ui.panel(_grid_table(t["budget_2027_smoothed"]), title="Budget 2027 (smoothed bills)"),
                ui.panel(_grid_table(t["budget_2027_runrate"]), title="Budget 2027 (monthly run-rate)"),
                ui.panel(_grid_table(t["budget_2027"]), title="Budget 2027 (annual view)"),
                ui.panel(_grid_table(t["budget_2026"]), title="Budget 2026 (annual view)"),
                ui.panel(_grid_table(t["budget_2026_smoothed"]), title="Budget 2026 (smoothed bills)"),
                ui.panel(_grid_table(t["actual_2026"]), title="Actual 2026 (annual view)"),
                ui.panel(_money_table(t["budget_by_category"], ["Budget", "Actual", "Variance"]), title="Budget vs actual (category)"),
                ui.panel(_money_table(t["budget_by_tag"], ["Budget", "Actual", "Variance"]), title="Budget vs actual (tag)"),
                ui.panel(_money_table(t["category_x_tag"], "Spend"), title="Category × tag"),
                ui.panel(
                    ui.table(
                        t["checks"],
                        format_=[
                            ui.TableFormat(cols=["Statement", "Ledger", "Diff"], value=MONEY),
                            ui.TableFormat(cols="Status", if_="Status == `MISMATCH`", background_color="negative"),
                            ui.TableFormat(cols="Status", if_="Status == `OK`", background_color="positive"),
                        ],
                        density="compact",
                    ),
                    title="Statement checks",
                ),
            ),
        ),
    )


finance_dashboard = ui.dashboard(finance_layout())
