"""Simple todo state management."""
import reflex as rx
import requests
import csv
import os
from todo.auth import get_cached_token, get_user_info, get_auth_url

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"


class TodoState(rx.State):
    """Main application state."""
    tasks: list[dict] = []
    lists_with_tasks: dict[str, list[dict]] = {}
    loading: bool = False
    error: str = ""
    auth_status: str = ""
    user_id: str = ""
    auth_url: str = ""
    current_group: str = ""
    selected_groups: list[str] = []
    list_to_group: dict[str, str] = {}
    list_metadata: dict[str, dict] = {}
    all_groups: list[str] = []

    def toggle_group(self, group_name: str):
        """Toggle group selection."""
        if group_name in self.selected_groups:
            self.selected_groups.remove(group_name)
        else:
            self.selected_groups.append(group_name)

    @rx.var(cache=True)
    def group_lists_map(self) -> dict[str, list[str]]:
        """Get lists organized by group."""
        groups_dict = {}
        for list_name, metadata in self.list_metadata.items():
            group = metadata.get('groupName', 'Uncategorized')
            if group not in groups_dict:
                groups_dict[group] = []
            groups_dict[group].append((list_name, metadata.get('listNo', 999)))

        result = {}
        for group in self.all_groups:
            if group in groups_dict:
                sorted_lists = sorted(groups_dict[group], key=lambda x: x[1])
                result[group] = [list_name for list_name, _ in sorted_lists]
        return result

    @rx.event(background=True)
    async def load_tasks(self):
        """Fetch tasks from Graph."""
        # Check auth and get URL on first load
        if not self.auth_url:
            try:
                url = get_auth_url()
                async with self:
                    self.auth_url = url
            except:
                pass

        if not self.auth_status:
            try:
                token = get_cached_token()
                if token:
                    user = get_user_info(token)
                    if user:
                        async with self:
                            self.auth_status = "authenticated"
                            self.user_id = user
            except:
                pass

        if self.auth_status != "authenticated":
            async with self:
                self.error = "Not authenticated"
            return

        token = get_cached_token()
        if not token:
            async with self:
                self.error = "No token"
            return

        try:
            async with self:
                self.loading = True
                self.error = ""

            headers = {"Authorization": f"Bearer {token}"}

            # Get lists
            lists_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers)
            if lists_resp.status_code != 200:
                async with self:
                    self.error = f"Failed to fetch lists: {lists_resp.status_code}"
                    self.loading = False
                return

            lists_with_tasks = {}
            all_tasks = []

            for list_item in lists_resp.json().get("value", []):
                list_id = list_item['id']
                list_name = list_item['displayName']

                # Skip smart lists
                if list_name.lower() in {'tasks', 'flagged emails', 'important', 'my day', 'planned', 'all'}:
                    continue

                tasks_resp = requests.get(
                    f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks",
                    headers=headers,
                    params={"$top": 100}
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

            # Export to CSV
            csv_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
            with open(csv_file, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['List Name', 'Task Title', 'Status', 'Importance', 'Due Date'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        due_date = ""
                        if task.get("dueDateTime"):
                            due_date = task["dueDateTime"].get("dateTime", "").split("T")[0]
                        writer.writerow([list_name, task.get("title", ""), task.get("status", ""), task.get("importance", ""), due_date])

            # Export uncompleted for sync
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
                        list_metadata[list_name] = {'groupName': row['groupName'], 'listNo': int(row['listNo'])}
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
                self.list_to_group = list_to_group
                self.list_metadata = list_metadata
                self.all_groups = all_groups_list
                self.loading = False

        except Exception as e:
            print(f"Error: {e}")
            async with self:
                self.error = f"Error: {str(e)}"
                self.loading = False
