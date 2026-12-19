"""Todo app UI - Microsoft To-Do (dark) inspired styling."""
import reflex as rx
from todo.state import TodoState

# --- Design tokens (Microsoft To-Do dark theme) ---
FONT = "'Segoe UI', 'Segoe UI Web (West European)', -apple-system, BlinkMacSystemFont, Roboto, 'Helvetica Neue', sans-serif"
BG_APP = "#202020"        # main content background
BG_SIDEBAR = "#1b1b1b"    # left navigation
BG_SURFACE = "#252526"    # list columns / cards
BG_HEADER = "#2d2d2d"     # list/column header strip
BG_HOVER = "rgba(255,255,255,0.06)"
BG_SELECTED = "rgba(255,255,255,0.10)"
BORDER = "#333333"
TEXT = "#f3f3f3"          # primary text
TEXT_DIM = "#a0a0a0"      # secondary text
TEXT_FAINT = "#6f6f6f"    # tertiary / icons
ACCENT = "#4cc2ff"        # To-Do blue accent

# JS expression: snapshot the board element to a PNG data URL via html2canvas.
# Resolves to "" if the board isn't on screen. Returned to email_screenshot().
CAPTURE_JS = """
(async () => {
  if (typeof html2canvas === 'undefined') return '';
  const el = document.getElementById('board-capture');
  if (!el) return '';
  // Temporarily lift height/overflow constraints so the whole board (every
  // column at full height) is captured, not just the visible viewport.
  const saved = [];
  const lift = (n) => {
    const cs = getComputedStyle(n);
    if (n === el || ['auto','scroll','hidden'].includes(cs.overflowY)
        || ['auto','scroll','hidden'].includes(cs.overflowX)) {
      saved.push([n, n.getAttribute('style')]);
      n.style.height = 'auto';
      n.style.maxHeight = 'none';
      n.style.overflow = 'visible';
    }
  };
  const parent = el.parentElement;
  if (parent) {
    saved.push([parent, parent.getAttribute('style')]);
    parent.style.height = 'auto';
    parent.style.maxHeight = 'none';
    parent.style.overflow = 'visible';
  }
  lift(el);
  el.querySelectorAll('*').forEach(lift);
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  let url = '';
  try {
    const canvas = await html2canvas(el, {
      backgroundColor: '#202020', scale: 1.25, useCORS: true,
      width: el.scrollWidth, height: el.scrollHeight,
      windowWidth: el.scrollWidth, windowHeight: el.scrollHeight,
    });
    url = canvas.toDataURL('image/jpeg', 0.92);
  } catch (e) { url = ''; }
  saved.forEach(([n, s]) => { if (s === null) n.removeAttribute('style'); else n.setAttribute('style', s); });
  return url;
})()
"""


def _view_toggle(label, active, on_click) -> rx.Component:
    """High-contrast pill toggle for the view options (Columns/Rows, Fit/Fixed)."""
    return rx.button(
        label,
        on_click=on_click,
        width="100%",
        size="1",
        padding="3",
        cursor="pointer",
        weight="medium",
        variant="surface",
        background=rx.cond(active, ACCENT, "#323232"),
        color=rx.cond(active, "#0b2531", TEXT),
        border=rx.cond(active, f"1px solid {ACCENT}", "1px solid #565656"),
        _hover={"background": rx.cond(active, "#6fceff", "#3f3f3f")},
    )


def _detail_row(label: str, value, value_color=TEXT_DIM) -> rx.Component:
    """One 'Label: value' line in the hover card, shown only when value is set."""
    return rx.cond(
        value != "",
        rx.hstack(
            rx.text(label, size="1", color=TEXT_FAINT, width="72px", flex_shrink="0"),
            rx.text(value, size="1", color=value_color, white_space="pre-wrap"),
            spacing="2",
            align="start",
            width="100%",
        ),
        rx.fragment(),
    )


