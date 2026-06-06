#!/usr/bin/env python3
"""Convert todo_delta_response.json to CSV with displayName and id columns."""

import json
import csv
from pathlib import Path

def json_to_csv(input_file, output_file):
    """Convert JSON delta response to CSV."""
    # Read the JSON file
    with open(input_file, 'r') as f:
        data = json.load(f)

    # Merge all value lists from all pages
    all_items = []
    for page in data.get('pages', []):
        all_items.extend(page.get('value', []))

    print(f"Found {len(all_items)} total items across {len(data.get('pages', []))} pages")

    # Write to CSV
    with open(output_file, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['displayName', 'id'])  # Header
        for item in all_items:
            writer.writerow([
                item.get('displayName', ''),
                item.get('id', '')
            ])

    print(f"✅ CSV written to {output_file}")

if __name__ == '__main__':
    script_dir = Path(__file__).parent
    input_file = script_dir / 'todo_delta_response.json'
    output_file = script_dir / 'todo_delta_response.csv'

    if not input_file.exists():
        print(f"❌ Input file not found: {input_file}")
        exit(1)

    json_to_csv(input_file, output_file)
