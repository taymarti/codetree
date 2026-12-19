import reflex as rx
from tv.state import ChartState
from frontend.lightweight_chart.lightweight_chart import LightweightChart

def index():
    return rx.vstack(
        rx.text("Live Chart Feed"),
        rx.button(
            rx.cond(~ChartState.running, "Start Feed", "Stop Feed"),
            on_click=ChartState.toggle_feed
        ),
        LightweightChart.create(data=ChartState.chart_data),
    )

app = rx.App()
app.add_page(index)