def task_details(task: dict) -> rx.Component:
    """The hover-card panel showing a task's due date, importance, notes, etc."""
    return rx.vstack(
        rx.text(task["title"], weight="bold", size="2", color=TEXT, white_space="pre-wrap"),
        rx.divider(border_color=BORDER),
        _detail_row("Due", task["due_display"]),
        _detail_row("Reminder", task["reminder_display"]),
        _detail_row(
            "Importance",
            task["importance_display"],
            value_color=rx.cond(task["importance_display"] == "High", "#ff6b6b", TEXT_DIM),
        ),
        _detail_row("Notes", task["notes"]),
        _detail_row("Subtasks", task["subtasks_display"]),
        spacing="2",
        align="start",
        width="100%",
    )


def task_row(task: dict) -> rx.Component:
    """Render a task row (circle + title) with a hover card of full details."""
    return rx.hover_card.root(
        rx.hover_card.trigger(
            rx.hstack(
                rx.box(
                    width="17px",
                    height="17px",
                    min_width="17px",
                    min_height="17px",
                    border=f"1.5px solid {TEXT_FAINT}",
                    border_radius="50%",
                    background="transparent",
                    _hover={"border_color": ACCENT},
                    cursor="pointer",
                    flex_shrink="0",
                    margin_top="1px",
                ),
                rx.vstack(
                    rx.html(
                        task["title_html"],
                        custom_style={
                            "word-break": "break-word",
                            "font-size": "13px",
                            "color": TEXT,
                            "line-height": "1.45",
                        },
                    ),
                    rx.cond(
                        task["next_subtask_display"] != "",
                        rx.text(
                            task["next_subtask_display"],
                            size="1",
                            color=TEXT_DIM,
                            white_space="pre-wrap",
                        ),
                        rx.fragment(),
                    ),
                    spacing="0",
                    align="start",
                    width="100%",
                    flex="1",
                ),
                spacing="3",
                width="100%",
                padding_x="14px",
                padding_y="9px",
                border_bottom=f"1px solid {BORDER}",
                align="start",
                _hover={"background": BG_HOVER},
                cursor="default",
            ),
        ),
        rx.hover_card.content(
            task_details(task),
            side="right",
            align="start",
            side_offset=6,
            max_width="340px",
            background=BG_HEADER,
            border=f"1px solid {BORDER}",
            border_radius="8px",
            padding="12px",
            box_shadow="0 10px 30px rgba(0,0,0,0.55)",
        ),
        open_delay=250,
        close_delay=80,
    )


def group_section(group_name: str) -> rx.Component:
    """Render a section for a single group with its lists in a 1/3 viewport height row."""
    return rx.box(
        rx.vstack(
            # Group header
            rx.heading(
                group_name,
                size="7",
                weight="bold",
                color=TEXT,
                letter_spacing="-0.01em",
                padding_bottom="14px",
            ),
            # Horizontal scrolling lists container
            rx.box(
                rx.hstack(
                    rx.foreach(
                        TodoState.group_lists_map[group_name],
                        list_column,
                    ),
                    spacing="4",
                    width="fit-content",
                    padding_bottom="4px",
                ),
                width="100%",
                overflow_x="auto",
                flex="1",
            ),
            spacing="0",
            width="100%",
        ),
        width="100%",
        padding_y="8px",
        margin_bottom="0px",
    )


def group_column(group_name: str) -> rx.Component:
    """Transposed layout: a group is a vertical column of stacked list cards."""
    return rx.vstack(
        rx.heading(
            group_name,
            size="7",
            weight="bold",
            color=TEXT,
            letter_spacing="-0.01em",
            padding_bottom="14px",
            position="sticky",
            top="0",
            background=BG_APP,
            width="100%",
            z_index="1",
        ),
        rx.vstack(
            rx.foreach(
                TodoState.group_lists_map[group_name],
                list_column,
            ),
            spacing="4",
            width="100%",
            padding_bottom="8px",
        ),
        spacing="0",
        min_width="360px",
        max_width="360px",
        flex_shrink="0",
        height="100%",
        overflow_y="auto",
        align="start",
    )


def _list_body(list_name: str) -> rx.Component:
    """The task rows (or 'No tasks') for a list — used in both card modes."""
    tasks = TodoState.lists_with_tasks[list_name]
    return rx.cond(
        tasks != [],
        rx.vstack(
            rx.foreach(tasks, task_row),
            spacing="0",
            width="100%",
            padding="0",
        ),
        rx.text(
            "No tasks",
            size="2",
            color=TEXT_FAINT,
            padding="14px",
            text_align="center",
        ),
    )


