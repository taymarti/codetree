"""Simple todo state management."""
import reflex as rx
import requests
import csv
import os
from todo.auth import get_cached_token, get_user_info, get_auth_url

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"

# Smart lists to ignore
SMART_LISTS = {
    "tasks", "flaggedEmails", "flaggedEmail", "important", "myDay",
    "planned", "all", "tasks_v2"
}


class TodoState(rx.State):
    """Main application state."""
    tasks: list[dict] = []
    lists_with_tasks: dict[str, list[dict]] = {}
    loading: bool = False
    is_force_refreshing: bool = False
    lists_queried: int = 0
    total_lists_to_query: int = 0
    error: str = ""
    auth_status: str = ""
    user_id: str = ""
    auth_url: str = ""
    current_group: str = ""
    selected_groups: list[str] = []
    list_to_group: dict[str, str] = {}
    list_metadata: dict[str, dict] = {}
    all_groups: list[str] = []
    total_list_count: int = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Initialize auth URL on startup
        try:
            self.auth_url = get_auth_url()
        except Exception as e:
            print(f"[State] Failed to get auth URL: {e}")

    def select_group(self, group_name: str):
        """Select a group to view."""
        self.current_group = group_name

    def toggle_group(self, group_name: str):
        """Toggle a group's selection for multi-group view."""
        if group_name in self.selected_groups:
            self.selected_groups.remove(group_name)
        else:
            self.selected_groups.append(group_name)

    @rx.var(cache=True)
    def group_lists_map(self) -> dict[str, list[str]]:
        """Get lists organized by group with sorting."""
        groups_dict = {}
        for list_name, metadata in self.list_metadata.items():
            group = metadata.get('groupName', 'Uncategorized')
            if group not in groups_dict:
                groups_dict[group] = []
            groups_dict[group].append((list_name, metadata.get('listNo', 999)))

        # Sort lists within each group by listNo
        result = {}
        for group in self.all_groups:
            if group in groups_dict:
                sorted_lists = sorted(groups_dict[group], key=lambda x: x[1])
                result[group] = [list_name for list_name, _ in sorted_lists]

        return result

    def force_refresh_tasks(self):
        """Clear cache and force refresh from Graph."""
        import os

        self.is_force_refreshing = True
        self.selected_groups = []
        self.lists_with_tasks = {}
        self.all_groups = []
        self.loading = True
        self.lists_queried = 0
        self.total_lists_to_query = 0

        # Delete cache file
        cache_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
        if os.path.exists(cache_file):
            try:
                os.remove(cache_file)
                print("[State] Cleared cache")
            except Exception as e:
                print(f"[State] Failed to clear cache: {e}")

    @rx.event(background=True)
    async def load_tasks(self):
        """Fetch tasks from Microsoft Graph."""
        if self.auth_status != "authenticated":
            async with self:
                self.error = "Not authenticated"
            return

        token = get_cached_token()
        if not token:
            async with self:
                self.error = "No token available"
            return

        try:
            headers = {"Authorization": f"Bearer {token}"}

            # Check for cache
            tasks_csv_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")

            if os.path.exists(tasks_csv_file) and not self.is_force_refreshing:
                # Use cached data
                print(f"[State] Loading from cache")
                lists_with_tasks = {}
                all_tasks = []
                with open(tasks_csv_file, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        import re
                        list_name = row['List Name']
                        if list_name not in lists_with_tasks:
                            lists_with_tasks[list_name] = []
                        title = row['Task Title']
                        title_html = re.sub(
                            r'(#\w+)',
                            r'<a href="#" style="color:#0f172a;text-decoration:underline">\1</a>',
                            title
                        )
                        lists_with_tasks[list_name].append({
                            "title": title,
                            "title_html": title_html,
                            "status": row['Status'],
                            "importance": row['Importance'],
                            "dueDateTime": {"dateTime": row['Due Date']} if row['Due Date'] else {}
                        })
                        all_tasks.append({
                            "title": row['Task Title'],
                            "status": row['Status'],
                            "importance": row['Importance'],
                        })

                # Load group mapping
                group_csv_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "group_to_list.csv.csv")
                list_to_group = {}
                list_metadata = {}
                group_order = {}
                if os.path.exists(group_csv_file):
                    with open(group_csv_file, 'r') as f:
                        reader = csv.DictReader(f)
                        for row in reader:
                            list_name = row['displayName']
                            list_to_group[list_name] = row['groupName']
                            list_metadata[list_name] = {
                                'groupName': row['groupName'],
                                'listNo': int(row['listNo'])
                            }
                            if list_name not in lists_with_tasks:
                                lists_with_tasks[list_name] = []
                            group_no = int(row['groupNo'])
                            if group_no not in group_order:
                                group_order[group_no] = row['groupName']
                    all_groups_list = [group_order[i] for i in sorted(group_order.keys())]
                else:
                    all_groups_list = []

                async with self:
                    self.tasks = all_tasks
                    self.lists_with_tasks = lists_with_tasks
                    self.total_list_count = len(list_to_group) if list_to_group else len(lists_with_tasks)
                    self.list_to_group = list_to_group
                    self.list_metadata = list_metadata
                    self.all_groups = all_groups_list
                    if self.all_groups:
                        self.current_group = self.all_groups[0]
                    self.loading = False
                    self.is_force_refreshing = False
                return

            # Fetch from Graph
            print("[State] Fetching from Graph API")

            # Get list of lists
            csv_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "todo_delta_response.csv")
            id_to_name = {}

            if not os.path.exists(csv_file):
                # Query Graph for lists
                print("[State] Fetching list metadata from Graph")
                lists_resp = requests.get(
                    f"{GRAPH_API_BASE}/me/todo/lists",
                    headers=headers,
                )
                if lists_resp.status_code == 200:
                    for list_item in lists_resp.json().get("value", []):
                        id_to_name[list_item['id']] = list_item['displayName']
            else:
                with open(csv_file, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        id_to_name[row['id']] = row['displayName']

            print(f"[State] Loaded {len(id_to_name)} lists")

            # Set up progress
            async with self:
                self.total_lists_to_query = len(id_to_name)
                self.lists_queried = 0

            lists_with_tasks = {}
            all_tasks = []

            # Query each list
            for idx, (list_id, list_name) in enumerate(id_to_name.items(), 1):
                tasks_resp = requests.get(
                    f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks",
                    headers=headers,
                    params={"$top": 100},
                )

                if tasks_resp.status_code == 200:
                    import re
                    list_tasks = tasks_resp.json().get("value", [])
                    active_tasks = []
                    for t in list_tasks:
                        if t.get("status") != "completed":
                            title = t.get("title", "")
                            title_html = re.sub(
                                r'(#\w+)',
                                r'<a href="#" style="color:#0f172a;text-decoration:underline">\1</a>',
                                title
                            )
                            t["title_html"] = title_html
                            active_tasks.append(t)
                    lists_with_tasks[list_name] = active_tasks
                    all_tasks.extend(active_tasks)

                # Update progress
                async with self:
                    self.lists_queried = idx

            # Export tasks to CSV
            csv_output_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
            with open(csv_output_file, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['List Name', 'Task Title', 'Status', 'Importance', 'Due Date'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        due_date = task.get("dueDateTime", {}).get("dateTime", "").split("T")[0] if task.get("dueDateTime", {}).get("dateTime") else ""
                        writer.writerow([
                            list_name,
                            task.get("title", ""),
                            task.get("status", ""),
                            task.get("importance", ""),
                            due_date
                        ])
            print(f"[State] Exported tasks to CSV")

            # Export uncompleted tasks for calendar sync
            uncompleted_csv = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uncompleted_tasks.csv")
            with open(uncompleted_csv, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['task_name', 'task_notes', 'task_reminder_date_time', 'task_due_date_time', 'list_name', 'task_id'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        if task.get("status") != "completed":
                            writer.writerow([
                                task.get("title", ""),
                                task.get("bodyPreview", ""),
                                task.get("reminderDateTime", {}).get("dateTime", "") if task.get("reminderDateTime") else "",
                                task.get("dueDateTime", {}).get("dateTime", "") if task.get("dueDateTime") else "",
                                list_name,
                                task.get("id", "")
                            ])

            # Load group mapping
            group_csv_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "group_to_list.csv.csv")
            list_to_group = {}
            list_metadata = {}
            group_order = {}
            if os.path.exists(group_csv_file):
                with open(group_csv_file, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        list_name = row['displayName']
                        list_to_group[list_name] = row['groupName']
                        list_metadata[list_name] = {
                            'groupName': row['groupName'],
                            'listNo': int(row['listNo'])
                        }
                        if list_name not in lists_with_tasks:
                            lists_with_tasks[list_name] = []
                        group_no = int(row['groupNo'])
                        if group_no not in group_order:
                            group_order[group_no] = row['groupName']
                all_groups_list = [group_order[i] for i in sorted(group_order.keys())]
            else:
                all_groups_list = []

            async with self:
                self.tasks = all_tasks
                self.lists_with_tasks = lists_with_tasks
                self.total_list_count = len(list_to_group) if list_to_group else len(lists_with_tasks)
                self.list_to_group = list_to_group
                self.list_metadata = list_metadata
                self.all_groups = all_groups_list
                if self.all_groups:
                    self.current_group = self.all_groups[0]
                self.loading = False
                self.is_force_refreshing = False

            # Auto-sync to calendar
            print(f"[State] Syncing tasks to calendar in background")
            import subprocess
            import sys
            import threading

            def sync_calendar():
                try:
                    app_dir = os.path.dirname(os.path.abspath(__file__))
                    sync_script = os.path.join(app_dir, '..', 'sync_to_calendar.py')
                    subprocess.run([sys.executable, sync_script], capture_output=True, timeout=120)
                    print("[State] Calendar sync complete")
                except Exception as e:
                    print(f"[State] Calendar sync error: {e}")

            threading.Thread(target=sync_calendar, daemon=True).start()

        except Exception as e:
            print(f"[State] Task fetch failed: {e}")
            async with self:
                self.error = f"Error: {str(e)}"
                self.loading = False
                self.is_force_refreshing = False

    def check_auth(self):
        """Check if user is authenticated."""
        try:
            token = get_cached_token()
            print(f"[State] check_auth - token: {bool(token)}")

            if token:
                user = get_user_info(token)
                print(f"[State] check_auth - user: {user}")
                if user:
                    self.auth_status = "authenticated"
                    self.user_id = user
                    print(f"[State] User authenticated: {user}")
                else:
                    self.auth_status = ""
                    self.user_id = ""
            else:
                self.auth_status = ""
                self.user_id = ""
        except Exception as e:
            print(f"[State] check_auth error: {e}")
            self.auth_status = ""
