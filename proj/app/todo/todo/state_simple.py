"""Minimal working state."""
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
    selected_groups: list[str] = []
    list_to_group: dict[str, str] = {}
    list_metadata: dict[str, dict] = {}
    all_groups: list[str] = []

    def toggle_group(self, name: str):
        if name in self.selected_groups:
            self.selected_groups.remove(name)
        else:
            self.selected_groups.append(name)

    @rx.var(cache=True)
    def group_lists_map(self) -> dict:
        result = {}
        for group in self.all_groups:
            result[group] = [l for l, m in self.list_metadata.items() if m.get('groupName') == group]
            result[group].sort(key=lambda l: self.list_metadata.get(l, {}).get('listNo', 999))
        return result

    @rx.event(background=True)
    async def load_tasks(self):
        """Load tasks from Graph."""
        # Auth check
        if not self.auth_status:
            try:
                token = get_cached_token()
                user = get_user_info(token) if token else None
                if user:
                    async with self:
                        self.auth_status = "authenticated"
                        self.user_id = user
                        if not self.auth_url:
                            self.auth_url = get_auth_url()
            except:
                pass

        if self.auth_status != "authenticated":
            return

        async with self:
            self.loading = True

        try:
            token = get_cached_token()
            headers = {"Authorization": f"Bearer {token}"}

            # Fetch lists
            lists = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers).json().get("value", [])

            lists_with_tasks = {}
            all_tasks = []

            for lst in lists:
                list_name = lst['displayName']
                if list_name.lower() in {'tasks', 'flagged emails', 'important', 'my day', 'planned'}:
                    continue

                tasks = requests.get(f"{GRAPH_API_BASE}/me/todo/lists/{lst['id']}/tasks", headers=headers, params={"$top": 100}).json().get("value", [])

                active = []
                for t in tasks:
                    if t.get("status") != "completed":
                        t["title_html"] = t["title"].replace("#", '<a href="#">#</a>').replace('<a href="#">#</a>', lambda m: '<a href="#">#' + m.group(0).split('#')[1] + '</a>' if len(m.group(0).split('#')) > 1 else m.group(0))
                        active.append(t)
                lists_with_tasks[list_name] = active
                all_tasks.extend(active)

            # Save CSV
            csv_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
            with open(csv_path, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['List Name', 'Task Title', 'Status', 'Importance', 'Due Date'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        due = task.get("dueDateTime", {}).get("dateTime", "").split("T")[0] if task.get("dueDateTime") else ""
                        w.writerow([list_name, task.get("title", ""), task.get("status", ""), task.get("importance", ""), due])

            # Load groups
            group_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "group_to_list.csv.csv")
            list_to_group = {}
            list_metadata = {}
            groups_order = {}
            if os.path.exists(group_path):
                with open(group_path) as f:
                    for row in csv.DictReader(f):
                        ln = row['displayName']
                        list_to_group[ln] = row['groupName']
                        list_metadata[ln] = {'groupName': row['groupName'], 'listNo': int(row['listNo'])}
                        if ln not in lists_with_tasks:
                            lists_with_tasks[ln] = []
                        g_no = int(row['groupNo'])
                        if g_no not in groups_order:
                            groups_order[g_no] = row['groupName']
                all_groups = [groups_order[i] for i in sorted(groups_order)]
            else:
                all_groups = []

            async with self:
                self.tasks = all_tasks
                self.lists_with_tasks = lists_with_tasks
                self.list_to_group = list_to_group
                self.list_metadata = list_metadata
                self.all_groups = all_groups
                self.loading = False
        except Exception as e:
            async with self:
                self.error = str(e)
                self.loading = False
