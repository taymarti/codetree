"""Todo app UI - Professional To Do style."""
import reflex as rx
from todo.state import TodoState


def task_row(task: dict) -> rx.Component:
    """Render a single task row with centered circle checkbox and hashtag links."""
    # Use title_html if available (with hashtag links), otherwise fall back to title
    title_content = task.get("title_html", task["title"])

    return rx.hstack(
        rx.button(
            "",
            width="20px",
            height="20px",
            min_width="20px",
            min_height="20px",
            padding="0",
            border="2px solid #0f172a",
            border_radius="50%",
            background="transparent",
            _hover={"bg": "rgba(15, 23, 42, 0.05)"},
            cursor="pointer",
            margin_top="2",
        ),
        rx.html(
            title_content,
            custom_style={
                "flex": "1",
                "word-break": "break-word",
                "font-size": "0.875rem",
                "color": "#334155",
                "line-height": "1.8",
            },
        ),
        spacing="5",
        width="100%",
        padding="8",
        padding_bottom="10",
        margin_bottom="0",
        border_bottom="1px solid #e2e8f0",
        align="start",
        _hover={"bg": "#f9fafb"},
    )


def group_section(group_name: str) -> rx.Component:
    """Render a section for a single group with its lists in a 1/3 viewport height row."""
    return rx.box(
        rx.vstack(
            # Group header
            rx.heading(
                group_name,
                size="6",
                weight="bold",
                color="#0f172a",
                padding_left="0",
                padding_right="0",
                padding_top="32",
                padding_bottom="16",
            ),
            # Horizontal scrolling lists container
            rx.box(
                rx.hstack(
                    rx.foreach(
                        TodoState.group_lists_map[group_name],
                        list_column,
                    ),
                    spacing="2",
                    width="fit-content",
                    padding_left="0",
                    padding_right="12",
                    padding_top="12",
                    padding_bottom="0",
                ),
                width="100%",
                overflow_x="auto",
                flex="1",
            ),
            spacing="0",
            width="100%",
        ),
        width="100%",
        padding="20",
        padding_top="24",
        padding_bottom="24",
        margin_bottom="20",
        background="#fafbfc",
        border_radius="8px",
    )


def list_column(list_name: str) -> rx.Component:
    """Render a single list as a column with independent scrolling."""
    tasks = TodoState.lists_with_tasks[list_name]

    return rx.box(
        rx.vstack(
            # List header (sticky, doesn't scroll)
            rx.vstack(
                rx.heading(
                    list_name,
                    size="4",
                    weight="bold",
                    color="#0f172a",
                    word_break="break-word",
                    padding_left="10",
                    padding_right="10",
                    padding_top="14",
                    padding_bottom="12",
                    margin="0",
                    background="#f9fafb",
                    border_bottom="2px solid #e2e8f0",
                    text_align="center",
                    width="100%",
                ),
                spacing="0",
                width="100%",
                padding="0",
            ),
            # Scrollable tasks area (limited to ~1/3 of screen)
            rx.scroll_area(
                rx.cond(
                    tasks != [],
                    rx.vstack(
                        rx.foreach(tasks, task_row),
                        spacing="0",
                        width="100%",
                        padding="0",
                        custom_style={
                            "& > :nth-child(odd)": {
                                "background-color": "#ffffff"
                            },
                            "& > :nth-child(even)": {
                                "background-color": "#f8fafc"
                            }
                        }
                    ),
                    rx.text(
                        "No tasks",
                        size="2",
                        color="#94a3b8",
                        padding="10",
                        text_align="center",
                    ),
                ),
                type_="auto",
                width="100%",
                height="calc(33vh - 140px)",
                flex="none",
            ),
            spacing="0",
            width="100%",
        ),
        width="100%",
        min_width="380px",
        max_width="420px",
        border="1px solid #e2e8f0",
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
            color="#64748b",
            text_transform="uppercase",
            letter_spacing="0.05em",
            padding_bottom="3",
        ),
        rx.vstack(
            *children,
            spacing="4",
            width="100%",
        ),
        spacing="5",
        width="100%",
        padding_bottom="8",
        border_bottom="1px solid #e2e8f0",
    )


def sidebar_item(label: str, group_name: str) -> rx.Component:
    """Render a sidebar navigation item."""
    is_selected = TodoState.current_group == group_name

    return rx.button(
        label,
        on_click=lambda: TodoState.select_group(group_name),
        width="100%",
        padding="3",
        variant=rx.cond(is_selected, "solid", "ghost"),
        color_scheme=rx.cond(is_selected, "blue", "gray"),
        justify="start",
        size="1",
    )


def sidebar_group_item(group_name: str) -> rx.Component:
    """Render a checkbox-based sidebar group item for multi-select."""
    is_checked = TodoState.selected_groups.contains(group_name)

    return rx.hstack(
        rx.checkbox(
            is_checked=is_checked,
            on_change=lambda _: TodoState.toggle_group(group_name),
        ),
        rx.text(
            group_name,
            size="2",
            weight="medium",
            color=rx.cond(is_checked, "#0f172a", "#64748b"),
            flex="1",
        ),
        spacing="4",
        width="100%",
        padding="5",
        padding_bottom="4",
        margin_bottom="2",
        _hover={"bg": "#f1f5f9"},
    )


