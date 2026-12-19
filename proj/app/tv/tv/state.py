import reflex as rx
import asyncio
import time

class ChartState(rx.State):
    chart_data: list[dict] = []
    running: bool = False
    _n_tasks: int = 0  # optional: prevent duplicate tasks
    N: int = 1

    @rx.event
    def toggle_feed(self):
        self.running = not self.running
        print("Starting feed")
        if self.running:
            return ChartState.stream_data  # triggers the background task

    @rx.event(background=True)
    async def stream_data(self):
        async with self:
            if self._n_tasks > 0:
                return
            self._n_tasks += 1

        while True:
            async with self:
                if not self.running:
                    self._n_tasks -= 1
                    return

                now = int(time.time())
                self.chart_data = [
                    {"time": now - 60 * i, "value": 100 + (i % 10)}
                    for i in reversed(range(self.N))
                ]
                self.N += 1
                print(self.N, self.chart_data)
            await asyncio.sleep(2)