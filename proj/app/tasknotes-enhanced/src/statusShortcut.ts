import { App, Notice } from "obsidian";

/**
 * Ctrl+click (Cmd+click on a Mac) on a task card's status dot marks the task
 * done in one go, instead of clicking through every status in between — on
 * any TaskNotes card: the pivot board, the stock Kanban board, task lists.
 *
 * It goes through the same TaskNotes calls a plain click on the dot does, so
 * everything that follows a status change (completion date, auto-archive,
 * calendar sync) happens as usual:
 * - a one-off task gets TaskNotes' completed status via updateTaskProperty —
 *   the call a plain click makes with the *next* status;
 * - a recurring task has no done state of its own (a plain click completes
 *   today's occurrence), so this completes today's occurrence, and leaves it
 *   alone if it's already complete rather than toggling it back.
 */

type TaskLike = { path: string; status?: string; recurrence?: unknown; complete_instances?: string[] };

type TaskNotesLike = {
	cacheManager?: { getTaskInfo?(path: string): Promise<TaskLike | null> | TaskLike | null };
	statusManager?: {
		getCompletedStatuses?(): string[];
		isCompletedStatus?(value: string): boolean;
		getStatusConfig?(value: string): { label?: string } | undefined;
	};
	updateTaskProperty?(task: TaskLike, property: string, value: unknown): Promise<unknown>;
	toggleRecurringTaskComplete?(task: TaskLike, date?: Date): Promise<unknown>;
};

function tasknotesOf(app: App): TaskNotesLike | undefined {
	return (app as unknown as { plugins?: { plugins?: Record<string, TaskNotesLike> } }).plugins?.plugins?.tasknotes;
}

/** Today as TaskNotes keys a recurring task's completed occurrences: local YYYY-MM-DD. */
function todayKey(): string {
	const now = new Date();
	const pad = (n: number) => String(n).padStart(2, "0");
	return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export async function markDone(app: App, path: string): Promise<void> {
	const tasknotes = tasknotesOf(app);
	const task = await tasknotes?.cacheManager?.getTaskInfo?.(path);
	if (!tasknotes || !task) {
		new Notice("Couldn't find that task in TaskNotes.");
		return;
	}
	if (task.recurrence) {
		if ((task.complete_instances ?? []).includes(todayKey())) {
			new Notice("Today's occurrence is already complete.");
			return;
		}
		await tasknotes.toggleRecurringTaskComplete?.(task, new Date());
		return;
	}
	const done = tasknotes.statusManager?.getCompletedStatuses?.()[0];
	if (!done || !tasknotes.updateTaskProperty) {
		new Notice("TaskNotes has no completed status to set.");
		return;
	}
	if (task.status && tasknotes.statusManager?.isCompletedStatus?.(task.status)) return;
	await tasknotes.updateTaskProperty(task, "status", done);
}

/**
 * Listens on the whole document in the capture phase, so a Ctrl/Cmd+click on
 * a status dot is handled here before TaskNotes' own click handler on the dot
 * (which would cycle the status) or its card (which would open or select it)
 * ever see it. Any other click passes straight through. Returns the
 * function that stops listening.
 */
export function installStatusShortcut(app: App, enabled: () => boolean): () => void {
	const onClick = (event: MouseEvent) => {
		if (!(event.ctrlKey || event.metaKey) || !enabled()) return;
		const dot = (event.target as HTMLElement | null)?.closest?.<HTMLElement>(".task-card__status-dot");
		const path = dot?.dataset.taskPath;
		if (!dot || !path) return;
		event.preventDefault();
		event.stopImmediatePropagation();
		markDone(app, path).catch((error) => {
			console.error("[tasknotes-enhanced] Couldn't mark task done", error);
			new Notice("Couldn't mark that task done — see the console.");
		});
	};
	document.addEventListener("click", onClick, true);
	return () => document.removeEventListener("click", onClick, true);
}