def index() -> rx.Component:
    """Main dashboard with sidebar + content."""
    auth_url = "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?client_id=588272a0-a5a2-409a-b938-3e8f94d13a36&redirect_uri=http%3A%2F%2Flocalhost%3A3001%2Fcallback&response_type=code&scope=Tasks.Read%20Calendars.ReadWrite%20User.Read"

    return rx.box(
        rx.vstack(
            rx.script("window._checkAuthOnLoad = true;"),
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
                                    rx.cond(
                                        TodoState.sync_status != "",
                                        rx.text(
                                            TodoState.sync_status,
                                            size="1",
                                            color="#64748b",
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
                                        color="#64748b",
                                        padding="3",
                                    ),
                                    rx.box(),
                                ),
                            ],
                        ),
                        # Group navigation with checkboxes
                        rx.vstack(
                            rx.text(
                                "Groups",
                                size="1",
                                weight="bold",
                                color="#64748b",
                                text_transform="uppercase",
                                letter_spacing="0.05em",
                                padding_bottom="3",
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
                                    color="#cbd5e1",
                                ),
                            ),
                            spacing="5",
                            width="100%",
                            padding_bottom="8",
                            border_bottom="1px solid #e2e8f0",
                        ),
                        spacing="0",
                        width="100%",
                        padding_left="24",
                        padding_right="16",
                        padding_top="20",
                        padding_bottom="20",
                        overflow_y="auto",
                        height="calc(100vh - 32px)",
                    ),
                    width="380px",
                    border_right="2px solid #e2e8f0",
                    bg="#f8fafc",
                    min_height="calc(100vh - 32px)",
                    margin_right="8",
                ),
                # Main content
                rx.cond(
                    TodoState.is_force_refreshing,
                    rx.box(
                        rx.vstack(
                            rx.heading("Refreshing from Graph...", size="5", color="#0f172a"),
                            rx.text("Querying Microsoft Graph for latest tasks", size="3", color="#64748b"),
                            rx.vstack(
                                rx.text(
                                    rx.cond(
                                        TodoState.total_lists_to_query > 0,
                                        f"Lists queried: {TodoState.lists_queried} / {TodoState.total_lists_to_query}",
                                        "Initializing..."
                                    ),
                                    size="2",
                                    color="#94a3b8",
                                ),
                                rx.progress(
                                    value=rx.cond(
                                        TodoState.total_lists_to_query > 0,
                                        TodoState.lists_queried / TodoState.total_lists_to_query,
                                        0
                                    ),
                                    width="300px",
                                ),
                                spacing="3",
                                align="center",
                            ),
                            rx.spinner(size="3", color="blue"),
                            spacing="6",
                            align="center",
                            justify="center",
                            width="100%",
                            height="calc(100vh - 32px)",
                        ),
                        width="100%",
                        bg="white",
                        margin_left="4",
                    ),
                    rx.cond(
                        TodoState.auth_status == "authenticated",
                        rx.cond(
                            TodoState.selected_groups != [],
                            rx.box(
                                rx.scroll_area(
                                    rx.vstack(
                                        rx.foreach(
                                            TodoState.selected_groups,
                                            lambda group: rx.vstack(
                                                group_section(group),
                                                rx.box(height="48px"),
                                                spacing="0",
                                                width="100%",
                                            ),
                                        ),
                                        spacing="0",
                                        width="100%",
                                        padding_left="40",
                                        padding_right="40",
                                        padding_top="40",
                                        padding_bottom="40",
                                    ),
                                    type_="auto",
                                    width="100%",
                                ),
                                width="100%",
                                min_height="calc(100vh - 32px)",
                                bg="white",
                                margin_left="4",
                            ),
                            rx.box(
                                rx.vstack(
                                    rx.text("Select groups to view tasks", size="3", color="#94a3b8", text_align="center"),
                                    spacing="4",
                                    align="center",
                                    justify="center",
                                    width="100%",
                                    height="calc(100vh - 32px)",
                                ),
                                width="100%",
                                bg="white",
                                margin_left="4",
                            ),
                        ),
                        rx.box(
                            rx.vstack(
                                rx.heading("Sign in required", size="5", color="#0f172a"),
                                rx.link(
                                    rx.button("🔐 Sign in with Microsoft", size="2", color_scheme="blue"),
                                    href="http://localhost:3001/signin",
                                    is_external=True,
                                ),
                                spacing="4",
                                align="center",
                                justify="center",
                                width="100%",
                                height="calc(100vh - 32px)",
                            ),
                            width="100%",
                            bg="white",
                            margin_left="4",
                        ),
                    ),
                ),
                spacing="0",
                width="100%",
                height="calc(100vh - 32px)",
            ),
            spacing="0",
            width="100%",
            height="100vh",
        ),
        width="100%",
        height="100vh",
        padding="4",
        bg="#ffffff",
    )


@rx.page(route="/callback")
def callback():
    """OAuth callback handler - just redirect home."""
    return rx.box(
        rx.vstack(
            rx.heading("Redirecting...", size="5"),
            rx.script("window.location.href = '/';"),
            spacing="4",
            align="center",
            justify="center",
            width="100%",
            height="100vh",
        ),
        width="100%",
        height="100vh",
        bg="white",
    )


app = rx.App()
app.add_page(index)
app.add_page(callback)
