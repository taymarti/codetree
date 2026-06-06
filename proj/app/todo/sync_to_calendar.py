#!/usr/bin/env python3
"""Sync uncompleted tasks with reminders/due dates to Outlook calendar."""

import csv
import json
import re
import sys
from pathlib import Path
from datetime import datetime, timedelta
import pytz

import requests

# Add the todo module to path
sys.path.insert(0, str(Path(__file__).parent))

from todo.auth import get_cached_token

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
CSV_FILE = "uncompleted_tasks.csv"
EVENT_MARKER = "TaskSync"  # Marker to identify events created by this script


def load_tasks_from_csv():
    """Load tasks from the CSV file that have reminders or due dates (not in the past)."""
    csv_path = Path(__file__).parent / CSV_FILE

    if not csv_path.exists():
        print(f"Error: {csv_path} not found")
        return []

    tasks_to_sync = []
    now = datetime.now(pytz.UTC)

    with open(csv_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            # Only include tasks with reminder or due date
            due_date_str = row.get('task_due_date_time')
            reminder_date_str = row.get('task_reminder_date_time')

            if not (due_date_str or reminder_date_str):
                continue

            # Check if date is in the past
            date_to_check = due_date_str or reminder_date_str
            try:
                task_date = parse_iso_datetime(date_to_check)
                if task_date and task_date < now:
                    # Skip tasks with past dates
                    continue
            except:
                pass

            tasks_to_sync.append(row)

    print(f"Loaded {len(tasks_to_sync)} tasks with reminders or due dates (future only)")
    return tasks_to_sync


def parse_iso_datetime(iso_str):
    """Parse ISO 8601 datetime string (keep as-is, don't convert timezone)."""
    if not iso_str:
        return None

    try:
        # Handle the format: 2026-05-11T11:50:00.0000000
        dt = datetime.fromisoformat(iso_str.replace('Z', '+00:00').split('.')[0])

        # Keep the time as-is - Outlook will display in user's local timezone
        # Just ensure timezone-aware
        if dt.tzinfo is None:
            # If no timezone info, treat as user's local timezone (Eastern)
            eastern = pytz.timezone('US/Eastern')
            dt = eastern.localize(dt)

        return dt
    except Exception as e:
        print(f"Error parsing datetime '{iso_str}': {e}")
        return None


def parse_date_range_from_notes(notes_str, default_date=None):
    """Parse date range from task notes format like [6/6-6/7] or [10:30-11:30].

    If end time < start time (e.g., [23:00-02:00]), spans midnight to next day.

    Returns: (start_datetime, end_datetime, is_all_day) or (None, None, False)
    """
    if not notes_str:
        return None, None, False

    # Check if first line matches pattern [something-something]
    first_line = notes_str.split('\n')[0].strip()
    match = re.match(r'\[(.*?)\]', first_line)

    if not match:
        return None, None, False

    range_str = match.group(1)
    # Split on hyphen, en-dash, or em-dash
    parts = re.split(r'[-–—]', range_str)

    if len(parts) != 2:
        return None, None, False

    start_str, end_str = parts[0].strip(), parts[1].strip()

    try:
        current_year = datetime.now().year

        # Determine if we're dealing with dates or times
        has_date_start = '/' in start_str or len(start_str.split('-')) == 3
        has_date_end = '/' in end_str or len(end_str.split('-')) == 3
        has_time_start = ':' in start_str
        has_time_end = ':' in end_str

        # Parse start
        if has_date_start:
            # Format: M/D or M/D/YYYY
            if start_str.count('/') == 1:
                start_str = f"{start_str}/{current_year}"
            start_dt = datetime.strptime(start_str, '%m/%d/%Y')
            start_all_day = not has_time_start
        elif has_time_start:
            # Just time, use default date
            if default_date is None:
                return None, None, False
            time_part = datetime.strptime(start_str, '%H:%M')
            start_dt = default_date.replace(hour=time_part.hour, minute=time_part.minute, second=0, microsecond=0)
            start_all_day = False
        else:
            return None, None, False

        # Parse end
        if has_date_end:
            # Format: M/D or M/D/YYYY
            if end_str.count('/') == 1:
                end_str = f"{end_str}/{current_year}"
            end_dt = datetime.strptime(end_str, '%m/%d/%Y')
            end_all_day = not has_time_end
        elif has_time_end:
            # Just time, use default date
            if default_date is None:
                return None, None, False
            time_part = datetime.strptime(end_str, '%H:%M')
            end_dt = default_date.replace(hour=time_part.hour, minute=time_part.minute, second=0, microsecond=0)
            end_all_day = False

            # If end time < start time (and both are time-only), it crosses midnight
            if has_time_start and has_time_end and not has_date_start and not has_date_end:
                if end_dt < start_dt:
                    end_dt = end_dt + timedelta(days=1)
        else:
            return None, None, False

        # Adjust for all-day events (add 1 day to end)
        is_all_day = start_all_day and end_all_day
        if is_all_day:
            end_dt = end_dt + timedelta(days=1)

        # Add timezone info if not all-day
        if not is_all_day:
            eastern = pytz.timezone('US/Eastern')
            # Check if already timezone-aware
            if start_dt.tzinfo is None:
                start_dt = eastern.localize(start_dt)
            else:
                start_dt = start_dt.astimezone(eastern)

            if end_dt.tzinfo is None:
                end_dt = eastern.localize(end_dt)
            else:
                end_dt = end_dt.astimezone(eastern)

        return start_dt, end_dt, is_all_day

    except Exception as e:
        return None, None, False


def find_existing_event(token, task_id, task_name):
    """Find an existing event created by this script for this task."""
    headers = {"Authorization": f"Bearer {token}"}

    try:
        # Search for events with our marker and matching task
        filter_str = f"categories/any(c:c eq '{EVENT_MARKER}') and contains(subject, '{task_name[:30]}')"
        response = requests.get(
            f"{GRAPH_API_BASE}/me/events",
            headers=headers,
            params={"$filter": filter_str, "$top": 10}
        )

        if response.status_code == 200:
            events = response.json().get('value', [])
            # Look for an exact match on our marker
            for event in events:
                if EVENT_MARKER in event.get('categories', []):
                    return event

        return None
    except Exception:
        return None


def build_event_body(task, start_dt, end_dt, is_all_day, remaining_notes):
    """Build the calendar event body."""
    task_name = task.get('task_name', 'Task')
    list_name = task.get('list_name', '')

    if is_all_day:
        # True all-day event: isAllDay=true with start/end at midnight and end
        # on the day AFTER the last day (Graph treats end as exclusive).
        event_body = {
            "subject": task_name,
            "isAllDay": True,
            "start": {
                "dateTime": start_dt.strftime('%Y-%m-%dT00:00:00.0000000'),
                "timeZone": "Eastern Standard Time"
            },
            "end": {
                "dateTime": end_dt.strftime('%Y-%m-%dT00:00:00.0000000'),
                "timeZone": "Eastern Standard Time"
            },
            "categories": [EVENT_MARKER],
            "body": {
                "contentType": "text",
                "content": f"From list: {list_name}" + (f"\n\n{remaining_notes}" if remaining_notes else "")
            }
        }
    else:
        # Format times without timezone suffix - use timeZone field instead
        start_time_str = start_dt.strftime('%Y-%m-%dT%H:%M:%S')
        end_time_str = end_dt.strftime('%Y-%m-%dT%H:%M:%S')

        event_body = {
            "subject": task_name,
            "isAllDay": False,
            "start": {
                "dateTime": start_time_str,
                "timeZone": "Eastern Standard Time"
            },
            "end": {
                "dateTime": end_time_str,
                "timeZone": "Eastern Standard Time"
            },
            "isReminderOn": True,
            "reminderMinutesBeforeStart": 15,
            "categories": [EVENT_MARKER],
            "body": {
                "contentType": "text",
                "content": f"From list: {list_name}" + (f"\n\n{remaining_notes}" if remaining_notes else "")
            }
        }

    return event_body


def create_or_update_event(token, task, dry_run=False):
    """Create or update a calendar event for a task."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }

    # Get base date (due or reminder)
    event_date_str = task.get('task_due_date_time') or task.get('task_reminder_date_time')
    if not event_date_str:
        return False, "No date available", None

    base_date = parse_iso_datetime(event_date_str)
    if not base_date:
        return False, "Could not parse date", None

    task_name = task.get('task_name', 'Task')
    task_notes = task.get('task_notes', '')

    # Try to parse date range from notes
    start_dt, end_dt, is_all_day = parse_date_range_from_notes(task_notes, base_date)

    # Extract location if present (format: [dates] @ Location)
    location = ""
    remaining_notes = task_notes
    if start_dt:
        first_line = task_notes.split('\n')[0]
        remaining_notes = '\n'.join(task_notes.split('\n')[1:]).strip()

        # Check for location after " @ "
        if " @ " in first_line:
            location = first_line.split(" @ ", 1)[1].strip()
    else:
        # Use default logic: 1 hour event
        start_dt = base_date
        end_dt = base_date + timedelta(hours=1)
        is_all_day = False

    # Build event body
    event_body = build_event_body(task, start_dt, end_dt, is_all_day, remaining_notes)

    # Add location if found
    if location:
        event_body["location"] = {"displayName": location}

    if dry_run:
        return True, "DRY RUN", event_body

    # Check if event already exists
    existing = find_existing_event(token, task.get('task_id'), task_name)
    existing_event_id = existing.get('id') if existing else None

    # Graph won't let you PATCH a timed event into an all-day one (or vice
    # versa) — it's a type change. If the type flipped, delete and recreate.
    if existing and bool(existing.get('isAllDay')) != bool(is_all_day):
        requests.delete(f"{GRAPH_API_BASE}/me/events/{existing_event_id}", headers=headers)
        existing_event_id = None

    try:
        if existing_event_id:
            # Graph only supports PATCH to update an event (PUT returns 405).
            response = requests.patch(
                f"{GRAPH_API_BASE}/me/events/{existing_event_id}",
                headers=headers,
                json=event_body
            )

            if response.status_code in [200, 201]:
                return True, f"Updated (ID: {existing_event_id})", event_body
            else:
                return False, f"Failed to update: {response.status_code}", None
        else:
            # Create new event
            response = requests.post(
                f"{GRAPH_API_BASE}/me/events",
                headers=headers,
                json=event_body
            )

            if response.status_code == 201:
                event_data = response.json()
                return True, f"Created (ID: {event_data.get('id', 'unknown')})", event_body
            else:
                try:
                    error_data = response.json()
                    error_msg = error_data.get('error', {}).get('message', 'Unknown error')
                except:
                    error_msg = response.text[:100]
                return False, f"HTTP {response.status_code}: {error_msg}", None

    except Exception as e:
        return False, str(e), None


def sync_tasks_to_calendar(token, dry_run=False):
    """Sync all tasks with dates to calendar."""
    tasks = load_tasks_from_csv()

    if not tasks:
        print("No tasks to sync")
        return 0

    mode = "DRY RUN" if dry_run else "SYNC"
    print(f"\n{mode}: {len(tasks)} tasks to calendar...\n")

    success_count = 0
    error_count = 0

    for i, task in enumerate(tasks, 1):
        task_name = task.get('task_name', 'Unnamed')[:60]
        due_date = task.get('task_due_date_time', '')
        reminder_date = task.get('task_reminder_date_time', '')
        date_str = due_date or reminder_date
        date_type = "due" if due_date else "reminder"

        print(f"[{i}/{len(tasks)}] {task_name}")
        print(f"  Date ({date_type}): {date_str[:19]}")

        success, message, event_body = create_or_update_event(token, task, dry_run=dry_run)

        if success:
            print(f"  ✓ {message}")
            if dry_run and event_body:
                # Print event details in dry run mode
                if 'start' in event_body and 'dateTime' in event_body['start']:
                    print(f"    Start: {event_body['start']['dateTime']}")
                    print(f"    End: {event_body['end']['dateTime']}")
                elif 'start' in event_body and 'date' in event_body['start']:
                    print(f"    Start: {event_body['start']['date']} (all-day)")
                    print(f"    End: {event_body['end']['date']}")
            success_count += 1
        else:
            print(f"  ✗ {message}")
            error_count += 1

    print("\n" + "=" * 60)
    print(f"{mode} Results:")
    print(f"  ✓ Created/Updated: {success_count}")
    print(f"  ✗ Errors: {error_count}")
    print("=" * 60)

    return success_count


def main():
    """Main function."""
    print("=" * 60)
    print("Sync Tasks to Outlook Calendar")
    print("=" * 60)
    print()

    # Get authentication token
    token = get_cached_token()
    if not token:
        print("❌ Error: No authentication token found")
        print("Please authenticate using the web app first")
        return 1

    print("✓ Authenticated successfully\n")

    # Sync live
    print("Creating/updating calendar events...\n")
    sync_tasks_to_calendar(token, dry_run=False)

    return 0


if __name__ == "__main__":
    sys.exit(main())
