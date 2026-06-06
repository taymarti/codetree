# Microsoft ToDo Reflex App

This app fetches the latest tasks from Microsoft ToDo via Microsoft Graph and displays them in a simple list for verification.

## Setup

1. Install dependencies:

```bash
cd proj/app/todo
pip install -r requirements.txt
```

2. Configure authentication:

Option A: use a local project credentials file:

```bash
cp proj/app/todo/credentials.example.txt proj/app/todo/credentials.txt
# then edit proj/app/todo/credentials.txt with your values
```

Option B: use environment variables:

```bash
export AZURE_CLIENT_ID=your-client-id
export AZURE_TENANT_ID=your-tenant-id
export MS_GRAPH_ACCESS_TOKEN=your-token
```

If your Azure app registration is configured as a confidential client, also set:

```bash
export AZURE_CLIENT_SECRET=your-client-secret
```

If you choose environment variables, set them like this:

```bash
export AZURE_CLIENT_ID=your-client-id
export AZURE_TENANT_ID=your-tenant-id
```

3. Run the Reflex app:

```bash
reflex run
```

4. Click **Fetch latest tasks**. If using device code flow, follow the printed login URL and user code in your terminal.

## Notes

- The app requests the `Tasks.Read` scope from Microsoft Graph.
- Microsoft Graph will return tasks from your ToDo lists. The first 50 tasks from each list are shown.
- If you want a dashboard view later, the task data is already stored in `TodoState.tasks`.
