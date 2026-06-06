import reflex as rx
import requests
import csv
import os
from todo.auth import get_cached_token, get_user_info, get_auth_url

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"


class TodoState(rx.State):
    tasks: list[dict] = []
    lists_with_tasks: dict[str, list[dict]] = {}
    loading: bool = False
    is_force_refreshing: bool = False
    lists_queried: int = 0
    total_lists_to_query: int = 0
    error: str = ""
    auth_status: str = ""
    user_id: str = ""
    auth_url: str = "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?client_id=588272a0-a5a2-409a-b938-3e8f94d13a36&redirect_uri=http%3A%2F%2Flocalhost%3A3001%2Fcallback&response_type=code&scope=Tasks.Read%20Calendars.ReadWrite%20User.Read"
    selected_groups: list[str] = []
    list_to_group: dict[str, str] = {}
    list_metadata: dict[str, dict] = {}
    all_groups: list[str] = []

    @rx.event(background=True)
    async def check_auth_on_startup(self):
        """Check if user is already authenticated from cached token."""
        try:
            token = get_cached_token()
            if token:
                user = get_user_info(token)
                if user:
                    async with self:
                        self.auth_status = "authenticated"
                        self.user_id = user
                        print(f"[Auth] User already authenticated: {user}")
                else:
                    async with self:
                        self.auth_status = "unauthenticated"
            else:
                async with self:
                    self.auth_status = "unauthenticated"
        except Exception as e:
            print(f"[Auth] Startup check failed: {e}")
            async with self:
                self.auth_status = "unauthenticated"

    def toggle_group(self, name: str):
        if name in self.selected_groups:
            self.selected_groups.remove(name)
        else:
            self.selected_groups.append(name)

    def force_refresh_tasks(self):
        """Clear cache and force refresh."""
        import os
        cache_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
        if os.path.exists(cache_file):
            os.remove(cache_file)
        self.is_force_refreshing = True
        self.selected_groups = []
        self.load_tasks()

    @rx.var(cache=True)
    def group_lists_map(self) -> dict[str, list[str]]:
        result = {}
        for group in self.all_groups:
            lists = [l for l, m in self.list_metadata.items() if m.get('groupName') == group]
            result[group] = sorted(lists, key=lambda l: self.list_metadata.get(l, {}).get('listNo', 999))
        return result

    @rx.event(background=True)
    async def load_tasks(self):
        if self.auth_status != "authenticated":
            return

        async with self:
            self.loading = True

        try:
            token = get_cached_token()
            headers = {"Authorization": f"Bearer {token}"}
            
            lists_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers)
            lists = lists_resp.json().get("value", [])
            
            lists_with_tasks = {}
            all_tasks = []
            
            for lst in lists:
                name = lst['displayName']
                if name.lower() in {'tasks', 'flagged emails', 'important', 'my day', 'planned'}:
                    continue
                    
                tasks_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists/{lst['id']}/tasks", headers=headers, params={"$top": 100})
                tasks = tasks_resp.json().get("value", [])
                active = [t for t in tasks if t.get("status") != "completed"]
                lists_with_tasks[name] = active
                all_tasks.extend(active)
            
            csv_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
            with open(csv_path, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['List Name', 'Task Title', 'Status', 'Importance', 'Due Date'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        due = task.get("dueDateTime", {}).get("dateTime", "").split("T")[0] if task.get("dueDateTime") else ""
                        w.writerow([list_name, task.get("title", ""), task.get("status", ""), task.get("importance", ""), due])
            
            group_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "group_to_list.csv.csv")
            list_metadata = {}
            groups_order = {}
            if os.path.exists(group_path):
                with open(group_path) as f:
                    for row in csv.DictReader(f):
                        ln = row['displayName']
                        list_metadata[ln] = {'groupName': row['groupName'], 'listNo': int(row['listNo'])}
                        if ln not in lists_with_tasks:
                            lists_with_tasks[ln] = []
                        groups_order[int(row['groupNo'])] = row['groupName']
                all_groups = [groups_order[i] for i in sorted(groups_order)]
            else:
                all_groups = []
            
            async with self:
                self.tasks = all_tasks
                self.lists_with_tasks = lists_with_tasks
                self.list_metadata = list_metadata
                self.all_groups = all_groups
                self.loading = False
        except Exception as e:
            async with self:
                self.error = str(e)
                self.loading = False