def list_column(list_name: str) -> rx.Component:
    """Render a single list card. Tasks area is either fixed-height/scrolling
    or sized to its contents (no scroll), per the fit_cards toggle."""
    tasks = TodoState.lists_with_tasks[list_name]
    is_collapsed = TodoState.collapsed_lists.contains(list_name)

    return rx.box(
        rx.vstack(
            # List header — click to collapse/expand the card.
            rx.hstack(
                rx.icon(
                    "chevron_down",
                    size=16,
                    color=TEXT_DIM,
                    flex_shrink="0",
                    style={
                        "transform": rx.cond(is_collapsed, "rotate(-90deg)", "rotate(0deg)"),
                        "transition": "transform 0.15s ease",
                    },
                ),
                rx.heading(
                    list_name,
                    size="3",
                    weight="bold",
                    color=TEXT,
                    word_break="break-word",
                    margin="0",
                    flex="1",
                ),
                rx.text(
                    tasks.length(),
                    size="1",
                    weight="medium",
                    color=TEXT_DIM,
                    flex_shrink="0",
                ),
                on_click=lambda: TodoState.toggle_list_collapsed(list_name),
                align="center",
                spacing="2",
                width="100%",
                padding_x="12px",
                padding_y="11px",
                background=BG_HEADER,
                border_bottom=rx.cond(is_collapsed, "0px", f"1px solid {BORDER}"),
                cursor="pointer",
                _hover={"background": "#343434"},
            ),
            # Tasks area: hidden when collapsed; otherwise fit-to-content or scrolling.
            rx.cond(
                is_collapsed,
                rx.fragment(),
                rx.cond(
                    TodoState.fit_cards,
                    rx.box(
                        _list_body(list_name),
                        width="100%",
                    ),
                    rx.scroll_area(
                        _list_body(list_name),
                        type_="auto",
                        scrollbars="vertical",
                        width="100%",
                        height=rx.cond(TodoState.transposed, "220px", "calc(33vh - 140px)"),
                        flex="none",
                    ),
                ),
            ),
            spacing="0",
            width="100%",
        ),
        width="100%",
        min_width="320px",
        max_width="360px",
        background=BG_SURFACE,
        border=f"1px solid {BORDER}",
        border_radius="8px",
        overflow="hidden",
        display="flex",
        flex_direction="column",
    )


def sidebar_section(title: str, children: list) -> rx.Component:
    """Render a section in the sidebar."""
    return rx.vstack(
        rx.text(
            title,
            size="1",
            weight="bold",
            color=TEXT_DIM,
            text_transform="uppercase",
            letter_spacing="0.06em",
            padding_bottom="2px",
        ),
        rx.vstack(
            *children,
            spacing="2",
            width="100%",
        ),
        spacing="3",
        width="100%",
        padding_bottom="14px",
        margin_bottom="6px",
        border_bottom=f"1px solid {BORDER}",
    )


def sidebar_group_item(group_name: str) -> rx.Component:
    """Render a click-to-toggle sidebar group item for multi-select."""
    is_selected = TodoState.selected_groups.contains(group_name)

    return rx.box(
        rx.text(
            group_name,
            size="2",
            weight=rx.cond(is_selected, "medium", "regular"),
            color=rx.cond(is_selected, TEXT, TEXT_DIM),
        ),
        on_click=lambda: TodoState.toggle_group(group_name),
        width="100%",
        padding_left="9px",
        padding_right="8px",
        padding_y="7px",
        border_radius="4px",
        border_left=rx.cond(is_selected, f"3px solid {ACCENT}", "3px solid transparent"),
        background=rx.cond(is_selected, BG_SELECTED, "transparent"),
        _hover={"background": BG_HOVER},
        cursor="pointer",
    )


