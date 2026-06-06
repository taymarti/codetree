#!/usr/bin/env python3
"""Export all uncompleted tasks from Microsoft To Do lists to JSON and CSV."""

import csv
import json
import sys
from pathlib import Path
from datetime import datetime

import requests

# Add the todo module to path
sys.path.insert(0, str(Path(__file__).parent))

from todo.auth import get_cached_token

GRAPH_API_BASE = "https://graph.microsoft.com/beta"

def load_list_ids():
    """Load list IDs from group_to_list.csv.csv"""
    csv_file = Path(__file__).parent / "group_to_list.csv.csv"

    if not csv_file.exists():
        print(f"Error: {csv_file} not found")
        return []

    list_ids = {}
    with open(csv_file, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            list_id = row.get('id')
            display_name = row.get('displayName')
            if list_id:
                list_ids[list_id] = display_name

    print(f"Loaded {len(list_ids)} lists from CSV")
    return list_ids

def get_uncompleted_tasks(token):
    """Fetch all uncompleted tasks from all lists."""
    list_ids = load_list_ids()

    if not list_ids:
        print("No lists found to query")
        return []

    all_tasks = []
    headers = {"Authorization": f"Bearer {token}"}

    for list_id, display_name in list_ids.items():
        try:
            print(f"Fetching tasks from: {display_name}")

            response = requests.get(
                f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks",
                headers=headers,
                params={"$top": 200}
            )

            if response.status_code == 200:
                tasks = response.json().get("value", [])

                # Filter for uncompleted tasks
                for task in tasks:
                    if task.get("status") != "completed":
                        task["listName"] = display_name
                        all_tasks.append(task)

                print(f"  ✓ Found {len([t for t in tasks if t.get('status') != 'completed'])} uncompleted tasks")
            else:
                print(f"  ✗ Failed to fetch tasks: {response.status_code}")

        except Exception as e:
            print(f"  ✗ Error fetching tasks: {e}")

    return all_tasks

def export_json(tasks, output_file="uncompleted_tasks.json"):
    """Export tasks as raw JSON."""
    with open(output_file, 'w') as f:
        json.dump(tasks, f, indent=2, default=str)
    print(f"\n✅ Exported {len(tasks)} tasks to {output_file}")

def export_csv(tasks, output_file="uncompleted_tasks.csv"):
    """Export tasks as CSV with specified columns."""
    fieldnames = ["task_name", "task_notes", "task_reminder_date_time", "task_due_date_time", "list_name", "task_id"]

    with open(output_file, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()

        for task in tasks:
            # Extract dueDateTime (full ISO format)
            due_date_time = ""
            if task.get("dueDateTime"):
                due_date_time = task["dueDateTime"].get("dateTime", "")

            # Extract reminderDateTime (full ISO format)
            reminder_date_time = ""
            if task.get("reminderDateTime"):
                reminder_date_time = task["reminderDateTime"].get("dateTime", "")

            # Extract notes (body)
            notes = task.get("bodyPreview", "") or task.get("body", {}).get("content", "")

            writer.writerow({
                "task_name": task.get("title", ""),
                "task_notes": notes,
                "task_reminder_date_time": reminder_date_time,
                "task_due_date_time": due_date_time,
                "list_name": task.get("listName", ""),
                "task_id": task.get("id", ""),
            })

    print(f"✅ Exported {len(tasks)} tasks to {output_file}")

def main():
    """Main function."""
    print("=" * 60)
    print("Microsoft To Do Task Exporter")
    print("=" * 60)

    # Get authentication token
    token = get_cached_token()
    if not token:
        print("❌ Error: No authentication token found")
        print("Please authenticate using the web app first")
        return 1

    print("✓ Authenticated successfully\n")

    # Fetch tasks
    print("Fetching uncompleted tasks...")
    tasks = get_uncompleted_tasks(token)

    if not tasks:
        print("❌ No uncompleted tasks found")
        return 1

    print(f"\n✓ Total uncompleted tasks: {len(tasks)}\n")

    # Export files
    export_json(tasks)
    export_csv(tasks)

    print("\n" + "=" * 60)
    print("Export complete!")
    print("=" * 60)

    return 0

if __name__ == "__main__":
    sys.exit(main())