def index() -> rx.Component:
    """Main dashboard with sidebar + content."""
    return rx.box(
        rx.vstack(
            rx.script("window._checkAuthOnLoad = true;"),
            rx.script(src="https://cdnjs.cloudflare.com/ajax/libs/html2canvas/1.4.1/html2canvas.min.js"),
            # Blend scrollbars into the dark theme — thin, transparent track,
            # a barely-there thumb that's only slightly more visible on hover.
            rx.html(
                "<style>"
                "::-webkit-scrollbar{width:8px;height:8px;}"
                "::-webkit-scrollbar-track{background:transparent;}"
                "::-webkit-scrollbar-thumb{background:rgba(255,255,255,0.06);border-radius:4px;}"
                "::-webkit-scrollbar-thumb:hover{background:rgba(255,255,255,0.16);}"
                "::-webkit-scrollbar-corner{background:transparent;}"
                "*{scrollbar-width:thin;scrollbar-color:rgba(255,255,255,0.06) transparent;}"
                "</style>"
            ),
            rx.box(
                on_mount=TodoState.check_auth_on_startup,
                display="none",
            ),
            rx.hstack(
                # Left Sidebar
                rx.box(
                    rx.vstack(
                        # Top section - Controls
                        sidebar_section(
                            "Your Tasks",
                            [
                                rx.vstack(
                                    rx.button(
                                        rx.cond(
                                            TodoState.loading,
                                            "Loading...",
                                            "📊 Fetch Tasks",
                                        ),
                                        on_click=TodoState.load_tasks,
                                        is_disabled=TodoState.loading,
                                        width="100%",
                                        size="2",
                                        color_scheme="blue",
                                        padding="4",
                                    ),
                                    rx.button(
                                        "🔄 Force Refresh",
                                        on_click=TodoState.force_refresh_tasks,
                                        is_disabled=TodoState.loading,
                                        width="100%",
                                        size="1",
                                        color_scheme="gray",
                                        padding="3",
                                    ),
                                    rx.button(
                                        rx.cond(
                                            TodoState.is_syncing,
                                            "Syncing...",
                                            "📅 Sync to Calendar",
                                        ),
                                        on_click=TodoState.sync_calendar,
                                        is_disabled=TodoState.is_syncing | TodoState.loading,
                                        width="100%",
                                        size="1",
                                        color_scheme="green",
                                        padding="3",
                                    ),
                                    rx.button(
                                        rx.cond(
                                            TodoState.is_emailing,
                                            "Sending...",
                                            "✉ Email screenshot",
                                        ),
                                        on_click=[
                                            TodoState.begin_email,
                                            rx.call_script(CAPTURE_JS, callback=TodoState.email_screenshot),
                                        ],
                                        is_disabled=TodoState.is_emailing | TodoState.loading,
                                        width="100%",
                                        size="1",
                                        color_scheme="purple",
                                        padding="3",
                                    ),
                                    rx.cond(
                                        TodoState.email_status != "",
                                        rx.text(TodoState.email_status, size="1", color=TEXT_DIM),
                                        rx.box(),
                                    ),
                                    rx.button(
                                        rx.cond(
                                            TodoState.is_exporting,
                                            "Exporting...",
                                            "🤖 Export for LLM",
                                        ),
                                        on_click=TodoState.export_for_llm,
                                        is_disabled=TodoState.is_exporting | TodoState.loading,
                                        width="100%",
                                        size="1",
                                        color_scheme="orange",
                                        padding="3",
                                    ),
                                    rx.cond(
                                        TodoState.export_status != "",
                                        rx.text(
                                            TodoState.export_status,
                                            size="1",
                                            color=TEXT_DIM,
                                            word_break="break-all",
                                        ),
                                        rx.box(),
                                    ),
                                    _view_toggle(
                                        rx.cond(TodoState.transposed, "▦ Columns", "▤ Rows"),
                                        TodoState.transposed,
                                        TodoState.toggle_transpose,
                                    ),
                                    _view_toggle(
                                        rx.cond(TodoState.fit_cards, "↕ Fit to content", "⤢ Fixed height"),
                                        TodoState.fit_cards,
                                        TodoState.toggle_fit_cards,
                                    ),
                                    rx.cond(
                                        TodoState.sync_status != "",
                                        rx.text(
                                            TodoState.sync_status,
                                            size="1",
                                            color=TEXT_DIM,
                                        ),
                                        rx.box(),
                                    ),
                                    spacing="2",
                                    width="100%",
                                ),
                                rx.cond(
                                    TodoState.auth_status == "authenticated",
                                    rx.text(
                                        TodoState.user_id,
                                        size="1",
                                        color=TEXT_DIM,
                                        padding="3",
                                    ),
                                    rx.box(),
                                ),
                            ],
                        ),
                        sidebar_section(
                            "OneNote",
                            [
                                rx.vstack(
                                    rx.button(
                                        rx.cond(
                                            TodoState.is_onenote_exporting,
                                            "Exporting...",
                                            "🗒️ Export OneNote",
                                        ),
                                        on_click=TodoState.export_onenote_notebook,
                                        is_disabled=TodoState.is_onenote_exporting | TodoState.loading,
                                        width="100%",
                                        size="1",
                                        color_scheme="teal",
                                        padding="3",
                                    ),
                                    rx.cond(
                                        TodoState.onenote_export_status != "",
                                        rx.text(
                                            TodoState.onenote_export_status,
                                            size="1",
                                            color=TEXT_DIM,
                                            word_break="break-all",
                                        ),
                                        rx.box(),
                                    ),
                                    spacing="2",
                                    width="100%",
                                ),
                            ],
                        ),
                        # Group navigation with checkboxes
                        rx.vstack(
                            rx.text(
                                "Groups",
                                size="1",
                                weight="bold",
                                color=TEXT_DIM,
                                text_transform="uppercase",
                                letter_spacing="0.05em",
                                padding_bottom="3",
                            ),
                            rx.checkbox(
                                "Hide empty lists",
                                checked=TodoState.hide_empty,
                                on_change=TodoState.set_hide_empty,
                                color_scheme="blue",
                                size="1",
                                color=TEXT_DIM,
                                padding_left="9px",
                                padding_bottom="6px",
                            ),
                            rx.cond(
                                TodoState.all_groups != [],
                                rx.vstack(
                                    rx.foreach(
                                        TodoState.all_groups,
                                        sidebar_group_item,
                                    ),
                                    spacing="4",
                                    width="100%",
                                ),
                                rx.text(
                                    "No groups yet",
                                    size="1",
                                    color=TEXT_FAINT,
                                ),
                            ),
                            spacing="3",
                            width="100%",
                            padding_bottom="4px",
                        ),
                        width="100%",
                        padding_left="16px",
                        padding_right="12px",
                        padding_top="18px",
                        padding_bottom="18px",
                        spacing="4",
                        overflow_y="auto",
                        height="100vh",
                    ),
                    width="300px",
                    border_right=f"1px solid {BORDER}",
                    bg=BG_SIDEBAR,
                    min_height="100vh",
                ),
                # Main content
                rx.cond(
                    TodoState.is_force_refreshing,
                    rx.box(
                        rx.vstack(
                            rx.heading("Refreshing from Graph...", size="5", color=TEXT),
                            rx.text("Querying Microsoft Graph for latest tasks", size="3", color=TEXT_DIM),
                            rx.vstack(
                                rx.text(
                                    rx.cond(
                                        TodoState.total_lists_to_query > 0,
                                        f"Lists queried: {TodoState.lists_queried} / {TodoState.total_lists_to_query}",
                                        "Initializing..."
                                    ),
                                    size="2",
                                    color=TEXT_FAINT,
                                ),
                                rx.progress(
                                    value=rx.cond(
                                        TodoState.total_lists_to_query > 0,
                                        TodoState.lists_queried / TodoState.total_lists_to_query,
                                        0
                                    ),
                                    width="300px",
                                    color_scheme="blue",
                                ),
                                spacing="3",
                                align="center",
                            ),
                            rx.spinner(size="3", color="#4cc2ff"),
                            spacing="6",
                            align="center",
                            justify="center",
                            width="100%",
                            height="100vh",
                        ),
                        width="100%",
                        bg=BG_APP,
                    ),
                    rx.cond(
                        TodoState.auth_status == "authenticated",
                        rx.cond(
                            TodoState.selected_groups != [],
                            rx.cond(
                                TodoState.transposed,
                                # Transposed: groups as side-by-side columns.
                                rx.box(
                                    rx.hstack(
                                        rx.foreach(
                                            TodoState.selected_groups,
                                            group_column,
                                        ),
                                        spacing="7",
                                        align="stretch",
                                        height="100%",
                                        width="fit-content",
                                        padding_left="44px",
                                        padding_right="40px",
                                        padding_top="32px",
                                        padding_bottom="32px",
                                        id="board-capture",
                                        background=BG_APP,
                                    ),
                                    width="100%",
                                    height="100vh",
                                    overflow_x="auto",
                                    overflow_y="hidden",
                                    bg=BG_APP,
                                ),
                                # Default: groups stacked as rows.
                                rx.box(
                                    rx.scroll_area(
                                        rx.vstack(
                                            rx.foreach(
                                                TodoState.selected_groups,
                                                lambda group: rx.vstack(
                                                    group_section(group),
                                                    rx.box(height="18px"),
                                                    spacing="0",
                                                    width="100%",
                                                ),
                                            ),
                                            spacing="0",
                                            width="100%",
                                            padding_left="44px",
                                            padding_right="40px",
                                            padding_top="32px",
                                            padding_bottom="32px",
                                            id="board-capture",
                                            background=BG_APP,
                                        ),
                                        type_="auto",
                                        width="100%",
                                    ),
                                    width="100%",
                                    min_height="100vh",
                                    bg=BG_APP,
                                ),
                            ),
                            rx.box(
                                rx.vstack(
                                    rx.text("Select groups to view tasks", size="3", color=TEXT_FAINT, text_align="center"),
                                    spacing="4",
                                    align="center",
                                    justify="center",
                                    width="100%",
                                    height="100vh",
                                ),
                                width="100%",
                                bg=BG_APP,
                            ),
                        ),
                        rx.cond(
                            # Only show the sign-in screen once we've *confirmed*
                            # there's no valid token. While auth_status is still
                            # "" the startup check is in flight — show a spinner so
                            # a returning user isn't sent to sign in prematurely.
                            TodoState.auth_status == "unauthenticated",
                            rx.box(
                                rx.vstack(
                                    rx.heading("Sign in required", size="5", color=TEXT),
                                    rx.link(
                                        rx.button("🔐 Sign in with Microsoft", size="2", color_scheme="blue"),
                                        href="https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?client_id=588272a0-a5a2-409a-b938-3e8f94d13a36&redirect_uri=http%3A%2F%2Flocalhost%3A3001%2Fcallback&response_type=code&scope=Tasks.Read%20Calendars.ReadWrite%20User.Read%20Mail.Send",
                                    ),
                                    spacing="4",
                                    align="center",
                                    justify="center",
                                    width="100%",
                                    height="100vh",
                                ),
                                width="100%",
                                bg=BG_APP,
                            ),
                            rx.box(
                                rx.center(
                                    rx.spinner(size="3", color="#4cc2ff"),
                                    width="100%",
                                    height="100vh",
                                ),
                                width="100%",
                                bg=BG_APP,
                            ),
                        ),
                    ),
                ),
                spacing="0",
                width="100%",
                height="100vh",
                align="stretch",
            ),
            spacing="0",
            width="100%",
            height="100vh",
        ),
        width="100%",
        height="100vh",
        bg=BG_APP,
        color=TEXT,
        font_family=FONT,
    )


@rx.page(route="/callback")
def callback():
    """OAuth callback handler - just redirect home."""
    return rx.box(
        rx.vstack(
            rx.heading("Redirecting...", size="5", color=TEXT),
            rx.script("window.location.href = '/';"),
            spacing="4",
            align="center",
            justify="center",
            width="100%",
            height="100vh",
        ),
        width="100%",
        height="100vh",
        bg=BG_APP,
        color=TEXT,
        font_family=FONT,
    )


app = rx.App(
    theme=rx.theme(
        appearance="dark",
        accent_color="blue",
        gray_color="slate",
        radius="medium",
    ),
)
app.add_page(index)
app.add_page(callback)
